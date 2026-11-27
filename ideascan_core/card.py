"""Idea text in, structured card out.

The model may propose a card; the idea text itself is ground truth. Vocabulary
matches in the text are always kept, and anything the model returns is cleaned
against the vocabularies before use. With no model (or a failed one) a keyword
heuristic builds the card. `--keywords` on the command line overrides both.
"""
from .llm import llm_json
from .textutil import find_terms, norm, tokens

CARD_SYSTEM = (
    "You turn a rough app idea into a structured card for App Store research. "
    "Reply with JSON only: {\"job\": one plain sentence, \"category\": short phrase, "
    "\"keywords\": [5 to 8 short search phrases, mostly one or two words (three only for "
    "a fixed term), that a customer would type into the App Store to find this kind of app; "
    "prefer the plain words for the product, e.g. \"job scam\" over \"job scam checker\"], \"capabilities\": [names from the given list], "
    "\"desktop_needs\": [names from the given list, only for Mac-relevant needs], "
    "\"needs_background\": true|false, \"needs_persistent_data\": true|false, "
    "\"sensitive_topics\": [names from the given list], "
    "\"pricing_model\": \"one_time|subscription|free|unknown\", "
    "\"review_rules\": [ids from the given App Review list that the idea, as described, would "
    "plausibly run into; [] if none. Name a rule only for what the idea actually does]}. "
    "Describe only what the idea says; do not invent facts about the market. "
    "Keywords name what the product is, not marketing words."
)

PRICING_MODELS = ("one_time", "subscription", "free", "unknown")


def review_prompt(cfg: dict) -> str:
    """The App Review list as prompt lines, or "" when [review] is off."""
    rules = cfg.get("review", {}).get("rules", {})
    if not rules:
        return ""
    lines = [f"  {rid}: {r['summary']}" + (" (never allowed)" if r["kind"] == "never" else "")
             for rid, r in rules.items()]
    return "APP REVIEW RULES (for review_rules, use only these ids):\n" + "\n".join(lines) + "\n"


def _clean_keywords(raw, cfg) -> list[str]:
    out, seen = [], set()
    if not isinstance(raw, list):
        return out
    for k in raw:
        if not isinstance(k, str):
            continue
        n = norm(k)
        if len(n) < 3 or not 1 <= len(n.split()) <= 3 or n in seen:
            continue
        seen.add(n)
        out.append(n)
    return out[: cfg["scan"]["max_terms"]]


def _vocab_hits(text_norm: str, cfg: dict) -> dict:
    caps = {c: find_terms(text_norm, words) for c, words in cfg["vocab"]["capabilities"].items()}
    sens = {s: find_terms(text_norm, words) for s, words in cfg["vocab"]["sensitive"].items()}
    desk = {d: find_terms(text_norm, words) for d, words in cfg["vocab"].get("desktop", {}).items()}
    return {
        "capabilities": {c: t for c, t in caps.items() if t},
        "desktop": {d: t for d, t in desk.items() if t},
        "sensitive": {s: t for s, t in sens.items() if t},
        "background": find_terms(text_norm, cfg["vocab"]["background"]),
        "persistent": find_terms(text_norm, cfg["vocab"]["persistent"]),
        "offpage": find_terms(text_norm, cfg["vocab"].get("offpage", [])),
    }


def heuristic_keywords(text: str, cfg: dict) -> list[str]:
    """Vocabulary terms first, then adjacent-word pairs, then long single words."""
    stop = {w.lower() for w in cfg["vocab"]["stopwords"]}
    toks = tokens(text)
    n = norm(text)
    terms: list[str] = []

    def add(t):
        if t not in terms:
            terms.append(t)

    for words in cfg["vocab"]["capabilities"].values():
        for w in find_terms(n, words):
            if " " not in w and w not in stop:
                add(norm(w))
    for a, b in zip(toks, toks[1:]):
        if a not in stop and b not in stop and len(a) > 2 and len(b) > 2:
            add(f"{a} {b}")
    for w in sorted({t for t in toks if t not in stop and len(t) > 4}, key=lambda t: (-len(t), t)):
        add(w)
    return terms[: cfg["scan"]["max_terms"]]


