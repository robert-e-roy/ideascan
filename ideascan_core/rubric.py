"""The rubric: gates, the eight scored rows, and the decision.

Mirrors the "App Idea Scoring Rubric" sheet. Rows and gates are dicts so a
report can show every one with its weight, source and reason:

  source  auto       computed from the App Store scan
          suggested  computed from the idea text; confirm it
          human      entered by you (--score / --gate / --ask)
          missing    nothing yet; counts as unknown, never as 0

A row's score is 0-3 or None ("the input says nothing"). Open space and pricing
fit come from the scan; sensor and privacy are suggestions from the card; the
other four are yours to give.
"""
import math
from datetime import date
from statistics import median

from .config import ConfigError
from .textutil import find_terms, has_phrase, norm


def days_since(iso, as_of: date):
    """Whole days from an ISO date to the injected clock, or None if unreadable."""
    try:
        return (as_of - date.fromisoformat(str(iso)[:10])).days
    except ValueError:
        return None


def row_keys(cfg):
    return list(cfg["rubric"]["rows"])


def gate_keys(cfg):
    return list(cfg["rubric"]["gates"])


def scan_platforms(scan: dict) -> set[str]:
    """Stores a scan covered. Older scans only carry 'platform' ('ios' or 'ios+mac')."""
    return set(scan.get("platforms") or str(scan.get("platform") or "ios").split("+"))


def is_mac_only(scan: dict) -> bool:
    return scan_platforms(scan) == {"mac"}


def row_spec(cfg, key, mac_only=False) -> dict:
    """The row's label and 0/3 anchors, with the Mac variant laid over it on a Mac-only scan."""
    spec = dict(cfg["rubric"]["rows"][key])
    if mac_only:
        spec.update(cfg["rubric"].get("mac_rows", {}).get(key, {}))
    return spec


def _row(cfg, key, score, source, reason, evidence=None, mac_only=False):
    r = row_spec(cfg, key, mac_only)
    return {"key": key, "label": r["label"], "weight": r["weight"], "score": score,
            "source": source if score is not None else "missing", "reason": reason,
            "evidence": evidence or []}


def _gate(cfg, key, value, source, reason, evidence=None):
    g = cfg["rubric"]["gates"][key]
    return {"key": key, "label": g["label"], "value": value,
            "source": source if value is not None else "missing", "reason": reason,
            "evidence": evidence or []}


def relevant_apps(scan: dict, card: dict, cfg: dict) -> list[dict]:
    """Apps that mention enough of the card's keywords to be real competitors."""
    kws = card["keywords"]
    if not kws:
        return []
    need = min(cfg["scan"]["min_term_hits"], len(kws))
    excluded = set(cfg["scan"].get("exclude_genres", []))
    loose = cfg["scan"].get("match", "words") == "words"

    def hit(text, k):
        if has_phrase(text, k):
            return True
        return loose and all(has_phrase(text, w) for w in k.split())

    out = []
    for a in scan.get("apps", []):
        if a.get("genre") in excluded:
            continue
        name = norm(a.get("name", ""))
        text = norm(a.get("name", "") + " " + a.get("description", ""))
        hits = [k for k in kws if hit(text, k)]
        if len(hits) >= need or any(hit(name, k) for k in kws):
            out.append({**a, "hits": hits})
    return out


def _fmt_app(a):
    price = "free" if not a.get("price") else f"${a['price']:.2f}"
    return f"{a['name']} ({price}, {a.get('ratings', 0)} ratings)"


# ---- scan-derived rows and the free-competitor gate ----------------------

def row_open_space(scan, rel, cfg, as_of):
    if not scan.get("apps"):
        return _row(cfg, "open_space", None, "auto", "no scan data")
    if not rel:
        return _row(cfg, "open_space", None, "auto",
                    f"no relevant apps among {len(scan['apps'])} seen: widen --keywords, or score it by hand")
    paid = [a for a in rel if (a.get("price") or 0) > 0]
    n = len(paid)
    if not scan.get("complete", True) and n == 0:
        return _row(cfg, "open_space", None, "auto", "scan incomplete and no paid app found yet")
    score = 0
    for limit, s in cfg["open_space"]["bands"]:
        if n <= limit:
            score = s
            break
    days = cfg["scan"]["new_entrant_days"]
    new = [a for a in paid if (d := days_since(a.get("released"), as_of)) is not None and d <= days]
    penalty = len(new) >= cfg["open_space"]["new_entrant_penalty_at"] and score > 0
    if penalty:
        score -= 1
    reason = f"{n} relevant paid app(s); {len(new)} released in the last {days} days"
    if penalty:
        reason += " (new-entrant penalty: -1)"
    if not scan.get("complete", True):
        reason += "; scan incomplete, count may be low"
    return _row(cfg, "open_space", score, "auto", reason, [_fmt_app(a) for a in paid])


