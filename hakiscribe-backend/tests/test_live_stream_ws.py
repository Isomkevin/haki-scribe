"""WebSocket live capture through the real /sessions router (fake ASR)."""

from __future__ import annotations

import io
import math
import struct
import unittest
import wave
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.schemas import Session, SessionSource
from app.routers import stream
from app.services import storage
from app.services.live_audio import SAMPLE_RATE, pack_frame
from app.services.transcription import TranscriptionProvider, TranscriptionResult


class FakeProvider(TranscriptionProvider):
    def __init__(self):
        self.calls: list[bytes] = []

    async def transcribe_chunk(self, audio_bytes, language_hint=None):
        self.calls.append(audio_bytes)
        with wave.open(io.BytesIO(audio_bytes)) as wav:  # must be a decodable WAV
            ms = wav.getnframes() * 1000 // wav.getframerate()
        return TranscriptionResult(text=f"utterance of {ms} ms", confidence=0.9)


def tone(ms: int, dbfs: float) -> bytes:
    amp = 32767 * (10 ** (dbfs / 20))
    n = SAMPLE_RATE * ms // 1000
    return struct.pack(f"<{n}h", *(int(amp * math.sin(2 * math.pi * 220 * i / SAMPLE_RATE)) for i in range(n)))


class LiveStreamTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(stream.router, prefix="/sessions")
        self.client = TestClient(app)
        self.persist = mock.patch.object(storage, "_persist", lambda: None)
        self.persist.start()
        self.session = storage.create_session(Session(title="WS test", source=SessionSource.mic))
        self.provider = FakeProvider()
        self.patch = mock.patch.object(stream.transcription, "get_provider", return_value=self.provider)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.persist.stop()

    def test_v2_hello_frames_stop_done(self):
        audio = tone(600, -80) + tone(1500, -20) + tone(1200, -80) + tone(900, -25) + tone(400, -80)
        step = SAMPLE_RATE // 10 * 2  # 100 ms frames
        received = []
        with self.client.websocket_connect(f"/sessions/{self.session.id}/stream") as ws:
            ws.send_json({"type": "hello", "protocol": 2, "encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1,
                          "device": {"position": "primary", "preset": "court_record"}})
            self.assertEqual(ws.receive_json()["type"], "ready")
            sample = 0
            for seq, offset in enumerate(range(0, len(audio), step)):
                chunk = audio[offset : offset + step]
                ws.send_bytes(pack_frame(seq, sample, chunk))
                sample += len(chunk) // 2
            ws.send_json({"type": "stop"})
            while True:
                message = ws.receive_json()
                if message.get("type") == "done":
                    break
                if "text" in message:
                    received.append(message)
        self.assertEqual(len(received), 2)
        self.assertLess(received[0]["start_ms"], received[1]["start_ms"])
        self.assertEqual(received[0]["source_raw"]["protocol"], 2)
        stored = storage.get_transcript(self.session.id)
        self.assertEqual([s.text for s in stored], [r["text"] for r in received])

    def test_bad_hello_is_refused(self):
        with self.client.websocket_connect(f"/sessions/{self.session.id}/stream") as ws:
            ws.send_json({"type": "hello", "protocol": 2, "encoding": "pcm_s16le", "sample_rate": 44100})
            self.assertEqual(ws.receive_json()["code"], "bad_hello")

    def test_legacy_blob_clients_still_work(self):
        with self.client.websocket_connect(f"/sessions/{self.session.id}/stream") as ws:
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(tone(1000, -20))
            ws.send_bytes(buf.getvalue())
            message = ws.receive_json()
        self.assertEqual(message["source_raw"]["protocol"], 1)
        self.assertEqual(message["end_ms"], 3000)


if __name__ == "__main__":
    unittest.main()
