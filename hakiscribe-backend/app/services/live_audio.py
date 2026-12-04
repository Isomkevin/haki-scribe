"""Live capture protocol v2: PCM frames in, speech segments out.

Why this exists
---------------
Protocol v1 sent MediaRecorder timeslice blobs (WebM/MP4 fragments). Only the
first blob of a recording carries the container header, so every later 3 s
chunk sent to Whisper on its own was an undecodable fragment, cut mid-word,
and stamped with an assumed 3000 ms. See docs/engineering/hakiscribe-audio-capture.

Protocol v2
-----------
1. Client sends one JSON text message first::

       {"type": "hello", "protocol": 2, "encoding": "pcm_s16le",
        "sample_rate": 16000, "channels": 1,
        "device": {"position": "primary", "label": "iPhone mic", "preset": "court_record"}}

2. Then binary frames: a 12-byte little-endian header followed by mono PCM16::

       bytes 0-1  magic b"HS"
       byte  2    version (2)
       byte  3    flags (bit 0 = first frame after a gap)
       bytes 4-7  uint32 sequence number
       bytes 8-11 uint32 index of the first sample in this frame (at sample_rate)

3. Optional JSON text messages: {"type": "gap", "from_ms", "to_ms", "reason"}.

Server cuts speech at pauses with an adaptive energy VAD whose floor follows
the room, so a quiet witness several metres away still counts as speech, and
pure silence never reaches (or is billed by) the ASR provider. Timestamps come
from sample positions, never from an assumed chunk length.
"""

from __future__ import annotations

import io
import math
import struct
import sys
import wave
from array import array
from dataclasses import dataclass, field
from typing import Optional

MAGIC = b"HS"
HEADER = struct.Struct("<2sBBII")
HEADER_SIZE = HEADER.size  # 12
FLAG_AFTER_GAP = 0x01

SAMPLE_RATE = 16000
WINDOW_MS = 20
WINDOW_SAMPLES = SAMPLE_RATE * WINDOW_MS // 1000  # 320


class ProtocolError(ValueError):
    pass


@dataclass
class Frame:
    seq: int
    start_sample: int
    after_gap: bool
    pcm: bytes  # int16 little-endian mono


def parse_frame(data: bytes) -> Frame:
    if len(data) < HEADER_SIZE:
        raise ProtocolError("frame shorter than header")
    magic, version, flags, seq, start = HEADER.unpack_from(data, 0)
    if magic != MAGIC:
        raise ProtocolError("bad frame magic")
    if version != 2:
        raise ProtocolError(f"unsupported frame version {version}")
    pcm = data[HEADER_SIZE:]
    if len(pcm) % 2:
        raise ProtocolError("PCM payload must be whole int16 samples")
    return Frame(seq=seq, start_sample=start, after_gap=bool(flags & FLAG_AFTER_GAP), pcm=pcm)


def pack_frame(seq: int, start_sample: int, pcm: bytes, after_gap: bool = False) -> bytes:
    """Test/helper counterpart of the client's packer."""
    return HEADER.pack(MAGIC, 2, FLAG_AFTER_GAP if after_gap else 0, seq, start_sample) + pcm


def validate_hello(message: dict) -> dict:
    if message.get("type") != "hello" or int(message.get("protocol", 0)) != 2:
        raise ProtocolError("expected a protocol 2 hello")
    if message.get("encoding") != "pcm_s16le":
        raise ProtocolError("only pcm_s16le is supported")
    if int(message.get("sample_rate", 0)) != SAMPLE_RATE:
        raise ProtocolError(f"live stream must be {SAMPLE_RATE} Hz")
    if int(message.get("channels", 1)) != 1:
        raise ProtocolError("live stream must be mono")
    device = message.get("device") if isinstance(message.get("device"), dict) else {}
    return {
        "position": str(device.get("position") or "primary")[:40],
        "label": str(device.get("label") or "")[:120],
        "preset": str(device.get("preset") or "")[:40],
    }


def _samples(pcm: bytes) -> array:
    values = array("h")
    values.frombytes(pcm)
    if sys.byteorder != "little":
        values.byteswap()
    return values


def rms_dbfs(samples) -> float:
    if not len(samples):
        return -120.0
    total = 0
    for s in samples:
        total += s * s
    rms = math.sqrt(total / len(samples))
    return 20 * math.log10(rms / 32768) if rms > 0 else -120.0


