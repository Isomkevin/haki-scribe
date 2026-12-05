/**
 * WebCaptureEngine — browser implementation of HakiScribe capture.
 *
 * One microphone stream feeds three things:
 *  1. a level meter (setup sheet + recording screen),
 *  2. live captions: resampled to 16 kHz PCM, framed (protocol v2) and streamed,
 *  3. the kept recording at the chosen preset, written to IndexedDB in hashed
 *     ~10 s segments as it is captured and uploaded resumably.
 *
 * The Capacitor native plugin (iOS/Android) will implement the same surface;
 * see docs/engineering/hakiscribe-audio-capture/README.md §6.
 */

import {
  Downsampler,
  floatToInt16,
  int16ToLeBytes,
  LIVE_SAMPLE_RATE,
  packFrame,
  rmsDbfs,
  sha256Hex,
} from "./pcm";
import {
  audioConstraints,
  classifyInput,
  pickRecorderFormat,
  RECORDING_PRESETS,
  type ArchiveContainer,
  type InputKind,
  type MicPosition,
  type RecordingPreset,
  type RoomMode,
} from "./presets";
import { putRecording, putSegment, type CaptureGap, type StoredRecording } from "./segment-store";

export interface AudioInputInfo {
  deviceId: string;
  label: string;
  kind: InputKind;
}

export type LiveStatus = "off" | "connecting" | "live" | "reconnecting";

export interface CaptureStartOptions {
  sessionId: string;
  preset: RecordingPreset;
  position?: MicPosition;
  /** Track name when it differs from the position (a second witness mic is "witness_2"). */
  track?: string;
  /** Server clock minus device clock (ms), from syncClock(); kept for aligning room mics. */
  clockOffsetMs?: number | undefined;
  /** Room mic only: the signed join link its recording uploads through. */
  joinToken?: string;
  /** What feeds the track, when not just a microphone (e.g. shared call audio). */
  source?: Record<string, unknown>;
  /** The recording notice the person confirmed (call capture). */
  consent?: Record<string, unknown>;
  /** Live caption socket URL; null records without live captions. */
  websocketUrl: string | null;
  onCaption: (segment: unknown) => void;
  onLiveStatus?: (status: LiveStatus) => void;
  onGap?: (gap: CaptureGap) => void;
  /** Called after each kept segment is safely stored on the device. */
  onSegmentStored?: (index: number) => void;
  /** Capture came back after an interruption (the gap is also reported via onGap). */
  onResumed?: (gap: CaptureGap) => void;
}

const SEGMENT_SECONDS = 10;
const LIVE_FRAME_SAMPLES = LIVE_SAMPLE_RATE / 10; // 100 ms
const LIVE_QUEUE_LIMIT = 1200; // 2 minutes of frames while offline
const WORKLET_URL = "/capture-worklet.js";

type WakeLockSentinelLike = { release: () => Promise<void> };

/** Android vibrates; iPhone browsers have no vibration API (callers then keep the notice on screen). */
export function canVibrate(): boolean {
  return typeof navigator !== "undefined" && typeof navigator.vibrate === "function";
}

function vibrate() {
  if (canVibrate()) navigator.vibrate([120, 80, 120]);
}

export class WebCaptureEngine {
  private stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private node: AudioWorkletNode | null = null;
  private sink: GainNode | null = null;
  /** Compressed recordings are taken from the graph, not the raw mic, so a re-opened mic continues the same file. */
  private recordTap: MediaStreamAudioDestinationNode | null = null;
  private lastBlockAt = 0;
  private watchdog: ReturnType<typeof setInterval> | null = null;
  private reacquiring = false;
  private levelListeners = new Set<(dbfs: number) => void>();
  private roomMode: RoomMode = "meeting";
  private deviceId: string | null = null;
  /** True when recording a shared stream (call audio) rather than a microphone. */
  private external = false;
  /** External source ended; paused until the person shares again. */
  private awaitingSource = false;
  private mixSource: MediaStreamAudioSourceNode | null = null;
  /** External sources only: the person stopped sharing. */
  onSourceEnded: (() => void) | null = null;

