"""Decode any kept recording (WAV, FLAC, WebM/Opus, M4A, MP3, 3GP…) to 16 kHz mono PCM.

The record pass works on raw 16 kHz int16 little-endian PCM in a temp file, read in
blocks, so a three-hour hearing never sits in memory. ffmpeg comes from PATH or,
on hosts without it (Render's native Python runtime), from the `imageio-ffmpeg`
wheel, which ships a static binary.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Iterator, Optional

TARGET_RATE = 16000


class DecodeError(RuntimeError):
    pass


def ffmpeg_exe() -> Optional[str]:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001 — optional dependency
        return None


def _wav_is_target(path: Path) -> bool:
    try:
        with wave.open(str(path)) as wav:
            return wav.getframerate() == TARGET_RATE and wav.getnchannels() == 1 and wav.getsampwidth() == 2
    except (wave.Error, EOFError):
        return False


def decode_to_pcm16k(source: Path, *, workdir: Optional[Path] = None, timeout_s: int = 3600) -> Path:
    """Write <tmp>/audio.s16 (raw PCM, 16 kHz mono) and return its path."""
    folder = Path(tempfile.mkdtemp(prefix="hs-pass-", dir=str(workdir) if workdir else None))
    out = folder / "audio.s16"
    if source.suffix.lower() == ".wav" and _wav_is_target(source):
        with wave.open(str(source)) as wav, out.open("wb") as handle:
            while True:
                frames = wav.readframes(TARGET_RATE * 30)
                if not frames:
                    break
                handle.write(frames)
        return out
    exe = ffmpeg_exe()
    if not exe:
        raise DecodeError("ffmpeg is not available to decode this recording (install ffmpeg or imageio-ffmpeg)")
    proc = subprocess.run(
        [exe, "-nostdin", "-v", "error", "-y", "-i", str(source), "-vn", "-ac", "1", "-ar", str(TARGET_RATE),
         "-f", "s16le", "-acodec", "pcm_s16le", str(out)],
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    if proc.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        raise DecodeError(f"could not decode the recording: {(proc.stderr or '').strip()[:300] or 'no audio'}")
    return out


def pcm_duration_ms(pcm: Path) -> int:
    return pcm.stat().st_size // 2 * 1000 // TARGET_RATE


def iter_pcm_blocks(pcm: Path, block_samples: int = TARGET_RATE // 10) -> Iterator[tuple[int, bytes]]:
    """Yield (start_sample, bytes) blocks from a raw PCM file."""
    sample = 0
    with pcm.open("rb") as handle:
        while True:
            data = handle.read(block_samples * 2)
            if not data:
                return
            if len(data) % 2:
                data = data[:-1]
            yield sample, data
            sample += len(data) // 2


def read_pcm(pcm: Path, start_ms: int, end_ms: int) -> bytes:
    start = max(0, start_ms) * TARGET_RATE // 1000
    end = max(start, end_ms * TARGET_RATE // 1000)
    with pcm.open("rb") as handle:
        handle.seek(start * 2)
        return handle.read((end - start) * 2)


def cleanup(pcm: Path) -> None:
    shutil.rmtree(pcm.parent, ignore_errors=True)


MAX_CLIP_MS = 15_000


def clip_wav(source: Path, start_ms: int, end_ms: int) -> bytes:
    """A short 16 kHz mono WAV of [start_ms, end_ms) of a kept recording (playback samples)."""
    import io

    start_ms = max(0, int(start_ms))
    end_ms = max(start_ms + 200, min(int(end_ms), start_ms + MAX_CLIP_MS))
    if source.suffix.lower() == ".wav":
        with wave.open(str(source)) as wav:
            rate, channels, width = wav.getframerate(), wav.getnchannels(), wav.getsampwidth()
            wav.setpos(min(wav.getnframes(), start_ms * rate // 1000))
            frames = wav.readframes((end_ms - start_ms) * rate // 1000)
        out = io.BytesIO()
        with wave.open(out, "wb") as clip:
            clip.setnchannels(channels)
            clip.setsampwidth(width)
            clip.setframerate(rate)
            clip.writeframes(frames)
        return out.getvalue()
    exe = ffmpeg_exe()
    if not exe:
        raise DecodeError("ffmpeg is not available to cut a clip from this recording")
    proc = subprocess.run(
        [exe, "-nostdin", "-v", "error", "-ss", f"{start_ms / 1000:.3f}", "-t", f"{(end_ms - start_ms) / 1000:.3f}",
         "-i", str(source), "-vn", "-ac", "1", "-ar", str(TARGET_RATE), "-f", "wav", "pipe:1"],
        capture_output=True,
        timeout=60,
    )
    if proc.returncode != 0 or len(proc.stdout) <= 44:
        raise DecodeError("could not cut a clip from this recording")
    return proc.stdout
