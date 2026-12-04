import { WebCaptureEngine } from "../../src/lib/capture/web-engine";
import { getRecording, listSegments } from "../../src/lib/capture/segment-store";
const w = window as unknown as Record<string, unknown>;
const log: unknown[] = [];
w.log = log;
w.run = async (preset: "court_record" | "standard") => {
  const engine = new WebCaptureEngine();
  w.engine = engine;
  await engine.prepare("courtroom", null);
  const sessionId = `e2e-${preset}`;
  await engine.start({
    sessionId,
    preset,
    websocketUrl: null,
    onCaption: () => undefined,
    onGap: (g) => log.push({ gap: g }),
    onResumed: (g) => log.push({ resumed: g }),
    onSegmentStored: (i) => log.push({ stored: i }),
  });
  return sessionId;
};
w.dropMic = () => {
  const e = w.engine as unknown as { stream: MediaStream };
  e.stream.getAudioTracks()[0]!.stop();
  e.stream.getAudioTracks()[0]!.dispatchEvent(new Event("ended"));
};
w.finish = async (sessionId: string) => {
  const rec = await (w.engine as WebCaptureEngine).stop();
  const segs = await listSegments(sessionId, "primary");
  const stored = await getRecording(sessionId, "primary");
  return { rec, segments: segs.map((s) => ({ i: s.index, bytes: s.bytes, sha: s.sha256.length })), stored };
};
