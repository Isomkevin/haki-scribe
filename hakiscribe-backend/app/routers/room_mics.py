"""Room mics by QR: owner routes (workspace mode) and the public join routes.

Owner (workspace mode, prefix /sessions):
  POST   /{id}/room-mics            issue a mic for a position → join URL + QR (SVG)
  GET    /{id}/room-mics            mics with presence and upload status
  POST   /{id}/room-mics/stop       tell every room mic to stop and upload
  DELETE /{id}/room-mics/{nonce}    revoke a mic

Join (both modes, prefix /join) — authorised only by the signed token:
  GET  /time                        server clock, for aligning tracks
  GET  /{token}                     session title, position, state (no transcript)
  PUT  /{token}/segments/{index}    hashed segment upload
  GET  /{token}/segments            received segment indexes (resume)
  POST /{token}/complete            verify + assemble the track; re-runs the record pass

Firm owner routes live in production_sessions.py and share the helpers here.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from app.models.schemas import RecordingManifest
from app.services import record_pass_jobs, room_mics, session_recordings, storage

logger = logging.getLogger(__name__)

_PRESETS = {"data_saver", "standard", "court_record"}
_ROOM_MODES = {"courtroom", "chambers", "meeting", "virtual"}

owner_router = APIRouter()
join_router = APIRouter()


class RoomMicRequest(BaseModel):
    position: str
    label: Optional[str] = None
    join_base: str  # the app origin the phone will open, e.g. https://hakiscribe.app
    # The primary's settings, so the room mic records the same way before the primary uploads.
    preset: Optional[str] = None
    room_mode: Optional[str] = None


def production_mode() -> bool:
    return os.environ.get("HAKISCRIBE_PRODUCTION_AUTH", "").lower() in {"1", "true", "yes", "on"}


def new_entry(capture: Optional[dict[str, Any]], session_id: uuid.UUID, payload: RoomMicRequest, *,
              organisation_id: Optional[str] = None, owner_id: Optional[str] = None) -> dict[str, Any]:
    if room_mics.active_count(capture) >= room_mics.MAX_ROOM_MICS:
        raise room_mics.JoinError(f"A session can have at most {room_mics.MAX_ROOM_MICS} room mics")
    track = room_mics.next_track(capture, payload.position)
    token, claims = room_mics.issue_token(
        session_id, track, payload.position, organisation_id=organisation_id, owner_id=owner_id
    )
    url = room_mics.join_url(payload.join_base, token)
    code = room_mics.issue_code(token, claims.expires_at)
    return {
        "nonce": claims.nonce,
        "track": track,
        "position": payload.position,
        "position_label": room_mics.POSITIONS[payload.position],
        "label": (payload.label or "").strip()[:60] or None,
        "created_at": int(time.time() * 1000),
        "expires_at": claims.expires_at * 1000,
        "join_url": url,
        "join_code": code,
        "code_url": room_mics.app_url(payload.join_base, "/j"),
        "revoked": False,
        **({"preset": payload.preset} if payload.preset in _PRESETS else {}),
        **({"room_mode": payload.room_mode} if payload.room_mode in _ROOM_MODES else {}),
    }


def with_qr(entry: dict[str, Any]) -> dict[str, Any]:
    return {**entry, "qr_svg": room_mics.qr_svg(entry["join_url"])}


# ---------------------------------------------------------------------------
# Owner routes — workspace mode
# ---------------------------------------------------------------------------


def _session(session_id: uuid.UUID):
    detail = storage.get_session(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return detail


@owner_router.post("/{session_id}/room-mics", status_code=201)
def create_room_mic(session_id: uuid.UUID, payload: RoomMicRequest):
    detail = _session(session_id)
    try:
        entry = new_entry(detail.capture, session_id, payload)
    except room_mics.JoinError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    capture = room_mics.merge_entry(detail.capture, entry)
    capture.pop("room_mics_state", None)  # a new mic re-opens the room
    storage.update_session_fields(session_id, capture=capture)
    return with_qr(entry)


@owner_router.get("/{session_id}/room-mics")
def list_room_mics(session_id: uuid.UUID):
    detail = _session(session_id)
    capture = detail.capture
    return {
        "state": room_mics.state(capture),
        "mics": [room_mics.public_entry(e, capture) for e in room_mics.registry(capture).values()],
    }


@owner_router.get("/{session_id}/room-mics/{nonce}/qr")
def room_mic_qr(session_id: uuid.UUID, nonce: str):
    entry = room_mics.registry(_session(session_id).capture).get(nonce)
    if not entry or entry.get("revoked"):
        raise HTTPException(status_code=404, detail="Room mic not found")
    return with_qr(entry)


@owner_router.post("/{session_id}/room-mics/stop")
def stop_room_mics(session_id: uuid.UUID):
    detail = _session(session_id)
    storage.update_session_fields(session_id, capture={**(detail.capture or {}), "room_mics_state": "stopped"})
    return {"state": "stopped"}


@owner_router.delete("/{session_id}/room-mics/{nonce}")
def revoke_room_mic(session_id: uuid.UUID, nonce: str):
    detail = _session(session_id)
    if nonce not in room_mics.registry(detail.capture):
        raise HTTPException(status_code=404, detail="Room mic not found")
    room_mics.drop_code(room_mics.registry(detail.capture)[nonce].get("join_code"))
    storage.update_session_fields(session_id, capture=room_mics.merge_revoked(detail.capture, nonce))
    return {"revoked": nonce}


# ---------------------------------------------------------------------------
# Join routes — token only
# ---------------------------------------------------------------------------


@dataclass
class _Target:
    """Where a verified token points: the session's capture, title, and writers."""

    claims: room_mics.JoinClaims
    title: str
    capture: Optional[dict[str, Any]]
    session_meta: dict[str, Any]
    firm: Any = None  # (client, row) for firm sessions

    def save_track(self, manifest: dict[str, Any], stored: dict[str, Any]) -> None:
        if self.firm is None:
            detail = storage.get_session(self.claims.session_id)
            capture = session_recordings.merge_capture(detail.capture, self.claims.track, manifest, stored)
            storage.update_session_fields(self.claims.session_id, capture=capture)
            return
        from app.routers import production_sessions

        client, _row = self.firm
        production_sessions.append_record(client, self.claims.session_id, self.claims.owner_id, "capture",
                                          {"track": self.claims.track, "manifest": manifest, "stored": stored})
        client.table("haki_audit_events").insert({
            "organisation_id": self.claims.organisation_id, "actor_id": self.claims.owner_id,
            "event_type": "room_mic_completed", "target_type": "session", "target_id": str(self.claims.session_id),
            "metadata": {"track": self.claims.track, "position": self.claims.position,
                         "segments": stored["segments"], "chain_sha256": stored["chain_sha256"]},
        }).execute()

    def record_pass_adapter(self):
        if self.firm is None:
            from app.routers.sessions import _WorkspaceRecordPass

            return _WorkspaceRecordPass(self.claims.session_id)
        from app.routers.production_sessions import _FirmRecordPass

        client, row = self.firm
        return _FirmRecordPass(client, row, _Owner(self.claims.owner_id), self.claims.organisation_id)


