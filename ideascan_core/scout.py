"""The pipeline: idea -> card -> scan -> auto rows -> (your input) -> decision.

Two stages so the CLI can ask you questions between them without rescanning:
`prepare` does everything that needs the model or the network, `finalize`
overlays what you entered and decides.
"""
import copy
from datetime import date

from .appstore import Client, parse_platforms, run_scan
from .card import build_card
from .rubric import apply_human, auto_rows, decide


def prepare(idea: str, cfg: dict, *, use_llm=True, keywords=None, scan=None, client=None,
            as_of: date | None = None, order=None, model=None, platform=None, country=None,
            progress=None, card=None, reuse_scan=None) -> dict:
    """`progress`, if given, is called with one-line status messages as each stage runs."""
    say = progress or (lambda msg: None)
    as_of = as_of or date.today()
    if card is None:
        say("Building the idea card with the model…" if use_llm else "Building the idea card (keyword heuristic, no model)…")
        card = build_card(idea, cfg, use_llm=use_llm, keywords=keywords, order=order, model=model, progress=progress)
        say(f"  card from {card['source']}; search phrases: {', '.join(card['keywords']) or '(none)'}")
    else:
        say(f"Reusing the saved card ({card['source']}, no model call); search phrases: "
            f"{', '.join(card['keywords']) or '(none)'}")
    if scan is None:
        stores = parse_platforms(platform or cfg["scan"].get("platform", "ios"))
        say(f"Searching the App Store ({', '.join(stores)})…")
        scan = run_scan(card, cfg, client or Client(cfg), as_of, platform=platform, country=country,
                        progress=progress, reuse=reuse_scan)
        say(f"  {len(scan['apps'])} distinct apps found")
    else:
        say(f"Using the saved scan ({len(scan.get('apps', []))} apps), no network")
    say("Scoring the rubric rows…")
    rows, gates, rel = auto_rows(card, scan, cfg, as_of)
    return {"as_of": as_of, "card": card, "scan": scan, "rows": rows, "gates": gates, "relevant": rel}


def finalize(ctx: dict, cfg: dict, human: dict | None = None) -> dict:
    rows = copy.deepcopy(ctx["rows"])
    gates = copy.deepcopy(ctx["gates"])
    apply_human(rows, gates, human or {}, cfg)
    return {**{k: ctx[k] for k in ("as_of", "card", "scan", "relevant")},
            "rows": rows, "gates": gates, "result": decide(rows, gates, cfg)}
