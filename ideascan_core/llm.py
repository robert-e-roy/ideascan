"""Model backends. The Ollama client is adapted from jobvet_core/llm.py.

A backend turns (system, prompt) into text; `llm_json` extracts a JSON object
from it. Backends are tried in the order given by `[models] order` and the
first valid object wins, so Apple Foundation Models can sit first with a local
or cloud model behind it. Model output is never trusted: callers validate it.
"""
import json
import subprocess
import urllib.error
import urllib.request


class ModelError(Exception):
    """One backend failed. Reported by the caller, never fatal."""


def extract_json_object(text):
    """First JSON object in `text`, or None. Tolerates code fences and prose."""
    if not isinstance(text, str):
        return None
    i = text.find("{")
    while i != -1:
        depth, in_str, esc = 0, False, False
        for j in range(i, len(text)):
            c = text[j]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[i:j + 1])
                    except ValueError:
                        break
                    if isinstance(obj, dict):
                        return obj
                    break
        i = text.find("{", i + 1)
    return None


def _secret(b: dict):
    """API key from the macOS Keychain (the only place credentials may live)."""
    svc = b.get("api_key_keychain")
    if not svc:
        return None
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", svc, "-w"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        raise ModelError(f"cannot read Keychain item '{svc}': {e}")
    if r.returncode != 0:
        raise ModelError(f"Keychain item '{svc}' not found "
                         f"(add it: security add-generic-password -s {svc} -a \"$USER\" -w)")
    return r.stdout.strip()


def _post_json(url: str, body: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        hint = " (is the model name right and pulled?)" if e.code == 404 else ""
        raise ModelError(f"HTTP {e.code} from {url}{hint}")
    except (urllib.error.URLError, OSError) as e:
        raise ModelError(f"cannot reach {url}: {e}")
    except ValueError as e:
        raise ModelError(f"unreadable response from {url}: {e}")


def call_ollama(b, m, system, prompt) -> str:
    host = b.get("host", "http://localhost:11434").rstrip("/")
    body = {"model": b["model"], "stream": False, "format": "json",
            "options": {"temperature": m.get("temperature", 0.1)},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": prompt}]}
    data = _post_json(host + "/api/chat", body, {}, m.get("timeout_s", 120))
    try:
        return data["message"]["content"]
    except (KeyError, TypeError) as e:
        raise ModelError(f"unexpected Ollama response shape: {e}")


def call_openai(b, m, system, prompt) -> str:
    host = b.get("host", "http://localhost:1234").rstrip("/")
    body = {"model": b["model"], "temperature": m.get("temperature", 0.1),
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": prompt}]}
    if b.get("json_mode", True):
        body["response_format"] = {"type": "json_object"}
    key = _secret(b)
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    data = _post_json(host + b.get("path", "/v1/chat/completions"), body, headers, m.get("timeout_s", 120))
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise ModelError(f"unexpected OpenAI-style response shape: {e}")


def call_anthropic(b, m, system, prompt) -> str:
    host = b.get("host", "https://api.anthropic.com").rstrip("/")
    key = _secret(b)
    if not key:
        raise ModelError("anthropic backend needs api_key_keychain")
    body = {"model": b["model"], "max_tokens": b.get("max_tokens", 1024),
            "temperature": m.get("temperature", 0.1), "system": system,
            "messages": [{"role": "user", "content": prompt}]}
    headers = {"x-api-key": key, "anthropic-version": b.get("version", "2023-06-01")}
    data = _post_json(host + "/v1/messages", body, headers, m.get("timeout_s", 120))
    try:
        return "".join(blk.get("text", "") for blk in data["content"] if isinstance(blk, dict))
    except (KeyError, TypeError) as e:
        raise ModelError(f"unexpected Anthropic response shape: {e}")


def call_command(b, m, system, prompt) -> str:
    argv = b.get("argv")
    if not isinstance(argv, list) or not argv:
        raise ModelError("command backend needs argv = [...]")
    full = system + "\n\n" + prompt
    if any("{prompt}" in str(a) for a in argv):
        args, stdin = [str(a).replace("{prompt}", full) for a in argv], None
    else:
        args, stdin = [str(a) for a in argv], full
    try:
        r = subprocess.run(args, input=stdin, capture_output=True, text=True,
                           timeout=m.get("timeout_s", 120))
    except FileNotFoundError:
        raise ModelError(f"command not found: {args[0]}")
    except (OSError, subprocess.SubprocessError) as e:
        raise ModelError(f"command failed: {e}")
    if r.returncode != 0:
        raise ModelError(f"{args[0]} exited {r.returncode}: {r.stderr.strip()[:200]}")
    return r.stdout


CALLERS = {"ollama": call_ollama, "openai": call_openai,
           "anthropic": call_anthropic, "command": call_command}


def llm_json(cfg: dict, system: str, prompt: str, order=None, model=None, progress=None):
    """Try each backend in turn. Returns (dict | None, error | None, backend | None).

    `error` lists the backends that failed before one succeeded (or all of them).
    `model` overrides the model name of the first backend only.
    """
    m = cfg["models"]
    backends = m.get("backends", {})
    errors = []
    for idx, name in enumerate(order or m.get("order", [])):
        b = backends.get(name)
        if not b:
            errors.append(f"{name}: not defined in [models.backends]")
            continue
        if model and idx == 0:
            b = {**b, "model": model}
        caller = CALLERS.get(b.get("kind"))
        if caller is None:
            errors.append(f"{name}: unknown kind '{b.get('kind')}'")
            continue
        if progress:
            progress(f"  asking {name} ({b.get('model', b.get('kind'))})…")
        try:
            raw = caller(b, m, system, prompt)
        except ModelError as e:
            errors.append(f"{name}: {e}")
            if progress:
                progress(f"  {name} failed: {e}")
            continue
        except KeyError as e:
            errors.append(f"{name}: backend config is missing {e}")
            continue
        obj = extract_json_object(raw)
        if obj is None:
            errors.append(f"{name}: reply had no JSON object")
            continue
        return obj, "; ".join(errors) or None, name
    return None, "; ".join(errors) or "no model backend configured", None
