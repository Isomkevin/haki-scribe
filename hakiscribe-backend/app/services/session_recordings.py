"""Durable, resumable storage for live-session recordings (mic / room mics).

The device keeps the authoritative recording in segments while it records
(survives a crash, a phone call or a dropped network) and uploads each segment
here with its SHA-256. `complete()` checks every hash, assembles the file on
the local volume, and mirrors it to S3 when configured (ADR-008 still holds:
local first, S3 as mirror).

A session can hold several *tracks* — one per capture device ("primary",
"bench", "witness", …) — so room mics fit without a new storage model.

Hashes are chained (h_i = sha256(h_{i-1} || sha256(segment_i))) so the final
chain hash commits to every segment in order. That value is what a later
integrity anchor (Keystone) will register; nothing here depends on it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import uuid
import wave
from pathlib import Path
from typing import Any, Optional

from app.services import object_store, recording_store

log = logging.getLogger(__name__)

TRACK_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
CONTAINERS = {
    # container -> (file extension, content type)
    "pcm_s16le": ("wav", "audio/wav"),
    "webm": ("webm", "audio/webm"),
    "ogg": ("ogg", "audio/ogg"),
    "mp4": ("m4a", "audio/mp4"),
    # Imported files from the phone's own recorder app (kept byte-for-byte).
    "wav": ("wav", "audio/wav"),
    "mp3": ("mp3", "audio/mpeg"),
    "aac": ("aac", "audio/aac"),
    "3gp": ("3gp", "audio/3gpp"),
}


class RecordingError(ValueError):
    pass


def max_segment_bytes() -> int:
    return int(os.environ.get("HAKISCRIBE_MAX_SEGMENT_MB", "32")) * 1024 * 1024


def max_total_bytes() -> int:
    return int(os.environ.get("HAKISCRIBE_MAX_SESSION_RECORDING_MB", "4096")) * 1024 * 1024


def check_track(track: str) -> str:
    if not TRACK_RE.match(track or ""):
        raise RecordingError("track must be lowercase letters, digits or underscore")
    return track


def _base(scope: Optional[str]) -> Path:
    """Demo/workspace recordings live under sessions/; firm recordings under orgs/<org>/sessions/."""
    if scope is None:
        return recording_store.root() / "sessions"
    return recording_store.root() / "orgs" / str(uuid.UUID(str(scope))) / "sessions"


def key_prefix(session_id: uuid.UUID, track: str, scope: Optional[str] = None) -> str:
    base = "sessions" if scope is None else f"orgs/{uuid.UUID(str(scope))}/sessions"
    return f"{base}/{session_id}/{check_track(track)}"


def _track_dir(session_id: uuid.UUID, track: str, scope: Optional[str] = None) -> Path:
    path = (_base(scope) / str(session_id) / check_track(track)).resolve()
    if recording_store.root() not in path.parents:
        raise RecordingError("track path escapes storage root")
    return path


def _segment_path(session_id: uuid.UUID, track: str, index: int, scope: Optional[str] = None) -> Path:
    if index < 0 or index > 999_999:
        raise RecordingError("segment index out of range")
    return _track_dir(session_id, track, scope) / "segments" / f"{index:06d}.part"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def chain_hash(segment_hashes: list[str]) -> str:
    current = b"\x00" * 32
    for value in segment_hashes:
        current = hashlib.sha256(current + bytes.fromhex(value)).digest()
    return current.hex()


def save_segment(
    session_id: uuid.UUID, track: str, index: int, data: bytes, sha256: str, scope: Optional[str] = None
) -> dict[str, Any]:
    sha256 = (sha256 or "").lower()
    if not SHA_RE.match(sha256):
        raise RecordingError("X-Content-SHA256 header must be a hex SHA-256")
    if not data:
        raise RecordingError("empty segment")
    if len(data) > max_segment_bytes():
        raise RecordingError("segment too large")
    actual = sha256_hex(data)
    if actual != sha256:
        raise RecordingError("segment hash mismatch — resend the segment")
    path = _segment_path(session_id, track, index, scope)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and sha256_hex(path.read_bytes()) == sha256:
        return {"index": index, "bytes": len(data), "duplicate": True}
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return {"index": index, "bytes": len(data), "duplicate": False}


def received_segments(session_id: uuid.UUID, track: str, scope: Optional[str] = None) -> list[int]:
    folder = _track_dir(session_id, track, scope) / "segments"
    if not folder.is_dir():
        return []
    return sorted(int(p.stem) for p in folder.glob("*.part") if p.stem.isdigit())


def complete(session_id: uuid.UUID, track: str, manifest: dict[str, Any], scope: Optional[str] = None) -> dict[str, Any]:
    """Verify every segment against the manifest and assemble the recording."""
    container = str(manifest.get("container") or "")
    if container not in CONTAINERS:
        raise RecordingError(f"unsupported container {container!r}")
    hashes = [str(h).lower() for h in manifest.get("segment_sha256") or []]
    if not hashes:
        raise RecordingError("manifest lists no segments")
    if any(not SHA_RE.match(h) for h in hashes):
        raise RecordingError("manifest contains an invalid hash")
    missing = [i for i in range(len(hashes)) if not _segment_path(session_id, track, i, scope).is_file()]
    if missing:
        raise RecordingError(f"missing segments: {missing[:20]}")

    total = 0
    for index, expected in enumerate(hashes):
        data = _segment_path(session_id, track, index, scope).read_bytes()
        if sha256_hex(data) != expected:
            raise RecordingError(f"segment {index} does not match its manifest hash")
        total += len(data)
    if total > max_total_bytes():
        raise RecordingError("recording exceeds the configured size limit")

    ext, content_type = CONTAINERS[container]
    out = _track_dir(session_id, track, scope) / f"recording.{ext}"
    if container == "pcm_s16le":
        sample_rate = int(manifest.get("sample_rate") or 0)
        if sample_rate not in (8000, 16000, 22050, 24000, 32000, 44100, 48000):
            raise RecordingError("pcm_s16le manifest needs a standard sample_rate")
        with wave.open(str(out), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sample_rate)
            for index in range(len(hashes)):
                wav.writeframes(_segment_path(session_id, track, index, scope).read_bytes())
    else:
        # MediaRecorder timeslice blobs concatenate back into one valid file.
        with out.open("wb") as handle:
            for index in range(len(hashes)):
                handle.write(_segment_path(session_id, track, index, scope).read_bytes())

    stored = out
    archive_format = container
    if container == "pcm_s16le" and shutil.which("ffmpeg"):
        flac = out.with_suffix(".flac")
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(out), "-c:a", "flac", str(flac)],
                check=True,
                timeout=1800,
            )
            stored, archive_format, content_type = flac, "flac", "audio/flac"
        except (subprocess.SubprocessError, OSError) as exc:
            log.warning("FLAC conversion failed, keeping WAV: %s", exc)

    file_hash = hashlib.sha256()
    with stored.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            file_hash.update(block)

    key = f"{key_prefix(session_id, track, scope)}/{stored.name}"
    mirrored = _mirror(stored, key, content_type)
    return {
        "track": track,
        "key": key,
        "path": str(stored),
        "format": archive_format,
        "content_type": content_type,
        "bytes": stored.stat().st_size,
        "segments": len(hashes),
        "chain_sha256": chain_hash(hashes),
        "file_sha256": file_hash.hexdigest(),
        "s3": mirrored,
    }


def _mirror(path: Path, key: str, content_type: str) -> bool:
    client = object_store._client() if object_store.configured() else None  # noqa: SLF001
    if client is None:
        return False
    try:
        client.upload_file(str(path), object_store.bucket(), key, ExtraArgs={"ContentType": content_type})
        return True
    except Exception as exc:  # noqa: BLE001 — mirroring must never lose the local copy
        log.warning("S3 mirror failed for %s: %s", key, exc)
        return False


def recording_path(session_id: uuid.UUID, track: str = "primary", scope: Optional[str] = None) -> Optional[Path]:
    folder = _track_dir(session_id, track, scope)
    for ext in ("flac", "wav", "webm", "ogg", "m4a", "mp3", "aac", "3gp"):
        candidate = folder / f"recording.{ext}"
        if candidate.is_file():
            return candidate
    return None


def merge_capture(existing: Optional[dict[str, Any]], track: str, manifest: dict[str, Any], stored: dict[str, Any]) -> dict[str, Any]:
    """Session-level capture metadata after a track completes (never exposes local paths)."""
    stored = {k: v for k, v in stored.items() if k != "path"}
    capture = dict(existing or {})
    tracks = dict(capture.get("tracks") or {})
    tracks[track] = {**{k: v for k, v in manifest.items() if k != "segment_sha256"}, "stored": stored}
    capture["tracks"] = tracks
    capture["preset"] = capture.get("preset") or manifest.get("preset")
    capture["room_mode"] = capture.get("room_mode") or manifest.get("room_mode")
    return capture


MEDIA_TYPES = {
    "flac": "audio/flac",
    "wav": "audio/wav",
    "webm": "audio/webm",
    "ogg": "audio/ogg",
    "m4a": "audio/mp4",
    "mp3": "audio/mpeg",
    "aac": "audio/aac",
    "3gp": "audio/3gpp",
}


def restore_from_mirror(session_id: uuid.UUID, track: str, key: Optional[str], scope: Optional[str] = None) -> Optional[Path]:
    """Bring a completed recording back from S3 when the local copy is gone.

    Hosts without a persistent disk (e.g. Render free) lose local files on restart;
    the verified S3 mirror is then the source for the record pass and playback.
    """
    if not key or not object_store.configured():
        return None
    if not key.startswith(key_prefix(session_id, track, scope) + "/"):
        raise RecordingError("stored key does not belong to this session track")
    target = _track_dir(session_id, track, scope) / key.rsplit("/", 1)[-1]
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        object_store._client().download_file(object_store.bucket(), key, str(tmp))  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001
        log.warning("could not restore %s from S3: %s", key, exc)
        tmp.unlink(missing_ok=True)
        return None
    tmp.replace(target)
    return target


def available_recording(
    session_id: uuid.UUID, track: str, capture: Optional[dict[str, Any]], scope: Optional[str] = None
) -> Optional[Path]:
    """Local recording, or restored from the S3 mirror using the key in capture metadata."""
    local = recording_path(session_id, track, scope)
    if local is not None:
        return local
    stored = (((capture or {}).get("tracks") or {}).get(track) or {}).get("stored") or {}
    return restore_from_mirror(session_id, track, stored.get("key"), scope)
