"""The record pass: the full kept recording → the record transcript.

Live captions are provisional (one device, short context, no speakers). After Stop
(or an import) the kept recording is uploaded and verified; this pass then:

  1. decodes it to 16 kHz mono PCM (any format — imported phone files included)
  2. cuts it into utterances at natural pauses (same adaptive VAD as live capture)
  3. transcribes every utterance with the active ASR provider, a few at a time
     (local Whisper instead transcribes the whole file with timestamps)
  4. finds who spoke when (sherpa-onnx diarization) and labels Speaker 1…N
  5. converts times to hearing time, so moments after a lock/call gap line up with
     the clock and with flags, and inserts a record note for every gap
  6. suggests court roles per speaker, with the line that justifies each one

Utterances the ASR service fails on are kept as visible "[Not transcribed…]" lines,
never silently dropped. Nothing is renamed here; people confirm on the Speakers screen.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from app.services import audio_decode, court_roles, diarization, live_audio, transcription

logger = logging.getLogger(__name__)

Progress = Callable[[str, float, Optional[str]], Awaitable[None]]

NOT_TRANSCRIBED = "[Not transcribed: the transcription service failed on this part. Listen to the recording.]"
RECORD_NOTE_SPEAKER = "Record note"


class RecordPassError(RuntimeError):
    pass


@dataclass
class PassSegment:
    start_ms: int  # hearing (wall-clock) time
    end_ms: int
    rec_start_ms: int  # position in the kept recording (for playback)
    rec_end_ms: int
    text: str
    speaker: Optional[str]
    confidence: Optional[float] = None
    kind: str = "speech"  # speech | asr_failed | gap
    extra: dict[str, Any] = field(default_factory=dict)  # best_track, levels_db, best_rec_*

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def to_hearing_ms(rec_ms: int, gaps: list[dict[str, Any]]) -> int:
    """Recording position → time since recording started (adds back every earlier gap).

    Gaps are measured on the wall clock; the kept recording has no audio for them.
    """
    offset = 0
    for gap in sorted(gaps, key=lambda g: g["from_ms"]):
        length = max(0, int(gap["to_ms"]) - int(gap["from_ms"]))
        if rec_ms >= int(gap["from_ms"]) - offset:
            offset += length
        else:
            break
    return rec_ms + offset


def offline_utterances(pcm: Path, *, max_segment_ms: int = 25_000) -> list[live_audio.SpeechSegment]:
    """Run the live VAD over a whole file (no ASR here)."""
    segmenter = live_audio.Segmenter(config=live_audio.SegmenterConfig(max_segment_ms=max_segment_ms))
    out: list[live_audio.SpeechSegment] = []
    for seq, (start, data) in enumerate(audio_decode.iter_pcm_blocks(pcm)):
        out.extend(segmenter.push(live_audio.Frame(seq=seq, start_sample=start, after_gap=False, pcm=data)))
    out.extend(segmenter.flush())
    return out


def split_at_turns(
    pcm: Path, utterances: list[live_audio.SpeechSegment], turns: list[diarization.Turn], *, min_ms: int = 400
) -> list[live_audio.SpeechSegment]:
    """Cut passages wherever the speaker changes, so each passage has one voice.

    Energy VAD alone can run several speakers into one 25 s passage when a room never
    falls quiet; diarization turns give the real boundaries.
    """
    cuts = sorted({t.start_ms for t in turns} | {t.end_ms for t in turns})
    out: list[live_audio.SpeechSegment] = []
    for utt in utterances:
        points = [utt.start_ms] + [c for c in cuts if utt.start_ms < c < utt.end_ms] + [utt.end_ms]
        for start, end in zip(points, points[1:]):
            if end - start < min_ms:
                continue
            inside = any(t.start_ms < end and t.end_ms > start for t in turns)
            if not inside and end - start < 1000:
                continue  # short non-speech sliver between turns
            out.append(live_audio.SpeechSegment(start, end, audio_decode.read_pcm(pcm, start, end), utt.peak_dbfs))
    return out


def _concurrency() -> int:
    return max(1, int(os.environ.get("HAKISCRIBE_RECORD_PASS_CONCURRENCY", "4")))


async def _transcribe_utterances(provider, utterances, language_hint, progress: Progress) -> list[tuple[str, Optional[float], bool]]:
    semaphore = asyncio.Semaphore(_concurrency())
    results: list[Optional[tuple[str, Optional[float], bool]]] = [None] * len(utterances)
    done = 0

    async def one(index: int, utt: live_audio.SpeechSegment):
        nonlocal done
        async with semaphore:
            failed = False
            text, confidence = "", None
            for attempt in range(2):
                try:
                    result = await provider.transcribe_chunk(utt.wav(), language_hint=language_hint)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("record pass ASR failed (%s): %s", index, exc)
                    failed = True
                    continue
                if isinstance(result.raw, dict) and result.raw.get("error"):
                    failed = True
                    continue
                text, confidence, failed = transcription.clean_asr_text(result.text), result.confidence, False
                break
            results[index] = (text, confidence, failed)
            done += 1
            if done % 5 == 0 or done == len(utterances):
                await progress("transcribe", done / max(1, len(utterances)), f"{done} of {len(utterances)} passages")

    await asyncio.gather(*(one(i, u) for i, u in enumerate(utterances)))
    return [r or ("", None, True) for r in results]


async def run(
    recording: Path,
    *,
    language_hint: Optional[str],
    room_mode: Optional[str],
    gaps: list[dict[str, Any]],
    progress: Progress,
    provider: Any = None,
    extra_tracks: Optional[list[dict[str, Any]]] = None,
    primary_started_at_server_ms: Optional[int] = None,
) -> tuple[list[PassSegment], dict[str, Any]]:
    """Build the record transcript.

    extra_tracks: room mics, each {track, position, path, gaps, started_at_server_ms}.
    """
    from app.services import multitrack, transcription

    provider = provider or transcription.get_provider()
    if isinstance(provider, transcription.UnavailableProvider):
        raise RecordPassError("No transcription service is available in the current AI mode")
    extra_tracks = [t for t in (extra_tracks or []) if t.get("path")]

    await progress("decode", 0.0, "Preparing the recording")
    pcm = await asyncio.to_thread(audio_decode.decode_to_pcm16k, recording)
    temp: list[Path] = [pcm]
    try:
        meta: dict[str, Any] = {"duration_ms": audio_decode.pcm_duration_ms(pcm), "asr_provider": type(provider).__name__}
        segments: list[PassSegment] = []
        speech_levels: dict[int, list[float]] = {}
        track_names = ["primary"]
        positions: list[Optional[str]] = [None]

        if isinstance(provider, transcription.LocalWhisperProvider) and not extra_tracks:
            segments, turns, diar_meta, speakers_from_asr = await _whisper_file(provider, recording, pcm, language_hint, progress, meta)
            for seg in segments:
                seg.start_ms = to_hearing_ms(seg.rec_start_ms, gaps)
                seg.end_ms = to_hearing_ms(seg.rec_end_ms, gaps)
            tracks: list[Path] = [pcm]
        else:
            speakers_from_asr = False
            # Everything below runs on the wall clock of the primary phone.
            wall = await asyncio.to_thread(multitrack.expand_gaps, pcm, gaps)
            temp.append(wall)
            total_ms = audio_decode.pcm_duration_ms(wall)
            tracks = [wall]
            if extra_tracks:
                await progress("decode", 0.5, f"Lining up {len(extra_tracks)} room mic{'s' if len(extra_tracks) > 1 else ''}")
                meta["alignment"] = {}
                for extra in extra_tracks:
                    extra_pcm = await asyncio.to_thread(audio_decode.decode_to_pcm16k, Path(extra["path"]))
                    extra_wall = await asyncio.to_thread(multitrack.expand_gaps, extra_pcm, extra.get("gaps"))
                    temp += [extra_pcm, extra_wall]
                    coarse = 0
                    if extra.get("started_at_server_ms") and primary_started_at_server_ms:
                        coarse = int(extra["started_at_server_ms"]) - int(primary_started_at_server_ms)
                    offset, confidence = await asyncio.to_thread(multitrack.align_offset, wall, extra_wall, coarse)
                    placed = await asyncio.to_thread(multitrack.place, extra_wall, offset, total_ms)
                    temp.append(placed)
                    tracks.append(placed)
                    track_names.append(extra["track"])
                    positions.append(extra.get("position"))
                    meta["alignment"][extra["track"]] = {"coarse_ms": coarse, "offset_ms": offset, "confidence": round(confidence, 2),
                                                        "position": extra.get("position"), "gaps": extra.get("gaps") or []}
            mixed = await asyncio.to_thread(multitrack.mix, tracks)
            if mixed not in tracks:
                temp.append(mixed)
            meta["tracks"] = track_names

            await progress("speakers", 0.0, "Telling speakers apart")
            turns, diar_meta = await asyncio.to_thread(diarization.diarize, mixed)
            meta["diarization"] = diar_meta
            await progress("speakers", 1.0, None)
            await progress("segment", 0.0, "Finding speech")
            utterances = await asyncio.to_thread(offline_utterances, mixed)
            if turns:
                utterances = await asyncio.to_thread(split_at_turns, mixed, utterances, turns)
            meta["utterances"] = len(utterances)
            if not utterances:
                raise RecordPassError("No speech was found in the recording")

            # Transcribe each passage from the mic that heard it best.
            best_of: list[int] = []
            for index, utt in enumerate(utterances):
                row = multitrack.levels(tracks, utt.start_ms, utt.end_ms) if len(tracks) > 1 else [utt.peak_dbfs]
                best = max(range(len(row)), key=lambda i: row[i])
                speech_levels[index] = row
                best_of.append(best)
                if len(tracks) > 1:
                    utt.pcm = audio_decode.read_pcm(tracks[best], utt.start_ms, utt.end_ms)
            await progress("transcribe", 0.0, f"0 of {len(utterances)} passages")
            texts = await _transcribe_utterances(provider, utterances, language_hint, progress)
            failed = sum(1 for _, _, f in texts if f)
            meta["asr_failed"] = failed
            if failed > len(utterances) / 2:
                raise RecordPassError(f"Transcription failed for {failed} of {len(utterances)} passages; try again later")
            for index, (utt, (text, confidence, did_fail)) in enumerate(zip(utterances, texts)):
                if not did_fail and not text:
                    continue
                rec_start = multitrack.wall_to_rec(utt.start_ms, gaps)
                rec_end = multitrack.wall_to_rec(utt.end_ms, gaps)
                seg = PassSegment(
                    utt.start_ms, utt.end_ms,
                    rec_start if rec_start is not None else -1, rec_end if rec_end is not None else -1,
                    NOT_TRANSCRIBED if did_fail else text, None, None if did_fail else confidence,
                    "asr_failed" if did_fail else "speech",
                )
                seg.extra = _best_track_info(meta, track_names, best_of[index], utt, speech_levels[index])
                segments.append(seg)
            meta["segmentation"] = "vad_utterances"

        # Speakers.
        if speakers_from_asr:
            meta["diarization"] = {"backend": "local_whisper"}
            order: dict[str, int] = {}
            for seg in segments:
                if seg.speaker:
                    seg.speaker = f"Speaker {order.setdefault(seg.speaker, len(order) + 1)}"
            meta["speakers"] = len(order)
        elif turns:
            labels = diarization.assign_speakers([(s.start_ms, s.end_ms) for s in segments], turns) if not isinstance(
                provider, transcription.LocalWhisperProvider) or extra_tracks else diarization.assign_speakers(
                [(s.rec_start_ms, s.rec_end_ms) for s in segments], turns)
            for seg, label in zip(segments, labels):
                seg.speaker = f"Speaker {label}" if label else None
            meta["speakers"] = (meta.get("diarization") or {}).get("speakers")
        else:
            meta["speakers"] = None

        # Where each speaker sits: the room mic that is consistently loudest for them.
        speaker_positions: dict[str, dict[str, Any]] = {}
        if len(tracks) > 1:
            per_speaker: dict[str, list[list[float]]] = {}
            for seg in segments:
                if seg.speaker and seg.kind == "speech" and seg.extra.get("levels_db"):
                    per_speaker.setdefault(seg.speaker, []).append(seg.extra["levels_db"])
            speaker_positions = multitrack.dominant_positions(per_speaker, positions)
        meta["speaker_positions"] = speaker_positions

        # Gap notes (primary phone). A room mic that kept recording covers the gap.
        for gap in gaps:
            length = int(gap["to_ms"]) - int(gap["from_ms"])
            if length < 2000:
                continue
            seconds = round(length / 1000)
            reason = gap.get("reason") or "interruption"
            covered = None
            if len(tracks) > 1:
                row = multitrack.levels(tracks[1:], int(gap["from_ms"]), int(gap["to_ms"]))
                loud = [i for i, level in enumerate(row) if level > -55]
                if loud:
                    covered = track_names[1 + loud[0]]
            text = (
                f"[The main phone was interrupted for about {seconds} s ({reason}); the {covered} room mic kept recording.]"
                if covered
                else f"[Recording interrupted for about {seconds} s ({reason}). Nothing in this period was captured.]"
            )
            segments.append(PassSegment(int(gap["from_ms"]), int(gap["to_ms"]), -1, -1, text, RECORD_NOTE_SPEAKER, None, "gap"))
        segments.sort(key=lambda s: (s.start_ms, s.kind != "gap"))

        await progress("roles", 0.0, "Suggesting roles")
        speech = [s.as_dict() for s in segments if s.kind == "speech"]
        meta["role_suggestions"] = court_roles.suggest(speech, room_mode=room_mode, positions=speaker_positions)
        meta["segments"] = len(segments)
        meta["gaps_noted"] = sum(1 for s in segments if s.kind == "gap")
        return segments, meta
    finally:
        for path in temp:
            audio_decode.cleanup(path)


def _best_track_info(meta, track_names, best: int, utt, row: list[float]) -> dict[str, Any]:
    """Which mic a passage was transcribed from, and where it is in that mic's recording."""
    from app.services import multitrack

    info: dict[str, Any] = {"best_track": track_names[best]}
    if len(track_names) > 1:
        info["levels_db"] = [round(v, 1) for v in row]
    if best > 0:
        align = meta["alignment"][track_names[best]]
        start = multitrack.wall_to_rec(utt.start_ms - align["offset_ms"], align["gaps"])
        end = multitrack.wall_to_rec(utt.end_ms - align["offset_ms"], align["gaps"])
        if start is not None and end is not None and start >= 0:
            info["best_rec_start_ms"], info["best_rec_end_ms"] = start, end
    return info


async def _whisper_file(provider, recording: Path, pcm: Path, language_hint, progress: Progress, meta: dict[str, Any]):
    """Single-track local Whisper: whole-file transcription with timestamps (+ its own diarization)."""
    await progress("transcribe", 0.05, "Transcribing the full recording")
    result = await provider.transcribe_file(recording.read_bytes(), filename=recording.name, language_hint=language_hint, diarize=True)
    segments: list[PassSegment] = []
    speakers_from_asr = False
    for s in result.raw.get("segments") or []:
        start, end = int(float(s["start"]) * 1000), int(float(s["end"]) * 1000)
        speakers_from_asr = speakers_from_asr or bool(s.get("speaker"))
        segments.append(PassSegment(start, end, start, end, str(s["text"]).strip(), s.get("speaker")))
    meta["segmentation"] = "whisper_timestamps"
    meta["asr_diarization"] = result.raw.get("diarization")
    turns, diar_meta = None, None
    if not speakers_from_asr:
        await progress("speakers", 0.0, "Telling speakers apart")
        turns, diar_meta = await asyncio.to_thread(diarization.diarize, pcm)
        meta["diarization"] = diar_meta
    return segments, turns, diar_meta, speakers_from_asr
