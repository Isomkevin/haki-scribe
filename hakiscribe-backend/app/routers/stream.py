import uuid
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.models.schemas import TranscriptSegment
from app.services import live_stream, storage, transcription
from app.services.transcription import TranscriptionResult

router = APIRouter()


def live_speaker(result: TranscriptionResult, previous: list[TranscriptSegment]) -> str:
    """Live captions are provisional: speakers are settled by the post-Stop pass.

    Use a provider label when one is returned, else carry the last label.
    """
    if isinstance(result.raw, dict):
        label = result.raw.get("speaker") or result.raw.get("speaker_label")
        if label:
            return str(label)
    return previous[-1].speaker if previous and previous[-1].speaker else "Speaker 1"


@router.websocket("/{session_id}/stream")
async def stream_audio(websocket: WebSocket, session_id: uuid.UUID):
    """Live captions. Protocol v2 (PCM frames + VAD) — see services/live_audio.py.

    Older clients that send MediaRecorder blobs still work (protocol v1).
    """
    await websocket.accept()

    detail = storage.get_session(session_id)
    if detail is None:
        await websocket.close(code=4404)
        return

    async def emit(start_ms: int, end_ms: int, text: str, result: TranscriptionResult, extra: dict[str, Any]):
        segment = TranscriptSegment(
            session_id=session_id,
            speaker=live_speaker(result, storage.get_transcript(session_id)),
            text=text,
            start_ms=start_ms,
            end_ms=end_ms,
            confidence=result.confidence,
            source_raw={**(result.raw or {}), **extra},
        )
        storage.append_segment(session_id, segment)
        return segment.model_dump(mode="json")

    try:
        await live_stream.serve(
            websocket,
            provider=transcription.get_provider(),
            language_hint=detail.language_hint,
            emit=emit,
        )
    except WebSocketDisconnect:
        pass