@dataclass
class _Owner:
    id: Optional[str]


def _resolve(token: str) -> _Target:
    try:
        claims = room_mics.verify_token(token)
    except room_mics.JoinError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    firm = claims.organisation_id is not None
    if firm != production_mode():
        # A workspace link never reaches firm data, and the reverse.
        raise HTTPException(status_code=401, detail="This room-mic link is not valid here")
    if not firm:
        detail = storage.get_session(claims.session_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="Session not found")
        target = _Target(claims, detail.title, detail.capture, {"language_hint": detail.language_hint})
    else:
        from app.routers import production_sessions
        from app.services.tenant_context import production_client

        client = production_client()
        rows = (client.table("haki_sessions").select("*").eq("id", str(claims.session_id))
                .eq("organisation_id", claims.organisation_id).limit(1).execute()).data or []
        if not rows:
            raise HTTPException(status_code=404, detail="Session not found")
        row = rows[0]
        detail = production_sessions.session_detail(client, row)
        target = _Target(claims, row.get("title") or "", detail.capture, {"language_hint": row.get("language_hint")}, (client, row))
    try:
        room_mics.check_live(claims, target.capture)
    except room_mics.JoinError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return target


@join_router.get("/code/{code}")
def join_by_code(code: str, request: Request):
    """Short code typed on a phone that could not scan → the signed join token."""
    client = request.client.host if request.client else "anon"
    try:
        token = room_mics.resolve_code(code, client)
    except room_mics.JoinError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    if not token:
        raise HTTPException(status_code=404, detail="No room mic has that code. Check it with the person recording.")
    _resolve(token)  # still live, not revoked, right mode
    return {"token": token}


