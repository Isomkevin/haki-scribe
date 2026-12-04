/**
 * PCM helpers for capture protocol v2 (mirrors hakiscribe-backend/app/services/live_audio.py).
 */

export const LIVE_SAMPLE_RATE = 16_000;
export const FRAME_HEADER_BYTES = 12;
const FLAG_AFTER_GAP = 0x01;

/**
 * Streaming resampler from the device's native rate (usually 48 kHz) to 16 kHz.
 * Box-filter average over each output period, then linear position tracking, so
 * it works for non-integer ratios (44.1 kHz) and carries state across blocks.
 */
export class Downsampler {
  private readonly ratio: number;
  private position = 0; // fractional input index of the next output sample, relative to carry start
  private carry: Float32Array = new Float32Array(0);

  constructor(
    readonly inputRate: number,
    readonly outputRate = LIVE_SAMPLE_RATE,
  ) {
    if (inputRate < outputRate) throw new Error("input rate must be >= output rate");
    this.ratio = inputRate / outputRate;
  }

  process(input: Float32Array): Float32Array {
    const data = new Float32Array(this.carry.length + input.length);
    data.set(this.carry, 0);
    data.set(input, this.carry.length);
    const out: number[] = [];
    const half = this.ratio / 2;
    while (this.position + half < data.length) {
      const start = Math.max(0, Math.floor(this.position - half));
      const end = Math.min(data.length, Math.ceil(this.position + half));
      let sum = 0;
      for (let i = start; i < end; i++) sum += data[i] ?? 0;
      out.push(end > start ? sum / (end - start) : 0);
      this.position += this.ratio;
    }
    // Keep enough tail for the next window, rebasing the position.
    const keepFrom = Math.max(0, Math.floor(this.position - half));
    this.carry = data.slice(keepFrom);
    this.position -= keepFrom;
    return Float32Array.from(out);
  }
}

export function floatToInt16(input: Float32Array): Int16Array {
  const out = new Int16Array(input.length);
  for (let i = 0; i < input.length; i++) {
    const s = Math.max(-1, Math.min(1, input[i] ?? 0));
    out[i] = s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7fff);
  }
  return out;
}

export function rmsDbfs(input: Float32Array): number {
  if (!input.length) return -120;
  let sum = 0;
  for (let i = 0; i < input.length; i++) {
    const v = input[i] ?? 0;
    sum += v * v;
  }
  const rms = Math.sqrt(sum / input.length);
  return rms > 0 ? 20 * Math.log10(rms) : -120;
}

/** 12-byte little-endian header: "HS", version 2, flags, uint32 seq, uint32 start sample. */
export function packFrame(
  seq: number,
  startSample: number,
  pcm: Int16Array,
  afterGap = false,
): ArrayBuffer {
  const buffer = new ArrayBuffer(FRAME_HEADER_BYTES + pcm.byteLength);
  const view = new DataView(buffer);
  view.setUint8(0, 0x48); // H
  view.setUint8(1, 0x53); // S
  view.setUint8(2, 2);
  view.setUint8(3, afterGap ? FLAG_AFTER_GAP : 0);
  view.setUint32(4, seq >>> 0, true);
  view.setUint32(8, startSample >>> 0, true);
  const samples = new DataView(buffer, FRAME_HEADER_BYTES);
  for (let i = 0; i < pcm.length; i++) samples.setInt16(i * 2, pcm[i] ?? 0, true);
  return buffer;
}

/** Little-endian bytes for an Int16Array regardless of platform endianness. */
export function int16ToLeBytes(pcm: Int16Array): Uint8Array {
  const out = new Uint8Array(pcm.length * 2);
  const view = new DataView(out.buffer);
  for (let i = 0; i < pcm.length; i++) view.setInt16(i * 2, pcm[i] ?? 0, true);
  return out;
}

export function wavHeader(sampleRate: number, dataBytes: number): Uint8Array {
  const header = new Uint8Array(44);
  const view = new DataView(header.buffer);
  const write = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
  };
  write(0, "RIFF");
  view.setUint32(4, 36 + dataBytes, true);
  write(8, "WAVE");
  write(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  write(36, "data");
  view.setUint32(40, dataBytes, true);
  return header;
}

export async function sha256Hex(data: ArrayBuffer | Uint8Array): Promise<string> {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
  const digest = await crypto.subtle.digest("SHA-256", bytes as unknown as ArrayBuffer);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}