def row_pricing_fit(scan, rel, cfg):
    p = cfg["pricing"]
    paid = [a for a in rel if (a.get("price") or 0) > 0]
    free = [a for a in rel if not a.get("price")]
    anchors = [a for a in paid if p["sweet_min"] <= a["price"] <= p["sweet_max"]
               and a.get("ratings", 0) >= p["anchor_min_ratings"]]
    note = "; the API cannot see in-app subscriptions"
    if len(anchors) >= p["anchors_for_3"]:
        score = 3
    elif len(anchors) >= p["anchors_for_2"]:
        score = 2
    elif paid:
        score = 1
    elif len(free) >= p["free_wall"]:
        score = 0
        return _row(cfg, "pricing_fit", score, "auto",
                    f"{len(free)} relevant apps, all free: the market expects free" + note)
    else:
        return _row(cfg, "pricing_fit", None, "auto", "no paid price anchor and too few free apps to judge" + note)
    med = median(a["price"] for a in paid)
    return _row(cfg, "pricing_fit", score, "auto",
                f"{len(anchors)} one-time price anchor(s) between ${p['sweet_min']:.2f} and ${p['sweet_max']:.2f}; "
                f"median paid price ${med:.2f}" + note, [_fmt_app(a) for a in anchors])


def core_job_types(card, cfg, mac_only=False) -> dict:
    """The idea's capability types the core-job check looks for: {type: vocab phrases}."""
    found = card.get("desktop_needs", {}) if mac_only else card.get("capabilities", {})
    counted, _ = _split(found, cfg)
    vocab = cfg["vocab"].get("desktop", {}) if mac_only else cfg["vocab"]["capabilities"]
    return {t: vocab[t] for t in counted if t in vocab}


def core_job_match(app, types: dict) -> list[str]:
    """Which of the idea's capability types an app's name and description mention."""
    text = norm(app.get("name", "") + " " + app.get("description", ""))
    return [t for t, words in types.items() if find_terms(text, words)]


def gate_free_competitor(scan, rel, cfg, card=None):
    g = cfg["free_gate"]
    if not scan.get("apps"):
        return _gate(cfg, "free_competitor", None, "auto", "no scan data")
    free = [a for a in rel if not a.get("price")]
    strong = [a for a in free if a.get("rating", 0) >= g["min_rating"] and a.get("ratings", 0) >= g["min_ratings"]]
    bar = f"rated {g['min_rating']}+ with {g['min_ratings']}+ ratings"
    share = float(g.get("core_job_share", 0))
    types = core_job_types(card, cfg, is_mac_only(scan)) if card and share > 0 else {}
    if types:
        need = max(1, math.ceil(share * len(types)))
        doing = [(a, m) for a in strong if len(m := core_job_match(a, types)) >= need]
        topic_only = [a for a in strong if a not in [d for d, _ in doing]]
        core = f"mention {need}+ of {', '.join(types)}"
        if len(doing) >= g["fail_at"]:
            return _gate(cfg, "free_competitor", False, "auto",
                         f"{len(doing)} relevant free app(s) {bar} that also do the core job ({core})",
                         [f"{a['name']} ({a['rating']:.1f} stars, {a['ratings']} ratings; mentions {', '.join(m)})"
                          for a, m in doing])
        reason = f"no relevant free app {bar} does the core job ({core})"
        if topic_only:
            reason += f"; {len(topic_only)} strong free app(s) share the topic only (confirm they don't do the job)"
        return _gate(cfg, "free_competitor", True, "auto", reason,
                     [f"topic only: {a['name']} ({a['rating']:.1f} stars, {a['ratings']} ratings)" for a in topic_only])
    if len(strong) >= g["fail_at"]:
        return _gate(cfg, "free_competitor", False, "auto",
                     f"{len(strong)} relevant free app(s) {bar}"
                     + ("; the idea names no capability, so the core-job check could not run" if share > 0 else ""),
                     [f"{a['name']} ({a['rating']:.1f} stars, {a['ratings']} ratings)" for a in strong])
    return _gate(cfg, "free_competitor", True, "auto",
                 f"no relevant free app {bar} ({len(free)} relevant free app(s) seen)")


