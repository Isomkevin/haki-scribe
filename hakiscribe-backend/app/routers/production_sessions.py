"""Tenant-isolated session APIs used after production authentication is enabled.

The original /sessions API remains the intentionally separate demo path. These
routes never read from the in-memory demo store and always verify firm context.
"""
from __future__ import annotations

import uuid
import asyncio
import os
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.models.schemas import (
    ActionResult,
    DetectedAction,
    FlagCreate,
    FlaggedMoment,
    RecordingManifest,
    RecordPassRequest,
    SegmentRedactRequest,
    Session,
    SessionCreate,
    SessionDetail,
    SessionStatus,
    SpeakerRelabelRequest,
    TranscriptSegment,
)
from app.services.production_auth import require_csrf
from app.services.production_auth import require_production_user
from app.services import (
    anchoring,
    live_stream,
    platform_sync,
    record_pass_jobs,
    room_mics,
    session_recordings,
    transcription,
)
from app.routers.stream import live_speaker
from app.services.tenant_context import (
    production_client,
    require_organisation,
    require_session_access,
    require_workspace_administrator,
    require_workspace,
)

router = APIRouter()

# "capture" and "record_pass" need migration 006 (adds it to the haki_session_records check constraint).
RecordType = Literal["segment", "flag", "action", "result", "chat", "contact", "capture", "record_pass", "platform"]


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)


class SessionRecordCreate(BaseModel):
    record_type: RecordType
    payload: dict[str, Any]


class SessionStatusUpdate(BaseModel):
    status: SessionStatus


