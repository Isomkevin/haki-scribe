"""Connect HakiScribe sessions to the platforms around it, without depending on them.

Two optional connectors:

  HakiChain  When connected (Connectors → HakiChain) and the session's matter is linked
             to a HakiChain workspace, the record transcript, speakers and the record's
             integrity summary are filed to that workspace (ingress action
             `finalize_transcript`, keyed by the session id, so re-syncing updates in place).
  Keystone   When connected (Connectors → Keystone), each verified recording's file
             SHA-256 and each version of the record transcript are anchored on a public
             ledger (anchoring.py). Receipts are kept on the session.

Standalone is the default: with neither connected nothing is queued, and the session
says so. With a connector set up, work goes through a small durable outbox (kv_store
"job:" keys) that retries with backoff, so a network blip, a sleeping laptop or a
HakiChain outage never loses a sync — it lands when the platform is back.

Everything is idempotent: HakiChain upserts by session id, Keystone dedupes by
externalRef, so a job that runs twice changes nothing.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

from app.services import anchoring, kv_store

logger = logging.getLogger(__name__)

JOB_TTL_S = 14 * 24 * 3600
MAX_ATTEMPTS = 12
DEBOUNCE_S = 15  # transcript edits often come in bursts (speakers, privilege)
POLL_SCHEDULE_S = [60, 120, 300, 600, 1800, 3600, 3600 * 3, 3600 * 6, 3600 * 12, 3600 * 24]


@dataclass
class PlatformRef:
    """Which session, and (firm mode) which organisation and acting owner."""

    session_id: uuid.UUID
    organisation_id: Optional[str] = None
    owner_id: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        return {"session_id": str(self.session_id), "organisation_id": self.organisation_id, "owner_id": self.owner_id}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlatformRef":
        return cls(uuid.UUID(str(data["session_id"])), data.get("organisation_id"), data.get("owner_id"))


# ---------------------------------------------------------------------------
# State on the session
# ---------------------------------------------------------------------------


def merge_platform(existing: Optional[dict[str, Any]], patch: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge dictionaries (patch wins); used for both stores."""
    out = dict(existing or {})
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge_platform(out[key], value)
        else:
            out[key] = value
    return out


class _Access:
    """Read a session and write its platform state, in workspace or firm mode."""

    def __init__(self, ref: PlatformRef):
        self.ref = ref
        self.firm = ref.organisation_id is not None
        self._client = None
        self._row = None

    def _firm(self):
        if self._client is None:
            from app.services.tenant_context import production_client

            self._client = production_client()
            rows = (self._client.table("haki_sessions").select("*").eq("id", str(self.ref.session_id))
                    .eq("organisation_id", str(self.ref.organisation_id)).limit(1).execute()).data or []
            if not rows:
                raise LookupError("session not found")
            self._row = rows[0]
        return self._client, self._row

    def detail(self):
        if not self.firm:
            from app.services import storage

            detail = storage.get_session(self.ref.session_id)
            if detail is None:
                raise LookupError("session not found")
            return detail
        from app.routers import production_sessions

        client, row = self._firm()
        return production_sessions.session_detail(client, row)

    def matter(self, detail) -> Optional[dict[str, Any]]:
        """{matter_name, client_name, hakichain_workspace_id, hakichain_client_id} or None."""
        if not self.firm:
            matters = list(getattr(detail, "matters", None) or [])
            linked = [m for m in matters if m.hakichain_workspace_id or m.hakichain_client_id]
            chosen = (linked or matters or [None])[0]
            return chosen.model_dump(mode="json") if chosen else None
        client, row = self._firm()
        matter_id = row.get("matter_id")
        if not matter_id:
            return None
        rows = (client.table("haki_matters").select("*").eq("id", str(matter_id))
                .eq("organisation_id", str(self.ref.organisation_id)).limit(1).execute()).data or []
        return rows[0] if rows else None

    def save(self, patch: dict[str, Any]) -> None:
        if not self.firm:
            from app.services import storage

            detail = storage.get_session(self.ref.session_id)
            storage.update_session_fields(self.ref.session_id,
                                          platform=merge_platform(getattr(detail, "platform", None), patch))
            return
        from app.routers import production_sessions

        client, row = self._firm()
        actor = self.ref.owner_id or row.get("created_by") or row.get("owner_id")
        production_sessions.append_record(client, self.ref.session_id, actor, "platform", patch)


