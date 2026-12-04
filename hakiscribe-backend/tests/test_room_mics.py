"""Room mics by QR: token security, the join flow, and firm isolation."""

from __future__ import annotations

import os
import struct
import sys
import tempfile
import time
import types
import unittest
import uuid
from datetime import datetime, timezone
from unittest import mock

sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=lambda *_a, **_k: None))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.models.schemas import Session, SessionSource  # noqa: E402
from app.routers import production_sessions, room_mics as room_mics_router, sessions  # noqa: E402
from app.services import room_mics, session_recordings as rec, storage  # noqa: E402
from app.services.production_auth import ProductionUser, require_csrf  # noqa: E402
from app.services.tenant_context import require_organisation  # noqa: E402
from tests.fake_supabase import FakeSupabase  # noqa: E402

SECRET = {"HAKISCRIBE_JOIN_SECRET": "test-secret"}


def pcm_parts(n=3):
    parts = [struct.pack("<3200h", *([i * 40] * 3200)) for i in range(n)]
    return parts, [rec.sha256_hex(p) for p in parts]


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, SECRET)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_round_trip(self):
        sid = uuid.uuid4()
        token, claims = room_mics.issue_token(sid, "witness", "witness", organisation_id="org-1", owner_id="u1")
        back = room_mics.verify_token(token)
        self.assertEqual((back.session_id, back.track, back.organisation_id, back.owner_id), (sid, "witness", "org-1", "u1"))

    def test_tampered_token_is_refused(self):
        token, _ = room_mics.issue_token(uuid.uuid4(), "witness", "witness")
        body, sig = token.split(".")
        forged_body = room_mics._b64(room_mics._unb64(body).replace(b'"witness"', b'"primary"', 1))
        with self.assertRaises(room_mics.JoinError):
            room_mics.verify_token(f"{forged_body}.{sig}")

    def test_expired_token_is_refused(self):
        token, _ = room_mics.issue_token(uuid.uuid4(), "witness", "witness", ttl_s=-1)
        with self.assertRaisesRegex(room_mics.JoinError, "expired"):
            room_mics.verify_token(token)

    def test_track_ids_are_unique_per_position(self):
        capture = {"room_mics": {"a": {"nonce": "a", "track": "witness"}}}
        self.assertEqual(room_mics.next_track(capture, "witness"), "witness_2")
        self.assertEqual(room_mics.next_track(capture, "bench"), "bench")
        with self.assertRaises(room_mics.JoinError):
            room_mics.next_track(capture, "primary")


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {**SECRET, "HAKISCRIBE_RECORDINGS_DIR": self.tmp.name})
        self.env.start()
        self.which = mock.patch.object(rec.shutil, "which", return_value=None)
        self.which.start()

    def tearDown(self):
        self.which.stop()
        self.env.stop()
        self.tmp.cleanup()

    def upload_via_token(self, http, token, started=None):
        parts, hashes = pcm_parts()
        for i, part in enumerate(parts):
            r = http.put(f"/join/{token}/segments/{i}", content=part, headers={"X-Content-SHA256": hashes[i]})
            self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(http.get(f"/join/{token}/segments").json()["received"], [0, 1, 2])
        manifest = {"container": "pcm_s16le", "sample_rate": 16000, "preset": "court_record", "segment_sha256": hashes,
                    "started_at_server_ms": started}
        return http.post(f"/join/{token}/complete", json=manifest)