# ---- card-derived suggestions -------------------------------------------

MODEL_ONLY = ["(model)"]


def _trust_model(cfg) -> bool:
    return bool(cfg["models"].get("model_claims_score", False))


def _split(found: dict, cfg) -> tuple[dict, list]:
    """(counted, unconfirmed): entries backed only by the model are unconfirmed unless trusted."""
    if _trust_model(cfg):
        return dict(found), []
    counted = {k: v for k, v in found.items() if v != MODEL_ONLY}
    return counted, [k for k in found if k not in counted]


def _flag(card, key, cfg) -> tuple[bool, bool]:
    """(counted, unconfirmed) for needs_background / needs_persistent_data."""
    on = bool(card.get(key))
    model_only = on and bool(card.get("model_only", {}).get(key)) and not _trust_model(cfg)
    return on and not model_only, model_only


def _unconfirmed_note(items: list) -> str:
    return f"; model also suggested {', '.join(items)} (not counted: the idea text does not say so; confirm with --score)" if items else ""


def row_sensor(card, cfg, mac_only=False):
    """iOS: sensors. Mac-only scan: desktop context needs, same arithmetic and weight.
    Model-only claims are reported but not counted (see [models] model_claims_score)."""
    s = cfg["sensor"]
    found = card.get("desktop_needs", {}) if mac_only else card["capabilities"]
    caps, unconfirmed = _split(found, cfg)
    bg, bg_unconfirmed = _flag(card, "needs_background", cfg)
    what = "desktop need(s)" if mac_only else "capability(ies)"
    score = min(s["max"], len(caps) * s["per_capability"] + (s["background_bonus"] if bg else 0))
    bits = [f"{len(caps)} {what}: {', '.join(caps) or 'none'}"]
    bits.append("background operation" if bg else "no background operation")
    extra = unconfirmed + (["background operation"] if bg_unconfirmed else [])
    return _row(cfg, "sensor", score, "suggested",
                "; ".join(bits) + " (from the idea text; confirm)" + _unconfirmed_note(extra),
                [f"{c}: {', '.join(t)}" for c, t in caps.items()], mac_only=mac_only)


def row_privacy(card, cfg):
    p = cfg["privacy"]
    w = p["weights"]
    found, unconfirmed = _split(card["sensitive_topics"], cfg)
    score = min(p["max"], sum(w.get(t, w.get("other", 1)) for t in found))
    return _row(cfg, "privacy", score, "suggested",
                f"sensitive topic(s): {', '.join(found) or 'none'} (from the idea text; confirm)"
                + _unconfirmed_note(unconfirmed),
                [f"{t}: {', '.join(m)}" for t, m in found.items()])


def gate_chat(card, cfg, platforms=frozenset({"ios"})):
    """Passes when the idea needs something a chat assistant lacks. Sensors count when an
    iPhone/iPad store is in the scan; desktop needs count when the Mac store is."""
    needs, unconfirmed = [], []
    mobile = bool(set(platforms) & {"ios", "ipad"})
    if mobile:
        caps, u = _split(card["capabilities"], cfg)
        unconfirmed += u
        if caps:
            needs.append("sensors (" + ", ".join(caps) + ")")
    if "mac" in platforms:
        desk, u = _split(card.get("desktop_needs", {}), cfg)
        unconfirmed += u
        if desk:
            needs.append("desktop access (" + ", ".join(desk) + ")")
    for key, words in (("needs_background", "background operation"), ("needs_persistent_data", "a persistent data store")):
        on, u = _flag(card, key, cfg)
        if on:
            needs.append(words)
        elif u:
            unconfirmed.append(words)
    if card.get("offpage_data"):
        needs.append("data a chat assistant does not see (" + ", ".join(card["offpage_data"]) + ")")
    if needs:
        return _gate(cfg, "chat_test", True, "suggested",
                     "needs " + ", ".join(needs) + ", which a chat assistant lacks (from the idea text; confirm)")
    lacking = "/".join(w for w, on in (("sensor", mobile), ("desktop", "mac" in platforms)) if on)
    note = (f"; the model suggested {', '.join(unconfirmed)} but the idea text does not say so "
            "(--gate chat_test=pass:why if it is real)") if unconfirmed else ""
    return _gate(cfg, "chat_test", False, "suggested",
                 f"no {lacking}, background, persistent-data or off-page-data need found in the idea text: "
                 "a chat assistant may do it (confirm)" + note)