# ---------------------------------------------------------------------------
# Outbox
# ---------------------------------------------------------------------------


def _job_key(kind: str, ref: PlatformRef, part: str = "") -> str:
    return f"job:{kind}:{ref.session_id}" + (f":{part}" if part else "")


def enqueue(kind: str, ref: PlatformRef, *, part: str = "", delay_s: float = 0, data: Optional[dict] = None) -> None:
    key = _job_key(kind, ref, part)
    existing = kv_store.get(key) or {}
    kv_store.put(key, {
        "kind": kind, "ref": ref.as_dict(), "part": part, "data": data or existing.get("data") or {},
        "attempts": 0, "next_at": time.time() + delay_s, "last_error": None,
    }, JOB_TTL_S)


def pending_jobs(session_id: uuid.UUID) -> list[dict[str, Any]]:
    return [job for key, job in kv_store.list_prefix("job:").items() if key.split(":")[2] == str(session_id)]


def hakichain_configured() -> bool:
    from app.integrations import hakichain_client

    return hakichain_client.configured()


def on_track_completed(ref: PlatformRef, track: str) -> None:
    """A recording track was verified and stored: anchor its file fingerprint."""
    if anchoring.configured():
        enqueue("keystone_track", ref, part=track)


def on_record_changed(ref: PlatformRef) -> None:
    """The record transcript or its speakers changed: re-anchor and re-file (debounced)."""
    if anchoring.configured():
        enqueue("keystone_transcript", ref, delay_s=DEBOUNCE_S)
    if hakichain_configured():
        enqueue("hakichain_session", ref, delay_s=DEBOUNCE_S)


def sync_now(ref: PlatformRef) -> dict[str, Any]:
    """User asked to sync: queue everything the configured connectors can do, now."""
    queued: list[str] = []
    detail = _Access(ref).detail()
    if anchoring.configured():
        for track in ((detail.capture or {}).get("tracks") or {}):
            enqueue("keystone_track", ref, part=track)
            queued.append(f"keystone_track:{track}")
        if detail.transcript:
            enqueue("keystone_transcript", ref)
            queued.append("keystone_transcript")
        # Check on anything still waiting for its ledger batch, now rather than on schedule.
        keystone = (getattr(detail, "platform", None) or {}).get("keystone") or {}
        waiting = [(track, r) for track, r in (keystone.get("tracks") or {}).items()]
        if keystone.get("transcript"):
            waiting.append(("transcript", keystone["transcript"]))
        for part, receipt in waiting:
            if receipt.get("record_id") and receipt.get("status") not in {"anchored", "revoked"}:
                enqueue("keystone_poll", ref, part=part,
                        data={"record_id": receipt["record_id"], "fingerprint": receipt.get("fingerprint") or "", "poll_step": 1})
                queued.append(f"keystone_poll:{part}")
    if hakichain_configured():
        enqueue("hakichain_session", ref)
        queued.append("hakichain_session")
    return {"queued": queued}


async def run_due(*, now: Optional[float] = None, limit: int = 50) -> int:
    """Run jobs whose time has come. Returns how many ran."""
    now = now or time.time()
    due = sorted(((k, j) for k, j in kv_store.list_prefix("job:").items() if j.get("next_at", 0) <= now),
                 key=lambda item: item[1].get("next_at", 0))[:limit]
    for key, job in due:
        await _run_job(key, job)
    return len(due)


async def _run_job(key: str, job: dict[str, Any]) -> None:
    ref = PlatformRef.from_dict(job["ref"])
    handler = _HANDLERS.get(job.get("kind", ""))
    if handler is None:
        kv_store.delete(key)
        return
    try:
        follow_up = await handler(ref, job)
    except LookupError:
        kv_store.delete(key)  # session deleted: nothing to sync
        return
    except Exception as exc:  # noqa: BLE001 — retry with backoff
        attempts = int(job.get("attempts") or 0) + 1
        message = str(exc)[:300]
        logger.warning("platform job %s failed (attempt %s): %s", key, attempts, message)
        try:
            _Access(ref).save(_error_patch(job["kind"], job.get("part") or "", message, final=attempts >= MAX_ATTEMPTS))
        except Exception:  # noqa: BLE001
            pass
        if attempts >= MAX_ATTEMPTS:
            kv_store.delete(key)
            return
        kv_store.put(key, {**job, "attempts": attempts, "last_error": message,
                           "next_at": time.time() + min(3600, 30 * 2 ** (attempts - 1))}, JOB_TTL_S)
        return
    if follow_up is None:
        kv_store.delete(key)
    else:
        kv_store.put(key, {**job, **follow_up, "attempts": 0, "last_error": None}, JOB_TTL_S)


