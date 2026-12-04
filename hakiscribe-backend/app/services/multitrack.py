"""Several microphones, one record.

Every phone in the room records its own track on its own clock, with its own gaps
(a locked screen, a call). This module puts them on one timeline and uses them:

  expand_gaps     a track on the wall clock: silence inserted where it had gaps
  wall_to_rec     wall time → position in the kept recording (for playback)
  align_offset    coarse offset from server clocks, refined by cross-correlating
                  the audio envelopes (every mic hears the same room)
  place           a track shifted onto the primary's wall timeline
  mix             RMS-normalised mix (each mic contributes equally) for diarization
  levels          speech level of each track over a span: the loudest mic is both the
                  best audio to transcribe and evidence of where the speaker sits

All file work is block-wise on raw 16 kHz int16 PCM, so three-hour tracks never sit
in memory whole.
"""

from __future__ import annotations

import math
import tempfile
from pathlib import Path
from typing import Any, Optional

from app.services import audio_decode

RATE = audio_decode.TARGET_RATE
BLOCK = RATE * 30  # samples per block for streaming work


def _gaps(gaps: Optional[list[dict[str, Any]]]) -> list[tuple[int, int]]:
    out = []
    for gap in gaps or []:
        start, end = int(gap["from_ms"]), int(gap["to_ms"])
        if end > start:
            out.append((start, end))
    return sorted(out)


def wall_to_rec(wall_ms: int, gaps: Optional[list[dict[str, Any]]]) -> Optional[int]:
    """Position in the kept recording for a wall-clock time; None inside a gap."""
    missing = 0
    for start, end in _gaps(gaps):
        if wall_ms < start:
            break
        if wall_ms < end:
            return None
        missing += end - start
    return wall_ms - missing