  // recording state
  private options: CaptureStartOptions | null = null;
  private recording: StoredRecording | null = null;
  private recorder: MediaRecorder | null = null;
  private downsampler: Downsampler | null = null;
  private live: LiveLink | null = null;
  private liveBuffer: number[] = [];
  private liveSamples = 0;
  private liveSeq = 0;
  private liveAfterGap = false;
  private archiveParts: Int16Array[] = [];
  private archiveSamples = 0;
  private totalSamples = 0;
  private segmentIndex = 0;
  private writeChain: Promise<void> = Promise.resolve();
  private startedAt = 0;
  private gapStartedAt: number | null = null;
  private wakeLock: WakeLockSentinelLike | null = null;
  private onVisibility = () => void this.handleVisibility();

  static supported(): boolean {
    return (
      typeof window !== "undefined" &&
      Boolean(navigator.mediaDevices?.getUserMedia) &&
      typeof AudioWorkletNode !== "undefined"
    );
  }

  /** Labels are only filled in once the user has granted microphone access. */
  static async listInputs(): Promise<AudioInputInfo[]> {
    const devices = await navigator.mediaDevices.enumerateDevices();
    return devices
      .filter((device) => device.kind === "audioinput")
      .map((device, index) => {
        const label = device.label || `Microphone ${index + 1}`;
        return { deviceId: device.deviceId, label, kind: classifyInput(label) };
      });
  }

  get isRecording(): boolean {
    return this.recording !== null;
  }

  get activeInput(): { deviceId: string | null; label: string } {
    const track = this.stream?.getAudioTracks()[0];
    return { deviceId: track?.getSettings().deviceId ?? this.deviceId, label: track?.label ?? "" };
  }

  onLevel(listener: (dbfs: number) => void): () => void {
    this.levelListeners.add(listener);
    return () => this.levelListeners.delete(listener);
  }