def _error_patch(kind: str, part: str, message: str, *, final: bool) -> dict[str, Any]:
    state = "failed" if final else "retrying"
    if kind == "hakichain_session":
        return {"hakichain": {"state": state, "error": message, "updated_at": _ms()}}
    if kind in {"keystone_track", "keystone_poll"} and part and not part.startswith("transcript"):
        return {"keystone": {"tracks": {part: {"status": state, "error": message, "checked_at": _ms()}}}}
    return {"keystone": {"transcript": {"status": state, "error": message, "checked_at": _ms()}}}


def _ms() -> int:
    return int(time.time() * 1000)


# ---------------------------------------------------------------------------
# Handlers. Return None when done, or {"next_at": …, "data": …} to run again later.
# ---------------------------------------------------------------------------


def _poll_later(job: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    step = int((job.get("data") or {}).get("poll_step") or 0)
    if step >= len(POLL_SCHEDULE_S):
        return {"next_at": time.time() + POLL_SCHEDULE_S[-1], "data": {**data, "poll_step": step}}
    return {"next_at": time.time() + POLL_SCHEDULE_S[step], "data": {**data, "poll_step": step + 1}}


async def _keystone_track(ref: PlatformRef, job: dict[str, Any]):
    provider = anchoring.provider()
    if provider is None:
        return None
    access = _Access(ref)
    detail = access.detail()
    track = job.get("part") or "primary"
    info = ((detail.capture or {}).get("tracks") or {}).get(track) or {}
    stored = info.get("stored") or {}
    fingerprint = stored.get("file_sha256")
    if not fingerprint:
        return None  # track not completed yet; the completion will queue it again
    existing = (((getattr(detail, "platform", None) or {}).get("keystone") or {}).get("tracks") or {}).get(track) or {}
    if existing.get("fingerprint") == fingerprint and existing.get("status") == "anchored":
        return None
    receipt = await provider.anchor(
        fingerprint=fingerprint,
        title=f"{detail.title} — {'main recording' if track == 'primary' else f'room mic: {track}'}",
        kind="hakiscribe_recording",
        metadata={
            "session_id": str(ref.session_id), "track": track, "position": info.get("position"),
            "format": stored.get("format"), "bytes": stored.get("bytes"), "duration_ms": info.get("duration_ms"),
            "preset": info.get("preset"), "segments": stored.get("segments"),
            "chain_sha256": stored.get("chain_sha256"), "started_at_server_ms": info.get("started_at_server_ms"),
        },
        external_ref=f"hakiscribe:{ref.session_id}:{track}:{fingerprint[:16]}",
    )
    access.save({"keystone": {"tracks": {track: {**receipt.as_dict(), "error": None}}}})
    if receipt.status != "anchored":
        enqueue_poll(ref, part=track, record_id=receipt.record_id, fingerprint=fingerprint)
    return None


async def _keystone_transcript(ref: PlatformRef, job: dict[str, Any]):
    provider = anchoring.provider()
    if provider is None:
        return None
    access = _Access(ref)
    detail = access.detail()
    segments = [s.model_dump(mode="json") for s in detail.transcript]
    if not segments:
        return None
    _canonical, fingerprint = anchoring.transcript_fingerprint(segments)
    existing = ((getattr(detail, "platform", None) or {}).get("keystone") or {}).get("transcript") or {}
    if existing.get("fingerprint") == fingerprint and existing.get("status") in {"anchored", "submitted", "pending"}:
        return None
    speakers = sorted({s.get("speaker") for s in segments if s.get("speaker")})
    receipt = await provider.anchor(
        fingerprint=fingerprint,
        title=f"{detail.title} — record transcript",
        kind="hakiscribe_transcript",
        metadata={
            "session_id": str(ref.session_id), "passages": len(segments), "speakers": ", ".join(speakers)[:300],
            "format": "HakiScribe record transcript v1 (download from the session to verify)",
            "recording_sha256": ((((detail.capture or {}).get("tracks") or {}).get("primary") or {})
                                 .get("stored") or {}).get("file_sha256"),
        },
        external_ref=f"hakiscribe:{ref.session_id}:transcript:{fingerprint[:16]}",
    )
    access.save({"keystone": {"transcript": {**receipt.as_dict(), "error": None, "passages": len(segments)}}})
    if receipt.status != "anchored":
        enqueue_poll(ref, part="transcript", record_id=receipt.record_id, fingerprint=fingerprint)
    return None


def enqueue_poll(ref: PlatformRef, *, part: str, record_id: str, fingerprint: str) -> None:
    # Index the Keystone record so a webhook (record.anchored) can find its session.
    kv_store.put(f"keystone_record:{record_id}", {"ref": ref.as_dict(), "part": part, "fingerprint": fingerprint},
                 JOB_TTL_S * 4)
    enqueue("keystone_poll", ref, part=part, delay_s=POLL_SCHEDULE_S[0],
            data={"record_id": record_id, "fingerprint": fingerprint, "poll_step": 1})


async def _keystone_poll(ref: PlatformRef, job: dict[str, Any]):
    provider = anchoring.provider()
    data = job.get("data") or {}
    if provider is None or not data.get("record_id"):
        return None
    receipt = await provider.status(data["record_id"], data.get("fingerprint") or "")
    apply_receipt(ref, job.get("part") or "", receipt.as_dict())
    if receipt.status in {"anchored", "revoked"}:
        return None
    return _poll_later(job, data)


def apply_webhook(event: str, data: dict[str, Any]) -> dict[str, Any]:
    """Keystone record.anchored / record.revoked → update the session right away."""
    record = data.get("record") if isinstance(data.get("record"), dict) else data
    record_id = str((record or {}).get("id") or "")
    index = kv_store.get(f"keystone_record:{record_id}") if record_id else None
    if not index:
        return {"ok": True, "ignored": "unknown record"}
    ref = PlatformRef.from_dict(index["ref"])
    provider = anchoring.provider()
    web = getattr(provider, "web_url", None)
    receipt = anchoring.AnchorReceipt(
        provider="keystone", record_id=record_id, status=str(record.get("status") or "pending"),
        fingerprint=str(record.get("fingerprint") or index.get("fingerprint") or ""), anchor=record.get("anchor") or None,
        verify_url=f"{web}/r/{record_id}" if web else None,
    ).as_dict()
    apply_receipt(ref, index.get("part") or "", receipt)
    if receipt["status"] in {"anchored", "revoked"}:
        kv_store.delete(_job_key("keystone_poll", ref, index.get("part") or ""))
    return {"ok": True, "session_id": str(ref.session_id), "status": receipt["status"]}


def apply_receipt(ref: PlatformRef, part: str, receipt: dict[str, Any]) -> None:
    """Store a fresh Keystone receipt (from a poll or a webhook)."""
    access = _Access(ref)
    if part == "transcript":
        current = (((getattr(access.detail(), "platform", None) or {}).get("keystone") or {}).get("transcript") or {})
        if current.get("fingerprint") and current["fingerprint"] != receipt.get("fingerprint"):
            return  # a newer transcript version has replaced this one
        access.save({"keystone": {"transcript": {**receipt, "error": None}}})
    else:
        access.save({"keystone": {"tracks": {part: {**receipt, "error": None}}}})


async def _hakichain_session(ref: PlatformRef, job: dict[str, Any]):
    from app.integrations import hakichain_client

    access = _Access(ref)
    if not hakichain_client.configured():
        access.save({"hakichain": {"state": "standalone", "updated_at": _ms()}})
        return None
    detail = access.detail()
    matter = access.matter(detail)
    workspace_id = (matter or {}).get("hakichain_workspace_id")
    client_id = (matter or {}).get("hakichain_client_id")
    if not (workspace_id or client_id):
        access.save({"hakichain": {
            "state": "not_linked", "updated_at": _ms(),
            "error": "Link this session to a matter that is connected to a HakiChain workspace to file it there.",
        }})
        return None
    platform = getattr(detail, "platform", None) or {}
    capture = detail.capture or {}
    tracks = {
        name: {k: (info.get("stored") or {}).get(k) for k in ("format", "bytes", "segments", "chain_sha256", "file_sha256")}
        | {"position": info.get("position"), "duration_ms": info.get("duration_ms"), "preset": info.get("preset"),
           "gaps": len(info.get("gaps") or [])}
        for name, info in (capture.get("tracks") or {}).items()
    }
    segments = [
        {"start_ms": s.start_ms, "end_ms": s.end_ms, "speaker": s.speaker, "text": "" if s.redacted else s.text,
         "redacted": s.redacted}
        for s in sorted(detail.transcript, key=lambda s: s.start_ms)
    ]
    keystone = platform.get("keystone") or {}
    proceedings = {
        "source": "hakiscribe_session",
        "contract": "hakiscribe-session-1",
        "session_id": str(ref.session_id),
        "recorded_at": detail.created_at.isoformat() if detail.created_at else None,
        "room_mode": capture.get("room_mode"),
        "record_pass": {k: ((detail.record_pass or {}).get("meta") or {}).get(k)
                        for k in ("speakers", "segments", "duration_ms", "gaps_noted")},
        "integrity": {
            "tracks": tracks,
            "keystone": {
                "tracks": {n: {k: r.get(k) for k in ("record_id", "status", "fingerprint", "anchor", "verify_url")}
                           for n, r in (keystone.get("tracks") or {}).items()},
                "transcript": {k: (keystone.get("transcript") or {}).get(k)
                               for k in ("record_id", "status", "fingerprint", "anchor", "verify_url")} or None,
            },
        },
        "flags": [{"at_ms": f.at_ms, "label": f.label} for f in (detail.flagged_moments or [])],
    }
    result = await hakichain_client.finalize_transcript(
        action_key=f"hakiscribe-session:{ref.session_id}",
        scribe_hearing_id=str(ref.session_id),
        workspace_id=workspace_id,
        client_id=client_id,
        segments=segments,
        proceedings=proceedings,
        title=detail.title,
    )
    if result is None:
        raise RuntimeError(hakichain_client.last_error() or "HakiChain did not accept the transcript")
    access.save({"hakichain": {
        "state": "synced", "error": None, "updated_at": _ms(), "synced_at": _ms(),
        "workspace_id": result.get("workspace_id") or workspace_id,
        "hearing_id": result.get("hearing_id"),
        "workspace_url": result.get("workspace_url") or hakichain_client.workspace_url(result.get("client_id") or client_id),
        "passages": len(segments),
    }})
    return None


_HANDLERS = {
    "keystone_track": _keystone_track,
    "keystone_transcript": _keystone_transcript,
    "keystone_poll": _keystone_poll,
    "hakichain_session": _hakichain_session,
}


# ---------------------------------------------------------------------------
# What the UI shows
# ---------------------------------------------------------------------------


def status(ref: PlatformRef, detail=None) -> dict[str, Any]:
    detail = detail or _Access(ref).detail()
    platform = getattr(detail, "platform", None) or {}
    capture = detail.capture or {}
    hakichain = dict(platform.get("hakichain") or {})
    if not hakichain_configured():
        hakichain = {"state": "standalone"}
    keystone = dict(platform.get("keystone") or {})
    jobs = pending_jobs(ref.session_id)
    return {
        "mode": "connected" if (hakichain_configured() or anchoring.configured()) else "standalone",
        "hakichain": {"configured": hakichain_configured(), **hakichain},
        "keystone": {"configured": anchoring.configured(), "tracks": keystone.get("tracks") or {},
                     "transcript": keystone.get("transcript")},
        "local_integrity": {
            name: {k: (info.get("stored") or {}).get(k) for k in ("chain_sha256", "file_sha256", "segments", "format")}
            for name, info in (capture.get("tracks") or {}).items()
        },
        "pending": [{"kind": j["kind"], "part": j.get("part") or None, "attempts": j.get("attempts"),
                     "last_error": j.get("last_error"), "next_at_ms": int(j.get("next_at", 0) * 1000)} for j in jobs],
    }


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------


class Worker:
    def __init__(self, interval_s: float = 20):
        self.interval_s = interval_s
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        if os.environ.get("HAKISCRIBE_PLATFORM_WORKER", "on").lower() in {"0", "off", "false"}:
            return
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def _loop(self) -> None:
        while True:
            try:
                await run_due()
            except Exception:  # noqa: BLE001
                logger.exception("platform sync worker pass failed")
            await asyncio.sleep(self.interval_s)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
