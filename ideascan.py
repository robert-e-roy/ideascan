#!/usr/bin/env python3
"""ideascan: turn a rough app idea into a researched, scored decision.

    ideascan.py "I want an app that tells me when someone leaves a geofence"
    ideascan.py --no-llm --keywords "geofence alert, family locator" idea.txt
    ideascan.py --ask "..."            # asks for the rows only you can score
    ideascan.py -                      # type the idea at a prompt; blank line finishes
    ideascan.py --platform ios,mac "..."   # research the iPhone and Mac stores together

Exit codes: 2 config or input error, 3 the scan produced nothing usable, 130 cancelled.
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

from ideascan_core import Client, ConfigError, finalize, load_config, prepare
from ideascan_core.appstore import parse_platforms
from ideascan_core.rubric import is_mac_only, row_spec
from ideascan_core.report import ledger_line, render, to_json, tsv_row

HERE = Path(__file__).resolve().parent


def parse_score(spec: str):
    """'repeat_use=3' or 'repeat_use=3:daily when walking' -> (key, (3, text))."""
    key, sep, rest = spec.partition("=")
    if not sep:
        raise ConfigError(f"--score wants key=N[:why], got '{spec}'")
    val, _, text = rest.partition(":")
    try:
        return key.strip(), (int(val), text.strip())
    except ValueError:
        raise ConfigError(f"--score {key}: '{val}' is not a whole number 0-3")


def parse_gate(spec: str):
    """'chat_test=pass' or 'paying_audience=fail:nobody asked' -> (key, (bool, text))."""
    key, sep, rest = spec.partition("=")
    val, _, text = rest.partition(":")
    if not sep or val.strip().lower() not in ("pass", "fail"):
        raise ConfigError(f"--gate wants key=pass|fail[:why], got '{spec}'")
    return key.strip(), (val.strip().lower() == "pass", text.strip())


def ask_missing(ctx: dict, cfg: dict, human: dict, input_fn=None, out=None) -> dict:
    """Prompt for every open row and gate. Enter skips; the row stays open.
    End of input (a closed or piped stdin) stops asking and keeps what was answered."""
    raw_input = input_fn or input
    out = out or sys.stderr

    def input_fn(prompt):
        try:
            return raw_input(prompt)
        except EOFError:
            raise _StopAsking

    try:
        return _ask(ctx, cfg, human, input_fn, out)
    except _StopAsking:
        print("\n(end of input: the remaining rows stay open)", file=out)
        return human


class _StopAsking(Exception):
    pass


def read_idea_interactive(input_fn=None, out=None) -> str:
    """Prompt for the idea at a terminal. A blank line (or Ctrl-D) finishes.
    Reading line by line leaves stdin open, so --ask can still prompt afterwards."""
    raw_input = input_fn or input
    out = out or sys.stderr
    print("Describe your app idea: who it is for, what it does, why they would pay.\n"
          "Finish with a blank line (or Ctrl-D). Ctrl-C cancels.\n", file=out)
    lines = []
    while True:
        try:
            line = raw_input("> " if not lines else "  ")
        except EOFError:
            print(file=out)
            break
        if not line.strip():
            if lines:
                break
            continue  # ignore leading blank lines
        lines.append(line)
    return "\n".join(lines)


def _ask(ctx, cfg, human, input_fn, out):
    rubric = cfg["rubric"]
    for key, g in ctx["gates"].items():
        if g["value"] is not None or key in human["gates"]:
            continue
        spec = rubric["gates"][key]
        print(f"\n{spec['label']}: {spec['question']}\n  passes if: {spec['pass']}", file=out)
        ans = input_fn("  pass / fail / Enter to skip: ").strip().lower()
        if ans in ("pass", "p", "fail", "f"):
            why = input_fn("  evidence (one line): ").strip()
            human["gates"][key] = (ans.startswith("p"), why)
    for key, r in ctx["rows"].items():
        if r["score"] is not None or key in human["scores"]:
            continue
        spec = row_spec(cfg, key, is_mac_only(ctx["scan"]))
        print(f"\n{spec['label']} (x{spec['weight']})\n  0 = {spec['zero']}\n  3 = {spec['three']}", file=out)
        ans = input_fn("  score 0-3, or Enter to skip: ").strip()
        if ans in ("0", "1", "2", "3"):
            why = input_fn("  evidence (one line): ").strip()
            human["scores"][key] = (int(ans), why)
    if "typical_user" in human["scores"] and human["scores"]["typical_user"][0] > 2 and not human["outsiders"]:
        ans = input_fn(f"\nHow many outsiders said they would pay? (a 3 needs {rubric['required_outsiders']}): ").strip()
        human["outsiders"] = int(ans) if ans.isdigit() else 0
    return human


def _preview(text: str, width: int = 70) -> str:
    flat = " ".join(text.split())
    return f'"{flat}"' if len(flat) <= width else f'"{flat[: width - 1]}…"'


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("idea", nargs="?", help="the idea as text, '-' for stdin, or a path to a text file")
    ap.add_argument("--config", type=Path, default=HERE / "config.toml")
    ap.add_argument("--no-llm", action="store_true", help="skip the model; build the card with the keyword heuristic")
    ap.add_argument("--backend", action="append", help="model backend(s) to try, in order (overrides [models] order)")
    ap.add_argument("--model", help="model name for the first backend")
    ap.add_argument("--keywords", help="comma-separated search phrases (override the card's)")
    ap.add_argument("--card-only", action="store_true", help="print the card and stop (no scan)")
    ap.add_argument("--platform", help="store(s) to search: ios, ipad, mac, or several, e.g. ios,mac")
    ap.add_argument("--country")
    ap.add_argument("--as-of", help="YYYY-MM-DD clock for date signals (default today)")
    ap.add_argument("--refresh", action="store_true", help="ignore the on-disk cache")
    ap.add_argument("--scan-json", type=Path, help="score a saved scan instead of calling the App Store")
    ap.add_argument("--save-scan", type=Path, help="write the scan to this file")
    ap.add_argument("--score", action="append", default=[], metavar="KEY=N[:WHY]", help="set a row, e.g. repeat_use=3:weekly")
    ap.add_argument("--gate", action="append", default=[], metavar="KEY=pass|fail[:WHY]")
    ap.add_argument("--audience", help="who would pay, and where they gather (passes the evidence test)")
    ap.add_argument("--outsiders", type=int, default=0, help="outsiders who said they would pay (a typical_user 3 needs 3)")
    ap.add_argument("--ask", action="store_true", help="prompt for the rows and gates still open")
    ap.add_argument("--json", type=Path, help="write the full result as JSON")
    ap.add_argument("--tsv", action="store_true", help="also print columns D:O of the Ideas sheet")
    ap.add_argument("--ledger", type=Path, help="append one JSON line to this ledger file")
    ap.add_argument("--quiet", action="store_true", help="no progress messages on stderr")
    args = ap.parse_args(argv)
    say = (lambda msg: None) if args.quiet else (lambda msg: print(msg, file=sys.stderr, flush=True))

    try:
        cfg = load_config(args.config)
        if not args.idea:
            raise ConfigError("give the idea as text, '-' for stdin, or a file path")
        typed = args.idea == "-" and sys.stdin.isatty()
        if typed:
            try:
                idea = read_idea_interactive()
            except KeyboardInterrupt:
                print("\nideascan: cancelled", file=sys.stderr)
                return 130
        elif args.idea == "-":
            idea = sys.stdin.read()
        elif len(args.idea) < 255 and Path(args.idea).is_file():
            idea = Path(args.idea).read_text(encoding="utf-8")
        else:
            idea = args.idea
        if not idea.strip():
            raise ConfigError("the idea is empty")
        if args.ask and args.idea == "-" and not typed:
            raise ConfigError("--ask needs the keyboard, so the idea cannot be piped in")
        try:
            as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()
        except ValueError:
            raise ConfigError(f"--as-of wants YYYY-MM-DD, got '{args.as_of}'")
        human = {"scores": dict(parse_score(s) for s in args.score),
                 "gates": dict(parse_gate(s) for s in args.gate), "outsiders": args.outsiders}
        if args.audience:
            human["gates"]["paying_audience"] = (True, args.audience)
        # Catch typos now, before spending a model call and a network scan on them.
        rubric = cfg["rubric"]
        for key, (val, _) in human["scores"].items():
            if key not in rubric["rows"]:
                raise ConfigError(f"unknown row '{key}' (rows: {', '.join(rubric['rows'])})")
            if not 0 <= val <= 3:
                raise ConfigError(f"score for '{key}' must be 0-3, got {val}")
        for key in human["gates"]:
            if key not in rubric["gates"]:
                raise ConfigError(f"unknown gate '{key}' (gates: {', '.join(rubric['gates'])})")
        scan = None
        if args.scan_json:
            try:
                scan = json.loads(args.scan_json.read_text())
            except (OSError, ValueError) as e:
                raise ConfigError(f"cannot read --scan-json {args.scan_json}: {e}")
        keywords = [k.strip() for k in args.keywords.split(",") if k.strip()] if args.keywords else None
        try:
            parse_platforms(args.platform or cfg["scan"].get("platform", "ios"))
        except ValueError as e:
            raise ConfigError(f"{'--platform' if args.platform else '[scan] platform'}: {e}")
        words = len(idea.split())
        say(f"Got the idea ({words} word{'s' if words != 1 else ''}): {_preview(idea)}")
        if args.card_only:
            from ideascan_core import build_card
            card = build_card(idea, cfg, use_llm=not args.no_llm, keywords=keywords,
                              order=args.backend, model=args.model, progress=say)
            print(json.dumps(card, indent=2))
            return 0
        client = None if scan is not None else Client(cfg, refresh=args.refresh)
        ctx = prepare(idea, cfg, use_llm=not args.no_llm, keywords=keywords, scan=scan, client=client,
                      as_of=as_of, order=args.backend, model=args.model,
                      platform=args.platform, country=args.country, progress=say)
        if args.ask:
            say("\nA few rows need your judgement (Enter skips one):")
            human = ask_missing(ctx, cfg, human)
        say("Deciding…\n")
        out = finalize(ctx, cfg, human)
    except ConfigError as e:
        print(f"ideascan: {e}", file=sys.stderr)
        return 2

    if not out["scan"].get("apps") and not any(q["error"] is None for q in out["scan"].get("queries", [])):
        print(render(out, cfg), end="")
        print("ideascan: the scan returned nothing usable (see the failed queries above)", file=sys.stderr)
        return 3
    print(render(out, cfg), end="")
    if args.tsv:
        print("\nSheet columns D:O (paste after typing the idea's name in column A):\n" + tsv_row(out, cfg))
    if args.save_scan:
        args.save_scan.write_text(json.dumps(out["scan"], indent=2))
    if args.json:
        args.json.write_text(json.dumps(to_json(out), indent=2, default=str))
    if args.ledger:
        with open(args.ledger, "a", encoding="utf-8") as f:
            f.write(ledger_line(out) + "\n")
    for label, path in (("scan", args.save_scan), ("JSON", args.json), ("ledger line", args.ledger)):
        if path:
            say(f"Wrote {label} to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