@join_router.get("/time")
def server_time():
    return {"server_time_ms": int(time.time() * 1000)}


_REPORTED = {"ready", "recording", "uploading"}


@join_router.get("/{token}")
def join_info(token: str, status: Optional[str] = None):
    """The join page polls this; `status` lets the owner see the phone is ready or recording."""
    target = _resolve(token)
    claims = target.claims
    capture = target.capture or {}
    if status in _REPORTED:
        room_mics.touch(claims.nonce, state=status)
    elif room_mics.presence(claims.nonce).get("state"):
        room_mics.touch(claims.nonce)  # keep the reported state; just mark it seen
    else:
        room_mics.touch(claims.nonce, state="joined")
    primary = (capture.get("tracks") or {}).get("primary") or {}
    entry = room_mics.registry(capture).get(claims.nonce) or {}
    return {
        "session_title": target.title,
        "position": claims.position,
        "position_label": room_mics.POSITIONS.get(claims.position, claims.position),
        "track": claims.track,
        "state": room_mics.state(capture),
        "uploaded": bool((capture.get("tracks") or {}).get(claims.track)),
        "preset": entry.get("preset") or primary.get("preset") or capture.get("preset") or "court_record",
        "room_mode": entry.get("room_mode") or capture.get("room_mode") or primary.get("room_mode") or "courtroom",
        "expires_at": claims.expires_at * 1000,
        "server_time_ms": int(time.time() * 1000),
    }


@join_router.put("/{token}/segments/{index}")
async def join_upload_segment(token: str, index: int, request: Request,
                              x_content_sha256: str = Header(..., alias="X-Content-SHA256")):
    target = _resolve(token)
    claims = target.claims
    data = await request.body()
    try:
        out = session_recordings.save_segment(claims.session_id, claims.track, index, data, x_content_sha256,
                                              scope=claims.scope)
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    room_mics.touch(claims.nonce, state="recording", segments=index + 1)
    return out


@join_router.get("/{token}/segments")
def join_list_segments(token: str):
    target = _resolve(token)
    claims = target.claims
    return {"track": claims.track,
            "received": session_recordings.received_segments(claims.session_id, claims.track, scope=claims.scope)}


@join_router.post("/{token}/complete")
async def join_complete(token: str, manifest: RecordingManifest):
    target = _resolve(token)
    claims = target.claims
    manifest_json = {**manifest.model_dump(mode="json"), "position": claims.position}
    try:
        stored = session_recordings.complete(claims.session_id, claims.track, manifest_json, scope=claims.scope)
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    stored.pop("path", None)
    target.save_track(manifest_json, stored)
    room_mics.touch(claims.nonce, state="uploaded")
    from app.services import platform_sync

    platform_sync.on_track_completed(
        platform_sync.PlatformRef(claims.session_id, claims.organisation_id, claims.owner_id), claims.track)
    # A new track improves the record: run (or re-run) the record pass once the primary is in.
    rerun = None
    try:
        rerun = record_pass_jobs.start_or_queue(target.record_pass_adapter())
    except (FileNotFoundError, session_recordings.RecordingError):
        pass  # primary not uploaded yet: its upload starts the pass, which will include this track
    return {"track": claims.track, "stored": {k: stored[k] for k in ("format", "bytes", "segments", "chain_sha256")},
            "record_pass": rerun}