class WorkspaceJoinTests(_Base):
    def setUp(self):
        super().setUp()
        self.persist = mock.patch.object(storage, "_persist", lambda: None)
        self.persist.start()
        app = FastAPI()
        app.include_router(sessions.router, prefix="/sessions")
        app.include_router(room_mics_router.owner_router, prefix="/sessions")
        app.include_router(room_mics_router.join_router, prefix="/join")
        self.http = TestClient(app).__enter__()
        self.session = storage.create_session(Session(title="Hearing 5", source=SessionSource.mic))
        self.base = f"/sessions/{self.session.id}"

    def tearDown(self):
        self.http.__exit__(None, None, None)
        self.persist.stop()
        super().tearDown()

    def issue(self, position="witness"):
        r = self.http.post(f"{self.base}/room-mics", json={"position": position, "join_base": "https://app.hakiscribe.test"})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def test_issue_join_upload_complete(self):
        mic = self.issue()
        self.assertTrue(mic["join_url"].startswith("https://app.hakiscribe.test/join/"))
        self.assertTrue(mic["qr_svg"].startswith("<svg"))
        token = mic["join_url"].rsplit("/", 1)[1]
        info = self.http.get(f"/join/{token}").json()
        self.assertEqual((info["session_title"], info["position_label"], info["state"]), ("Hearing 5", "Witness box", "recording"))
        self.assertNotIn("transcript", info)
        r = self.upload_via_token(self.http, token, started=int(time.time() * 1000))
        self.assertEqual(r.status_code, 200, r.text)
        capture = storage.get_session(self.session.id).capture
        self.assertEqual(capture["tracks"]["witness"]["position"], "witness")
        self.assertTrue(capture["tracks"]["witness"]["started_at_server_ms"])
        listed = self.http.get(f"{self.base}/room-mics").json()["mics"][0]
        self.assertTrue(listed["uploaded"])
        self.assertTrue(listed["presence"]["online"])

    def test_room_mic_records_like_the_primary(self):
        r = self.http.post(f"{self.base}/room-mics", json={"position": "bench", "join_base": "https://a.test",
                                                           "preset": "standard", "room_mode": "meeting"})
        token = r.json()["join_url"].rsplit("/", 1)[1]
        info = self.http.get(f"/join/{token}").json()
        self.assertEqual((info["preset"], info["room_mode"]), ("standard", "meeting"))
        r = self.http.post(f"{self.base}/room-mics", json={"position": "bench", "join_base": "https://a.test",
                                                           "preset": "bogus"})
        token = r.json()["join_url"].rsplit("/", 1)[1]
        self.assertEqual(self.http.get(f"/join/{token}").json()["preset"], "court_record")

    def test_short_code_for_phones_that_cannot_scan(self):
        mic = self.issue()
        code = mic["join_code"]
        self.assertEqual(len(code), 6)
        self.assertTrue(mic["code_url"].endswith("/j"))
        token = mic["join_url"].rsplit("/", 1)[1]
        typed = f" {code[:3].lower()}-{code[3:]} "  # spaces, dash, lower case all fine
        self.assertEqual(self.http.get(f"/join/code/{typed}").json()["token"], token)
        self.assertEqual(self.http.get("/join/code/ZZZZZZ").status_code, 404)
        # Removing the mic kills its code.
        self.http.delete(f"{self.base}/room-mics/{mic['nonce']}")
        self.assertEqual(self.http.get(f"/join/code/{code}").status_code, 404)

    def test_code_guessing_is_rate_limited(self):
        room_mics._code_attempts.clear()
        codes = [self.http.get("/join/code/ABCDEF").status_code for _ in range(room_mics.CODE_LOOKUPS_PER_MINUTE + 1)]
        self.assertEqual(codes[-1], 429)
        room_mics._code_attempts.clear()

    def test_join_page_reports_its_status(self):
        mic = self.issue()
        token = mic["join_url"].rsplit("/", 1)[1]
        presence = lambda: self.http.get(f"{self.base}/room-mics").json()["mics"][0]["presence"]
        self.http.get(f"/join/{token}")
        self.assertEqual(presence()["state"], "joined")
        self.http.get(f"/join/{token}", params={"status": "recording"})
        self.http.get(f"/join/{token}")  # a plain poll keeps the reported state
        self.assertEqual(presence()["state"], "recording")
        self.http.get(f"/join/{token}", params={"status": "nonsense"})
        self.assertEqual(presence()["state"], "recording")

    def test_stop_reaches_room_mics(self):
        token = self.issue()["join_url"].rsplit("/", 1)[1]
        self.http.post(f"{self.base}/room-mics/stop")
        self.assertEqual(self.http.get(f"/join/{token}").json()["state"], "stopped")

    def test_revoked_mic_cannot_upload(self):
        mic = self.issue()
        token = mic["join_url"].rsplit("/", 1)[1]
        self.http.delete(f"{self.base}/room-mics/{mic['nonce']}")
        r = self.http.put(f"/join/{token}/segments/0", content=b"ab", headers={"X-Content-SHA256": rec.sha256_hex(b"ab")})
        self.assertEqual(r.status_code, 403)

    def test_token_cannot_write_another_track(self):
        token = self.issue("witness")["join_url"].rsplit("/", 1)[1]
        self.upload_via_token(self.http, token)
        tracks = storage.get_session(self.session.id).capture["tracks"]
        self.assertEqual(set(tracks), {"witness"})  # never primary

    def test_firm_token_is_refused_in_workspace_mode(self):
        token, _ = room_mics.issue_token(self.session.id, "witness", "witness", organisation_id=str(uuid.uuid4()))
        self.assertEqual(self.http.get(f"/join/{token}").status_code, 401)

    def test_limit_on_room_mics(self):
        for _ in range(room_mics.MAX_ROOM_MICS):
            self.issue("gallery")
        r = self.http.post(f"{self.base}/room-mics", json={"position": "gallery", "join_base": "https://x.test"})
        self.assertEqual(r.status_code, 400)


