"""Small text helpers shared by the card builder and the scorer."""
import re

_WORD = re.compile(r"[a-z0-9][a-z0-9'+-]*")


def tokens(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


def norm(text: str) -> str:
    """Lowercase, punctuation-free, single-spaced."""
    return " ".join(tokens(text))


def has_phrase(haystack_norm: str, phrase: str) -> bool:
    """Whole-word phrase match, tolerant of a plural ending (s / es)."""
    p = norm(phrase)
    if not p:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(p) + r"(?:s|es)?(?![a-z0-9])"
    return re.search(pattern, haystack_norm) is not None


def find_terms(haystack_norm: str, phrases) -> list[str]:
    """The phrases (from a vocabulary list) that occur in the text, in list order."""
    seen, out = set(), []
    for ph in phrases:
        key = norm(ph)
        if key and key not in seen and has_phrase(haystack_norm, ph):
            seen.add(key)
            out.append(ph)
    return out
