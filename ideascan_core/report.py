"""Text, JSON, TSV and ledger output. Every row is shown with its weight."""
import json

GATE_WORD = {True: "PASS", False: "FAIL", None: "open"}


def _clip(s, n):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def review_hits(card: dict, scan: dict, cfg: dict) -> list[tuple[dict, str]]:
    """(rule, source) for each App Review rule that applies. Source is "your text" when the
    idea's own words trigger it (the backstop), else "model". Filtered to the scanned stores."""
    from .rubric import _flag, _split  # text-backed facts only, same rule as the scorer
    rules = cfg.get("review", {}).get("rules", {})
    stores = set(scan.get("platforms") or str(scan.get("platform") or "ios").split("+"))
    caps, _ = _split(card.get("capabilities", {}), cfg)
    desk, _ = _split(card.get("desktop_needs", {}), cfg)
    sens, _ = _split(card.get("sensitive_topics", {}), cfg)
    bg, _ = _flag(card, "needs_background", cfg)
    out = []
    for rid, r in rules.items():
        if r.get("platforms") and not stores & set(r["platforms"]):
            continue
        text = (set(r.get("capabilities", [])) & set(caps) or set(r.get("desktop", [])) & set(desk)
                or set(r.get("sensitive", [])) & set(sens) or (r.get("background") and bg))
        if text:
            out.append((r, "your text"))
        elif rid in (card.get("review_rules") or []):
            out.append((r, "model"))
    return sorted(out, key=lambda h: h[0]["kind"] != "never")


def review_lines(card: dict, scan: dict, cfg: dict) -> list[str]:
    """App Review rules with Apple's wording. Reported, never scored."""
    rv = cfg.get("review", {})
    if not rv.get("rules"):
        return []
    modeled = str(card.get("source", "")).startswith("model") and "review_rules" in card
    head = (f"APP REVIEW (guidelines updated {rv.get('updated') or '?'}; "
            + ("the model's reading plus your text's sensors and topics, check it)" if modeled
               else "from your text only: the model did not run)"))
    hits = review_hits(card, scan, cfg)
    if not hits:
        return ["", head, "  no rule flagged" if modeled else
                "  no rule flagged by your text; the full check needs the model"]
    out = ["", head]
    for r, src in hits:
        word = "NEVER" if r["kind"] == "never" else "ALLOWED IF"
        out.append(f"  {word:<10}  {r['id']:<11} {_clip(r['summary'], 66)}  ({src})")
        if r["kind"] == "conditional":
            out.append(f"  {'':<10}  {'':<11} if: {_clip(r['condition'], 90)}")
        if r.get("quote"):
            out.append(f"  {'':<10}  {'':<11} Apple: \"{_clip(r['quote'], 88)}\"")
    if any(r["kind"] == "never" for r, _ in hits):
        out.append("  a NEVER here would block release if it is right; it does not change the score")
    return out


