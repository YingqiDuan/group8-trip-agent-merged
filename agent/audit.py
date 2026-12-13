"""Hash-chained events in the current session's state directory.

Verification checks the links and hashes of the records present in the file.
This local demo log is subject to the same retention policy as the trip.
"""
from threading import Lock
import hashlib
import json
from datetime import datetime, timezone

from .config import state_dir
from .guard import mask_pii

_LOCK = Lock()


def path():
    return state_dir() / "audit.jsonl"


GENESIS = "0" * 64


def _mask(value):
    if isinstance(value, str):
        text, _ = mask_pii(value)
        return text[:300]
    if isinstance(value, dict):
        return {k: _mask(v) for k, v in value.items() if k not in ("idempotency_key",)}
    if isinstance(value, list):
        return [_mask(v) for v in value[:20]]
    return value


def _last_hash(target) -> str:
    try:
        lines = target.read_text(encoding="utf-8").strip().splitlines()
        return json.loads(lines[-1])["hash"] if lines else GENESIS
    except (FileNotFoundError, json.JSONDecodeError, KeyError, IndexError):
        return GENESIS


def log(event: str, actor: str = "system", user_id: str = "demo-user", **detail) -> dict:
    target = path()
    with _LOCK:
        entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "user_id": user_id,
                 "actor": actor, "event": event, "detail": _mask(detail), "prev": _last_hash(target)}
        entry["hash"] = hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
    return entry


def verify() -> dict:
    """Recompute the chain. Returns {"ok": bool, "entries": n, "broken_at": line or None}."""
    try:
        with _LOCK:
            lines = path().read_text(encoding="utf-8").strip().splitlines()
    except FileNotFoundError:
        return {"ok": True, "entries": 0, "broken_at": None}
    prev = GENESIS
    for i, line in enumerate(lines, 1):
        try:
            e = json.loads(line)
            h = e.pop("hash")
            valid = e["prev"] == prev and hashlib.sha256(json.dumps(e, sort_keys=True).encode()).hexdigest() == h
        except (ValueError, KeyError, TypeError, AttributeError):
            valid = False
        if not valid:
            return {"ok": False, "entries": len(lines), "broken_at": i}
        prev = h
    return {"ok": True, "entries": len(lines), "broken_at": None}