def _to_session(row: dict[str, Any]) -> Session:
    return Session(
        id=row["id"],
        title=row["title"],
        source=row["source"],
        language_hint=row.get("language_hint"),
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def append_record(client, session_id: uuid.UUID, user_id: str, record_type: RecordType, payload: dict[str, Any]) -> dict[str, Any]:
    response = client.table("haki_session_records").insert({
        "session_id": str(session_id), "record_type": record_type,
        "payload": payload, "created_by": user_id,
    }).execute()
    if not response.data:
        raise HTTPException(status_code=500, detail="Could not save session record")
    return response.data[0]


def session_detail(client, row: dict[str, Any]) -> SessionDetail:
    """Rebuild the current session view from its append-only tenant records."""
    response = client.table("haki_session_records").select("record_type,payload").eq("session_id", row["id"]).order("created_at").execute()
    transcript_by_id: dict[str, TranscriptSegment] = {}
    flags: list[FlaggedMoment] = []
    actions: dict[str, DetectedAction] = {}
    results: dict[str, ActionResult] = {}
    capture: dict[str, Any] | None = None
    record_pass_state: dict[str, Any] | None = None
    platform_state: dict[str, Any] | None = None
    for record in response.data or []:
        payload = record.get("payload") or {}
        try:
            if record["record_type"] == "segment":
                segment = TranscriptSegment(**payload)
                transcript_by_id[str(segment.id)] = segment
            elif record["record_type"] == "flag":
                flags.append(FlaggedMoment(**payload))
            elif record["record_type"] == "action":
                action = DetectedAction(**payload)
                actions[str(action.id)] = action
            elif record["record_type"] == "result":
                result = ActionResult(**payload)
                results[str(result.action_id)] = result
            elif record["record_type"] == "record_pass":
                record_pass_state = payload
            elif record["record_type"] == "platform":
                platform_state = platform_sync.merge_platform(platform_state, payload)
            elif record["record_type"] == "capture":
                kind = payload.get("kind")
                if kind == "room_mic":
                    capture = room_mics.merge_entry(capture, payload["entry"])
                elif kind == "room_mic_revoked":
                    capture = room_mics.merge_revoked(capture, payload["nonce"])
                elif kind == "room_mics_state":
                    capture = {**(capture or {}), "room_mics_state": payload["state"]}
                else:
                    capture = session_recordings.merge_capture(
                        capture, str(payload["track"]), payload["manifest"], payload["stored"]
                    )
        except (TypeError, ValueError):
            # Corrupt records are retained for audit but never crash a user's
            # workspace view; operational monitoring should investigate them.
            continue
    return SessionDetail(
        **{**_to_session(row).model_dump(), "capture": capture, "record_pass": record_pass_state,
           "platform": platform_state}, transcript=list(transcript_by_id.values()),
        flagged_moments=flags, detected_actions=list(actions.values()), action_results=list(results.values()),
    )


@router.websocket("/{session_id}/stream")
async def stream_audio(
    websocket: WebSocket,
    session_id: uuid.UUID,
    organisation_id: str,
    workspace_id: str,
):
    """Live capture for a verified production session; audio is not stored here."""
    if not os.environ.get("HAKISCRIBE_PRODUCTION_AUTH", "").lower() in {"1", "true", "yes", "on"}:
        await websocket.close(code=4403)
        return
    allowed = {item.strip() for item in os.environ.get("HAKISCRIBE_ALLOWED_ORIGINS", "").split(",") if item.strip()}
    if not allowed or websocket.headers.get("origin") not in allowed:
        await websocket.close(code=4403)
        return
    try:
        user = await require_production_user(access_token=websocket.cookies.get("hakiscribe_access_token"))
        org_id = uuid.UUID(organisation_id)
        workspace_uuid = uuid.UUID(workspace_id)
        client = production_client()
        membership = client.table("haki_memberships").select("role").eq("organisation_id", str(org_id)).eq("user_id", user.id).eq("status", "active").execute()
        if not membership.data:
            raise HTTPException(status_code=403, detail="No organisation access")
        row = require_session_access(client, session_id, org_id, user.id)
        if row["workspace_id"] != str(workspace_uuid):
            raise HTTPException(status_code=404, detail="Session not found")
    except (ValueError, HTTPException):
        await websocket.close(code=4403)
        return

    await websocket.accept()

    async def emit(start_ms: int, end_ms: int, text: str, result, extra: dict[str, Any]):
        detail = session_detail(client, row)
        speaker = live_speaker(result, detail.transcript)
        segment = TranscriptSegment(session_id=session_id, speaker=speaker, text=text, start_ms=start_ms, end_ms=end_ms, confidence=result.confidence, source_raw={**(result.raw or {}), **extra})
        append_record(client, session_id, user.id, "segment", segment.model_dump(mode="json"))
        return segment.model_dump(mode="json")

    try:
        await live_stream.serve(websocket, provider=transcription.get_provider(), language_hint=row.get("language_hint"), emit=emit)
    except WebSocketDisconnect:
        return


@router.post("/workspaces", status_code=201)
async def create_workspace(
    payload: WorkspaceCreate,
    context=Depends(require_workspace_administrator),
    _csrf: None = Depends(require_csrf),
):
    """Create a workspace within the selected firm."""
    user, organisation_id = context
    client = production_client()
    response = client.table("haki_workspaces").insert({
        "organisation_id": str(organisation_id),
        "name": payload.name.strip(),
        "created_by": user.id,
    }).execute()
    if not response.data:
        raise HTTPException(status_code=500, detail="Could not create workspace")
    client.table("haki_audit_events").insert({
        "organisation_id": str(organisation_id),
        "actor_id": user.id,
        "event_type": "workspace_created",
        "target_type": "workspace",
        "target_id": response.data[0]["id"],
    }).execute()
    return response.data[0]


@router.get("/workspaces")
async def list_workspaces(context=Depends(require_organisation)):
    """List only workspaces belonging to the verified firm."""
    _, organisation_id = context
    response = (
        production_client().table("haki_workspaces").select("*")
        .eq("organisation_id", str(organisation_id)).order("name").execute()
    )
    return response.data or []


@router.post("", response_model=Session, status_code=201)
async def create_session(
    payload: SessionCreate,
    context=Depends(require_workspace),
    _csrf: None = Depends(require_csrf),
):
    """Create a session in a workspace proven to belong to the current firm."""
    user, organisation_id, workspace_id = context
    session = Session(title=payload.title.strip(), source=payload.source, language_hint=payload.language_hint)
    client = production_client()
    response = client.table("haki_sessions").insert({
        "id": str(session.id),
        "organisation_id": str(organisation_id),
        "workspace_id": str(workspace_id),
        "created_by": user.id,
        "title": session.title,
        "source": session.source.value,
        "status": session.status.value,
        "language_hint": session.language_hint,
    }).execute()
    if not response.data:
        raise HTTPException(status_code=500, detail="Could not create session")
    client.table("haki_audit_events").insert({
        "organisation_id": str(organisation_id), "actor_id": user.id,
        "event_type": "session_created", "target_type": "session", "target_id": str(session.id),
    }).execute()
    return _to_session(response.data[0])


@router.get("", response_model=list[Session])
async def list_sessions(context=Depends(require_workspace)):
    """List sessions visible to the active user, including matter restrictions."""
    user, organisation_id, workspace_id = context
    client = production_client()
    response = (
        client.table("haki_sessions").select("*")
        .eq("organisation_id", str(organisation_id)).eq("workspace_id", str(workspace_id))
        .order("created_at", desc=True).execute()
    )
    visible: list[Session] = []
    for row in response.data or []:
        try:
            require_session_access(client, uuid.UUID(row["id"]), organisation_id, user.id)
            visible.append(_to_session(row))
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
    return visible


@router.get("/{session_id}", response_model=SessionDetail)
async def get_session(session_id: uuid.UUID, context=Depends(require_organisation)):
    user, organisation_id = context
    row = require_session_access(production_client(), session_id, organisation_id, user.id)
    return session_detail(production_client(), row)


@router.post("/{session_id}/flags", response_model=FlaggedMoment, status_code=201)
async def create_flag(
    session_id: uuid.UUID,
    payload: FlagCreate,
    context=Depends(require_organisation),
    _csrf: None = Depends(require_csrf),
):
    user, organisation_id = context
    client = production_client()
    require_session_access(client, session_id, organisation_id, user.id)
    flag = FlaggedMoment(session_id=session_id, at_ms=payload.at_ms, label=payload.label)
    append_record(client, session_id, user.id, "flag", flag.model_dump(mode="json"))
    return flag


@router.post("/{session_id}/speakers", response_model=list[TranscriptSegment])
async def relabel_speakers(
    session_id: uuid.UUID,
    payload: SpeakerRelabelRequest,
    context=Depends(require_organisation),
    _csrf: None = Depends(require_csrf),
):
    user, organisation_id = context
    client = production_client()
    row = require_session_access(client, session_id, organisation_id, user.id)
    detail = session_detail(client, row)
    for segment in detail.transcript:
        if segment.speaker in payload.mapping:
            segment.speaker = payload.mapping[segment.speaker]
            append_record(client, session_id, user.id, "segment", segment.model_dump(mode="json"))
    platform_sync.on_record_changed(platform_sync.PlatformRef(session_id, str(organisation_id), user.id))
    return session_detail(client, row).transcript


@router.patch("/{session_id}/segments/{segment_id}", response_model=TranscriptSegment)
async def update_segment(
    session_id: uuid.UUID,
    segment_id: uuid.UUID,
    payload: SegmentRedactRequest,
    context=Depends(require_organisation),
    _csrf: None = Depends(require_csrf),
):
    user, organisation_id = context
    client = production_client()
    row = require_session_access(client, session_id, organisation_id, user.id)
    segment = next((item for item in session_detail(client, row).transcript if item.id == segment_id), None)
    if segment is None:
        raise HTTPException(status_code=404, detail="Transcript segment not found")
    if payload.redacted is not None:
        segment.redacted = payload.redacted
    if payload.text is not None:
        segment.text = payload.text.strip()
    append_record(client, session_id, user.id, "segment", segment.model_dump(mode="json"))
    platform_sync.on_record_changed(platform_sync.PlatformRef(session_id, str(organisation_id), user.id))
    return segment


@router.post("/{session_id}/finalize", response_model=Session)
async def finalize_session(session_id: uuid.UUID, context=Depends(require_organisation), _csrf: None = Depends(require_csrf)):
    user, organisation_id = context
    client = production_client()
    require_session_access(client, session_id, organisation_id, user.id)
    response = client.table("haki_sessions").update({"status": SessionStatus.ready.value}).eq("id", str(session_id)).execute()
    if not response.data:
        raise HTTPException(status_code=500, detail="Could not finalize session")
    return _to_session(response.data[0])


@router.patch("/{session_id}/status", response_model=Session)
async def update_session_status(
    session_id: uuid.UUID,
    payload: SessionStatusUpdate,
    context=Depends(require_organisation),
    _csrf: None = Depends(require_csrf),
):
    user, organisation_id = context
    client = production_client()
    require_session_access(client, session_id, organisation_id, user.id)
    response = client.table("haki_sessions").update({"status": payload.status.value}).eq("id", str(session_id)).execute()
    if not response.data:
        raise HTTPException(status_code=500, detail="Could not update session")
    return _to_session(response.data[0])


@router.post("/{session_id}/records", status_code=201)
async def append_session_record(
    session_id: uuid.UUID,
    payload: SessionRecordCreate,
    context=Depends(require_organisation),
    _csrf: None = Depends(require_csrf),
):
    """Append an immutable transcript/flag/action/result/chat/contact record."""
    user, organisation_id = context
    client = production_client()
    require_session_access(client, session_id, organisation_id, user.id)
    return append_record(client, session_id, user.id, payload.record_type, payload.payload)


@router.get("/{session_id}/records")
async def list_session_records(session_id: uuid.UUID, context=Depends(require_organisation)):
    user, organisation_id = context
    client = production_client()
    require_session_access(client, session_id, organisation_id, user.id)
    response = client.table("haki_session_records").select("*").eq("session_id", str(session_id)).order("created_at").execute()
    return response.data or []


# ---------------------------------------------------------------------------
# Durable session recordings for firms (capture protocol v2).
# Same contract as /sessions/{id}/recording/*, plus: verified firm membership,
# CSRF on writes, storage under orgs/<firm>/, append-only "capture" record and
# an audit event when a recording is completed.
# ---------------------------------------------------------------------------


def _scope(context) -> tuple[Any, uuid.UUID, Any]:
    user, organisation_id = context
    return user, organisation_id, production_client()


@router.put("/{session_id}/recording/{track}/segments/{index}")
async def upload_recording_segment(
    session_id: uuid.UUID,
    track: str,
    index: int,
    request: Request,
    x_content_sha256: str = Header(..., alias="X-Content-SHA256"),
    context=Depends(require_organisation),
    _csrf: None = Depends(require_csrf),
):
    user, organisation_id, client = _scope(context)
    require_session_access(client, session_id, organisation_id, user.id)
    data = await request.body()
    try:
        return session_recordings.save_segment(
            session_id, track, index, data, x_content_sha256, scope=str(organisation_id)
        )
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{session_id}/recording/{track}/segments")
async def list_recording_segments(session_id: uuid.UUID, track: str, context=Depends(require_organisation)):
    user, organisation_id, client = _scope(context)
    require_session_access(client, session_id, organisation_id, user.id)
    try:
        received = session_recordings.received_segments(session_id, track, scope=str(organisation_id))
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"track": track, "received": received}


