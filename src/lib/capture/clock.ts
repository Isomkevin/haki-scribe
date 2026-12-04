/**
 * Server clock offset for lining up room mics with the primary recording.
 *
 * Each round asks the server for its time and assumes the reply was stamped halfway
 * through the round trip; the round with the shortest trip wins (least network jitter).
 * The record pass then refines the alignment from the audio itself, so this only needs
 * to land within a second or two.
 */

export interface ClockSample {
  offsetMs: number;
  rttMs: number;
}

export function offsetFromRound(sentAt: number, serverMs: number, receivedAt: number): ClockSample {
  const rttMs = Math.max(0, receivedAt - sentAt);
  return { offsetMs: Math.round(serverMs - (sentAt + rttMs / 2)), rttMs };
}

export function bestSample(samples: ClockSample[]): ClockSample | null {
  return samples.reduce<ClockSample | null>(
    (best, sample) => (!best || sample.rttMs < best.rttMs ? sample : best),
    null,
  );
}

/** Returns the offset (server − device, ms), or undefined if the server never answered. */
export async function syncClock(
  fetchServerMs: () => Promise<number>,
  { rounds = 3, now = () => Date.now(), timeoutMs = 4000 } = {},
): Promise<number | undefined> {
  const samples: ClockSample[] = [];
  for (let round = 0; round < rounds; round++) {
    const sentAt = now();
    try {
      const serverMs = await Promise.race([
        fetchServerMs(),
        new Promise<never>((_, reject) =>
          setTimeout(() => reject(new Error("timeout")), timeoutMs),
        ),
      ]);
      samples.push(offsetFromRound(sentAt, serverMs, now()));
    } catch {
      // A lost round is fine; the device clock is the fallback.
    }
  }
  return bestSample(samples)?.offsetMs;
}
