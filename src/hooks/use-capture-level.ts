import { useEffect, useRef, useState } from "react";
import type { WebCaptureEngine } from "@/lib/capture/web-engine";

/** Smoothed input level in dBFS from a capture engine (null = idle). */
export function useLevel(engine: WebCaptureEngine | null) {
  const [level, setLevel] = useState(-120);
  const latest = useRef(-120);
  useEffect(() => {
    if (!engine) return;
    const off = engine.onLevel((dbfs) => {
      // Fast attack, slow release so speech peaks are readable.
      latest.current = dbfs > latest.current ? dbfs : latest.current * 0.9 + dbfs * 0.1;
    });
    const timer = window.setInterval(() => setLevel(latest.current), 120);
    return () => {
      off();
      window.clearInterval(timer);
    };
  }, [engine]);
  return level;
}