def _assemble(idea: str, cfg: dict, model_card: dict | None, source: str, notes: list[str]) -> dict:
    text_n = norm(idea)
    hits = _vocab_hits(text_n, cfg)
    caps = {c: list(t) for c, t in hits["capabilities"].items()}
    sens = {s: list(t) for s, t in hits["sensitive"].items()}
    desk = {d: list(t) for d, t in hits["desktop"].items()}
    bg = bool(hits["background"])
    persistent = bool(hits["persistent"])
    job, category, pricing = "", "", "unknown"
    model_only: dict = {}  # booleans the model set with no support in the text
    review: list[str] = []  # App Review rule ids the model named (cleaned against the list)
    keywords: list[str] = []
    if model_card is not None:
        job = str(model_card.get("job", ""))[:200]
        category = str(model_card.get("category", ""))[:60]
        keywords = _clean_keywords(model_card.get("keywords"), cfg)
        for c in model_card.get("capabilities") or []:
            if isinstance(c, str) and c in cfg["vocab"]["capabilities"] and c not in caps:
                caps[c] = ["(model)"]
        for d in model_card.get("desktop_needs") or []:
            if isinstance(d, str) and d in cfg["vocab"].get("desktop", {}) and d not in desk:
                desk[d] = ["(model)"]
        for s in model_card.get("sensitive_topics") or []:
            if isinstance(s, str) and s in cfg["vocab"]["sensitive"] and s not in sens:
                sens[s] = ["(model)"]
        if not bg and model_card.get("needs_background") is True:
            bg, model_only["needs_background"] = True, True
        if not persistent and model_card.get("needs_persistent_data") is True:
            persistent, model_only["needs_persistent_data"] = True, True
        known = cfg.get("review", {}).get("rules", {})
        for rid in model_card.get("review_rules") or []:
            if isinstance(rid, str) and rid.strip() in known and rid.strip() not in review:
                review.append(rid.strip())
        if model_card.get("pricing_model") in PRICING_MODELS:
            pricing = model_card["pricing_model"]
        if not keywords:
            notes.append("model gave no usable keywords; used the keyword heuristic")
    if not keywords:
        keywords = heuristic_keywords(idea, cfg)
    return {"idea": idea.strip(), "job": job, "category": category, "keywords": keywords,
            "capabilities": caps, "desktop_needs": desk, "sensitive_topics": sens,
            "needs_background": bg, "needs_persistent_data": persistent, "model_only": model_only,
            "offpage_data": list(hits["offpage"]),
            "review_rules": review,
            "pricing_model": pricing, "source": source, "notes": notes}


def build_card(idea: str, cfg: dict, *, use_llm: bool = True, keywords=None,
               order=None, model=None, progress=None) -> dict:
    notes: list[str] = []
    model_card, source = None, "heuristic"
    if use_llm:
        prompt = (f"IDEA:\n{idea[: cfg['models'].get('max_chars', 6000)]}\n\n"
                  f"CAPABILITIES (use only these names): {', '.join(cfg['vocab']['capabilities'])}\n"
                  f"DESKTOP NEEDS (use only these names): {', '.join(cfg['vocab'].get('desktop', {}))}\n"
                  + review_prompt(cfg) +
                  f"SENSITIVE TOPICS (use only these names): {', '.join(cfg['vocab']['sensitive'])}")
        data, err, used = llm_json(cfg, CARD_SYSTEM, prompt, order=order, model=model, progress=progress)
        if err:
            notes.append(f"model: {err}")
        if data is not None:
            model_card, source = data, f"model:{used}"
        elif not err:
            notes.append("model returned nothing")
    card = _assemble(idea, cfg, model_card, source, notes)
    # Kept so a refinement can be re-merged with new text without a model call
    # (refresh_card). It is only ever read back through _assemble, which cleans it.
    card["model_card"] = model_card
    if keywords:
        card["keywords"] = _clean_keywords(list(keywords), cfg) or card["keywords"]
        card["notes"].append("keywords set on the command line")
    return card


def refresh_card(prev: dict, idea: str, cfg: dict, keywords=None) -> dict:
    """Rebuild the card for a refined idea WITHOUT calling the model.

    The previous model answer is re-merged with the new text, so anything the
    refinement says (a sensor, a background need) is picked up by the vocabulary,
    while the search phrases stay the same unless `keywords` replaces them.
    """
    model_card = prev.get("model_card") if isinstance(prev.get("model_card"), dict) else None
    card = _assemble(idea, cfg, model_card, prev.get("source", "heuristic"), [])
    card["model_card"] = model_card
    kws = _clean_keywords(list(keywords), cfg) if keywords else list(prev.get("keywords") or [])
    if kws:
        card["keywords"] = kws
    if keywords:
        card["notes"].append("keywords set by you")
    elif "keywords set on the command line" in prev.get("notes", []):
        card["notes"].append("keywords set on the command line")
    return card
