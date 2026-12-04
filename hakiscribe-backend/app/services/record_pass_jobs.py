"""Run the record pass in the background for a session, demo or firm.

State lives on the session (`record_pass`), so any page or device can follow it:
  {state: queued|running|done|error, step, progress, detail, error, started_at,
   updated_at, finished_at, meta}

One run per session at a time. A run that stops heart-beating (server restart,
free-tier spin-down) is reported as `error: interrupted` and can be started again —
the pass is idempotent: it replaces the transcript as a whole.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Protocol

from app.models.schemas import TranscriptSegment
from app.services import record_pass

logger = logging.getLogger(__name__)

STALE_AFTER_S = 180
_tasks: dict[str, asyncio.Task] = {}


class Adapter(Protocol):
    session_id: uuid.UUID

    def recording_path(self, track: str) -> Optional[Path]: ...
    def context(self) -> dict[str, Any]: ...  # language_hint, room_mode, gaps
    def get_state(self) -> Optional[dict[str, Any]]: ...
    def save_state(self, state: dict[str, Any]) -> None: ...
    def write_transcript(self, segments: list[TranscriptSegment]) -> None: ...
    def audit(self, event: str, meta: dict[str, Any]) -> None: ...


async def _call(adapter: Adapter, fn, *args):
    """Adapter I/O: in a worker thread when the adapter is thread-safe (network-backed
    firm records), on the event loop otherwise (the in-memory workspace store)."""
    if getattr(adapter, "threadsafe", True):
        return await asyncio.to_thread(fn, *args)
    return fn(*args)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_running(session_id: uuid.UUID) -> bool:
    task = _tasks.get(str(session_id))
    return bool(task and not task.done())


def current_state(adapter: Adapter) -> Optional[dict[str, Any]]:
    state = adapter.get_state()
    if not state or state.get("state") not in {"queued", "running"}:
        return state
    if is_running(adapter.session_id):
        return state
    updated = state.get("updated_at")
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(updated)).total_seconds() if updated else STALE_AFTER_S + 1
    except ValueError:
        age = STALE_AFTER_S + 1
    if age > STALE_AFTER_S:
        state = {**state, "state": "error", "error": "interrupted: the server restarted during the record pass. Start it again.", "updated_at": _now()}
        adapter.save_state(state)
    return state


class AlreadyRunning(RuntimeError):
    pass


_rerun: set[str] = set()


def start_or_queue(adapter: Adapter, *, track: str = "primary") -> dict[str, Any]:
    """Start the pass, or — if one is running — run it again right after (a room mic arrived)."""
    if is_running(adapter.session_id):
        _rerun.add(str(adapter.session_id))
        return {"state": "rerun_queued"}
    return start(adapter, track=track)


def start(adapter: Adapter, *, track: str = "primary") -> dict[str, Any]:
    if is_running(adapter.session_id):
        raise AlreadyRunning("A record pass is already running for this session")
    if adapter.recording_path(track) is None:
        raise FileNotFoundError("No verified recording for this session yet. Upload it first.")
    state = {"state": "queued", "step": "queued", "progress": 0.0, "detail": None, "error": None,
             "track": track, "started_at": _now(), "updated_at": _now(), "finished_at": None, "meta": None}
    adapter.save_state(state)
    _tasks[str(adapter.session_id)] = asyncio.get_running_loop().create_task(_run(adapter, track, state))
    return state


# Order: decode → speakers (diarization) → segment → transcribe → roles → write.
STEP_WEIGHTS = {"queued": (0.0, 0.0), "decode": (0.0, 0.05), "speakers": (0.05, 0.3), "segment": (0.3, 0.33),
                "transcribe": (0.33, 0.96), "roles": (0.96, 0.99), "write": (0.99, 1.0)}


async def _run(adapter: Adapter, track: str, state: dict[str, Any]) -> None:
    last_write = 0.0

    async def progress(step: str, fraction: float, detail: Optional[str]) -> None:
        nonlocal last_write
        lo, hi = STEP_WEIGHTS.get(step, (0.0, 1.0))
        state.update(state="running", step=step, progress=round(lo + (hi - lo) * max(0.0, min(1.0, fraction)), 3),
                     detail=detail, updated_at=_now())
        # Throttle writes (firm records are append-only rows); always write step changes.
        if time.monotonic() - last_write > 10 or fraction in (0.0, 1.0):
            last_write = time.monotonic()
            await _call(adapter, adapter.save_state, dict(state))

    async def heartbeat() -> None:
        while True:
            await asyncio.sleep(60)
            state["updated_at"] = _now()
            await _call(adapter, adapter.save_state, dict(state))

    beat = asyncio.create_task(heartbeat())
    try:
        recording = adapter.recording_path(track)
        if recording is None:
            raise record_pass.RecordPassError("recording disappeared")
        ctx = adapter.context()
        extras = []
        for extra in ctx.get("extra_tracks") or []:
            path = await _call(adapter, adapter.recording_path, extra["track"])
            if path is not None:
                extras.append({**extra, "path": str(path)})
        segments, meta = await record_pass.run(
            recording, language_hint=ctx.get("language_hint"), room_mode=ctx.get("room_mode"),
            gaps=ctx.get("gaps") or [], progress=progress, extra_tracks=extras,
            primary_started_at_server_ms=ctx.get("primary_started_at_server_ms"),
        )
        await progress("write", 0.0, "Saving the record transcript")
        rows = [
            TranscriptSegment(
                session_id=adapter.session_id, speaker=s.speaker, text=s.text, start_ms=s.start_ms, end_ms=s.end_ms,
                confidence=s.confidence,
                source_raw={"pass": "record", "kind": s.kind, "rec_start_ms": s.rec_start_ms, "rec_end_ms": s.rec_end_ms,
                            "track": track, **s.extra},
            )
            for s in segments
        ]
        await _call(adapter, adapter.write_transcript, rows)
        state.update(state="done", step="complete", progress=1.0, detail=None, meta=meta, finished_at=_now(), updated_at=_now())
        await _call(adapter, adapter.save_state, dict(state))
        platform_ref = getattr(adapter, "platform_ref", None)
        if platform_ref is not None:
            from app.services import platform_sync

            try:
                platform_sync.on_record_changed(platform_ref())
            except Exception:  # noqa: BLE001 — connectors never fail the record pass
                logger.exception("could not queue platform sync for %s", adapter.session_id)
        await _call(adapter, adapter.audit, "record_pass_completed", {
            "track": track, "segments": meta.get("segments"), "speakers": meta.get("speakers"),
            "asr_failed": meta.get("asr_failed"), "diarization": (meta.get("diarization") or {}).get("backend"),
        })
    except Exception as exc:  # noqa: BLE001 — surface to the user, keep the live captions
        logger.exception("record pass failed for %s", adapter.session_id)
        state.update(state="error", error=str(exc)[:400], updated_at=_now(), finished_at=_now())
        await _call(adapter, adapter.save_state, dict(state))
    finally:
        beat.cancel()
        _tasks.pop(str(adapter.session_id), None)
        if str(adapter.session_id) in _rerun:
            _rerun.discard(str(adapter.session_id))
            try:
                start(adapter, track=track)
            except Exception:  # noqa: BLE001
                logger.exception("record pass re-run failed to start for %s", adapter.session_id)


def capture_context(capture, language_hint):
    """Record-pass inputs from a session's capture metadata (primary + completed room mics)."""
    capture = capture or {}
    tracks = capture.get("tracks") or {}
    primary = tracks.get("primary") or {}
    extras = [
        {"track": name, "position": info.get("position"), "gaps": info.get("gaps") or [],
         "started_at_server_ms": info.get("started_at_server_ms")}
        for name, info in tracks.items() if name != "primary"
    ]
    return {
        "language_hint": language_hint,
        "room_mode": capture.get("room_mode"),
        "gaps": primary.get("gaps") or [],
        "primary_started_at_server_ms": primary.get("started_at_server_ms"),
        "extra_tracks": extras,
    }