def wav_bytes(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        out.writeframes(pcm)
    return buffer.getvalue()


@dataclass
class SpeechSegment:
    start_ms: int
    end_ms: int
    pcm: bytes
    peak_dbfs: float

    def wav(self) -> bytes:
        return wav_bytes(self.pcm)


@dataclass
class SegmenterConfig:
    # Absolute floor: anything quieter is silence even in a silent room.
    # Low on purpose: far-field speech in a courtroom sits around -50 dBFS.
    min_speech_dbfs: float = -55.0
    # Speech must stand this far above the room's running noise floor.
    margin_db: float = 8.0
    end_silence_ms: int = 700
    min_speech_ms: int = 400
    max_segment_ms: int = 15000
    pre_roll_ms: int = 300


@dataclass
class Segmenter:
    """Adaptive-energy VAD that turns a continuous PCM stream into utterances."""

    config: SegmenterConfig = field(default_factory=SegmenterConfig)
    noise_floor_dbfs: float = -60.0
    _cursor: int = 0  # next expected sample index
    _pending: array = field(default_factory=lambda: array("h"))  # samples not yet windowed
    _pre_roll: list = field(default_factory=list)  # recent silent windows
    _speech: list = field(default_factory=list)  # windows in the current utterance
    _speech_start: Optional[int] = None
    _voiced_ms: int = 0
    _silence_run_ms: int = 0
    _peak: float = -120.0

    def threshold(self) -> float:
        return max(self.config.min_speech_dbfs, self.noise_floor_dbfs + self.config.margin_db)

    def push(self, frame: Frame) -> list[SpeechSegment]:
        """Feed one frame; returns any utterances it completed."""
        out: list[SpeechSegment] = []
        if frame.start_sample < self._cursor:
            # Duplicate/resent frame (reconnect) — drop the overlap.
            skip = self._cursor - frame.start_sample
            samples = _samples(frame.pcm)[skip:]
            if not len(samples):
                return out
        else:
            samples = _samples(frame.pcm)
            if frame.start_sample > self._cursor or frame.after_gap:
                # Audio missing between frames: never join speech across a hole.
                out.extend(self.flush())
                self._pending = array("h")
                self._pre_roll = []
                self._cursor = frame.start_sample
        self._pending.extend(samples)
        while len(self._pending) >= WINDOW_SAMPLES:
            window = self._pending[:WINDOW_SAMPLES]
            del self._pending[:WINDOW_SAMPLES]
            start = self._cursor
            self._cursor += WINDOW_SAMPLES
            seg = self._window(start, window)
            if seg is not None:
                out.append(seg)
        return out

    def _window(self, start: int, window: array) -> Optional[SpeechSegment]:
        level = rms_dbfs(window)
        voiced = level >= self.threshold()
        if not voiced:
            # Slow-follow the room noise (rise slowly, fall fast).
            rate = 0.02 if level > self.noise_floor_dbfs else 0.2
            self.noise_floor_dbfs += (level - self.noise_floor_dbfs) * rate
        cfg = self.config
        if self._speech_start is None:
            if voiced:
                self._speech_start = self._pre_roll[0][0] if self._pre_roll else start
                self._speech = list(self._pre_roll) + [(start, window)]
                self._pre_roll = []
                self._voiced_ms = WINDOW_MS
                self._silence_run_ms = 0
                self._peak = level
            else:
                self._pre_roll.append((start, window))
                max_pre = cfg.pre_roll_ms // WINDOW_MS
                if len(self._pre_roll) > max_pre:
                    self._pre_roll.pop(0)
            return None

        self._speech.append((start, window))
        self._peak = max(self._peak, level)
        if voiced:
            self._voiced_ms += WINDOW_MS
            self._silence_run_ms = 0
        else:
            self._silence_run_ms += WINDOW_MS
        length_ms = len(self._speech) * WINDOW_MS
        if self._silence_run_ms >= cfg.end_silence_ms or length_ms >= cfg.max_segment_ms:
            return self._emit()
        return None

    def _emit(self) -> Optional[SpeechSegment]:
        windows = self._speech
        voiced_ms = self._voiced_ms
        peak = self._peak
        self._speech = []
        self._speech_start = None
        self._voiced_ms = 0
        self._silence_run_ms = 0
        self._peak = -120.0
        if not windows or voiced_ms < self.config.min_speech_ms:
            return None
        pcm = array("h")
        for _, w in windows:
            pcm.extend(w)
        if sys.byteorder != "little":
            pcm.byteswap()
        first = windows[0][0]
        last_end = windows[-1][0] + WINDOW_SAMPLES
        return SpeechSegment(
            start_ms=first * 1000 // SAMPLE_RATE,
            end_ms=last_end * 1000 // SAMPLE_RATE,
            pcm=pcm.tobytes(),
            peak_dbfs=round(peak, 1),
        )

    def flush(self) -> list[SpeechSegment]:
        """End of stream (or a gap): emit whatever utterance is open."""
        if self._speech_start is None:
            return []
        seg = self._emit()
        return [seg] if seg else []
