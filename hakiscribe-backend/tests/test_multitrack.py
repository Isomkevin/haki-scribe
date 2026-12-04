"""Several mics, one record: gaps, alignment, mixing, and who sits where."""

from __future__ import annotations

import asyncio
import os
import random
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from app.services import audio_decode, diarization, multitrack, record_pass
from tests.test_record_pass import ScriptedProvider, no_progress

RATE = 16000
MULTI = os.environ.get("HAKISCRIBE_TEST_MULTI_SPEAKER_WAV")


def write_raw(path: Path, samples: list[int]) -> Path:
    path.write_bytes(struct.pack(f"<{len(samples)}h", *samples))
    return path


def noise(n, amp, seed):
    rnd = random.Random(seed)
    return [int(rnd.gauss(0, amp)) for _ in range(n)]


class TimelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_expand_gaps_inserts_silence_where_the_phone_was_interrupted(self):
        pcm = write_raw(self.tmp / "a.s16", [1000] * RATE * 4)  # 4 s recorded
        wall = multitrack.expand_gaps(pcm, [{"from_ms": 1000, "to_ms": 3000}])
        self.assertEqual(audio_decode.pcm_duration_ms(wall), 6000)
        data = wall.read_bytes()
        sample = lambda ms: struct.unpack_from("<h", data, (ms * RATE // 1000) * 2)[0]  # noqa: E731
        self.assertEqual((sample(500), sample(2000), sample(4000)), (1000, 0, 1000))

    def test_wall_to_rec(self):
        gaps = [{"from_ms": 1000, "to_ms": 3000}]
        self.assertEqual(multitrack.wall_to_rec(500, gaps), 500)
        self.assertIsNone(multitrack.wall_to_rec(2000, gaps))
        self.assertEqual(multitrack.wall_to_rec(4000, gaps), 2000)

    def test_alignment_finds_the_true_offset_from_audio(self):
        # A shared "room" sound: bursts of noise with silences, heard by both mics.
        room = []
        rnd = random.Random(7)
        for _ in range(40):
            room += noise(int(RATE * rnd.uniform(0.3, 1.2)), 3000, rnd.random())
            room += [0] * int(RATE * rnd.uniform(0.2, 0.8))
        offset_ms = 1234
        ref = write_raw(self.tmp / "ref.s16", room)
        start = offset_ms * RATE // 1000
        other_samples = [int(x * 0.4) + n for x, n in zip(room[start:], noise(len(room) - start, 200, 3))]
        other = write_raw(self.tmp / "other.s16", other_samples)
        # Server clocks were 400 ms off; the audio fixes it.
        found, confidence = multitrack.align_offset(ref, other, coarse_ms=offset_ms - 400)
        self.assertLess(abs(found - offset_ms), 25)
        self.assertGreater(confidence, 0.5)

    def test_dominant_positions_need_a_clear_and_consistent_winner(self):
        rows = {
            "Speaker 1": [[-40, -20], [-42, -21], [-39, -25]],  # loud on the witness mic
            "Speaker 2": [[-20, -40], [-22, -38]],  # loud on the primary phone (no position)
            "Speaker 3": [[-30, -29], [-31, -30]],  # no clear winner
        }
        out = multitrack.dominant_positions(rows, [None, "witness"])
        self.assertEqual(out["Speaker 1"]["position"], "witness")
        self.assertNotIn("Speaker 2", out)
        self.assertNotIn("Speaker 3", out)


@unittest.skipUnless(MULTI and Path(MULTI).is_file() and diarization.status()["available"], "diarization models or test clip missing")
class TwoMicRecordPassTests(unittest.TestCase):
    """The main phone is far from everyone; a witness-box phone hears speaker 4 up close."""

    def test_witness_mic_is_aligned_used_and_explains_the_role(self):
        import numpy as np

        tmp = Path(tempfile.mkdtemp())
        with wave.open(MULTI) as w:
            clean = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32)
        pcm = tmp / "clean.s16"
        pcm.write_bytes(clean.astype("<i2").tobytes())
        turns, _ = diarization.diarize(pcm)
        # Which diarized speaker talks at 30 s: the "witness" for this test.
        witness = next(t.speaker for t in turns if t.start_ms <= 30500 <= t.end_ms)
        gain = np.full(len(clean), 0.06, dtype=np.float32)
        for t in turns:
            if t.speaker == witness:
                gain[t.start_ms * 16 : t.end_ms * 16] = 1.0
        rng = np.random.default_rng(1)
        primary = clean * 0.25 + rng.normal(0, 150, len(clean))
        offset = 1234
        witness_mic = (clean * gain)[offset * 16 :]
        # The witness phone lost 3 s at 40-43 s (its own clock): drop those samples.
        cut0, cut1 = (40000 - offset) * 16, (43000 - offset) * 16
        witness_mic = np.concatenate([witness_mic[:cut0], witness_mic[cut1:]]) + rng.normal(0, 60, len(witness_mic) - (cut1 - cut0))

        def wav(path, data):
            with wave.open(str(path), "wb") as out:
                out.setnchannels(1), out.setsampwidth(2), out.setframerate(16000)
                out.writeframes(np.clip(data, -32768, 32767).astype("<i2").tobytes())
            return path

        primary_path = wav(tmp / "primary.wav", primary)
        witness_path = wav(tmp / "witness.wav", witness_mic)
        extra = [{"track": "witness", "position": "witness", "path": str(witness_path),
                  "gaps": [{"from_ms": 40000 - offset, "to_ms": 43000 - offset, "reason": "call"}],
                  "started_at_server_ms": 1_000_000 + offset - 300}]  # clocks 300 ms off
        segments, meta = asyncio.run(record_pass.run(
            primary_path, language_hint=None, room_mode="courtroom", gaps=[], progress=no_progress,
            provider=ScriptedProvider(), extra_tracks=extra, primary_started_at_server_ms=1_000_000,
        ))
        align = meta["alignment"]["witness"]
        self.assertLess(abs(align["offset_ms"] - offset), 40, align)
        # The witness's passages were transcribed from the witness mic.
        best = [s.extra.get("best_track") for s in segments if s.kind == "speech" and s.start_ms > 27000 and s.end_ms < 38000]
        self.assertTrue(best and best.count("witness") >= len(best) - 1, best)
        # And the witness mic explains the role suggestion.
        positioned = {k: v["position"] for k, v in meta["speaker_positions"].items()}
        self.assertIn("witness", positioned.values(), meta["speaker_positions"])
        speaker = next(k for k, v in positioned.items() if v == "witness")
        suggestion = meta["role_suggestions"][speaker]
        self.assertEqual(suggestion["role"], "witness")
        self.assertIn("Loudest on the Witness box mic", suggestion["evidence"][0]["text"])


if __name__ == "__main__":
    unittest.main()