  /** Open (or switch) the microphone for the given room. Safe to call repeatedly before start(). */
  async prepare(roomMode: RoomMode, deviceId?: string | null): Promise<void> {
    if (this.recording) throw new Error("Cannot change microphone while recording");
    const same = this.stream && this.roomMode === roomMode && (deviceId ?? null) === this.deviceId;
    if (same) return;
    await this.closeInput();
    this.roomMode = roomMode;
    this.deviceId = deviceId ?? null;
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: audioConstraints(roomMode, deviceId),
    });
    this.external = false;
    await this.buildGraph(stream);
  }

  /**
   * Record a stream that is not a microphone, such as a shared call tab's audio. It
   * cannot be re-opened without the person sharing again, so the watchdog only marks
   * gaps and reports the end through `onSourceEnded`.
   */
  async prepareFromStream(stream: MediaStream, roomMode: RoomMode): Promise<void> {
    if (this.recording) throw new Error("Cannot change the source while recording");
    await this.closeInput();
    this.roomMode = roomMode;
    this.deviceId = null;
    this.external = true;
    await this.buildGraph(stream);
  }

  /** After the person shares the call again: continue the same recording from the new stream. */
  replaceExternalStream(stream: MediaStream) {
    if (!this.external) throw new Error("Only an external source can be replaced");
    this.attachStream(stream);
    this.awaitingSource = false;
    void this.context?.resume().catch(() => undefined);
  }

  /**
   * Mix another stream (the call audio) into live captions and this recording, next to
   * the microphone. Calling again replaces the previous one; null removes it.
   */
  mixIn(stream: MediaStream | null) {
    this.mixSource?.disconnect();
    this.mixSource = null;
    if (!stream || !this.context || !this.node) return;
    this.mixSource = this.context.createMediaStreamSource(stream);
    this.mixSource.connect(this.node);
    if (this.recordTap) this.mixSource.connect(this.recordTap);
  }

  private async buildGraph(stream: MediaStream) {
    // Capture at the device's native rate and resample ourselves: requesting a rate
    // the hardware doesn't run at fails or is ignored on several platforms.
    this.context = new AudioContext({ latencyHint: "interactive" });
    await this.context.audioWorklet.addModule(WORKLET_URL);
    this.node = new AudioWorkletNode(this.context, "haki-capture", {
      numberOfInputs: 1,
      numberOfOutputs: 1,
      channelCount: 1,
    });
    this.node.port.onmessage = (event: MessageEvent<Float32Array>) => this.handleBlock(event.data);
    // Some engines only pull a worklet that reaches the destination; keep it silent.
    this.sink = this.context.createGain();
    this.sink.gain.value = 0;
    this.node.connect(this.sink);
    this.sink.connect(this.context.destination);
    this.recordTap = this.context.createMediaStreamDestination();
    this.recordTap.channelCount = 1;
    this.context.onstatechange = () => this.handleContextState();
    this.attachStream(stream);
    if (this.context.state !== "running") await this.context.resume().catch(() => undefined);
  }

  /** Wire a (new) microphone stream into the existing graph. */
  private attachStream(stream: MediaStream) {
    if (!this.context || !this.node) return;
    this.source?.disconnect();
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = stream;
    this.source = this.context.createMediaStreamSource(stream);
    this.source.connect(this.node);
    if (this.recordTap) this.source.connect(this.recordTap);
    stream.getAudioTracks()[0]?.addEventListener("ended", () => {
      if (this.external) {
        if (this.stream !== stream) return; // replaced already
        // No audio until the person shares again: pause the graph so the missing time is a
        // real gap in this track (as with a locked phone), and alignment stays exact.
        this.awaitingSource = true;
        this.recordGapStart("call audio sharing stopped");
        void this.context?.suspend().catch(() => undefined);
        this.onSourceEnded?.();
        return;
      }
      this.recordGapStart("microphone stopped");
      void this.reacquire();
    });
  }

  /**
   * Re-open the microphone after the OS took it away (screen lock, call, app switch,
   * unplugged mic). The worklet, live link and kept recording all continue.
   */
  private async reacquire() {
    if (!this.recording || this.reacquiring || this.external) return;
    // Browsers refuse the mic to hidden pages; this runs again when the page is visible.
    if (typeof document !== "undefined" && document.visibilityState !== "visible") return;
    this.reacquiring = true;
    try {
      if (this.context && this.context.state !== "running")
        await this.context.resume().catch(() => undefined);
      const track = this.stream?.getAudioTracks()[0];
      if (!track || track.readyState === "ended" || track.muted) {
        let stream: MediaStream;
        try {
          stream = await navigator.mediaDevices.getUserMedia({
            audio: audioConstraints(this.roomMode, this.deviceId),
          });
        } catch {
          // Chosen mic gone (unplugged): fall back to the default input rather than stop.
          stream = await navigator.mediaDevices.getUserMedia({
            audio: audioConstraints(this.roomMode, null),
          });
        }
        this.attachStream(stream);
      }
    } catch (error) {
      console.error("[capture] could not re-open the microphone", error);
    } finally {
      this.reacquiring = false;
    }
  }

  /** Every second: if audio stopped arriving, mark a gap and try to bring it back. */
  private checkFlow() {
    if (!this.recording) return;
    if (Date.now() - this.lastBlockAt > 2500) {
      this.recordGapStart(
        typeof document !== "undefined" && document.visibilityState !== "visible"
          ? "screen locked or app in background"
          : "audio stopped",
      );
      void this.reacquire();
    }
  }

  async start(options: CaptureStartOptions): Promise<void> {
    if (!this.stream || !this.context) throw new Error("Call prepare() before start()");
    if (this.recording) return;
    const preset = RECORDING_PRESETS[options.preset];
    const track = this.stream.getAudioTracks()[0];
    const settings = (track?.getSettings() ?? {}) as MediaTrackSettings & Record<string, unknown>;
    let container: ArchiveContainer = "pcm_s16le";
    let codec = "pcm";
    let mimeType: string | null = null;
    if (preset.kind === "compressed") {
      const format =
        typeof MediaRecorder !== "undefined"
          ? pickRecorderFormat((t) => MediaRecorder.isTypeSupported(t))
          : null;
      if (format) {
        container = format.container;
        codec = format.codec;
        mimeType = format.mimeType;
      }
      // No MediaRecorder format: fall back to lossless PCM rather than keep nothing.
    }
    this.options = options;
    this.startedAt = Date.now();
    this.recording = {
      sessionId: options.sessionId,
      track: options.track ?? options.position ?? "primary",
      state: "recording",
      preset: options.preset,
      roomMode: this.roomMode,
      container,
      codec,
      mimeType,
      sampleRate: container === "pcm_s16le" ? this.context.sampleRate : null,
      bitrate: container === "pcm_s16le" ? this.context.sampleRate * 16 : (preset.bitrate ?? null),
      startedAt: this.startedAt,
      ...(options.clockOffsetMs !== undefined ? { clockOffsetMs: options.clockOffsetMs } : {}),
      ...(options.joinToken ? { joinToken: options.joinToken } : {}),
      durationMs: 0,
      segmentCount: 0,
      gaps: [],
      ...(options.source ? { source: options.source } : {}),
      ...(options.consent ? { consent: options.consent } : {}),
      device: {
        engine: "web",
        label: track?.label ?? "",
        kind: classifyInput(track?.label ?? ""),
        context_sample_rate: this.context.sampleRate,
        user_agent: navigator.userAgent,
      },
      processing: {
        requested: audioConstraints(this.roomMode, null),
        applied: {
          echoCancellation: settings.echoCancellation ?? null,
          noiseSuppression: settings.noiseSuppression ?? null,
          autoGainControl: settings.autoGainControl ?? null,
          sampleRate: settings.sampleRate ?? null,
          channelCount: settings.channelCount ?? null,
        },
      },
    };
    await putRecording(this.recording);

    this.downsampler = new Downsampler(this.context.sampleRate, LIVE_SAMPLE_RATE);
    if (options.websocketUrl) {
      this.live = new LiveLink(
        options.websocketUrl,
        {
          position: options.position ?? "primary",
          label: track?.label ?? "",
          preset: options.preset,
        },
        options.onCaption,
        options.onLiveStatus,
      );
      this.live.connect();
    }

    if (container !== "pcm_s16le" && mimeType) {
      this.recorder = new MediaRecorder(this.recordTap?.stream ?? this.stream, {
        mimeType,
        ...(preset.bitrate ? { audioBitsPerSecond: preset.bitrate } : {}),
      });
      this.recorder.ondataavailable = (event) => {
        if (event.data.size) this.queueSegment(event.data);
      };
      this.recorder.start(SEGMENT_SECONDS * 1000);
    }

    this.lastBlockAt = Date.now();
    this.watchdog = setInterval(() => this.checkFlow(), 1000);
    await this.acquireWakeLock();
    document.addEventListener("visibilitychange", this.onVisibility);
  }

  /** Stop capture; resolves once every segment is on the device and live captions are drained. */
  async stop(): Promise<StoredRecording | null> {
    const recording = this.recording;
    if (!recording) return null;
    if (this.watchdog) clearInterval(this.watchdog);
    this.watchdog = null;
    this.awaitingSource = false; // stopping ends any gap still waiting for the call
    if (this.gapStartedAt !== null) this.recordGapEnd();
    if (this.recorder && this.recorder.state !== "inactive") {
      await new Promise<void>((resolve) => {
        const active = this.recorder!;
        active.addEventListener("stop", () => resolve(), { once: true });
        active.stop();
      });
    }
    this.flushArchive();
    this.flushLive(true);
    await this.writeChain;
    recording.durationMs = Date.now() - this.startedAt;
    recording.segmentCount = this.segmentIndex;
    recording.state = "stopped";
    await putRecording(recording);
    await this.live?.stop();
    this.live = null;
    this.recorder = null;
    this.recording = null;
    this.options = null;
    document.removeEventListener("visibilitychange", this.onVisibility);
    await this.releaseWakeLock();
    return recording;
  }

  async dispose(): Promise<void> {
    if (this.recording) await this.stop().catch(() => undefined);
    await this.closeInput();
    this.levelListeners.clear();
  }

  // ---------------------------------------------------------------- internals

  private async closeInput() {
    this.node?.port.close();
    this.mixSource?.disconnect();
    this.mixSource = null;
    this.source?.disconnect();
    this.node?.disconnect();
    this.sink?.disconnect();
    this.recordTap?.disconnect();
    this.stream?.getTracks().forEach((t) => t.stop());
    if (this.context && this.context.state !== "closed")
      await this.context.close().catch(() => undefined);
    this.stream = null;
    this.context = null;
    this.source = null;
    this.node = null;
    this.sink = null;
    this.recordTap = null;
  }

  private handleBlock(block: Float32Array) {
    const level = rmsDbfs(block);
    this.levelListeners.forEach((listener) => listener(level));
    if (!this.recording || !this.context) return;
    this.lastBlockAt = Date.now();
    if (this.gapStartedAt !== null) this.recordGapEnd();
    this.totalSamples += block.length;

    if (this.recording.container === "pcm_s16le") {
      this.archiveParts.push(floatToInt16(block));
      this.archiveSamples += block.length;
      if (this.archiveSamples >= this.context.sampleRate * SEGMENT_SECONDS) this.flushArchive();
    }

    const down = this.downsampler?.process(block);
    if (down) {
      for (let i = 0; i < down.length; i++) this.liveBuffer.push(down[i] ?? 0);
      this.flushLive(false);
    }
  }

  private flushLive(final: boolean) {
    while (this.liveBuffer.length >= LIVE_FRAME_SAMPLES || (final && this.liveBuffer.length)) {
      const chunk = this.liveBuffer.splice(0, LIVE_FRAME_SAMPLES);
      const pcm = floatToInt16(Float32Array.from(chunk));
      const frame = packFrame(this.liveSeq++, this.liveSamples, pcm, this.liveAfterGap);
      this.liveAfterGap = false;
      this.liveSamples += pcm.length;
      this.live?.send(frame);
    }
  }

  private flushArchive() {
    if (!this.archiveParts.length) return;
    const total = this.archiveParts.reduce((sum, part) => sum + part.length, 0);
    const merged = new Int16Array(total);
    let offset = 0;
    for (const part of this.archiveParts) {
      merged.set(part, offset);
      offset += part.length;
    }
    this.archiveParts = [];
    this.archiveSamples = 0;
    const bytes = int16ToLeBytes(merged);
    this.queueSegment(
      new Blob([bytes as unknown as BlobPart], { type: "application/octet-stream" }),
      bytes,
    );
  }

  private queueSegment(data: Blob, bytes?: Uint8Array) {
    const recording = this.recording;
    if (!recording) return;
    const index = this.segmentIndex++;
    const onStored = this.options?.onSegmentStored;
    this.writeChain = this.writeChain
      .then(async () => {
        const raw = bytes ?? new Uint8Array(await data.arrayBuffer());
        const sha256 = await sha256Hex(raw);
        await putSegment({
          sessionId: recording.sessionId,
          track: recording.track,
          index,
          data,
          sha256,
          bytes: raw.byteLength,
          uploaded: false,
        });
        recording.segmentCount = index + 1;
        recording.durationMs = Date.now() - this.startedAt;
        await putRecording(recording);
        onStored?.(index);
      })
      .catch((error: unknown) => {
        // Storage full or blocked: surface it, keep capturing live captions.
        console.error("[capture] segment write failed", error);
        this.options?.onGap?.({ from_ms: 0, to_ms: 0, reason: "device storage write failed" });
      });
  }

  private handleContextState() {
    const state = this.context?.state as string | undefined;
    if (state === "running") return; // the gap closes when audio actually flows again
    if (state)
      this.recordGapStart(
        state === "interrupted" ? "interrupted (call or system audio)" : `audio ${state}`,
      );
  }

  private recordGapStart(reason: string) {
    if (!this.recording || this.gapStartedAt !== null) return;
    this.gapStartedAt = Date.now();
    this.pendingGapReason = reason;
  }

  private pendingGapReason = "";

  private recordGapEnd() {
    if (!this.recording || this.gapStartedAt === null) return;
    // Waiting for the call to be shared again: audio still in flight must not close the gap.
    if (this.awaitingSource) return;
    const gap: CaptureGap = {
      from_ms: this.gapStartedAt - this.startedAt,
      to_ms: Date.now() - this.startedAt,
      reason: this.pendingGapReason,
    };
    this.gapStartedAt = null;
    if (gap.to_ms - gap.from_ms < 250) return;
    this.recording.gaps.push(gap);
    this.liveAfterGap = true;
    this.live?.gap();
    this.options?.onGap?.(gap);
    this.options?.onResumed?.(gap);
    vibrate();
  }

  private async handleVisibility() {
    if (document.visibilityState !== "visible") return;
    if (this.context && this.context.state !== "running" && !this.awaitingSource)
      await this.context.resume().catch(() => undefined);
    if (this.recording) await this.reacquire();
    if (this.recording && !this.wakeLock) await this.acquireWakeLock();
  }

  private async acquireWakeLock() {
    const wakeLock = (
      navigator as Navigator & {
        wakeLock?: { request: (t: "screen") => Promise<WakeLockSentinelLike> };
      }
    ).wakeLock;
    if (!wakeLock) return;
    try {
      this.wakeLock = await wakeLock.request("screen");
      (this.wakeLock as unknown as EventTarget).addEventListener?.("release", () => {
        this.wakeLock = null;
      });
    } catch {
      this.wakeLock = null;
    }
  }

  private async releaseWakeLock() {
    await this.wakeLock?.release().catch(() => undefined);
    this.wakeLock = null;
  }
}

