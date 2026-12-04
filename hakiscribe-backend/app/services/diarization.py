"""Speaker diarization on the API host — CPU only, no torch.

Backend: sherpa-onnx (pyannote segmentation-3.0 int8 + 3D-Speaker CAM++ embeddings),
about 0.08× real time on two cores, so a three-hour hearing takes roughly 15 minutes
in the background.

Long recordings are processed in windows (default 10 min, ~40 MB of audio in memory)
and speakers are linked across windows by voice-embedding similarity, so the same
advocate keeps one label from the first minute to the last.

Models live in HAKISCRIBE_DIARIZATION_MODELS (default hakiscribe-backend/models/diarization):
  segmentation.onnx, embedding.onnx
Fetch them at build time:  python -m app.services.diarization --fetch-models

When the backend or models are missing, diarize() returns None with a reason — speakers
are never invented.
"""

from __future__ import annotations

import logging
import os
import shutil
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from app.services import audio_decode

logger = logging.getLogger(__name__)

SEGMENTATION_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/"
    "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
)
EMBEDDING_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
    "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
)


@dataclass
class Turn:
    start_ms: int
    end_ms: int
    speaker: int  # 1-based, in order of first appearance


def models_dir() -> Path:
    configured = os.environ.get("HAKISCRIBE_DIARIZATION_MODELS")
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[2] / "models" / "diarization"


def _threads() -> int:
    return max(1, int(os.environ.get("HAKISCRIBE_DIARIZATION_THREADS", "2")))


def status() -> dict[str, Any]:
    folder = models_dir()
    try:
        import sherpa_onnx  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        return {"available": False, "backend": "none", "reason": "sherpa-onnx is not installed"}
    try:
        import numpy  # noqa: F401
    except ImportError:
        return {"available": False, "backend": "none", "reason": "numpy is not installed"}
    missing = [name for name in ("segmentation.onnx", "embedding.onnx") if not (folder / name).is_file()]
    if missing:
        return {
            "available": False,
            "backend": "none",
            "reason": f"diarization models missing in {folder}: {', '.join(missing)} "
            "(run: python -m app.services.diarization --fetch-models)",
        }
    return {"available": True, "backend": "sherpa_onnx", "models": str(folder)}


_engines: dict[str, Any] = {}


def _load(cluster_threshold: float):
    import sherpa_onnx  # type: ignore[import-not-found]

    key = f"sd:{cluster_threshold}"
    if key not in _engines:
        folder = models_dir()
        config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(folder / "segmentation.onnx")
                ),
                num_threads=_threads(),
            ),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(folder / "embedding.onnx"), num_threads=_threads()
            ),
            clustering=sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=cluster_threshold),
            min_duration_on=0.3,
            min_duration_off=0.5,
        )
        if not config.validate():
            raise RuntimeError("invalid diarization configuration")
        _engines[key] = sherpa_onnx.OfflineSpeakerDiarization(config)
    if "emb" not in _engines:
        _engines["emb"] = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(models_dir() / "embedding.onnx"), num_threads=_threads()
            )
        )
    return _engines[key], _engines["emb"]


def _embedding(extractor, samples) -> Any:
    import numpy as np

    stream = extractor.create_stream()
    stream.accept_waveform(audio_decode.TARGET_RATE, samples)
    stream.input_finished()
    vector = np.array(extractor.compute(stream), dtype=np.float32)
    norm = float(np.linalg.norm(vector)) or 1.0
    return vector / norm