def expand_gaps(pcm: Path, gaps: Optional[list[dict[str, Any]]], workdir: Optional[Path] = None) -> Path:
    """Copy of the track on the wall clock (gaps filled with silence). Same file if no gaps."""
    spans = _gaps(gaps)
    if not spans:
        return pcm
    out = Path(tempfile.mkdtemp(prefix="hs-wall-", dir=str(workdir) if workdir else None)) / "wall.s16"
    with pcm.open("rb") as src, out.open("wb") as dst:
        rec_pos = 0  # samples copied so far
        missing = 0
        for start, end in spans:
            rec_at_gap = (start - missing) * RATE // 1000
            _copy(src, dst, rec_at_gap - rec_pos)
            rec_pos = max(rec_pos, rec_at_gap)
            _zeros(dst, (end - start) * RATE // 1000)
            missing += end - start
        while chunk := src.read(BLOCK * 2):
            dst.write(chunk)
    return out


def _copy(src, dst, samples: int) -> None:
    while samples > 0:
        chunk = src.read(min(samples, BLOCK) * 2)
        if not chunk:
            return
        dst.write(chunk)
        samples -= len(chunk) // 2


def _zeros(dst, samples: int) -> None:
    while samples > 0:
        n = min(samples, BLOCK)
        dst.write(b"\x00\x00" * n)
        samples -= n


def _envelope(pcm: Path, start_ms: int, length_ms: int, hop: int = 160):
    """Mean-absolute envelope at 100 Hz (10 ms hops), z-normalised."""
    import numpy as np

    raw = audio_decode.read_pcm(pcm, max(0, start_ms), max(0, start_ms) + length_ms)
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    n = len(x) // hop
    if n < 10:
        return np.zeros(0, dtype=np.float32)
    env = np.abs(x[: n * hop]).reshape(n, hop).mean(axis=1)
    env = np.log1p(env)
    std = float(env.std()) or 1.0
    return (env - env.mean()) / std


def align_offset(
    reference: Path, other: Path, coarse_ms: int, *, search_ms: int = 3000, window_ms: int = 60_000
) -> tuple[int, float]:
    """Refine where `other` starts on the reference timeline (ms), with a confidence 0..1.

    `coarse_ms` comes from server clock times; the audio is then cross-correlated over
    ±search_ms. Low confidence (rooms with little shared sound) keeps the coarse value.
    """
    import numpy as np

    ref_len = audio_decode.pcm_duration_ms(reference)
    other_len = audio_decode.pcm_duration_ms(other)
    # A stretch of the other track that should overlap the reference, away from the edges.
    # Start far enough in that the reference search window never begins before 0.
    other_start = max(max(0, -coarse_ms) + 2000, search_ms - coarse_ms)
    length = min(window_ms, other_len - other_start - 1000, ref_len - (coarse_ms + other_start) - search_ms)
    if length < 5000:
        return coarse_ms, 0.0
    b = _envelope(other, other_start, length)
    a = _envelope(reference, coarse_ms + other_start - search_ms, length + 2 * search_ms)
    if not len(a) or not len(b):
        return coarse_ms, 0.0
    size = 1 << int(math.ceil(math.log2(len(a) + len(b))))
    corr = np.fft.irfft(np.fft.rfft(a, size) * np.conj(np.fft.rfft(b, size)), size)[: len(a) - len(b) + 1]
    best = int(np.argmax(corr))
    confidence = float(corr[best] / len(b))
    if confidence < 0.3:
        return coarse_ms, max(0.0, confidence)
    refined = coarse_ms - search_ms + best * 10
    return refined, min(1.0, confidence)


def place(other: Path, offset_ms: int, total_ms: int, workdir: Optional[Path] = None) -> Path:
    """`other` on the reference timeline: starts at offset_ms, padded/trimmed to total_ms."""
    out = Path(tempfile.mkdtemp(prefix="hs-place-", dir=str(workdir) if workdir else None)) / "placed.s16"
    total = total_ms * RATE // 1000
    written = 0
    with out.open("wb") as dst, other.open("rb") as src:
        if offset_ms >= 0:
            lead = min(total, offset_ms * RATE // 1000)
            _zeros(dst, lead)
            written = lead
        else:
            src.seek((-offset_ms * RATE // 1000) * 2)
        while written < total:
            chunk = src.read(min(BLOCK, total - written) * 2)
            if not chunk:
                break
            dst.write(chunk)
            written += len(chunk) // 2
        _zeros(dst, total - written)
    return out


def _speech_rms(pcm: Path) -> float:
    """Typical level of the loud (speech) part of a track: 90th percentile of 100 ms RMS."""
    import numpy as np

    levels = []
    with pcm.open("rb") as src:
        while chunk := src.read(BLOCK * 2):
            x = np.frombuffer(chunk[: len(chunk) // 2 * 2], dtype="<i2").astype(np.float32)
            n = len(x) // 1600
            if n:
                levels.extend(np.sqrt((x[: n * 1600].reshape(n, 1600) ** 2).mean(axis=1)).tolist())
    if not levels:
        return 1.0
    return float(np.percentile(levels, 90)) or 1.0


def mix(tracks: list[Path], workdir: Optional[Path] = None) -> Path:
    """Equal-loudness mix of aligned tracks (same length) for VAD and diarization."""
    import numpy as np

    if len(tracks) == 1:
        return tracks[0]
    target = 3000.0
    gains = [min(8.0, target / _speech_rms(t)) for t in tracks]
    out = Path(tempfile.mkdtemp(prefix="hs-mix-", dir=str(workdir) if workdir else None)) / "mix.s16"
    handles = [t.open("rb") for t in tracks]
    try:
        with out.open("wb") as dst:
            while True:
                chunks = [h.read(BLOCK * 2) for h in handles]
                longest = max(len(c) for c in chunks) // 2
                if not longest:
                    break
                acc = np.zeros(longest, dtype=np.float32)
                for chunk, gain in zip(chunks, gains):
                    x = np.frombuffer(chunk[: len(chunk) // 2 * 2], dtype="<i2").astype(np.float32)
                    acc[: len(x)] += x * gain
                acc /= math.sqrt(len(tracks))
                dst.write(np.clip(acc, -32768, 32767).astype("<i2").tobytes())
    finally:
        for h in handles:
            h.close()
    return out


def levels(tracks: list[Path], start_ms: int, end_ms: int) -> list[float]:
    """RMS level (dBFS) of each aligned track over [start_ms, end_ms)."""
    import numpy as np

    out = []
    for track in tracks:
        x = np.frombuffer(audio_decode.read_pcm(track, start_ms, end_ms), dtype="<i2").astype(np.float32)
        rms = float(np.sqrt((x**2).mean())) if len(x) else 0.0
        out.append(20 * math.log10(rms / 32768) if rms > 0 else -120.0)
    return out


def dominant_positions(
    speaker_levels: dict[str, list[list[float]]], positions: list[Optional[str]], *, margin_db: float = 4.0
) -> dict[str, dict[str, Any]]:
    """Per speaker: the room-mic position that is consistently loudest for them.

    `speaker_levels[speaker]` holds, per passage, the level of each track; `positions`
    names each track (None for the primary phone, which has no fixed position).
    """
    out: dict[str, dict[str, Any]] = {}
    for speaker, rows in speaker_levels.items():
        if not rows:
            continue
        # Near-silent passages (pauses attributed to a speaker) say nothing about where they sit.
        loudest = max(max(row) for row in rows)
        rows = [row for row in rows if max(row) >= loudest - 12]
        wins: dict[int, int] = {}
        margins: dict[int, list[float]] = {}
        for row in rows:
            order = sorted(range(len(row)), key=lambda i: row[i], reverse=True)
            top = order[0]
            second = row[order[1]] if len(order) > 1 else -120.0
            wins[top] = wins.get(top, 0) + 1
            margins.setdefault(top, []).append(row[top] - second)
        best = max(wins, key=lambda i: wins[i])
        share = wins[best] / len(rows)
        margin = sum(margins[best]) / len(margins[best])
        if positions[best] and share >= 0.6 and margin >= margin_db:
            out[speaker] = {"position": positions[best], "share": round(share, 2), "margin_db": round(margin, 1)}
    return out
