"""Small expiring key-value store for state shared between server instances.

Used for room-mic presence (status dots) and short join codes. Values are small JSON
objects with an expiry. Backends:

  supabase  firm mode (HAKISCRIBE_PRODUCTION_AUTH on and Supabase configured): table
            public.haki_kv (migration 007). Survives restarts; shared by every instance.
  file      workspace mode: a JSON file next to the session store. Survives restarts.
  memory    tests, or when nothing else is available.

Every call degrades to memory on a backend error, so a database blip never breaks
recording; it only makes a status dot stale.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_memory: dict[str, tuple[float, dict[str, Any]]] = {}
_backend_override: Optional[str] = None


def _now() -> float:
    return time.time()


def backend() -> str:
    if _backend_override:
        return _backend_override
    explicit = os.environ.get("HAKISCRIBE_KV_BACKEND", "").strip().lower()
    if explicit in {"memory", "file", "supabase"}:
        return explicit
    production = os.environ.get("HAKISCRIBE_PRODUCTION_AUTH", "").lower() in {"1", "true", "yes", "on"}
    if production and os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY"):
        return "supabase"
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return "memory"
    return "file"


def use_backend(name: Optional[str]) -> None:
    """Tests: force a backend (None restores automatic choice)."""
    global _backend_override
    _backend_override = name


def _file_path() -> Path:
    store = Path(os.environ.get("HAKISCRIBE_STORE", "data/store.json"))
    return Path(os.environ.get("HAKISCRIBE_KV_FILE", str(store.with_name("kv.json"))))


def _file_load() -> dict[str, list]:
    path = _file_path()
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}


def _file_save(data: dict[str, list]) -> None:
    path = _file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def _client():
    from app.services.tenant_context import production_client

    return production_client()


def put(key: str, value: dict[str, Any], ttl_s: float) -> None:
    expires = _now() + ttl_s
    with _lock:
        _memory[key] = (expires, value)
    kind = backend()
    try:
        if kind == "file":
            with _lock:
                data = {k: v for k, v in _file_load().items() if v[0] > _now()}
                data[key] = [expires, value]
                _file_save(data)
        elif kind == "supabase":
            _client().table("haki_kv").upsert({
                "key": key, "value": value,
                "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires)),
            }).execute()
    except Exception:  # noqa: BLE001 — degrade to memory
        logger.warning("kv_store %s write failed for %s; kept in memory", kind, key.split(":")[0], exc_info=True)


def get(key: str) -> Optional[dict[str, Any]]:
    kind = backend()
    try:
        if kind == "file":
            with _lock:
                item = _file_load().get(key)
            if item and item[0] > _now():
                return item[1]
            return None
        if kind == "supabase":
            rows = (_client().table("haki_kv").select("value,expires_at").eq("key", key)
                    .gt("expires_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())).limit(1).execute()).data or []
            return rows[0]["value"] if rows else None
    except Exception:  # noqa: BLE001
        logger.warning("kv_store %s read failed; using memory", kind, exc_info=True)
    with _lock:
        item = _memory.get(key)
    return item[1] if item and item[0] > _now() else None


def update(key: str, fields: dict[str, Any], ttl_s: float) -> dict[str, Any]:
    """Read-merge-write (last writer wins; fine for status dots)."""
    merged = {**(get(key) or {}), **fields}
    put(key, merged, ttl_s)
    return merged


def delete(key: str) -> None:
    with _lock:
        _memory.pop(key, None)
    kind = backend()
    try:
        if kind == "file":
            with _lock:
                data = _file_load()
                if data.pop(key, None) is not None:
                    _file_save(data)
        elif kind == "supabase":
            _client().table("haki_kv").delete().eq("key", key).execute()
    except Exception:  # noqa: BLE001
        logger.warning("kv_store %s delete failed", kind, exc_info=True)


def list_prefix(prefix: str, limit: int = 500) -> dict[str, dict[str, Any]]:
    """Live entries whose key starts with prefix (job queues are small)."""
    kind = backend()
    now = _now()
    try:
        if kind == "file":
            with _lock:
                data = _file_load()
            return {k: v[1] for k, v in data.items() if k.startswith(prefix) and v[0] > now}
        if kind == "supabase":
            rows = (_client().table("haki_kv").select("key,value").like("key", f"{prefix}%")
                    .gt("expires_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())).limit(limit).execute()).data or []
            return {r["key"]: r["value"] for r in rows}
    except Exception:  # noqa: BLE001
        logger.warning("kv_store %s list failed; using memory", kind, exc_info=True)
    with _lock:
        return {k: v[1] for k, v in _memory.items() if k.startswith(prefix) and v[0] > now}


def clear_memory() -> None:
    with _lock:
        _memory.clear()