def diarize(
    pcm: Path,
    *,
    window_s: int = 600,
    cluster_threshold: float = 0.5,
    link_threshold: Optional[float] = None,
) -> tuple[Optional[list[Turn]], dict[str, Any]]:
    """Speaker turns for a raw 16 kHz PCM file, or (None, reason)."""
    state = status()
    if not state["available"]:
        return None, state
    import numpy as np

    link = link_threshold if link_threshold is not None else float(os.environ.get("HAKISCRIBE_SPEAKER_LINK", "0.55"))
    engine, extractor = _load(cluster_threshold)
    total_ms = audio_decode.pcm_duration_ms(pcm)
    window_ms = window_s * 1000
    centroids: list[Any] = []  # global speaker embeddings (running means, normalised)
    counts: list[int] = []
    raw_turns: list[tuple[int, int, int]] = []  # (start_ms, end_ms, global index)
    windows = 0
    for window_start in range(0, max(total_ms, 1), window_ms):
        audio = audio_decode.read_pcm(pcm, window_start, window_start + window_ms)
        if len(audio) < audio_decode.TARGET_RATE * 2:  # under 1 s
            continue
        windows += 1
        samples = np.frombuffer(audio, dtype="<i2").astype(np.float32) / 32768.0
        result = engine.process(samples).sort_by_start_time()
        local: dict[int, list[tuple[float, float]]] = {}
        for seg in result:
            local.setdefault(int(seg.speaker), []).append((float(seg.start), float(seg.end)))
        mapping: dict[int, int] = {}
        for local_id, spans in local.items():
            # Up to 30 s of this speaker's clearest (longest) turns for a stable voice print.
            pieces, total = [], 0.0
            for start, end in sorted(spans, key=lambda s: s[1] - s[0], reverse=True):
                if end - start < 0.5:
                    continue
                pieces.append(samples[int(start * audio_decode.TARGET_RATE) : int(end * audio_decode.TARGET_RATE)])
                total += end - start
                if total >= 30:
                    break
            if not pieces:
                pieces = [samples[int(s * audio_decode.TARGET_RATE) : int(e * audio_decode.TARGET_RATE)] for s, e in spans]
            vector = _embedding(extractor, np.concatenate(pieces))
            best, best_score = -1, -1.0
            for index, centroid in enumerate(centroids):
                score = float(np.dot(vector, centroid))
                if score > best_score:
                    best, best_score = index, score
            if best >= 0 and best_score >= link:
                merged = centroids[best] * counts[best] + vector
                centroids[best] = merged / (float(np.linalg.norm(merged)) or 1.0)
                counts[best] += 1
                mapping[local_id] = best
            else:
                centroids.append(vector)
                counts.append(1)
                mapping[local_id] = len(centroids) - 1
        for seg in result:
            raw_turns.append(
                (window_start + int(seg.start * 1000), window_start + int(seg.end * 1000), mapping[int(seg.speaker)])
            )
    raw_turns.sort()
    order: dict[int, int] = {}
    turns: list[Turn] = []
    for start, end, index in raw_turns:
        label = order.setdefault(index, len(order) + 1)
        if turns and turns[-1].speaker == label and start - turns[-1].end_ms <= 300:
            turns[-1].end_ms = max(turns[-1].end_ms, end)
        else:
            turns.append(Turn(start, end, label))
    return turns, {
        "available": True,
        "backend": "sherpa_onnx",
        "speakers": len(order),
        "windows": windows,
        "window_s": window_s,
        "link_threshold": link,
    }


def assign_speakers(utterances: list[tuple[int, int]], turns: list[Turn], *, tolerance_ms: int = 1000) -> list[Optional[int]]:
    """Speaker for each (start_ms, end_ms) utterance: most overlap, else nearest turn within tolerance."""
    out: list[Optional[int]] = []
    for start, end in utterances:
        overlap: dict[int, int] = {}
        nearest: tuple[int, Optional[int]] = (tolerance_ms + 1, None)
        for turn in turns:
            if turn.end_ms < start - tolerance_ms:
                continue
            if turn.start_ms > end + tolerance_ms:
                break
            shared = min(end, turn.end_ms) - max(start, turn.start_ms)
            if shared > 0:
                overlap[turn.speaker] = overlap.get(turn.speaker, 0) + shared
            else:
                distance = max(turn.start_ms - end, start - turn.end_ms)
                if distance < nearest[0]:
                    nearest = (distance, turn.speaker)
        out.append(max(overlap, key=lambda k: overlap[k]) if overlap else nearest[1])
    return out


def fetch_models(target: Optional[Path] = None) -> Path:
    folder = target or models_dir()
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "seg.tar.bz2"
        urllib.request.urlretrieve(SEGMENTATION_URL, archive)  # noqa: S310 — pinned https URL
        with tarfile.open(archive) as tar:
            member = next(m for m in tar.getmembers() if m.name.endswith("model.int8.onnx"))
            with tar.extractfile(member) as src, (folder / "segmentation.onnx").open("wb") as dst:  # type: ignore[union-attr]
                shutil.copyfileobj(src, dst)
    urllib.request.urlretrieve(EMBEDDING_URL, folder / "embedding.onnx")  # noqa: S310
    return folder


if __name__ == "__main__":
    import sys

    if "--fetch-models" in sys.argv:
        path = fetch_models()
        print(f"diarization models ready in {path}")
    else:
        print(status())
