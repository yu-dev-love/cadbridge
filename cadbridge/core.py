"""Shared primitives: error catalog, compact envelopes, response budget, small IO helpers."""

from __future__ import annotations

import hashlib
import json
import os

# Error catalog. Every failure returns one of these codes plus a <=80 char `fix`,
# so the model never has to spend a turn guessing why something broke.
ERR = {
    "E100": "internal error",
    "E101": "invalid job schema",
    "E102": "solidworks not reachable",
    "E103": "template or file not found",
    "E104": "feature build failed",
    "E105": "selection matched nothing",
    "E106": "export failed",
    "E107": "verification failed",
    "E201": "proteus not reachable",
    "E202": "control map missing or stale",
    "E203": "recipe step failed",
    "E204": "assertion failed",
    "E205": "window or focus lost",
    "E301": "harness request malformed",
}

DEFAULT_BUDGET = 900  # characters of JSON, per tool result


def ok(**kv):
    """Success envelope. Short keys only: the model pays for every byte."""
    out = {"ok": 1}
    out.update({k: v for k, v in kv.items() if v is not None})
    return out


def err(code, detail="", fix=""):
    return {"ok": 0, "e": code, "msg": ERR.get(code, "error"), "d": str(detail)[:240], "fix": str(fix)[:80]}


def digest(obj) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def pack(payload, limit: int = DEFAULT_BUDGET):
    """Hard cap on any single tool result. Truncation is explicit and idempotent."""
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= limit:
        return payload
    head = text[: max(60, limit - 70)]
    return {"ok": payload.get("ok", 0), "trunc": 1, "n": len(text), "part": head + "..."}


def fail(code, detail=""):
    """Raise a tagged exception; the executor reads .cadbridge_code."""
    exc = RuntimeError(str(detail))
    exc.cadbridge_code = code
    return exc


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def state_dir() -> str:
    """Per-user cache for control maps and learned API signatures."""
    base = os.environ.get("CADBRIDGE_HOME")
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".cadbridge")
    os.makedirs(base, exist_ok=True)
    return base
