"""WebSocket driver for live capture (protocol v2, with v1 fallback).

Shared by the demo router (`/sessions/{id}/stream`) and the production router
(`/production/{id}/stream`). Each router supplies `emit`, which persists a
transcript segment in its own store and returns it for the client.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable, Optional

from fastapi import WebSocket

from app.services import live_audio, transcription
from app.services.transcription import TranscriptionProvider, TranscriptionResult

log = logging.getLogger(__name__)

# (start_ms, end_ms, text, result, extra_raw) -> segment dict to send to the client
Emit = Callable[[int, int, str, TranscriptionResult, dict[str, Any]], Awaitable[Optional[dict[str, Any]]]]

LEGACY_CHUNK_MS = 3000


async def serve(
    websocket: WebSocket,
    *,
    provider: TranscriptionProvider,
    language_hint: Optional[str],
    emit: Emit,
) -> None:
    """Run one accepted live-capture socket until the client stops or leaves."""
    first = await websocket.receive()
    if first.get("type") == "websocket.disconnect":
        return
    text = first.get("text")
    if text is not None:
        try:
            hello = json.loads(text)
            device = live_audio.validate_hello(hello)
        except (ValueError, live_audio.ProtocolError) as exc:
            await _send(websocket, {"type": "error", "code": "bad_hello", "detail": str(exc)})
            await websocket.close(code=4400)
            return
        await _send(websocket, {"type": "ready", "protocol": 2, "sample_rate": live_audio.SAMPLE_RATE})
        await _serve_v2(websocket, provider=provider, language_hint=language_hint, emit=emit, device=device)
        return
    data = first.get("bytes")
    if data:
        await _serve_legacy(websocket, data, provider=provider, language_hint=language_hint, emit=emit)


async def _send(websocket: WebSocket, payload: dict[str, Any]) -> bool:
    try:
        await websocket.send_json(payload)
        return True
    except Exception:  # socket already closed
        return False


async def _serve_v2(
    websocket: WebSocket,
    *,
    provider: TranscriptionProvider,
    language_hint: Optional[str],
    emit: Emit,
    device: dict[str, str],
) -> None:
    segmenter = live_audio.Segmenter()
    queue: asyncio.Queue[Optional[live_audio.SpeechSegment]] = asyncio.Queue()

    async def worker() -> None:
        while True:
            seg = await queue.get()
            if seg is None:
                return
            try:
                result = await provider.transcribe_chunk(seg.wav(), language_hint=language_hint)
            except Exception as exc:  # provider down: keep capturing, report once per segment
                log.warning("live ASR failed for %s-%sms: %s", seg.start_ms, seg.end_ms, exc)
                await _send(websocket, {"type": "asr_error", "start_ms": seg.start_ms, "end_ms": seg.end_ms})
                continue
            text = transcription.clean_asr_text(result.text)
            if not text:
                continue
            extra = {"live": True, "protocol": 2, "peak_dbfs": seg.peak_dbfs, "device": device}
            payload = await emit(seg.start_ms, seg.end_ms, text, result, extra)
            if payload is not None:
                await _send(websocket, payload)

    task = asyncio.create_task(worker())
    stopped_by_client = False
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            data = message.get("bytes")
            if data:
                try:
                    frame = live_audio.parse_frame(data)
                except live_audio.ProtocolError as exc:
                    await _send(websocket, {"type": "error", "code": "bad_frame", "detail": str(exc)})
                    continue
                for seg in segmenter.push(frame):
                    queue.put_nowait(seg)
                continue
            text = message.get("text")
            if not text:
                continue
            try:
                control = json.loads(text)
            except ValueError:
                continue
            kind = control.get("type")
            if kind == "gap":
                for seg in segmenter.flush():
                    queue.put_nowait(seg)
            elif kind == "stop":
                stopped_by_client = True
                break
    finally:
        for seg in segmenter.flush():
            queue.put_nowait(seg)
        queue.put_nowait(None)
        await task
    if stopped_by_client:
        # Tell the client every caption has been delivered so it can close cleanly.
        await _send(websocket, {"type": "done"})
        try:
            await websocket.close()
        except Exception:
            pass


async def _serve_legacy(
    websocket: WebSocket,
    first_chunk: bytes,
    *,
    provider: TranscriptionProvider,
    language_hint: Optional[str],
    emit: Emit,
) -> None:
    """Protocol v1 (MediaRecorder blobs). Kept so older clients keep working."""
    elapsed_ms = 0
    chunk: Optional[bytes] = first_chunk
    while True:
        if chunk is None:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                return
            chunk = message.get("bytes")
            if not chunk:
                chunk = None
                continue
        result = await provider.transcribe_chunk(chunk, language_hint=language_hint)
        chunk = None
        text = transcription.clean_asr_text(result.text)
        if text:
            payload = await emit(elapsed_ms, elapsed_ms + LEGACY_CHUNK_MS, text, result, {"live": True, "protocol": 1})
            if payload is not None and not await _send(websocket, payload):
                return
        elapsed_ms += LEGACY_CHUNK_MS
