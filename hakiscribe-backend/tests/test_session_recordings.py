"""Resumable, hash-verified session recording storage."""

from __future__ import annotations

import os
import struct
import tempfile
import unittest
import uuid
import wave
from unittest import mock

from app.services import session_recordings as rec


class SessionRecordingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"HAKISCRIBE_RECORDINGS_DIR": self.tmp.name})
        self.env.start()
        self.session = uuid.uuid4()
        # Keep tests independent of a local ffmpeg.
        self.which = mock.patch.object(rec.shutil, "which", return_value=None)
        self.which.start()

    def tearDown(self):
        self.which.stop()
        self.env.stop()
        self.tmp.cleanup()

    def _segments(self, count=3, samples=4800):
        return [struct.pack(f"<{samples}h", *([i * 100] * samples)) for i in range(count)]

    def test_pcm_segments_assemble_into_wav_with_chain_hash(self):
        segs = self._segments()
        hashes = [rec.sha256_hex(s) for s in segs]
        for i, s in enumerate(segs):
            rec.save_segment(self.session, "primary", i, s, hashes[i])
        out = rec.complete(self.session, "primary", {"container": "pcm_s16le", "sample_rate": 48000, "segment_sha256": hashes})
        self.assertEqual(out["format"], "pcm_s16le")
        self.assertEqual(out["chain_sha256"], rec.chain_hash(hashes))
        with wave.open(out["path"]) as wav:
            self.assertEqual(wav.getframerate(), 48000)
            self.assertEqual(wav.getnframes(), 3 * 4800)

    def test_hash_mismatch_is_rejected(self):
        with self.assertRaises(rec.RecordingError):
            rec.save_segment(self.session, "primary", 0, b"abcd", "0" * 64)

    def test_resume_lists_received_and_complete_reports_missing(self):
        segs = self._segments()
        hashes = [rec.sha256_hex(s) for s in segs]
        rec.save_segment(self.session, "primary", 0, segs[0], hashes[0])
        rec.save_segment(self.session, "primary", 2, segs[2], hashes[2])
        self.assertEqual(rec.received_segments(self.session, "primary"), [0, 2])
        with self.assertRaisesRegex(rec.RecordingError, "missing segments: \\[1\\]"):
            rec.complete(self.session, "primary", {"container": "pcm_s16le", "sample_rate": 48000, "segment_sha256": hashes})

    def test_duplicate_upload_is_idempotent(self):
        seg = self._segments(1)[0]
        h = rec.sha256_hex(seg)
        rec.save_segment(self.session, "primary", 0, seg, h)
        self.assertTrue(rec.save_segment(self.session, "primary", 0, seg, h)["duplicate"])

    def test_track_names_cannot_escape(self):
        with self.assertRaises(rec.RecordingError):
            rec.save_segment(self.session, "../x", 0, b"ab", rec.sha256_hex(b"ab"))

    def test_webm_blobs_concatenate(self):
        segs = [b"\x1a\x45\xdf\xa3head", b"cluster1", b"cluster2"]
        hashes = [rec.sha256_hex(s) for s in segs]
        for i, s in enumerate(segs):
            rec.save_segment(self.session, "primary", i, s, hashes[i])
        out = rec.complete(self.session, "primary", {"container": "webm", "segment_sha256": hashes})
        with open(out["path"], "rb") as handle:
            self.assertEqual(handle.read(), b"".join(segs))


if __name__ == "__main__":
    unittest.main()


class ImportedRecordingTests(SessionRecordingTests):
    def test_imported_phone_recording_is_kept_byte_for_byte(self):
        data = [b"\x00\x00\x00\x18ftypM4A part1", b"part2", b"part3"]
        hashes = [rec.sha256_hex(s) for s in data]
        for i, s in enumerate(data):
            rec.save_segment(self.session, "primary", i, s, hashes[i])
        out = rec.complete(self.session, "primary", {"container": "mp4", "segment_sha256": hashes})
        self.assertTrue(out["path"].endswith("recording.m4a"))
        with open(out["path"], "rb") as handle:
            self.assertEqual(handle.read(), b"".join(data))
        self.assertEqual(rec.recording_path(self.session, "primary").suffix, ".m4a")

    def test_firm_recordings_live_under_their_firm(self):
        org = uuid.uuid4()
        seg = b"abc"
        rec.save_segment(self.session, "primary", 0, seg, rec.sha256_hex(seg), scope=str(org))
        self.assertEqual(rec.received_segments(self.session, "primary"), [])
        self.assertEqual(rec.received_segments(self.session, "primary", scope=str(org)), [0])


class MirrorRestoreTests(SessionRecordingTests):
    def test_recording_comes_back_from_s3_when_local_copy_is_gone(self):
        seg = b"\x01\x00" * 800
        h = rec.sha256_hex(seg)
        rec.save_segment(self.session, "primary", 0, seg, h)
        out = rec.complete(self.session, "primary", {"container": "pcm_s16le", "sample_rate": 16000, "segment_sha256": [h]})
        original = open(out["path"], "rb").read()
        capture = {"tracks": {"primary": {"stored": {"key": out["key"]}}}}
        import shutil as _sh
        _sh.rmtree(os.path.join(self.tmp.name, "sessions"))  # server restarted, disk wiped

        class FakeS3:
            def download_file(self, bucket, key, dest):
                assert key == out["key"]
                with open(dest, "wb") as handle:
                    handle.write(original)

        with mock.patch.object(rec.object_store, "configured", return_value=True), \
             mock.patch.object(rec.object_store, "_client", return_value=FakeS3()), \
             mock.patch.object(rec.object_store, "bucket", return_value="b"):
            path = rec.available_recording(self.session, "primary", capture)
        self.assertIsNotNone(path)
        self.assertEqual(open(path, "rb").read(), original)

    def test_foreign_key_is_refused(self):
        with mock.patch.object(rec.object_store, "configured", return_value=True):
            with self.assertRaises(rec.RecordingError):
                rec.restore_from_mirror(self.session, "primary", f"sessions/{uuid.uuid4()}/primary/recording.wav")


class CallCaptureManifestTests(unittest.TestCase):
    def test_consent_and_source_are_kept_with_the_track(self):
        from app.services.session_recordings import merge_capture

        manifest = {"container": "webm", "preset": "standard", "room_mode": "virtual", "position": "call",
                    "segment_sha256": ["a"], "consent": {"confirmed": True, "basis": "told_everyone", "at": 1},
                    "source": {"kind": "call_audio", "surface": "browser", "label": "Microsoft Teams"}}
        capture = merge_capture(None, "call", manifest, {"segments": 1, "path": "/secret"})
        track = capture["tracks"]["call"]
        self.assertEqual(track["consent"]["basis"], "told_everyone")
        self.assertEqual(track["source"]["kind"], "call_audio")
        self.assertNotIn("path", track["stored"])