@router.post("/{session_id}/recording/{track}/complete", response_model=SessionDetail)
async def complete_recording(
    session_id: uuid.UUID,
    track: str,
    manifest: RecordingManifest,
    context=Depends(require_organisation),
    _csrf: None = Depends(require_csrf),
):
    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    manifest_json = manifest.model_dump(mode="json")
    try:
        stored = session_recordings.complete(session_id, track, manifest_json, scope=str(organisation_id))
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    stored.pop("path", None)
    append_record(client, session_id, user.id, "capture", {"track": track, "manifest": manifest_json, "stored": stored})
    client.table("haki_audit_events").insert({
        "organisation_id": str(organisation_id),
        "actor_id": user.id,
        "event_type": "recording_completed",
        "target_type": "session",
        "target_id": str(session_id),
        "metadata": {
            "track": track,
            "preset": manifest.preset,
            "segments": stored["segments"],
            "bytes": stored["bytes"],
            "chain_sha256": stored["chain_sha256"],
            "file_sha256": stored["file_sha256"],
            "gaps": len(manifest.gaps),
        },
    }).execute()
    platform_sync.on_track_completed(platform_sync.PlatformRef(session_id, str(organisation_id), user.id), track)
    return session_detail(client, row)


@router.get("/{session_id}/recording/{track}")
async def download_recording(session_id: uuid.UUID, track: str, context=Depends(require_organisation)):
    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    try:
        path = session_recordings.available_recording(
            session_id, track, session_detail(client, row).capture, scope=str(organisation_id)
        )
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if path is None:
        raise HTTPException(status_code=404, detail="No completed recording for this track")
    client.table("haki_audit_events").insert({
        "organisation_id": str(organisation_id),
        "actor_id": user.id,
        "event_type": "recording_downloaded",
        "target_type": "session",
        "target_id": str(session_id),
        "metadata": {"track": track},
    }).execute()
    media = session_recordings.MEDIA_TYPES.get(path.suffix.lstrip("."), "application/octet-stream")
    return FileResponse(path, media_type=media, filename=f"{session_id}-{track}{path.suffix}")


