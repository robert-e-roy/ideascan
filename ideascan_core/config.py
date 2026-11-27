"""Load config.toml. Adapted from jobvet_core/config.py."""
import tomllib
from pathlib import Path


class ConfigError(Exception):
    """A problem with config.toml, or with input the user gave on the command line."""


REQUIRED_SECTIONS = ("models", "scan", "open_space", "pricing", "free_gate",
                     "sensor", "privacy", "rubric", "vocab")


def load_config(path: Path) -> dict:
    try:
        with open(path, "rb") as f:
            cfg = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"config not found: {path}")
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"config is not valid TOML ({path}): {e}")
    missing = [s for s in REQUIRED_SECTIONS if s not in cfg]
    if missing:
        raise ConfigError("config is missing section(s): " + ", ".join(f"[{m}]" for m in missing))
    rub = cfg["rubric"]
    for sub in ("rows", "gates", "bands"):
        if sub not in rub:
            raise ConfigError(f"config is missing section: [rubric.{sub}]")
    for k in ("build", "prototype"):
        if k not in rub["bands"]:
            raise ConfigError(f"config is missing key: rubric.bands.{k}")
    for key, row in rub["rows"].items():
        if "weight" not in row:
            raise ConfigError(f"rubric row '{key}' has no weight")
    for key, row in rub.get("mac_rows", {}).items():
        if key not in rub["rows"]:
            raise ConfigError(f"[rubric.mac_rows.{key}] names a row that is not in [rubric.rows]")
        if "weight" in row:
            raise ConfigError(f"[rubric.mac_rows.{key}] may not set a weight: it would change the max and the bands")
    rf = cfg.get("review", {}).get("rules_file")
    if rf:
        cfg["review"].update(load_review_rules(Path(path).parent / rf))
        vocab = cfg["vocab"]
        known = {"capabilities": vocab["capabilities"], "desktop": vocab.get("desktop", {}),
                 "sensitive": vocab["sensitive"]}
        for rid, r in cfg["review"]["rules"].items():
            for field, names in known.items():
                bad = [n for n in r.get(field, []) if n not in names]
                if bad:
                    raise ConfigError(f"review rule {rid}: {field} names unknown to [vocab]: {', '.join(bad)}")
    for name in cfg["models"].get("order", []):
        if name not in cfg["models"].get("backends", {}):
            raise ConfigError(f"[models] order names '{name}' but [models.backends.{name}] is not defined")
    return cfg


def load_review_rules(path: Path) -> dict:
    """The App Review rule list: {"updated", "url", "rules": {id: rule}}. Ids must be unique."""
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"[review] rules_file not found: {path}")
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"review rules are not valid TOML ({path}): {e}")
    rules = {}
    for r in data.get("rules", []):
        rid = r.get("id")
        if not rid or rid in rules:
            raise ConfigError(f"review rule id missing or repeated: {rid!r} ({path})")
        if r.get("kind") not in ("never", "conditional"):
            raise ConfigError(f"review rule {rid}: kind must be never or conditional")
        if r["kind"] == "conditional" and not r.get("condition"):
            raise ConfigError(f"review rule {rid}: a conditional rule needs a condition")
        rules[rid] = r
    return {"updated": str(data.get("updated", "")), "url": str(data.get("url", "")), "rules": rules}


def max_score(cfg: dict) -> int:
    return 3 * sum(r["weight"] for r in cfg["rubric"]["rows"].values())
