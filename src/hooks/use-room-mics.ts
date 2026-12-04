import { useCallback, useEffect, useRef, useState } from "react";
import { roomMicApi, type RoomMicList } from "@/lib/hakiscribe";

/** Room mics for a session, polled faster while the sheet is open. */
export function useRoomMics(
  sessionId: string,
  { enabled, fast }: { enabled: boolean; fast: boolean },
) {
  const [data, setData] = useState<RoomMicList | null>(null);
  const alive = useRef(true);
  const refresh = useCallback(async () => {
    const next = await roomMicApi.list(sessionId).catch(() => null);
    if (next && alive.current) setData(next);
    return next;
  }, [sessionId]);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  useEffect(() => {
    if (!enabled) return;
    void refresh();
    // Only poll in the background once there is something to watch.
    const hasMics = Boolean(data?.mics.some((mic) => !mic.revoked));
    if (!fast && !hasMics) return;
    const timer = window.setInterval(() => void refresh(), fast ? 3000 : 12_000);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, fast, refresh, Boolean(data?.mics.some((mic) => !mic.revoked))]);

  return { data, refresh, setData };
}
