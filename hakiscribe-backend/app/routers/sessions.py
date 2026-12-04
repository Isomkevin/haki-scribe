import uuid

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from typing import Optional

from app.models.schemas import (
    FlagCreate,
    RecordingManifest,
    RecordPassRequest,
    FlaggedMoment,
    SegmentRedactRequest,
    Session,
    SessionCreate,
    SessionDetail,
    SessionLibraryItem,
    SessionStatus,
    SpeakerRelabelRequest,
    TranscriptSegment,
)
from app.services import (
    anchoring,
    demo_library,
    platform_sync,
    record_pass_jobs,
    session_recordings,
    storage,
    transcription,
    workspace,
)

router = APIRouter()


@router.post("", response_model=Session)
def create_session(payload: SessionCreate):
    session = Session(**payload.model_dump())
    return storage.create_session(session)


@router.get("", response_model=list[SessionLibraryItem])
async def list_sessions(include_demo: bool = Query(default=True)):
    if include_demo:
        await demo_library.sync_demo_library()
    return storage.list_library_sessions()


@router.get("/{session_id}", response_model=SessionDetail)
def get_session(session_id: uuid.UUID):
    detail = storage.get_session(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return detail


@router.post("/{session_id}/asr/finalize", response_model=SessionDetail)
async def finalize_asr_with_sahara(
    session_id: uuid.UUID,
    audio: UploadFile = File(..., description="Full mic recording (WebM/WAV/…) for Sahara refine"),
    detected_mode: Optional[str] = Form(None),
):
    """Replace live Whisper captions with Intron Sahara (legal court-hearing mode).

    Triggered for African pair/monolingual hints, code-switch/multilingual, or when
    live captions were auto-detected as mixed. Default live ASR unchanged.
    """
    from app.services import language_detect

    detail = storage.get_session(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if not transcription.intron_configured():
        raise HTTPException(
            status_code=400,
            detail="Intron Sahara is not connected. Add the Intron connector in Settings or set INTRON_API_KEY.",
        )

    prior = storage.get_transcript(session_id)
    transcript_text = " ".join(seg.text for seg in prior if (seg.text or "").strip())
    mix = language_detect.detect_language_mix(transcript_text)
    mode = (detected_mode or "").strip() or mix.mode
    if mode in ("code-switch", "multilingual") or (mode and "-" in mode) or mode in (
        "en",
        "sw",
        "ha",
        "yo",
        "ig",
        "zu",
        "xh",
        "rw",
        "lg",
        "pcm",
        "fr",
        "am",
    ):
        storage.update_session_fields(session_id, detected_language=mode)

    if not language_detect.needs_sahara_refine(detail.language_hint, detected_mode=mode, transcript_text=transcript_text):
        raise HTTPException(
            status_code=400,
            detail="Sahara refine is for African language / code-switch sessions (explicit or auto-detected).",
        )

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio upload")
    # Soft guidance for Sahara sync ≤120s — refuse obviously huge uploads (~3MB/min webm ballpark × 3).
    if len(audio_bytes) > 12_000_000:
        raise HTTPException(
            status_code=400,
            detail="Audio is too large for Sahara sync (keep recordings under ~90 seconds).",
        )

    filename = audio.filename or transcription.chunk_filename(audio_bytes)
    sahara_hint = language_detect.effective_language_hint(
        detail.language_hint,
        detected_mode=mode,
        transcript_text=transcript_text,
    )
    provider = transcription.IntronVoiceProvider()
    result = await provider.transcribe_file(
        audio_bytes,
        filename=filename,
        language_hint=sahara_hint,
        legal=True,
    )
    if not (result.text or "").strip():
        err = (result.raw or {}).get("error") if isinstance(result.raw, dict) else None
        raise HTTPException(
            status_code=502,
            detail=f"Sahara returned no transcript{f' ({err})' if err else ''}. Live captions were kept.",
        )

    # Split on blank lines / sentence-ish breaks so speaker UI still has rows to label.
    chunks = [part.strip() for part in result.text.replace("\r\n", "\n").split("\n") if part.strip()]
    if not chunks:
        chunks = [result.text.strip()]

    # Estimate duration from prior live segments when available.
    total_ms = prior[-1].end_ms if prior else max(3000, len(chunks) * 4000)
    slice_ms = max(1000, total_ms // len(chunks))

    segments: list[TranscriptSegment] = []
    for index, text in enumerate(chunks):
        start_ms = index * slice_ms
        segments.append(
            TranscriptSegment(
                session_id=session_id,
                speaker="Speaker 1",
                text=text,
                start_ms=start_ms,
                end_ms=start_ms + slice_ms,
                confidence=result.confidence,
                source_raw={
                    **(result.raw if isinstance(result.raw, dict) else {"raw": result.raw}),
                    "provider": "sahara",
                    "detected_language": mode,
                    "language_detect_reason": mix.reason,
                },
            )
        )
    storage.replace_transcript(session_id, segments)
    workspace.capture_speaker_contacts(session_id)
    refreshed = storage.get_session(session_id)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return refreshed


@router.post("/{session_id}/finalize", response_model=Session)
def finalize_session(session_id: uuid.UUID):
    session = storage.update_session_status(session_id, SessionStatus.ready)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    workspace.capture_speaker_contacts(session_id)
    return session


@router.post("/{session_id}/flags", response_model=FlaggedMoment)
def flag_moment(session_id: uuid.UUID, payload: FlagCreate):
    """No-look bookmark dropped during recording (the 'Flag this moment'
    button) — call this the instant the user taps it, don't wait for Stop."""
    if storage.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")
    flag = FlaggedMoment(session_id=session_id, **payload.model_dump())
    storage.add_flag(session_id, flag)
    return flag


@router.post("/{session_id}/speakers", response_model=list[TranscriptSegment])
def relabel_speakers(session_id: uuid.UUID, payload: SpeakerRelabelRequest):
    """Call once, after Stop and before /detect — mapping raw diarization
    labels ('Speaker 1') to real names improves every downstream action."""
    if storage.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")
    segments = storage.relabel_speakers(session_id, payload.mapping)
    workspace.capture_speaker_contacts(session_id)
    platform_sync.on_record_changed(platform_sync.PlatformRef(session_id))
    return segments


@router.patch("/{session_id}/segments/{segment_id}", response_model=TranscriptSegment)
def redact_segment(session_id: uuid.UUID, segment_id: uuid.UUID, payload: SegmentRedactRequest):
    """Mark a segment privileged/off-record so it's excluded from /detect,
    or correct the transcript text before analysis."""
    if storage.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if payload.redacted is None and payload.text is None:
        raise HTTPException(status_code=400, detail="Provide redacted and/or text")
    segment = storage.update_segment(session_id, segment_id, redacted=payload.redacted, text=payload.text)
    if segment is None:
        raise HTTPException(status_code=404, detail="Segment not found")
    platform_sync.on_record_changed(platform_sync.PlatformRef(session_id))
    return segment



# ---------------------------------------------------------------------------
# Durable session recordings (capture protocol v2)
# The device uploads hashed segments while/after recording; resumable.
# ---------------------------------------------------------------------------


def _require_session(session_id: uuid.UUID):
    detail = storage.get_session(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return detail


@router.put("/{session_id}/recording/{track}/segments/{index}")
async def upload_recording_segment(
    session_id: uuid.UUID,
    track: str,
    index: int,
    request: Request,
    x_content_sha256: str = Header(..., alias="X-Content-SHA256"),
):
    _require_session(session_id)
    data = await request.body()
    try:
        return session_recordings.save_segment(session_id, track, index, data, x_content_sha256)
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{session_id}/recording/{track}/segments")
def list_recording_segments(session_id: uuid.UUID, track: str):
    _require_session(session_id)
    try:
        return {"track": track, "received": session_recordings.received_segments(session_id, track)}
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{session_id}/recording/{track}/complete", response_model=Session)
def complete_recording(session_id: uuid.UUID, track: str, manifest: RecordingManifest):
    detail = _require_session(session_id)
    try:
        stored = session_recordings.complete(session_id, track, manifest.model_dump(mode="json"))
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    manifest_json = manifest.model_dump(mode="json")
    updated = storage.update_capture(
        session_id, lambda capture: session_recordings.merge_capture(capture, track, manifest_json, stored))
    if updated is None:
        raise HTTPException(status_code=404, detail="Session not found")
    platform_sync.on_track_completed(platform_sync.PlatformRef(session_id), track)
    return updated


@router.get("/{session_id}/recording/{track}")
def download_recording(session_id: uuid.UUID, track: str = "primary"):
    _require_session(session_id)
    try:
        detail = storage.get_session(session_id)
        path = session_recordings.available_recording(session_id, track, detail.capture if detail else None)
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if path is None:
        raise HTTPException(status_code=404, detail="No completed recording for this track")
    media = session_recordings.MEDIA_TYPES
    return FileResponse(path, media_type=media.get(path.suffix.lstrip("."), "application/octet-stream"), filename=f"{session_id}-{track}{path.suffix}")


# ---------------------------------------------------------------------------
# Record pass: full verified recording → record transcript with speakers.
# ---------------------------------------------------------------------------


class _WorkspaceRecordPass:
    # The in-memory workspace store is not thread-safe: write on the event loop.
    threadsafe = False

    def __init__(self, session_id: uuid.UUID):
        self.session_id = session_id

    def platform_ref(self):
        return platform_sync.PlatformRef(self.session_id)

    def recording_path(self, track: str):
        detail = storage.get_session(self.session_id)
        return session_recordings.available_recording(self.session_id, track, detail.capture if detail else None)

    def context(self) -> dict:
        detail = storage.get_session(self.session_id)
        return record_pass_jobs.capture_context(detail.capture if detail else None, detail.language_hint if detail else None)

    def get_state(self):
        detail = storage.get_session(self.session_id)
        return detail.record_pass if detail else None

    def save_state(self, state: dict) -> None:
        storage.update_session_fields(self.session_id, record_pass=state)

    def write_transcript(self, segments: list[TranscriptSegment]) -> None:
        storage.replace_transcript(self.session_id, segments)
        storage.update_session_status(self.session_id, SessionStatus.ready)

    def audit(self, event: str, meta: dict) -> None:
        import logging

        logging.getLogger(__name__).info("%s session=%s %s", event, self.session_id, meta)


@router.post("/{session_id}/record-pass", status_code=202)
async def start_record_pass(session_id: uuid.UUID, payload: Optional[RecordPassRequest] = None):
    _require_session(session_id)
    try:
        return record_pass_jobs.start(_WorkspaceRecordPass(session_id), track=(payload.track if payload else "primary"))
    except record_pass_jobs.AlreadyRunning as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{session_id}/record-pass")
def record_pass_status(session_id: uuid.UUID):
    _require_session(session_id)
    return record_pass_jobs.current_state(_WorkspaceRecordPass(session_id)) or {"state": "none"}


@router.get("/{session_id}/recording/{track}/clip")
def recording_clip(session_id: uuid.UUID, track: str, start_ms: int = Query(..., ge=0), end_ms: int = Query(..., ge=0)):
    """A few seconds of the kept recording, e.g. to hear a speaker before naming them."""
    from fastapi import Response

    from app.services import audio_decode

    detail = _require_session(session_id)
    try:
        path = session_recordings.available_recording(session_id, track, detail.capture)
    except session_recordings.RecordingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if path is None:
        raise HTTPException(status_code=404, detail="No completed recording for this track")
    try:
        data = audio_decode.clip_wav(path, start_ms, end_ms)
    except audio_decode.DecodeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return Response(content=data, media_type="audio/wav", headers={"Cache-Control": "private, max-age=300"})


# ---------------------------------------------------------------------------
# Platform connectors (HakiChain filing, Keystone anchoring) — optional
# ---------------------------------------------------------------------------


@router.get("/{session_id}/platform")
def platform_status(session_id: uuid.UUID):
    detail = _require_session(session_id)
    return platform_sync.status(platform_sync.PlatformRef(session_id), detail)


@router.post("/{session_id}/platform/sync", status_code=202)
async def platform_sync_now(session_id: uuid.UUID):
    _require_session(session_id)
    ref = platform_sync.PlatformRef(session_id)
    queued = platform_sync.sync_now(ref)
    await platform_sync.run_due()  # do it now; failures stay queued and retry
    return {**queued, "status": platform_sync.status(ref)}


@router.get("/{session_id}/platform/transcript.txt")
def platform_transcript_text(session_id: uuid.UUID):
    """The exact text whose SHA-256 is anchored: drop it on Keystone to verify."""
    from fastapi.responses import PlainTextResponse

    detail = _require_session(session_id)
    canonical, digest = anchoring.transcript_fingerprint([s.model_dump(mode="json") for s in detail.transcript])
    return PlainTextResponse(canonical, headers={
        "Content-Disposition": f'attachment; filename="{session_id}-record-transcript.txt"',
        "X-Content-SHA256": digest,
    })
