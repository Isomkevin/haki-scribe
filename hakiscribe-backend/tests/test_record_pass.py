"""Record pass: decode → utterances → ASR → speakers → hearing time → roles.

The diarization test needs the sherpa-onnx models and a multi-speaker clip:
  python -m app.services.diarization --fetch-models
  HAKISCRIBE_TEST_MULTI_SPEAKER_WAV=/path/to/0-four-speakers-zh.wav   (sherpa-onnx test clip)
It is skipped otherwise; everything else runs anywhere with ffmpeg.
"""

from __future__ import annotations

import asyncio
import math
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from app.services import audio_decode, diarization, record_pass
from app.services.transcription import TranscriptionProvider, TranscriptionResult

RATE = 16000


def tone(ms, dbfs, freq=220.0):
    amp = 32767 * (10 ** (dbfs / 20))
    n = RATE * ms // 1000
    return struct.pack(f"<{n}h", *(int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n)))


def write_wav(path: Path, pcm: bytes, rate=RATE):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


class ScriptedProvider(TranscriptionProvider):
    """Returns scripted lines in order; can fail chosen calls."""

    def __init__(self, lines=None, fail=(), fail_ms=None):
        self.lines = list(lines or [])
        self.fail = set(fail)
        self.fail_ms = fail_ms  # (lo, hi): always fail passages of this length
        self.calls = 0

    async def transcribe_chunk(self, audio_bytes, language_hint=None):
        index = self.calls
        self.calls += 1
        with wave.open(__import__("io").BytesIO(audio_bytes)) as w:
            assert w.getframerate() == RATE
            ms = w.getnframes() * 1000 // RATE
        if self.fail_ms and self.fail_ms[0] <= ms <= self.fail_ms[1]:
            return TranscriptionResult(text="", raw={"error": "provider_down"})
        if index in self.fail:
            return TranscriptionResult(text="", raw={"error": "provider_down"})
        text = self.lines[index] if index < len(self.lines) else f"passage {index}"
        return TranscriptionResult(text=text, confidence=0.9)


async def no_progress(step, fraction, detail):
    return None


class HearingTimeTests(unittest.TestCase):
    def test_gaps_are_added_back(self):
        gaps = [{"from_ms": 6000, "to_ms": 9000}, {"from_ms": 20000, "to_ms": 25000}]
        self.assertEqual(record_pass.to_hearing_ms(5000, gaps), 5000)
        self.assertEqual(record_pass.to_hearing_ms(7000, gaps), 10000)  # after the 3 s gap
        # Second gap starts at recording time 17 000 (wall 20 000 minus 3 000 missing).
        self.assertEqual(record_pass.to_hearing_ms(16999, gaps), 19999)
        self.assertEqual(record_pass.to_hearing_ms(17000, gaps), 25000)


class RecordPassTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = mock.patch.dict(os.environ, {"HAKISCRIBE_DIARIZATION_MODELS": str(self.tmp / "no-models")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _three_utterances(self) -> Path:
        pcm = tone(800, -70) + tone(1500, -20) + tone(1200, -70) + tone(2000, -25) + tone(1200, -70) + tone(1000, -45) + tone(800, -70)
        path = self.tmp / "rec.wav"
        write_wav(path, pcm, 16000)
        return path

    def test_without_diarization_models_keeps_text_and_says_why(self):
        provider = ScriptedProvider(["I appear for the applicant.", "Proceed.", "Thank you."])
        segments, meta = asyncio.run(record_pass.run(self._three_utterances(), language_hint="en", room_mode="courtroom", gaps=[], progress=no_progress, provider=provider))
        self.assertEqual([s.text for s in segments], ["I appear for the applicant.", "Proceed.", "Thank you."])
        self.assertTrue(all(s.speaker is None for s in segments))
        self.assertFalse(meta["diarization"]["available"])
        self.assertIn("models missing", meta["diarization"]["reason"])
        self.assertEqual(meta["segmentation"], "vad_utterances")

    def test_failed_passages_stay_visible(self):
        provider = ScriptedProvider(fail_ms=(2900, 3100))  # the 3 s passage fails on every attempt
        segments, meta = asyncio.run(record_pass.run(self._three_utterances(), language_hint=None, room_mode=None, gaps=[], progress=no_progress, provider=provider))
        kinds = [s.kind for s in segments]
        self.assertIn("asr_failed", kinds)
        self.assertIn(record_pass.NOT_TRANSCRIBED, [s.text for s in segments])
        self.assertEqual(meta["asr_failed"], 1)

    def test_mostly_failing_service_is_an_error_not_a_thin_record(self):
        provider = ScriptedProvider(fail=set(range(20)))
        with self.assertRaises(record_pass.RecordPassError):
            asyncio.run(record_pass.run(self._three_utterances(), language_hint=None, room_mode=None, gaps=[], progress=no_progress, provider=provider))

    def test_gaps_become_record_notes_and_shift_times(self):
        gaps = [{"from_ms": 2000, "to_ms": 14000, "reason": "screen locked or app in background"}]
        segments, _ = asyncio.run(record_pass.run(self._three_utterances(), language_hint=None, room_mode=None, gaps=gaps, progress=no_progress, provider=ScriptedProvider()))
        notes = [s for s in segments if s.kind == "gap"]
        self.assertEqual(len(notes), 1)
        self.assertIn("12 s", notes[0].text)
        self.assertEqual(notes[0].speaker, record_pass.RECORD_NOTE_SPEAKER)
        later = [s for s in segments if s.kind == "speech" and s.rec_start_ms > 2000]
        self.assertTrue(all(s.start_ms == s.rec_start_ms + 12000 for s in later))
        self.assertEqual([s.start_ms for s in segments], sorted(s.start_ms for s in segments))

    @unittest.skipUnless(audio_decode.ffmpeg_exe(), "ffmpeg not available")
    def test_imported_phone_file_decodes(self):
        src = self._three_utterances()
        m4a = self.tmp / "Voice Memo.m4a"
        subprocess.run([audio_decode.ffmpeg_exe(), "-v", "error", "-y", "-i", str(src), "-c:a", "aac", "-ar", "44100", str(m4a)], check=True)
        segments, meta = asyncio.run(record_pass.run(m4a, language_hint=None, room_mode=None, gaps=[], progress=no_progress, provider=ScriptedProvider()))
        self.assertEqual(sum(1 for s in segments if s.kind == "speech"), 3)
        self.assertGreater(meta["duration_ms"], 8000)


MULTI = os.environ.get("HAKISCRIBE_TEST_MULTI_SPEAKER_WAV")


@unittest.skipUnless(MULTI and Path(MULTI).is_file() and diarization.status()["available"], "diarization models or test clip missing")
class DiarizedRecordPassTests(unittest.TestCase):
    def test_four_speakers_are_labelled(self):
        progress_steps = []

        async def progress(step, fraction, detail):
            progress_steps.append(step)

        segments, meta = asyncio.run(record_pass.run(Path(MULTI), language_hint=None, room_mode="courtroom", gaps=[], progress=progress, provider=ScriptedProvider()))
        speakers = {s.speaker for s in segments if s.kind == "speech"}
        self.assertEqual(meta["diarization"]["backend"], "sherpa_onnx")
        self.assertEqual(meta["speakers"], 4)
        self.assertTrue(speakers <= {"Speaker 1", "Speaker 2", "Speaker 3", "Speaker 4"})
        self.assertGreaterEqual(len(speakers), 3)
        for step in ("decode", "segment", "transcribe", "speakers", "roles"):
            self.assertIn(step, progress_steps)


if __name__ == "__main__":
    unittest.main()


class NonSpeechTests(unittest.TestCase):
    def test_whisper_noise_annotations_are_not_words(self):
        from app.services.transcription import clean_asr_text

        self.assertEqual(clean_asr_text("(buzzing)"), "")
        self.assertEqual(clean_asr_text("[BLANK_AUDIO"), "")
        self.assertEqual(clean_asr_text("Thank you (laughter) My Lady"), "Thank you My Lady")
        self.assertEqual(clean_asr_text("(birds chirping)"), "")
        self.assertEqual(clean_asr_text("Witness: (inhales) yes"), "Witness: yes")
        self.assertEqual(clean_asr_text("under paragraph (iv) and (ii)"), "under paragraph (iv) and (ii)")
        # Legal text and transcript markers stay.
        self.assertEqual(clean_asr_text("Section 3(1) and (a) apply."), "Section 3(1) and (a) apply.")
        self.assertEqual(clean_asr_text("[inaudible] he said"), "[inaudible] he said")
