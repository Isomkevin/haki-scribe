import { useEffect, useState } from "react";

/** Level (dBFS) of any audio stream, e.g. a shared call tab, for a meter. */
export function useStreamLevel(stream: MediaStream | null): number {
  const [level, setLevel] = useState(-100);
  useEffect(() => {
    if (!stream || !stream.getAudioTracks().length || typeof AudioContext === "undefined") return;
    const context = new AudioContext();
    const source = context.createMediaStreamSource(stream);
    const analyser = context.createAnalyser();
    analyser.fftSize = 2048;
    source.connect(analyser);
    const buffer = new Float32Array(analyser.fftSize);
    const timer = window.setInterval(() => {
      analyser.getFloatTimeDomainData(buffer);
      let sum = 0;
      for (let i = 0; i < buffer.length; i++) sum += (buffer[i] ?? 0) ** 2;
      const rms = Math.sqrt(sum / buffer.length);
      setLevel(rms > 0 ? 20 * Math.log10(rms) : -100);
    }, 120);
    return () => {
      window.clearInterval(timer);
      source.disconnect();
      void context.close().catch(() => undefined);
    };
  }, [stream]);
  return level;
}
