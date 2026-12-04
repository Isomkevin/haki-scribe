"""Record pass through the real workspace and firm routes (fake ASR, real decode/VAD)."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import types
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=lambda *_a, **_k: None))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.models.schemas import Session, SessionSource  # noqa: E402
from app.routers import production_sessions, sessions  # noqa: E402
from app.services import session_recordings as rec  # noqa: E402
from app.services import storage, transcription  # noqa: E402
from app.services.production_auth import ProductionUser, require_csrf  # noqa: E402
from app.services.tenant_context import require_organisation  # noqa: E402
from tests.fake_supabase import FakeSupabase  # noqa: E402
from tests.test_record_pass import ScriptedProvider, tone  # noqa: E402

LINES = ["All rise. Calling the matter, case number 4 of 2026.", "I appear for the applicant, My Lord.", "The matter will be mentioned on 12th January."]


def recording_pcm() -> bytes:
    return tone(800, -70) + tone(1500, -20) + tone(1200, -70) + tone(2000, -25) + tone(1200, -70) + tone(1600, -30) + tone(900, -70)


def upload(http, base: str, pcm: bytes, gaps=None, room_mode="courtroom"):
    parts = [pcm[i : i + 32000] for i in range(0, len(pcm), 32000)]
    hashes = [rec.sha256_hex(p) for p in parts]
    for i, part in enumerate(parts):
        r = http.put(f"{base}/recording/primary/segments/{i}", content=part, headers={"X-Content-SHA256": hashes[i]})
        assert r.status_code == 200, r.text
    manifest = {"container": "pcm_s16le", "sample_rate": 16000, "preset": "court_record", "room_mode": room_mode,
                "duration_ms": len(pcm) // 32, "segment_sha256": hashes, "gaps": gaps or []}
    r = http.post(f"{base}/recording/primary/complete", json=manifest)
    assert r.status_code == 200, r.text


def wait_done(http, base: str, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = http.get(f"{base}/record-pass").json()
        if state["state"] in {"done", "error"}:
            return state
        time.sleep(0.2)
    raise AssertionError("record pass did not finish")


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {
            "HAKISCRIBE_RECORDINGS_DIR": self.tmp.name,
            "HAKISCRIBE_DIARIZATION_MODELS": str(Path(self.tmp.name) / "no-models"),
        })
        self.env.start()
        self.which = mock.patch.object(rec.shutil, "which", return_value=None)
        self.which.start()
        self.provider = ScriptedProvider(LINES)
        self.asr = mock.patch.object(transcription, "get_provider", return_value=self.provider)
        self.asr.start()

    def tearDown(self):
        self.asr.stop()
        self.which.stop()
        self.env.stop()
        self.tmp.cleanup()


class WorkspaceRecordPassTests(_Base):
    def setUp(self):
        super().setUp()
        self.persist = mock.patch.object(storage, "_persist", lambda: None)
        self.persist.start()
        app = FastAPI()
        app.include_router(sessions.router, prefix="/sessions")
        # One event loop for the whole test, as under uvicorn, so the background pass keeps running.
        self.http = TestClient(app).__enter__()
        self.session = storage.create_session(Session(title="Mention", source=SessionSource.mic))
        self.base = f"/sessions/{self.session.id}"

    def tearDown(self):
        self.http.__exit__(None, None, None)
        self.persist.stop()
        super().tearDown()

    def test_needs_a_verified_recording_first(self):
        r = self.http.post(f"{self.base}/record-pass")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.http.get(f"{self.base}/record-pass").json(), {"state": "none"})

    def test_pass_replaces_live_captions_with_the_record(self):
        upload(self.http, self.base, recording_pcm(), gaps=[{"from_ms": 2500, "to_ms": 12500, "reason": "screen locked or app in background"}])
        r = self.http.post(f"{self.base}/record-pass")
        self.assertEqual(r.status_code, 202, r.text)
        state = wait_done(self.http, self.base)
        self.assertEqual(state["state"], "done", state)
        self.assertEqual(state["progress"], 1.0)
        transcript = storage.get_transcript(self.session.id)
        texts = [s.text for s in transcript]
        self.assertEqual([t for t in texts if not t.startswith("[")], LINES)
        self.assertTrue(any(t.startswith("[Recording interrupted for about 10 s") for t in texts))
        self.assertTrue(all(s.source_raw["pass"] == "record" for s in transcript))
        self.assertEqual(state["meta"]["role_suggestions"], {})  # no speakers without diarization
        self.assertIn("models missing", state["meta"]["diarization"]["reason"])

    def test_speaker_sample_clip(self):
        upload(self.http, self.base, recording_pcm())
        r = self.http.get(f"{self.base}/recording/primary/clip", params={"start_ms": 800, "end_ms": 3800})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers["content-type"], "audio/wav")
        import io
        import wave

        with wave.open(io.BytesIO(r.content)) as clip:
            self.assertEqual(round(clip.getnframes() / clip.getframerate(), 1), 3.0)
        # Clips are capped at 15 s.
        long = self.http.get(f"{self.base}/recording/primary/clip", params={"start_ms": 0, "end_ms": 600000})
        with wave.open(io.BytesIO(long.content)) as clip:
            self.assertLessEqual(clip.getnframes() / clip.getframerate(), 15.0)

    def test_second_start_while_running_is_refused(self):
        upload(self.http, self.base, recording_pcm())

        async def slow(*_a, **_k):
            import asyncio

            await asyncio.sleep(0.5)
            from app.services.transcription import TranscriptionResult

            return TranscriptionResult(text="x")

        self.provider.transcribe_chunk = slow  # type: ignore[assignment]
        self.assertEqual(self.http.post(f"{self.base}/record-pass").status_code, 202)
        self.assertEqual(self.http.post(f"{self.base}/record-pass").status_code, 409)
        wait_done(self.http, self.base)


ORG = uuid.uuid4()


class FirmRecordPassTests(_Base):
    def setUp(self):
        super().setUp()
        self.db = FakeSupabase()
        self.client_patch = mock.patch.object(production_sessions, "production_client", return_value=self.db)
        self.client_patch.start()
        now = datetime.now(timezone.utc).isoformat()
        self.session_id = uuid.uuid4()
        self.db.tables["haki_sessions"] = [{
            "id": str(self.session_id), "organisation_id": str(ORG), "workspace_id": str(uuid.uuid4()),
            "title": "Hearing", "source": "mic", "language_hint": "en", "status": "recording",
            "created_at": now, "updated_at": now, "matter_id": None,
        }]
        user = ProductionUser(id=str(uuid.uuid4()), email="a@firm.test", email_confirmed=True, aal="aal2")
        app = FastAPI()
        app.include_router(production_sessions.router, prefix="/production")
        app.dependency_overrides[require_organisation] = lambda: (user, ORG)
        app.dependency_overrides[require_csrf] = lambda: None
        self.http = TestClient(app).__enter__()
        self.base = f"/production/{self.session_id}"
        # A live caption that the record pass must supersede.
        production_sessions.append_record(self.db, self.session_id, user.id, "segment", {
            "id": str(uuid.uuid4()), "session_id": str(self.session_id), "speaker": "Speaker 1",
            "text": "live caption", "start_ms": 0, "end_ms": 3000,
        })

    def tearDown(self):
        self.http.__exit__(None, None, None)
        self.client_patch.stop()
        super().tearDown()

    def test_firm_pass_writes_record_state_and_audit(self):
        upload(self.http, self.base, recording_pcm())
        self.assertEqual(self.http.post(f"{self.base}/record-pass").status_code, 202)
        state = wait_done(self.http, self.base)
        self.assertEqual(state["state"], "done", state)
        detail = self.http.get(self.base).json()
        self.assertEqual([s["text"] for s in detail["transcript"]], LINES)
        self.assertEqual(detail["record_pass"]["state"], "done")
        self.assertEqual(detail["status"], "ready")
        events = [e["event_type"] for e in self.db.tables["haki_audit_events"]]
        self.assertIn("record_pass_completed", events)


if __name__ == "__main__":
    unittest.main()