def render(out: dict, cfg: dict) -> str:
    card, scan, rows, gates, res = out["card"], out["scan"], out["rows"], out["gates"], out["result"]
    rel = out["relevant"]
    paid = [a for a in rel if (a.get("price") or 0) > 0]
    lines = [f"ideascan: {_clip(card['idea'], 70)}", ""]
    lines.append(f"card ({card['source']})")
    if card["job"]:
        lines.append(f"  job:           {card['job']}")
    lines.append(f"  keywords:      {', '.join(card['keywords']) or '(none)'}")
    caps = "; ".join(f"{c} [{', '.join(t)}]" for c, t in card["capabilities"].items()) or "none"
    lines.append(f"  capabilities:  {caps}")
    def flag(key):
        on = "yes" if card[key] else "no"
        return on + (" (model)" if card.get("model_only", {}).get(key) else "")
    lines.append(f"  background:    {flag('needs_background')}    persistent data: {flag('needs_persistent_data')}")
    if card.get("offpage_data"):
        lines.append("  off-page data: " + ", ".join(card["offpage_data"]))
    if card.get("desktop_needs"):
        lines.append("  desktop needs: " + "; ".join(f"{d} [{', '.join(t)}]" for d, t in card["desktop_needs"].items()))
    for n in card["notes"]:
        lines.append(f"  note: {n}")
    failed_q = [q for q in scan.get("queries", []) if q["error"]]
    lines += ["", f"scan  {scan.get('country')}/{scan.get('platform')}, as of {scan.get('as_of')}: "
                  f"{len(scan.get('queries', []))} queries ({len(failed_q)} failed), "
                  f"{len(scan.get('apps', []))} apps seen, {len(rel)} relevant ({len(paid)} paid)"]
    multi = len(scan.get("platforms", [])) > 1
    if multi:
        per = {p: sum(1 for a in rel if p in a.get("platforms", [])) for p in scan["platforms"]}
        lines.append("  relevant by store: " + ", ".join(f"{p} {n}" for p, n in per.items()))
    for q in failed_q:
        where = f"{q['platform']} " if multi and q.get("platform") else ""
        lines.append(f"  ! {where}{q['term']}: {q['error']}")
    lines += ["", "GATES (one fail parks the idea)"]
    for g in gates.values():
        lines.append(f"  {g['label']:<22} {GATE_WORD[g['value']]:<5} {g['source']:<9} {_clip(g['reason'], 90)}")
        for e in g["evidence"][:3]:
            lines.append(f"      - {_clip(e, 90)}")
    lines += ["", f"ROWS (0-3 x weight, max {res['max']})"]
    for r in rows.values():
        sc = "-" if r["score"] is None else str(r["score"])
        pts = "" if r["score"] is None else f"= {r['weight'] * r['score']:>2}"
        lines.append(f"  {r['label']:<24} x{r['weight']}  {sc:>2} {pts:<4} {r['source']:<9} {_clip(r['reason'], 80)}")
        for e in r["evidence"][:4]:
            lines.append(f"      - {_clip(e, 90)}")
    lines += ["", f"SCORE  {res['known']} of {res['max']} scored so far"
              + (f", range {res['low']}-{res['high']}" if res["missing_rows"] else ""),
              f"DECISION  {res['decision']}  ({res['why']})"]
    if any(r["source"] == "suggested" for r in rows.values()) or any(g["source"] == "suggested" for g in gates.values()):
        lines.append("  suggested values come from the idea text; override with --score key=N or --gate key=pass|fail")
    lines += review_lines(card, scan, cfg)
    if rel:
        lines += ["", "COMPETITORS (relevant, most ratings first)"]
        for a in sorted(rel, key=lambda a: -a.get("ratings", 0))[:10]:
            price = "free" if not a.get("price") else f"${a['price']:.2f}"
            stores = f"  [{'+'.join(a.get('platforms', []))}]" if multi else ""
            lines.append(f"  {_clip(a['name'], 34):<34} {price:>7}  {a.get('ratings', 0):>6} ratings  "
                         f"{a.get('rating', 0):.1f}*  released {a.get('released') or '?'}{stores}")
            if a.get("url"):
                lines.append(f"      {a['url']}")
    return "\n".join(lines) + "\n"


def to_json(out: dict) -> dict:
    return {"as_of": out["as_of"].isoformat(), "card": out["card"], "scan": out["scan"],
            "rows": out["rows"], "gates": out["gates"], "result": out["result"]}


def tsv_row(out: dict, cfg: dict) -> str:
    """Columns D:O of the Ideas sheet: three gates, eight scores, notes. Name goes in A."""
    cells = []
    for g in out["gates"].values():
        cells.append({True: "Pass", False: "Fail", None: ""}[g["value"]])
    for r in out["rows"].values():
        cells.append("" if r["score"] is None else str(r["score"]))
    notes = f"ideascan {out['as_of'].isoformat()}: " + "; ".join(
        f"{r['key']}: {r['reason']}" for r in out["rows"].values() if r["source"] in ("auto", "human"))
    cells.append(" ".join(notes.replace("\t", " ").split()))
    return "\t".join(cells)


def ledger_line(out: dict) -> str:
    """One JSON line for the append-only ledger (the later App Store Connect loop reads it)."""
    res = out["result"]
    return json.dumps({
        "tool": "ideascan", "as_of": out["as_of"].isoformat(), "idea": out["card"]["idea"],
        "keywords": out["card"]["keywords"], "decision": res["decision"], "score": res["known"],
        "range": [res["low"], res["high"]],
        "rows": {k: r["score"] for k, r in out["rows"].items()},
        "gates": {k: g["value"] for k, g in out["gates"].items()},
        "sources": {k: r["source"] for k, r in out["rows"].items()},
    }, sort_keys=True)
