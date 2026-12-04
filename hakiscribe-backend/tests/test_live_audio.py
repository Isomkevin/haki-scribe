"""Capture protocol v2: frame parsing, adaptive VAD segmentation, timestamps."""

from __future__ import annotations

import io
import math
import struct
import unittest
import wave

from app.services import live_audio
from app.services.live_audio import SAMPLE_RATE, Segmenter, pack_frame, parse_frame


def tone(ms: int, dbfs: float, freq: float = 220.0) -> bytes:
    amp = 32767 * (10 ** (dbfs / 20))
    n = SAMPLE_RATE * ms // 1000
    return struct.pack(f"<{n}h", *(int(amp * math.sin(2 * math.pi * freq * i / SAMPLE_RATE)) for i in range(n)))


def noise_floor(ms: int, dbfs: float = -70.0) -> bytes:
    # Low hiss approximated by a high-frequency tone at the given level.
    return tone(ms, dbfs, freq=3900.0)


def feed(segmenter: Segmenter, pcm: bytes, start_sample: int, frame_ms: int = 100, seq: int = 0):
    out = []
    step = SAMPLE_RATE * frame_ms // 1000 * 2
    sample = start_sample
    for offset in range(0, len(pcm), step):
        chunk = pcm[offset : offset + step]
        out.extend(segmenter.push(parse_frame(pack_frame(seq, sample, chunk))))
        sample += len(chunk) // 2
        seq += 1
    return out, sample, seq


class FrameTests(unittest.TestCase):
    def test_round_trip(self):
        frame = parse_frame(pack_frame(7, 48000, b"\x01\x00\x02\x00", after_gap=True))
        self.assertEqual((frame.seq, frame.start_sample, frame.after_gap), (7, 48000, True))
        self.assertEqual(frame.pcm, b"\x01\x00\x02\x00")

    def test_rejects_bad_magic_and_odd_payload(self):
        with self.assertRaises(live_audio.ProtocolError):
            parse_frame(b"XX" + b"\x02\x00" + b"\x00" * 8)
        with self.assertRaises(live_audio.ProtocolError):
            parse_frame(pack_frame(0, 0, b"\x01"))

    def test_hello_requires_16k_mono_pcm(self):
        ok = live_audio.validate_hello(
            {"type": "hello", "protocol": 2, "encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1}
        )
        self.assertEqual(ok["position"], "primary")
        with self.assertRaises(live_audio.ProtocolError):
            live_audio.validate_hello({"type": "hello", "protocol": 2, "encoding": "pcm_s16le", "sample_rate": 48000})


class SegmenterTests(unittest.TestCase):
    def test_cuts_at_pause_with_real_timestamps(self):
        seg = Segmenter()
        audio = noise_floor(1000) + tone(1500, -20) + noise_floor(1200) + tone(800, -20) + noise_floor(1000)
        out, _, _ = feed(seg, audio, 0)
        out += seg.flush()
        self.assertEqual(len(out), 2)
        first, second = out
        # Speech starts at 1000 ms; pre-roll may pull the start back by <= 300 ms.
        self.assertTrue(700 <= first.start_ms <= 1000, first.start_ms)
        self.assertTrue(2500 <= first.end_ms <= 3300, first.end_ms)
        self.assertTrue(3400 <= second.start_ms <= 3700, second.start_ms)

    def test_far_quiet_speaker_is_kept(self):
        # A witness several metres away: about -48 dBFS over a -70 dBFS room.
        seg = Segmenter()
        out, _, _ = feed(seg, noise_floor(1500) + tone(1200, -48) + noise_floor(1000), 0)
        out += seg.flush()
        self.assertEqual(len(out), 1)

    def test_silence_never_reaches_asr(self):
        seg = Segmenter()
        out, _, _ = feed(seg, noise_floor(5000), 0)
        self.assertEqual(out + seg.flush(), [])

    def test_long_monologue_is_split_at_max_length(self):
        seg = Segmenter()
        out, _, _ = feed(seg, tone(40000, -20), 0)
        out += seg.flush()
        self.assertGreaterEqual(len(out), 3)
        self.assertTrue(all(s.end_ms - s.start_ms <= 15000 for s in out))

    def test_gap_in_stream_does_not_join_speech(self):
        seg = Segmenter()
        out, _, seq = feed(seg, noise_floor(500) + tone(1000, -20), 0)
        # 10 s of audio never arrived (network drop): next frame starts later.
        resume = (1500 + 10000) * SAMPLE_RATE // 1000
        more, _, _ = feed(seg, tone(1000, -20) + noise_floor(1000), resume, seq=seq)
        out += more + seg.flush()
        self.assertEqual(len(out), 2)
        self.assertLess(out[0].end_ms, 1600)
        self.assertGreaterEqual(out[1].start_ms, 11200)

    def test_resent_frames_are_deduplicated(self):
        seg = Segmenter()
        pcm = noise_floor(500) + tone(1000, -20) + noise_floor(1000)
        out, end, _ = feed(seg, pcm, 0)
        # Client reconnects and resends the last 500 ms.
        again, _, _ = feed(seg, pcm[-SAMPLE_RATE:], end - SAMPLE_RATE // 2)
        out += again + seg.flush()
        self.assertEqual(len(out), 1)

    def test_segment_wav_is_decodable(self):
        seg = Segmenter()
        out, _, _ = feed(seg, noise_floor(500) + tone(1000, -20) + noise_floor(1000), 0)
        out += seg.flush()
        with wave.open(io.BytesIO(out[0].wav())) as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()), (16000, 1, 2))
            self.assertGreater(wav.getnframes(), SAMPLE_RATE // 2)


if __name__ == "__main__":
    unittest.main()
