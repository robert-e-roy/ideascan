#!/usr/bin/env python3
"""ideascan: turn a rough app idea into a researched, scored decision.

    ideascan.py "I want an app that tells me when someone leaves a geofence"
    ideascan.py --no-llm --keywords "geofence alert, family locator" idea.txt
    ideascan.py --ask "..."            # asks for the rows only you can score
    ideascan.py -                      # type the idea at a prompt; blank line finishes
    ideascan.py --platform ios,mac "..."   # research the iPhone and Mac stores together
    ideascan.py --resume RUN.json --refine "it also logs every encounter"   # rerun a saved idea, changed

Exit codes: 2 config or input error, 3 the scan produced nothing usable, 130 cancelled.
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

from ideascan_core import Client, ConfigError, finalize, load_config, prepare
from ideascan_core.appstore import parse_platforms
from ideascan_core.card import refresh_card
from ideascan_core.rubric import is_mac_only, row_spec
from ideascan_core.session import default_path, human_from_json, human_to_json, idea_text, new_session
from ideascan_core.session import load as load_session, save as save_session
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


def validate_human(human: dict, cfg: dict) -> None:
    """Catch typos before spending a model call and a network scan on them."""
    rubric = cfg["rubric"]
    for key, (val, _) in human["scores"].items():
        if key not in rubric["rows"]:
            raise ConfigError(f"unknown row '{key}' (rows: {', '.join(rubric['rows'])})")
        if not 0 <= val <= 3:
            raise ConfigError(f"score for '{key}' must be 0-3, got {val}")
    for key in human["gates"]:
        if key not in rubric["gates"]:
            raise ConfigError(f"unknown gate '{key}' (gates: {', '.join(rubric['gates'])})")


def run_round(cfg, session, *, prev=None, fixed_scan=None, refresh=False, remodel=False, say=print,
              ask=False):
    """Score the session's idea once. `prev` is the last result (its card and scan are reused:
    no model call unless `remodel`, and only new searches go to the App Store)."""
    opts = session["options"]
    idea = idea_text(session)
    as_of = date.fromisoformat(session["as_of"])
    card = None
    if prev is not None and not remodel:
        card = refresh_card(prev["card"], idea, cfg, keywords=opts.get("keywords"))
    reuse = None if (refresh or prev is None) else prev["scan"]
    client = None if fixed_scan is not None else Client(cfg, refresh=refresh)
    ctx = prepare(idea, cfg, use_llm=not opts.get("no_llm"), keywords=opts.get("keywords"), scan=fixed_scan,
                  client=client, as_of=as_of, order=opts.get("backend"), model=opts.get("model"),
                  platform=opts.get("platform"), country=opts.get("country"), progress=say,
                  card=card, reuse_scan=reuse)
    human = human_from_json(session["human"])
    if ask:
        say("\nA few rows need your judgement (Enter skips one):")
        human = ask_missing(ctx, cfg, human)
        session["human"] = human_to_json(human)
    say("Deciding…\n")
    return finalize(ctx, cfg, human)


REFINE_HELP = """Refine it? Type a change and press Enter; a blank line (or 'done') finishes.
  any text             add a feature or correction to the idea (rescored without a model call)
  score KEY=N[:why]    set a row     ({rows})
  gate KEY=pass|fail[:why]  set a gate  ({gates})
  keywords a, b, c     replace the search phrases (only new ones are searched)
  platform ios,mac     change the store(s)
  remodel              ask the model for a fresh card (slow)
  report               print the full report again
  help                 show this list"""


def apply_command(line: str, session: dict, cfg: dict) -> str:
    """Apply one refine-prompt line to the session. Returns what to do next:
    'done', 'report', 'help', 'remodel', or 'rerun'. Raises ConfigError on a bad command."""
    text = line.strip()
    word, _, rest = text.partition(" ")
    cmd = word.lower()
    if not text or cmd in ("done", "quit", "exit", "q"):
        return "done"
    if cmd in ("report", "help", "?"):
        return "help" if cmd != "report" else "report"
    if cmd == "remodel":
        return "remodel"
    if cmd == "score" and "=" in rest:
        human = human_from_json(session["human"])
        key, val = parse_score(rest)
        human["scores"][key] = val
        validate_human(human, cfg)
        session["human"] = human_to_json(human)
        return "rerun"
    if cmd == "gate" and "=" in rest:
        human = human_from_json(session["human"])
        key, val = parse_gate(rest)
        human["gates"][key] = val
        validate_human(human, cfg)
        session["human"] = human_to_json(human)
        return "rerun"
    if cmd in ("keywords", "keyword") and rest.strip():
        session["options"]["keywords"] = [k.strip() for k in rest.split(",") if k.strip()]
        return "rerun"
    if cmd == "platform" and rest.strip():
        try:
            parse_platforms(rest)
        except ValueError as e:
            raise ConfigError(f"platform: {e}")
        session["options"]["platform"] = rest.strip()
        return "rerun"
    session["refinements"].append({"text": text, "on": date.today().isoformat()})
    return "rerun"


def summarize_change(before: dict, after: dict) -> list[str]:
    """Rows, gates and the decision that moved between two results."""
    lines = []
    bc, ac = before["card"], after["card"]
    for field, label in (("capabilities", "sensors"), ("desktop_needs", "desktop needs"),
                         ("sensitive_topics", "sensitive topics")):
        added = [k for k in ac.get(field, {}) if k not in bc.get(field, {})]
        gone = [k for k in bc.get(field, {}) if k not in ac.get(field, {})]
        if added or gone:
            lines.append(f"  card {label}: " + ", ".join([f"+{k}" for k in added] + [f"-{k}" for k in gone]))
    for field, label in (("needs_background", "background"), ("needs_persistent_data", "stored data")):
        if bool(bc.get(field)) != bool(ac.get(field)):
            lines.append(f"  card {label}: {'yes' if bc.get(field) else 'no'} -> {'yes' if ac.get(field) else 'no'}")
    if bool(bc.get("offpage_data")) != bool(ac.get("offpage_data")):
        lines.append(f"  card off-page data: {', '.join(ac.get('offpage_data') or []) or 'none'}")
    if bc.get("review_rules") != ac.get("review_rules") and "review_rules" in ac:
        lines.append(f"  App Review rules: {', '.join(ac['review_rules']) or 'none'}")
    if bc.get("keywords") != ac.get("keywords"):
        lines.append(f"  search phrases: {', '.join(ac.get('keywords', []))}")
    word = {True: "PASS", False: "FAIL", None: "open"}
    for key, g in after["gates"].items():
        o = before["gates"].get(key, {})
        if o.get("value") != g["value"] or o.get("source") != g["source"]:
            lines.append(f"  {g['label']:<24} {word[o.get('value')]} ({o.get('source', '?')}) -> "
                         f"{word[g['value']]} ({g['source']})")
    fmt = lambda v: "-" if v is None else str(v)
    for key, r in after["rows"].items():
        o = before["rows"].get(key, {})
        if o.get("score") != r["score"] or o.get("source") != r["source"]:
            lines.append(f"  {r['label']:<24} {fmt(o.get('score'))} ({o.get('source', '?')}) -> "
                         f"{fmt(r['score'])} ({r['source']})")
    if not lines:
        lines.append("  nothing the rubric reads changed (the idea text is updated and saved)")
    b, a = before["result"], after["result"]
    rng = lambda x: f"{x['known']}" + (f" (range {x['low']}-{x['high']})" if x.get("missing_rows") else "")
    if b["decision"] != a["decision"] or b["known"] != a["known"]:
        dec = (f"{b['decision']} -> {a['decision']}" if b["decision"] != a["decision"] else f"{a['decision']}")
        score = f"score {rng(b)} -> {rng(a)}" if rng(b) != rng(a) else f"score {rng(a)}"
        lines.append(f"  DECISION  {dec}   {score}")
    else:
        lines.append(f"  DECISION  unchanged: {a['decision']}   score {rng(a)}")
    if a.get("why"):
        lines.append(f"            ({a['why']})")
    return lines


def refine_loop(cfg, session, out, *, save_to, refresh, say, input_fn=None, err=None):
    raw_input = input_fn or input
    err = err or sys.stderr
    help_text = REFINE_HELP.format(rows=", ".join(cfg["rubric"]["rows"]), gates=", ".join(cfg["rubric"]["gates"]))
    print("\n" + help_text, file=err)
    while True:
        try:
            line = raw_input("refine> ")
        except (EOFError, KeyboardInterrupt):
            print(file=err)
            return out
        try:
            action = apply_command(line, session, cfg)
        except ConfigError as e:
            print(f"  {e}", file=err)
            continue
        if action == "done":
            return out
        if action == "help":
            print(help_text, file=err)
            continue
        if action == "report":
            print(render(out, cfg), end="")
            continue
        before = out
        try:
            out = run_round(cfg, session, prev=out, refresh=refresh, remodel=(action == "remodel"), say=say)
        except ConfigError as e:
            print(f"  {e}", file=err)
            continue
        session["history"].append({"change": line.strip(), "decision": out["result"]["decision"],
                                   "score": out["result"]["known"]})
        print("\nWhat changed:", file=err)
        for l in summarize_change(before, out):
            print(l, file=err)
        if save_to:
            save_session(save_to, session, to_json(out))
            print(f"  saved {save_to}", file=err)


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
    ap.add_argument("--as-of", help="YYYY-MM-DD clock for date signals (default today, or the saved run's)")
    ap.add_argument("--refresh", action="store_true", help="ignore the on-disk cache and any saved scan")
    ap.add_argument("--scan-json", type=Path, help="score a saved scan instead of calling the App Store")
    ap.add_argument("--save-scan", type=Path, help="write the scan to this file")
    ap.add_argument("--score", action="append", default=[], metavar="KEY=N[:WHY]", help="set a row, e.g. repeat_use=3:weekly")
    ap.add_argument("--gate", action="append", default=[], metavar="KEY=pass|fail[:WHY]")
    ap.add_argument("--audience", help="who would pay, and where they gather (passes the evidence test)")
    ap.add_argument("--outsiders", type=int, help="outsiders who said they would pay (a typical_user 3 needs 3)")
    ap.add_argument("--ask", action="store_true", help="prompt for the rows and gates still open")
    ap.add_argument("--resume", type=Path, metavar="RUN.json", help="reopen a saved run (rescored offline; saves back to it)")
    ap.add_argument("--refine", action="append", default=[], metavar="TEXT",
                    help="add a feature or correction to the idea (repeatable)")
    ap.add_argument("--json", type=Path, help="where to save the run (default: a file under [runs] dir)")
    ap.add_argument("--no-save", action="store_true", help="do not save the run")
    ap.add_argument("--no-refine", action="store_true", help="skip the refine prompt after the report")
    ap.add_argument("--tsv", action="store_true", help="also print columns D:O of the Ideas sheet")
    ap.add_argument("--ledger", type=Path, help="append one JSON line to this ledger file")
    ap.add_argument("--quiet", action="store_true", help="no progress messages on stderr")
    args = ap.parse_args(argv)
    say = (lambda msg: None) if args.quiet else (lambda msg: print(msg, file=sys.stderr, flush=True))

    try:
        cfg = load_config(args.config)
        session = prev = None
        typed = False
        if args.resume:
            if args.idea:
                raise ConfigError("give an idea or --resume, not both (add to a saved idea with --refine)")
            if args.card_only:
                raise ConfigError("--card-only starts from an idea, not a saved run")
            session, saved = load_session(args.resume)
            prev = {"card": saved.get("card") or {}, "scan": saved.get("scan") or {}}
            idea = session["idea"]
        else:
            if not args.idea:
                raise ConfigError("give the idea as text, '-' for stdin, or a file path (or --resume RUN.json)")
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
        piped = args.idea == "-" and not typed
        if args.ask and piped:
            raise ConfigError("--ask needs the keyboard, so the idea cannot be piped in")
        try:
            as_of = (date.fromisoformat(args.as_of) if args.as_of else
                     date.fromisoformat(session["as_of"]) if session else date.today())
        except ValueError:
            raise ConfigError(f"--as-of wants YYYY-MM-DD, got '{args.as_of}'")
        human = human_from_json(session["human"]) if session else {"scores": {}, "gates": {}, "outsiders": 0}
        human["scores"].update(dict(parse_score(s) for s in args.score))
        human["gates"].update(dict(parse_gate(s) for s in args.gate))
        if args.outsiders is not None:
            human["outsiders"] = args.outsiders
        if args.audience:
            human["gates"]["paying_audience"] = (True, args.audience)
        validate_human(human, cfg)
        fixed_scan = None
        if args.scan_json:
            try:
                fixed_scan = json.loads(args.scan_json.read_text())
            except (OSError, ValueError) as e:
                raise ConfigError(f"cannot read --scan-json {args.scan_json}: {e}")
        keywords = [k.strip() for k in args.keywords.split(",") if k.strip()] if args.keywords else None
        opts = dict(session["options"]) if session else {}
        for key, val in (("platform", args.platform), ("country", args.country), ("backend", args.backend),
                         ("model", args.model), ("keywords", keywords)):
            if val is not None:
                opts[key] = val
        if args.no_llm:
            opts["no_llm"] = True
        opts.setdefault("no_llm", False)
        try:
            parse_platforms(opts.get("platform") or cfg["scan"].get("platform", "ios"))
        except ValueError as e:
            raise ConfigError(f"{'--platform' if opts.get('platform') else '[scan] platform'}: {e}")
        if session is None:
            session = new_session(idea, as_of, opts, human)
        else:
            session["options"], session["human"], session["as_of"] = opts, human_to_json(human), as_of.isoformat()
        for text in args.refine:
            if text.strip():
                session["refinements"].append({"text": text.strip(), "on": date.today().isoformat()})
        full = idea_text(session)
        words = len(full.split())
        say(("Reopened " + str(args.resume) + ": " if args.resume else "Got the idea ")
            + f"({words} word{'s' if words != 1 else ''}"
            + (f", {len(session['refinements'])} refinement(s)" if session["refinements"] else "")
            + f"): {_preview(full)}")
        if args.card_only:
            from ideascan_core import build_card
            card = build_card(full, cfg, use_llm=not opts["no_llm"], keywords=keywords,
                              order=opts.get("backend"), model=opts.get("model"), progress=say)
            print(json.dumps({k: v for k, v in card.items() if k != "model_card"}, indent=2))
            return 0
        out = run_round(cfg, session, prev=prev, fixed_scan=fixed_scan, refresh=args.refresh, say=say,
                        ask=args.ask)
    except ConfigError as e:
        print(f"ideascan: {e}", file=sys.stderr)
        return 2

    print(render(out, cfg), end="")
    if not out["scan"].get("apps") and not any(q["error"] is None for q in out["scan"].get("queries", [])):
        print("ideascan: the scan returned nothing usable (see the failed queries above)", file=sys.stderr)
        return 3
    if args.tsv:
        print("\nSheet columns D:O (paste after typing the idea's name in column A):\n" + tsv_row(out, cfg))
    if args.save_scan:
        args.save_scan.write_text(json.dumps(out["scan"], indent=2))
    save_to = None if args.no_save else (args.json or args.resume or default_path(cfg, session["idea"], as_of))
    if save_to:
        if not session["history"]:
            session["history"].append({"change": "first run", "decision": out["result"]["decision"],
                                       "score": out["result"]["known"]})
        save_session(save_to, session, to_json(out))
    if args.ledger:
        with open(args.ledger, "a", encoding="utf-8") as f:
            f.write(ledger_line(out) + "\n")
    for label, path in (("scan", args.save_scan), ("run", save_to), ("ledger line", args.ledger)):
        if path:
            say(f"Wrote {label} to {path}")
    if save_to:
        say(f"Reopen it later with: ideascan.py --resume {save_to}")
    if not args.no_refine and not piped and sys.stdin.isatty() and sys.stderr.isatty():
        out = refine_loop(cfg, session, out, save_to=save_to, refresh=args.refresh, say=say)
        if args.ledger and session["history"][-1]["change"] != "first run":
            with open(args.ledger, "a", encoding="utf-8") as f:
                f.write(ledger_line(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
