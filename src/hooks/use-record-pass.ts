import { useQuery } from "@tanstack/react-query";
import { recordPassApi, type RecordPassState } from "@/lib/hakiscribe";

const ACTIVE = new Set(["queued", "running"]);

export function recordPassActive(state: RecordPassState | null | undefined) {
  return Boolean(state && ACTIVE.has(state.state));
}

/** Poll the record pass while it runs. */
export function useRecordPass(sessionId: string, initial?: RecordPassState | null) {
  return useQuery({
    queryKey: ["record-pass", sessionId],
    queryFn: () => recordPassApi.status(sessionId),
    initialData: initial ?? undefined,
    refetchInterval: (query) => (recordPassActive(query.state.data) ? 2500 : false),
  });
}