/** Live caption socket (protocol v2) with offline queue and reconnect. */
class LiveLink {
  private ws: WebSocket | null = null;
  private ready = false;
  private stopping = false;
  private queue: ArrayBuffer[] = [];
  private attempt = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private doneResolver: (() => void) | null = null;

  constructor(
    private readonly url: string,
    private readonly device: Record<string, string>,
    private readonly onCaption: (segment: unknown) => void,
    private readonly onStatus?: (status: LiveStatus) => void,
  ) {}

  connect() {
    this.onStatus?.(this.attempt ? "reconnecting" : "connecting");
    const ws = new WebSocket(this.url);
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onopen = () => {
      ws.send(
        JSON.stringify({
          type: "hello",
          protocol: 2,
          encoding: "pcm_s16le",
          sample_rate: LIVE_SAMPLE_RATE,
          channels: 1,
          device: this.device,
        }),
      );
    };
    ws.onmessage = (event) => {
      if (typeof event.data !== "string") return;
      let message: Record<string, unknown>;
      try {
        message = JSON.parse(event.data) as Record<string, unknown>;
      } catch {
        return;
      }
      if (message["type"] === "ready") {
        this.ready = true;
        this.attempt = 0;
        this.onStatus?.("live");
        this.drain();
      } else if (message["type"] === "done") {
        this.doneResolver?.();
      } else if (typeof message["text"] === "string") {
        this.onCaption(message);
      }
    };
    ws.onclose = () => {
      this.ready = false;
      this.ws = null;
      if (this.stopping) {
        this.doneResolver?.();
        return;
      }
      this.onStatus?.("reconnecting");
      const delay = Math.min(15_000, 1000 * 2 ** this.attempt++);
      this.reconnectTimer = setTimeout(() => this.connect(), delay);
    };
  }

  send(frame: ArrayBuffer) {
    if (this.ready && this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(frame);
      return;
    }
    this.queue.push(frame);
    if (this.queue.length > LIVE_QUEUE_LIMIT) this.queue.shift(); // kept recording is authoritative
  }

  gap() {
    if (this.ready && this.ws?.readyState === WebSocket.OPEN)
      this.ws.send(JSON.stringify({ type: "gap" }));
  }

  private drain() {
    while (this.queue.length && this.ws?.readyState === WebSocket.OPEN)
      this.ws.send(this.queue.shift()!);
  }

  /** Flush, ask the server to finish pending captions, wait briefly for them. */
  async stop(timeoutMs = 10_000) {
    this.stopping = true;
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    const ws = this.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN || !this.ready) {
      ws?.close();
      this.onStatus?.("off");
      return;
    }
    this.drain();
    const done = new Promise<void>((resolve) => {
      this.doneResolver = resolve;
    });
    ws.send(JSON.stringify({ type: "stop" }));
    await Promise.race([done, new Promise((resolve) => setTimeout(resolve, timeoutMs))]);
    ws.close();
    this.onStatus?.("off");
  }
}
