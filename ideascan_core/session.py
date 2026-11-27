"""Saved runs: everything needed to rerun and refine an idea, next to the result.

A run file is the full result JSON (card, scan, rows, gates, result) plus a
`session` block holding the INPUTS: the idea, each refinement you added, the
options, your scores and gates, and the as-of date. `--resume run.json` reads
it back; the saved card and scan are reused so a refinement costs seconds, not
a model call and a fresh scan.

Run files hold unreleased ideas, so the default directory ([runs] dir) is
outside the repo.
"""
import json
import os
import re
from datetime import date
from pathlib import Path

from .config import ConfigError

VERSION = 1


def new_session(idea: str, as_of: date, options: dict, human: dict) -> dict:
    return {"version": VERSION, "idea": idea.strip(), "refinements": [], "as_of": as_of.isoformat(),
            "options": dict(options), "human": human_to_json(human), "history": []}


def idea_text(session: dict) -> str:
    """The idea as scored: the original text, then each refinement on its own line."""
    return "\n".join([session["idea"]] + [r["text"] for r in session.get("refinements", [])])


def human_to_json(human: dict) -> dict:
    return {"scores": {k: [v, why] for k, (v, why) in human.get("scores", {}).items()},
            "gates": {k: [v, why] for k, (v, why) in human.get("gates", {}).items()},
            "outsiders": int(human.get("outsiders", 0) or 0)}


def human_from_json(data: dict) -> dict:
    try:
        return {"scores": {k: (int(v), str(why)) for k, (v, why) in data.get("scores", {}).items()},
                "gates": {k: (bool(v), str(why)) for k, (v, why) in data.get("gates", {}).items()},
                "outsiders": int(data.get("outsiders", 0) or 0)}
    except (TypeError, ValueError) as e:
        raise ConfigError(f"saved scores or gates are malformed: {e}")


def runs_dir(cfg: dict) -> Path:
    """Where run files go. IDEASCAN_RUNS_DIR wins (the tests use it), then [runs] dir."""
    raw = os.environ.get("IDEASCAN_RUNS_DIR") or cfg.get("runs", {}).get("dir", "~/.ideascan/runs")
    return Path(raw).expanduser()


def default_path(cfg: dict, idea: str, as_of: date) -> Path:
    slug = "-".join(re.findall(r"[a-z0-9]+", idea.lower())[:6]) or "idea"
    return runs_dir(cfg) / f"{as_of.isoformat()}-{slug[:60]}.json"


def save(path: Path, session: dict, result_json: dict) -> None:
    """Write atomically, so an interrupted save never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps({"session": session, **result_json}, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def load(path: Path) -> tuple[dict, dict]:
    """(session, saved result). Refuses files from a newer ideascan."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read run file {path}: {e}")
    s = data.get("session") if isinstance(data, dict) else None
    if not isinstance(s, dict) or "idea" not in s:
        raise ConfigError(f"{path} is not an ideascan run file (no session block); "
                          "write one with --json or let ideascan save the run")
    v = s.get("version")
    if not isinstance(v, int) or v > VERSION:
        raise ConfigError(f"{path} was written by a newer ideascan (run file version {v}, "
                          f"this one reads up to {VERSION})")
    try:
        date.fromisoformat(s.get("as_of", ""))
    except ValueError:
        raise ConfigError(f"{path}: session as_of is not YYYY-MM-DD")
    s.setdefault("refinements", [])
    s.setdefault("options", {})
    s.setdefault("history", [])
    s.setdefault("human", {})
    return s, data
