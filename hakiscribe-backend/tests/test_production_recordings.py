"""Firm (production) session recordings: tenant isolation, CSRF, capture record, audit."""

from __future__ import annotations

import os
import struct
import sys
import tempfile
import types
import unittest
import uuid
from datetime import datetime, timezone
from unittest import mock

# tenant_context imports supabase at module load; the fake client replaces it here.
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=lambda *_a, **_k: None))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.routers import production_sessions  # noqa: E402
from app.services import session_recordings as rec  # noqa: E402
from app.services.production_auth import ProductionUser, require_csrf  # noqa: E402
from app.services.tenant_context import require_organisation  # noqa: E402
from tests.fake_supabase import FakeSupabase  # noqa: E402

ORG_A = uuid.uuid4()
ORG_B = uuid.uuid4()


class ProductionRecordingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"HAKISCRIBE_RECORDINGS_DIR": self.tmp.name})
        self.env.start()
        self.which = mock.patch.object(rec.shutil, "which", return_value=None)
        self.which.start()
        self.db = FakeSupabase()
        self.client_patch = mock.patch.object(production_sessions, "production_client", return_value=self.db)
        self.client_patch.start()
        now = datetime.now(timezone.utc).isoformat()
        self.session_id = uuid.uuid4()
        self.db.tables["haki_sessions"] = [{
            "id": str(self.session_id), "organisation_id": str(ORG_A), "workspace_id": str(uuid.uuid4()),
            "title": "Mention — HCCC 12/2026", "source": "mic", "language_hint": "en",
            "status": "recording", "created_at": now, "updated_at": now, "matter_id": None,
        }]
        self.user = ProductionUser(id=str(uuid.uuid4()), email="advocate@firm.test", email_confirmed=True, aal="aal2")
        self.org = ORG_A
        app = FastAPI()
        app.include_router(production_sessions.router, prefix="/production")
        app.dependency_overrides[require_organisation] = lambda: (self.user, self.org)
        self.csrf_ok = True

        def csrf():
            if not self.csrf_ok:
                from fastapi import HTTPException

                raise HTTPException(status_code=403, detail="CSRF")

        app.dependency_overrides[require_csrf] = csrf
        self.http = TestClient(app)

    def tearDown(self):
        self.client_patch.stop()
        self.which.stop()
        self.env.stop()
        self.tmp.cleanup()

    def _upload_all(self):
        segs = [struct.pack("<4800h", *([i * 50] * 4800)) for i in range(3)]
        hashes = [rec.sha256_hex(s) for s in segs]
        for i, s in enumerate(segs):
            r = self.http.put(
                f"/production/{self.session_id}/recording/primary/segments/{i}",
                content=s,
                headers={"X-Content-SHA256": hashes[i], "Content-Type": "application/octet-stream"},
            )
            self.assertEqual(r.status_code, 200, r.text)
        return hashes

    def test_full_flow_records_capture_and_audit(self):
        hashes = self._upload_all()
        got = self.http.get(f"/production/{self.session_id}/recording/primary/segments").json()
        self.assertEqual(got["received"], [0, 1, 2])
        manifest = {
            "container": "pcm_s16le", "codec": "pcm", "sample_rate": 48000, "preset": "court_record",
            "room_mode": "courtroom", "duration_ms": 900, "segment_sha256": hashes,
            "gaps": [{"from_ms": 100, "to_ms": 400, "reason": "interrupted"}],
        }
        r = self.http.post(f"/production/{self.session_id}/recording/primary/complete", json=manifest)
        self.assertEqual(r.status_code, 200, r.text)
        capture = r.json()["capture"]
        stored = capture["tracks"]["primary"]["stored"]
        self.assertEqual(stored["chain_sha256"], rec.chain_hash(hashes))
        self.assertNotIn("path", stored)
        self.assertTrue(stored["key"].startswith(f"orgs/{ORG_A}/sessions/{self.session_id}/primary/"))
        audit = [e for e in self.db.tables["haki_audit_events"] if e["event_type"] == "recording_completed"]
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["metadata"]["gaps"], 1)
        # Session view rebuilds capture from the append-only record.
        again = self.http.get(f"/production/{self.session_id}").json()
        self.assertEqual(again["capture"]["preset"], "court_record")
        dl = self.http.get(f"/production/{self.session_id}/recording/primary")
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl.headers["content-type"], "audio/wav")

    def test_other_firm_cannot_touch_the_recording(self):
        self._upload_all()
        self.org = ORG_B
        r = self.http.get(f"/production/{self.session_id}/recording/primary/segments")
        self.assertEqual(r.status_code, 404)
        r = self.http.put(
            f"/production/{self.session_id}/recording/primary/segments/9",
            content=b"ab", headers={"X-Content-SHA256": rec.sha256_hex(b"ab")},
        )
        self.assertEqual(r.status_code, 404)

    def test_writes_require_csrf(self):
        self.csrf_ok = False
        r = self.http.put(
            f"/production/{self.session_id}/recording/primary/segments/0",
            content=b"ab", headers={"X-Content-SHA256": rec.sha256_hex(b"ab")},
        )
        self.assertEqual(r.status_code, 403)


if __name__ == "__main__":
    unittest.main()
