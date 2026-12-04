"""Platform connectors: standalone by default; HakiChain filing and Keystone anchoring
when connected, through a retrying outbox. Keystone is a fake that follows KeyStone's
real API shape (POST /v1/records with externalRef idempotency, GET /v1/records/:id,
signed record.anchored webhooks)."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
import json
import os
import re
import struct
import sys
import tempfile
import time
import types
import unittest
import uuid
from unittest import mock

sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=lambda *_a, **_k: None))

import httpx  # noqa: E402
from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.integrations import hakichain_client  # noqa: E402
from app.models.schemas import Matter, Session, SessionSource, TranscriptSegment  # noqa: E402
from app.routers import keystone_webhooks, sessions  # noqa: E402
from app.services import anchoring, kv_store, platform_sync, session_recordings as rec, storage  # noqa: E402

KEYSTONE_ENV = {"KEYSTONE_API_URL": "http://keystone.test/api", "KEYSTONE_API_KEY": "ks_live_test",
                "KEYSTONE_WEB_URL": "https://keystone.test", "KEYSTONE_WEBHOOK_SECRET": "whsec_test"}


def fake_keystone():
    """Minimal KeyStone API: same routes, validation and idempotency as apps/api."""
    app = FastAPI()
    app.state.records = {}
    app.state.calls = []

    def auth(request: Request):
        if request.headers.get("authorization") != "Bearer ks_live_test":
            raise HTTPException(status_code=401, detail="Invalid API key")

    @app.post("/api/v1/records")
    async def create(request: Request):
        auth(request)
        body = await request.json()
        app.state.calls.append(body)
        if not re.fullmatch(r"[0-9a-f]{64}", body.get("fingerprint", "")):
            raise HTTPException(status_code=400, detail="fingerprint must be 64 hex")
        assert all(isinstance(v, (str, int, float, bool)) or v is None for v in body["metadata"].values())
        for rec_ in app.state.records.values():
            if rec_["externalRef"] == body.get("externalRef"):
                return rec_
        rid = str(uuid.uuid4())
        app.state.records[rid] = {"id": rid, "status": "pending", "fingerprint": body["fingerprint"], "anchor": None,
                                  "externalRef": body.get("externalRef"), "anchorTarget": body.get("anchor") or "simulated"}
        return app.state.records[rid]

    @app.get("/api/v1/records/{rid}")
    async def get(rid: str, request: Request):
        auth(request)
        return app.state.records[rid]

    @app.get("/api/v1/orgs/current/stats")
    async def stats(request: Request):
        auth(request)
        return {"total": len(app.state.records)}

    def flush():
        for rec_ in app.state.records.values():
            rec_["status"] = "anchored"
            rec_["anchor"] = {"chain": "stellar", "network": "testnet", "txid": "abc123",
                              "explorerUrl": "https://stellar.expert/tx/abc123"}
    app.state.flush = flush
    return app


def pcm_parts(n=3):
    parts = [struct.pack("<3200h", *([i * 40] * 3200)) for i in range(n)]
    return parts, [rec.sha256_hex(p) for p in parts]


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"HAKISCRIBE_RECORDINGS_DIR": self.tmp.name}, clear=False)
        self.env.start()
        for key in KEYSTONE_ENV:
            os.environ.pop(key, None)
        self.persist = mock.patch.object(storage, "_persist", lambda: None)
        self.persist.start()
        self.which = mock.patch.object(rec.shutil, "which", return_value=None)
        self.which.start()
        kv_store.use_backend("memory")
        kv_store.clear_memory()
        app = FastAPI()
        app.include_router(sessions.router, prefix="/sessions")
        app.include_router(keystone_webhooks.router, prefix="/webhooks")
        self.http = TestClient(app).__enter__()
        self.session = storage.create_session(Session(title="ELC 112 of 2025", source=SessionSource.mic))
        self.sid = self.session.id
        self.ref = platform_sync.PlatformRef(self.sid)

    def tearDown(self):
        self.http.__exit__(None, None, None)
        kv_store.use_backend(None)
        self.which.stop()
        self.persist.stop()
        self.env.stop()
        self.tmp.cleanup()

    def complete_primary(self):
        parts, hashes = pcm_parts()
        for i, part in enumerate(parts):
            self.http.put(f"/sessions/{self.sid}/recording/primary/segments/{i}", content=part,
                          headers={"X-Content-SHA256": hashes[i]})
        r = self.http.post(f"/sessions/{self.sid}/recording/primary/complete",
                           json={"container": "pcm_s16le", "sample_rate": 16000, "preset": "court_record",
                                 "segment_sha256": hashes})
        self.assertEqual(r.status_code, 200, r.text)

    def add_transcript(self):
        storage.replace_transcript(self.sid, [
            TranscriptSegment(session_id=self.sid, speaker="Speaker 1", text="All rise.", start_ms=0, end_ms=1500),
            TranscriptSegment(session_id=self.sid, speaker="Speaker 2", text="My Lord, I appear for the applicant.",
                              start_ms=1600, end_ms=4000),
        ])

    def run_due(self, ahead_s=0.0):
        return self.http.portal.call(functools.partial(platform_sync.run_due, now=time.time() + ahead_s))


class StandaloneTests(_Base):
    def test_nothing_is_queued_and_the_session_says_standalone(self):
        self.complete_primary()
        self.add_transcript()
        self.http.post(f"/sessions/{self.sid}/speakers", json={"mapping": {"Speaker 1": "Court Assistant"}})
        self.assertEqual(platform_sync.pending_jobs(self.sid), [])
        status = self.http.get(f"/sessions/{self.sid}/platform").json()
        self.assertEqual(status["mode"], "standalone")
        self.assertEqual(status["hakichain"]["state"], "standalone")
        self.assertFalse(status["keystone"]["configured"])
        # Local integrity evidence is always there.
        self.assertRegex(status["local_integrity"]["primary"]["file_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(self.http.post(f"/sessions/{self.sid}/platform/sync").json()["queued"], [])


class KeystoneTests(_Base):
    def setUp(self):
        super().setUp()
        self.keystone = fake_keystone()
        os.environ.update(KEYSTONE_ENV)
        transport = httpx.ASGITransport(app=self.keystone)
        real = httpx.AsyncClient
        self.client_patch = mock.patch.object(
            httpx, "AsyncClient",
            functools.partial(real, transport=transport))
        self.client_patch.start()

    def tearDown(self):
        self.client_patch.stop()
        for key in KEYSTONE_ENV:
            os.environ.pop(key, None)
        super().tearDown()

    def test_recording_and_transcript_are_anchored_then_confirmed(self):
        self.complete_primary()
        jobs = platform_sync.pending_jobs(self.sid)
        self.assertEqual([j["kind"] for j in jobs], ["keystone_track"])
        self.run_due()
        call = self.keystone.state.calls[-1]
        file_sha = storage.get_session(self.sid).capture["tracks"]["primary"]["stored"]["file_sha256"]
        self.assertEqual(call["fingerprint"], file_sha)
        self.assertEqual(call["credentialType"], "hakiscribe_recording")
        self.assertEqual(call["visibility"], "private")
        self.assertTrue(call["externalRef"].startswith(f"hakiscribe:{self.sid}:primary:"))
        track = self.http.get(f"/sessions/{self.sid}/platform").json()["keystone"]["tracks"]["primary"]
        self.assertEqual(track["status"], "pending")
        self.assertTrue(track["verify_url"].startswith("https://keystone.test/r/"))

        # Batch lands on the ledger; the next poll picks it up.
        self.keystone.state.flush()
        self.run_due(ahead_s=61)
        track = self.http.get(f"/sessions/{self.sid}/platform").json()["keystone"]["tracks"]["primary"]
        self.assertEqual((track["status"], track["anchor"]["txid"]), ("anchored", "abc123"))

        # Speakers confirmed → transcript anchored (debounced).
        self.add_transcript()
        self.http.post(f"/sessions/{self.sid}/speakers", json={"mapping": {"Speaker 1": "Court Assistant"}})
        self.run_due()  # debounced: not yet
        self.assertIsNone(self.http.get(f"/sessions/{self.sid}/platform").json()["keystone"]["transcript"])
        self.run_due(ahead_s=platform_sync.DEBOUNCE_S + 1)
        transcript = self.http.get(f"/sessions/{self.sid}/platform").json()["keystone"]["transcript"]
        text = self.http.get(f"/sessions/{self.sid}/platform/transcript.txt")
        self.assertEqual(transcript["fingerprint"], hashlib.sha256(text.content).hexdigest())
        self.assertIn("Court Assistant: All rise.", text.text)

    def test_sync_now_is_idempotent(self):
        self.complete_primary()
        self.run_due()
        first = dict(self.keystone.state.records)
        self.http.post(f"/sessions/{self.sid}/platform/sync")
        self.assertEqual(self.keystone.state.records.keys(), first.keys())  # same externalRef → same record

    def test_keystone_outage_retries_with_backoff(self):
        self.complete_primary()
        with mock.patch.object(anchoring.KeystoneProvider, "anchor", side_effect=anchoring.AnchorError("Keystone unreachable")):
            self.run_due()
        job = platform_sync.pending_jobs(self.sid)[0]
        self.assertEqual((job["attempts"], job["last_error"]), (1, "Keystone unreachable"))
        self.assertGreater(job["next_at"], time.time() + 20)
        state = self.http.get(f"/sessions/{self.sid}/platform").json()["keystone"]["tracks"]["primary"]
        self.assertEqual(state["status"], "retrying")
        self.run_due(ahead_s=31)  # Keystone is back
        self.assertEqual(self.http.get(f"/sessions/{self.sid}/platform").json()["keystone"]["tracks"]["primary"]["status"],
                         "pending")

    def test_signed_webhook_marks_the_record_anchored(self):
        self.complete_primary()
        self.run_due()
        record_id = next(iter(self.keystone.state.records))
        self.keystone.state.flush()
        body = json.dumps({"event": "record.anchored", "data": {"record": self.keystone.state.records[record_id]}}).encode()
        t = int(time.time())
        sig = hmac.new(b"whsec_test", f"{t}.".encode() + body, hashlib.sha256).hexdigest()
        self.assertEqual(self.http.post("/webhooks/keystone", content=body,
                                        headers={"Keystone-Signature": f"t={t},v1=bad"}).status_code, 401)
        r = self.http.post("/webhooks/keystone", content=body, headers={"Keystone-Signature": f"t={t},v1={sig}"})
        self.assertEqual(r.json()["status"], "anchored")
        self.assertEqual(self.http.get(f"/sessions/{self.sid}/platform").json()["keystone"]["tracks"]["primary"]["status"],
                         "anchored")
        self.assertFalse([j for j in platform_sync.pending_jobs(self.sid) if j["kind"] == "keystone_poll"])

    def test_connector_check(self):
        result = asyncio.run(anchoring.KeystoneProvider("http://keystone.test/api", "ks_live_test").check())
        self.assertTrue(result["ok"])
        with self.assertRaises(anchoring.AnchorError):
            asyncio.run(anchoring.KeystoneProvider("http://keystone.test/api", "wrong").check())


class HakiChainTests(_Base):
    def setUp(self):
        super().setUp()
        self.configured = mock.patch.object(hakichain_client, "configured", return_value=True)
        self.configured.start()
        self.sent = []

        async def finalize(**kwargs):
            self.sent.append(kwargs)
            return {"ok": True, "workspace_id": "ws-1", "hearing_id": "h-1", "client_id": "c-1",
                    "workspace_url": "https://hakichain.com/workspace?ws=c-1"}
        self.finalize = mock.patch.object(hakichain_client, "finalize_transcript", side_effect=finalize)
        self.finalize.start()

    def tearDown(self):
        self.finalize.stop()
        self.configured.stop()
        super().tearDown()

    def link_matter(self):
        matter = storage.create_matter(Matter(client_name="Wanjiru", matter_name="ELC 112 of 2025",
                                              hakichain_workspace_id="ws-1", hakichain_client_id="c-1"))
        storage.link_matter_to_session(self.sid, matter.id)

    def test_unlinked_session_stays_local_and_says_why(self):
        self.add_transcript()
        self.http.post(f"/sessions/{self.sid}/platform/sync")
        status = self.http.get(f"/sessions/{self.sid}/platform").json()["hakichain"]
        self.assertEqual(status["state"], "not_linked")
        self.assertEqual(self.sent, [])

    def test_linked_session_files_transcript_and_integrity(self):
        self.complete_primary()
        self.add_transcript()
        self.link_matter()
        storage.update_segment(self.sid, storage.get_session(self.sid).transcript[1].id, redacted=True)
        self.http.post(f"/sessions/{self.sid}/speakers", json={"mapping": {"Speaker 1": "Court Assistant"}})
        self.run_due(ahead_s=platform_sync.DEBOUNCE_S + 1)
        sent = self.sent[-1]
        self.assertEqual((sent["scribe_hearing_id"], sent["workspace_id"], sent["client_id"]), (str(self.sid), "ws-1", "c-1"))
        self.assertEqual(sent["segments"][0]["speaker"], "Court Assistant")
        self.assertEqual((sent["segments"][1]["text"], sent["segments"][1]["redacted"]), ("", True))  # privilege never leaves
        integrity = sent["proceedings"]["integrity"]["tracks"]["primary"]
        self.assertRegex(integrity["file_sha256"], r"^[0-9a-f]{64}$")
        status = self.http.get(f"/sessions/{self.sid}/platform").json()["hakichain"]
        self.assertEqual((status["state"], status["workspace_url"]), ("synced", "https://hakichain.com/workspace?ws=c-1"))

    def test_hakichain_down_then_back(self):
        self.add_transcript()
        self.link_matter()
        self.finalize.stop()
        with mock.patch.object(hakichain_client, "finalize_transcript", new=mock.AsyncMock(return_value=None)), \
                mock.patch.object(hakichain_client, "last_error", return_value="finalize_transcript -> 503"):
            self.http.post(f"/sessions/{self.sid}/platform/sync")
        status = self.http.get(f"/sessions/{self.sid}/platform").json()
        self.assertEqual(status["hakichain"]["state"], "retrying")
        self.assertIn("503", status["pending"][0]["last_error"])
        self.finalize.start()
        self.run_due(ahead_s=31)
        self.assertEqual(self.http.get(f"/sessions/{self.sid}/platform").json()["hakichain"]["state"], "synced")


class FirmModeTests(_Base):
    """Firm sessions keep connector state as append-only `platform` records, scoped to the org."""

    def setUp(self):
        super().setUp()
        from datetime import datetime, timezone

        from app.routers import production_sessions
        from app.services.production_auth import ProductionUser, require_csrf
        from app.services.tenant_context import require_organisation
        from tests.fake_supabase import FakeSupabase

        self.keystone = fake_keystone()
        os.environ.update(KEYSTONE_ENV)
        self.client_patch = mock.patch.object(httpx, "AsyncClient",
                                              functools.partial(httpx.AsyncClient, transport=httpx.ASGITransport(app=self.keystone)))
        self.db = FakeSupabase()
        now = datetime.now(timezone.utc).isoformat()
        self.org = uuid.uuid4()
        self.firm_sid = uuid.uuid4()
        matter_id = uuid.uuid4()
        self.db.tables["haki_matters"] = [{"id": str(matter_id), "organisation_id": str(self.org), "client_name": "Wanjiru",
                                          "matter_name": "ELC 112", "hakichain_workspace_id": "ws-9", "hakichain_client_id": "c-9"}]
        self.db.tables["haki_sessions"] = [{
            "id": str(self.firm_sid), "organisation_id": str(self.org), "workspace_id": str(uuid.uuid4()), "title": "Firm hearing",
            "source": "mic", "language_hint": "en", "status": "recording", "created_at": now, "updated_at": now,
            "matter_id": str(matter_id),
        }]
        self.sent = []

        async def finalize(**kwargs):
            self.sent.append(kwargs)
            return {"ok": True, "workspace_id": "ws-9", "client_id": "c-9", "workspace_url": "https://hakichain.com/workspace?ws=c-9"}
        self.patches = [
            self.client_patch,
            mock.patch.dict(os.environ, {"HAKISCRIBE_PRODUCTION_AUTH": "true"}),
            mock.patch.object(production_sessions, "production_client", return_value=self.db),
            mock.patch("app.services.tenant_context.production_client", return_value=self.db),
            mock.patch.object(hakichain_client, "configured", return_value=True),
            mock.patch.object(hakichain_client, "finalize_transcript", side_effect=finalize),
        ]
        for patch in self.patches:
            patch.start()
        self.user = ProductionUser(id=str(uuid.uuid4()), email="a@firm.test", email_confirmed=True, aal="aal2")
        self.db.tables["haki_matter_memberships"] = [{"matter_id": str(matter_id), "user_id": self.user.id}]
        app = FastAPI()
        app.include_router(production_sessions.router, prefix="/production")
        app.dependency_overrides[require_organisation] = lambda: (self.user, self.org)
        app.dependency_overrides[require_csrf] = lambda: None
        self.firm = TestClient(app).__enter__()

    def tearDown(self):
        self.firm.__exit__(None, None, None)
        for patch in reversed(self.patches):
            patch.stop()
        for key in KEYSTONE_ENV:
            os.environ.pop(key, None)
        super().tearDown()

    def test_firm_recording_is_anchored_and_filed(self):
        parts, hashes = pcm_parts()
        for i, part in enumerate(parts):
            self.firm.put(f"/production/{self.firm_sid}/recording/primary/segments/{i}", content=part,
                          headers={"X-Content-SHA256": hashes[i]})
        r = self.firm.post(f"/production/{self.firm_sid}/recording/primary/complete",
                           json={"container": "pcm_s16le", "sample_rate": 16000, "preset": "court_record", "segment_sha256": hashes})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.firm.post(f"/production/{self.firm_sid}/platform/sync")
        self.assertEqual(r.status_code, 202, r.text)
        status = self.firm.get(f"/production/{self.firm_sid}/platform").json()
        self.assertEqual(status["keystone"]["tracks"]["primary"]["status"], "pending")
        self.assertEqual(status["hakichain"]["state"], "synced")
        self.assertEqual(self.sent[-1]["workspace_id"], "ws-9")
        kinds = {row["record_type"] for row in self.db.tables["haki_session_records"]}
        self.assertIn("platform", kinds)
        self.assertIn("platform_sync_requested", [e["event_type"] for e in self.db.tables["haki_audit_events"]])


class FingerprintTests(unittest.TestCase):
    def test_canonical_transcript_is_stable_and_hides_privileged_words(self):
        segs = [{"start_ms": 1000, "end_ms": 2000, "speaker": "B", "text": "secret advice", "redacted": True},
                {"start_ms": 0, "end_ms": 900, "speaker": "A", "text": "All   rise."}]
        text, digest = anchoring.transcript_fingerprint(segs)
        self.assertNotIn("secret", text)
        self.assertIn("[0-900] A: All rise.", text)
        self.assertEqual(digest, anchoring.transcript_fingerprint(list(reversed(segs)))[1])


if __name__ == "__main__":
    unittest.main()


class CaptureHealthTests(unittest.TestCase):
    def test_reports_problems_plainly(self):
        from app.main import app

        with mock.patch.dict(os.environ, {"HAKISCRIBE_JOIN_SECRET": ""}):
            body = TestClient(app).get("/health/capture").json()
        self.assertIn(body["status"], {"ok", "degraded"})
        self.assertIn("platform_outbox", body["checks"])
        self.assertTrue(any("JOIN_SECRET" in p for p in body["problems"]) or os.environ.get("BACKEND_INTERNAL_SECRET"))
        self.assertIsNotNone(body["checks"]["recordings_volume"]["disk"])