ORG = uuid.uuid4()
OTHER_ORG = uuid.uuid4()


class FirmJoinTests(_Base):
    def setUp(self):
        super().setUp()
        self.prod = mock.patch.dict(os.environ, {"HAKISCRIBE_PRODUCTION_AUTH": "true"})
        self.prod.start()
        self.db = FakeSupabase()
        now = datetime.now(timezone.utc).isoformat()
        self.session_id = uuid.uuid4()
        self.db.tables["haki_sessions"] = [{
            "id": str(self.session_id), "organisation_id": str(ORG), "workspace_id": str(uuid.uuid4()), "title": "Firm hearing",
            "source": "mic", "language_hint": "en", "status": "recording", "created_at": now, "updated_at": now, "matter_id": None,
        }]
        self.patches = [
            mock.patch.object(production_sessions, "production_client", return_value=self.db),
            mock.patch("app.services.tenant_context.production_client", return_value=self.db),
        ]
        for p in self.patches:
            p.start()
        self.user = ProductionUser(id=str(uuid.uuid4()), email="a@firm.test", email_confirmed=True, aal="aal2")
        self.org = ORG
        app = FastAPI()
        app.include_router(production_sessions.router, prefix="/production")
        app.include_router(room_mics_router.join_router, prefix="/join")
        app.dependency_overrides[require_organisation] = lambda: (self.user, self.org)
        app.dependency_overrides[require_csrf] = lambda: None
        self.http = TestClient(app).__enter__()

    def tearDown(self):
        self.http.__exit__(None, None, None)
        for p in self.patches:
            p.stop()
        self.prod.stop()
        super().tearDown()

    def test_firm_room_mic_flow_is_audited_and_isolated(self):
        r = self.http.post(f"/production/{self.session_id}/room-mics", json={"position": "bench", "join_base": "https://app.test"})
        self.assertEqual(r.status_code, 201, r.text)
        token = r.json()["join_url"].rsplit("/", 1)[1]
        self.assertEqual(self.upload_via_token(self.http, token).status_code, 200)
        detail = self.http.get(f"/production/{self.session_id}").json()
        self.assertIn("bench", detail["capture"]["tracks"])
        self.assertEqual(detail["capture"]["room_mics"][r.json()["nonce"]]["track"], "bench")
        events = [e["event_type"] for e in self.db.tables["haki_audit_events"]]
        self.assertIn("room_mic_issued", events)
        self.assertIn("room_mic_completed", events)
        # Stored under the firm's own folder.
        self.assertIsNotNone(rec.recording_path(self.session_id, "bench", scope=str(ORG)))
        self.assertIsNone(rec.recording_path(self.session_id, "bench"))
        # Another firm cannot list or issue mics on this session.
        self.org = OTHER_ORG
        self.assertEqual(self.http.get(f"/production/{self.session_id}/room-mics").status_code, 404)

    def test_token_for_another_firm_does_not_resolve(self):
        token, _ = room_mics.issue_token(self.session_id, "bench", "bench", organisation_id=str(OTHER_ORG), owner_id="x")
        self.assertEqual(self.http.get(f"/join/{token}").status_code, 404)

    def test_workspace_token_refused_in_firm_mode(self):
        token, _ = room_mics.issue_token(self.session_id, "bench", "bench")
        self.assertEqual(self.http.get(f"/join/{token}").status_code, 401)


if __name__ == "__main__":
    unittest.main()


class CaptureRaceTests(unittest.TestCase):
    def test_late_primary_completion_keeps_a_room_mic_that_finished_first(self):
        """The main phone's upload finalizes slowly; a room mic completes meanwhile. Both stay."""
        from unittest import mock

        from app.models.schemas import Session, SessionSource
        from app.services import storage

        with mock.patch.object(storage, "_persist", lambda: None):
            session = storage.create_session(Session(title="race", source=SessionSource.mic))
            stale = storage.get_session(session.id).capture  # read before the long finalize
            storage.update_capture(session.id, lambda c: {**(c or {}), "tracks": {**((c or {}).get("tracks") or {}), "witness": {"x": 1}}})
            storage.update_capture(session.id, lambda c: {**(c or {}), "tracks": {**((c or {}).get("tracks") or {}), "primary": {"y": 2}}})
            self.assertIsNone(stale)
            self.assertEqual(set(storage.get_session(session.id).capture["tracks"]), {"witness", "primary"})