# ---------------------------------------------------------------------------
# Record pass for firms: full verified recording → record transcript.
# ---------------------------------------------------------------------------


class _FirmRecordPass:
    def __init__(self, client, row: dict[str, Any], user, organisation_id):
        self.client = client
        self.row = row
        self.user = user
        self.organisation_id = organisation_id
        self.session_id = uuid.UUID(str(row["id"]))

    def platform_ref(self):
        return platform_sync.PlatformRef(self.session_id, str(self.organisation_id), self.user.id)

    def recording_path(self, track: str):
        return session_recordings.available_recording(
            self.session_id, track, self._detail().capture, scope=str(self.organisation_id)
        )

    def _detail(self) -> SessionDetail:
        return session_detail(self.client, self.row)

    def context(self) -> dict[str, Any]:
        return record_pass_jobs.capture_context(self._detail().capture, self.row.get("language_hint"))

    def get_state(self) -> Optional[dict[str, Any]]:
        response = (
            self.client.table("haki_session_records").select("payload").eq("session_id", str(self.session_id))
            .eq("record_type", "record_pass").order("created_at", desc=True).limit(1).execute()
        )
        rows = response.data or []
        return rows[0]["payload"] if rows else None

    def save_state(self, state: dict[str, Any]) -> None:
        append_record(self.client, self.session_id, self.user.id, "record_pass", state)

    def write_transcript(self, segments: list[TranscriptSegment]) -> None:
        # The record transcript replaces live captions as a whole (as hearing processing does).
        self.client.table("haki_session_records").delete().eq("session_id", str(self.session_id)).eq(
            "record_type", "segment"
        ).execute()
        rows = [
            {"session_id": str(self.session_id), "record_type": "segment", "payload": seg.model_dump(mode="json"), "created_by": self.user.id}
            for seg in segments
        ]
        for start in range(0, len(rows), 500):
            self.client.table("haki_session_records").insert(rows[start : start + 500]).execute()
        self.client.table("haki_sessions").update({"status": SessionStatus.ready.value}).eq("id", str(self.session_id)).execute()

    def audit(self, event: str, meta: dict[str, Any]) -> None:
        self.client.table("haki_audit_events").insert({
            "organisation_id": str(self.organisation_id), "actor_id": self.user.id, "event_type": event,
            "target_type": "session", "target_id": str(self.session_id), "metadata": meta,
        }).execute()