# ---- assembly ------------------------------------------------------------

def auto_rows(card, scan, cfg, as_of):
    """All rows and gates the tool can fill without you."""
    rel = relevant_apps(scan, card, cfg)
    rows = {k: _row(cfg, k, None, "missing", "give it with --score or --ask") for k in row_keys(cfg)}
    rows["open_space"] = row_open_space(scan, rel, cfg, as_of)
    rows["pricing_fit"] = row_pricing_fit(scan, rel, cfg)
    mac_only = is_mac_only(scan)
    rows["sensor"] = row_sensor(card, cfg, mac_only)
    rows["privacy"] = row_privacy(card, cfg)
    gates = {k: _gate(cfg, k, None, "missing", "give it with --gate, --audience or --ask") for k in gate_keys(cfg)}
    gates["chat_test"] = gate_chat(card, cfg, scan_platforms(scan))
    gates["free_competitor"] = gate_free_competitor(scan, rel, cfg, card)
    return rows, gates, rel


def apply_human(rows, gates, human, cfg):
    """Overlay what you entered. `human` = {"scores": {key: (int, text)}, "gates": {key: (bool, text)}, "outsiders": int}."""
    need = cfg["rubric"]["required_outsiders"]
    for key, (val, text) in human.get("scores", {}).items():
        if key not in rows:
            raise ConfigError(f"unknown row '{key}' (rows: {', '.join(rows)})")
        if not isinstance(val, int) or not 0 <= val <= 3:
            raise ConfigError(f"score for '{key}' must be 0-3, got {val!r}")
        reason = text or "entered by you"
        if key == "typical_user" and val > 2 and human.get("outsiders", 0) < need:
            val, reason = 2, f"capped at 2: a 3 needs {need} outsiders who say they would pay (--outsiders)"
        label = rows[key]["label"]  # keeps the Mac variant's label on a Mac-only scan
        rows[key] = {**_row(cfg, key, val, "human", reason), "label": label}
    for key, (val, text) in human.get("gates", {}).items():
        if key not in gates:
            raise ConfigError(f"unknown gate '{key}' (gates: {', '.join(gates)})")
        gates[key] = _gate(cfg, key, bool(val), "human", text or "entered by you")
    return rows, gates


def total(rows, cfg=None):
    """(known, unknown_weight): weighted score of scored rows, and weight of unscored rows."""
    known = sum(r["weight"] * r["score"] for r in rows.values() if r["score"] is not None)
    open_w = sum(r["weight"] for r in rows.values() if r["score"] is None)
    return known, open_w


def band(score, cfg):
    b = cfg["rubric"]["bands"]
    if score >= b["build"]:
        return "Build"
    if score >= b["prototype"]:
        return "Prototype risky part"
    return "Park"


def decide(rows, gates, cfg):
    """Decision dict. A failed gate parks the idea; open rows give a range, and
    the decision is still named when no possible value of them could change it."""
    known, open_w = total(rows, cfg)
    lo, hi = known, known + 3 * open_w
    failed = [g["label"] for g in gates.values() if g["value"] is False]
    open_gates = [g["label"] for g in gates.values() if g["value"] is None]
    missing = [r["label"] for r in rows.values() if r["score"] is None]
    out = {"known": known, "low": lo, "high": hi, "max": 3 * sum(r["weight"] for r in rows.values()),
           "failed_gates": failed, "open_gates": open_gates, "missing_rows": missing}
    if failed:
        out.update(decision="Park (failed gate)", settled=True,
                   why="failed gate: " + ", ".join(failed))
    elif open_gates:
        out.update(decision="Incomplete", settled=False, why="gate(s) still open: " + ", ".join(open_gates))
    elif band(lo, cfg) == band(hi, cfg):
        out.update(decision=band(lo, cfg), settled=True,
                   why="settled" if not missing else f"settled whatever the {len(missing)} open row(s) turn out to be")
    else:
        out.update(decision="Incomplete", settled=False,
                   why=f"{len(missing)} open row(s): score will land between {lo} and {hi} "
                       f"({band(lo, cfg)} to {band(hi, cfg)})")
    return out