@router.post("/{session_id}/record-pass", status_code=202)
async def start_record_pass(
    session_id: uuid.UUID,
    payload: Optional[RecordPassRequest] = None,
    context=Depends(require_organisation),
    _csrf: None = Depends(require_csrf),
):
    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    try:
        return record_pass_jobs.start(_FirmRecordPass(client, row, user, organisation_id), track=(payload.track if payload else "primary"))
    except (record_pass_jobs.AlreadyRunning, FileNotFoundError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{session_id}/record-pass")
async def record_pass_status(session_id: uuid.UUID, context=Depends(require_organisation)):
    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    return record_pass_jobs.current_state(_FirmRecordPass(client, row, user, organisation_id)) or {"state": "none"}


@router.get("/{session_id}/recording/{track}/clip")
async def recording_clip(
    session_id: uuid.UUID,
    track: str,
    start_ms: int,
    end_ms: int,
    context=Depends(require_organisation),
):
    """A few seconds of the kept recording (speaker samples). Not audited: clips are capped at 15 s."""
    from fastapi import Response

    from app.services import audio_decode

    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    if start_ms < 0 or end_ms < 0:
        raise HTTPException(status_code=400, detail="start_ms and end_ms must be positive")
    try:
        path = session_recordings.available_recording(
            session_id, track, session_detail(client, row).capture, scope=str(organisation_id)
        )
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if path is None:
        raise HTTPException(status_code=404, detail="No completed recording for this track")
    try:
        data = await asyncio.to_thread(audio_decode.clip_wav, path, start_ms, end_ms)
    except audio_decode.DecodeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return Response(content=data, media_type="audio/wav", headers={"Cache-Control": "private, max-age=300"})


# ---------------------------------------------------------------------------
# Room mics by QR for firms (join routes: app/routers/room_mics.py).
# Registry entries are append-only "capture" records; issuing and revoking are audited.
# ---------------------------------------------------------------------------


def _audit(client, organisation_id, user_id, event: str, session_id: uuid.UUID, meta: dict[str, Any]) -> None:
    client.table("haki_audit_events").insert({
        "organisation_id": str(organisation_id), "actor_id": user_id, "event_type": event,
        "target_type": "session", "target_id": str(session_id), "metadata": meta,
    }).execute()


@router.post("/{session_id}/room-mics", status_code=201)
async def create_room_mic(session_id: uuid.UUID, payload: "RoomMicRequest", context=Depends(require_organisation),
                          _csrf: None = Depends(require_csrf)):
    from app.routers.room_mics import new_entry, with_qr

    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    capture = session_detail(client, row).capture
    try:
        entry = new_entry(capture, session_id, payload, organisation_id=str(organisation_id), owner_id=user.id)
    except room_mics.JoinError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    append_record(client, session_id, user.id, "capture", {"kind": "room_mic", "entry": entry})
    if room_mics.state(capture) == "stopped":
        append_record(client, session_id, user.id, "capture", {"kind": "room_mics_state", "state": "recording"})
    _audit(client, organisation_id, user.id, "room_mic_issued", session_id, {"track": entry["track"], "position": entry["position"]})
    return with_qr(entry)


@router.get("/{session_id}/room-mics")
async def list_room_mics(session_id: uuid.UUID, context=Depends(require_organisation)):
    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    capture = session_detail(client, row).capture
    return {"state": room_mics.state(capture),
            "mics": [room_mics.public_entry(e, capture) for e in room_mics.registry(capture).values()]}


@router.get("/{session_id}/room-mics/{nonce}/qr")
async def room_mic_qr(session_id: uuid.UUID, nonce: str, context=Depends(require_organisation)):
    from app.routers.room_mics import with_qr

    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    entry = room_mics.registry(session_detail(client, row).capture).get(nonce)
    if not entry or entry.get("revoked"):
        raise HTTPException(status_code=404, detail="Room mic not found")
    return with_qr(entry)


@router.post("/{session_id}/room-mics/stop")
async def stop_room_mics(session_id: uuid.UUID, context=Depends(require_organisation), _csrf: None = Depends(require_csrf)):
    user, organisation_id, client = _scope(context)
    require_session_access(client, session_id, organisation_id, user.id)
    append_record(client, session_id, user.id, "capture", {"kind": "room_mics_state", "state": "stopped"})
    return {"state": "stopped"}


@router.delete("/{session_id}/room-mics/{nonce}")
async def revoke_room_mic(session_id: uuid.UUID, nonce: str, context=Depends(require_organisation),
                          _csrf: None = Depends(require_csrf)):
    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    mics = room_mics.registry(session_detail(client, row).capture)
    if nonce not in mics:
        raise HTTPException(status_code=404, detail="Room mic not found")
    room_mics.drop_code(mics[nonce].get("join_code"))
    append_record(client, session_id, user.id, "capture", {"kind": "room_mic_revoked", "nonce": nonce})
    _audit(client, organisation_id, user.id, "room_mic_revoked", session_id, {"nonce": nonce})
    return {"revoked": nonce}


from app.routers.room_mics import RoomMicRequest  # noqa: E402  (annotation used above)


# ---------------------------------------------------------------------------
# Platform connectors (HakiChain filing, Keystone anchoring) — optional
# ---------------------------------------------------------------------------


@router.get("/{session_id}/platform")
async def platform_status(session_id: uuid.UUID, context=Depends(require_organisation)):
    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    ref = platform_sync.PlatformRef(session_id, str(organisation_id), user.id)
    return platform_sync.status(ref, session_detail(client, row))


@router.post("/{session_id}/platform/sync", status_code=202)
async def platform_sync_now(session_id: uuid.UUID, context=Depends(require_organisation),
                            _csrf: None = Depends(require_csrf)):
    user, organisation_id, client = _scope(context)
    require_session_access(client, session_id, organisation_id, user.id)
    ref = platform_sync.PlatformRef(session_id, str(organisation_id), user.id)
    queued = platform_sync.sync_now(ref)
    await platform_sync.run_due()
    _audit(client, organisation_id, user.id, "platform_sync_requested", session_id, queued)
    return {**queued, "status": platform_sync.status(ref)}


@router.get("/{session_id}/platform/transcript.txt")
async def platform_transcript_text(session_id: uuid.UUID, context=Depends(require_organisation)):
    from fastapi.responses import PlainTextResponse

    user, organisation_id, client = _scope(context)
    row = require_session_access(client, session_id, organisation_id, user.id)
    detail = session_detail(client, row)
    canonical, digest = anchoring.transcript_fingerprint([s.model_dump(mode="json") for s in detail.transcript])
    return PlainTextResponse(canonical, headers={
        "Content-Disposition": f'attachment; filename="{session_id}-record-transcript.txt"',
        "X-Content-SHA256": digest,
    })
