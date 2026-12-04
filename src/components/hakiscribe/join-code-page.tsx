import { useState } from "react";
import { useNavigate } from "@tanstack/react-router";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import logoAsset from "@/assets/hakiscribe-logo.png";
import { friendlyErrorMessage, joinApi } from "@/lib/hakiscribe";

/** For a room-mic phone that could not scan the QR code: type the six-character code. */
export function JoinCodePage({ initialCode = "" }: { initialCode?: string }) {
  const navigate = useNavigate();
  const [code, setCode] = useState(initialCode.toUpperCase());
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const clean = code.replace(/[^0-9a-z]/gi, "").toUpperCase();

  const submit = async (value = clean) => {
    if (value.length !== 6) return;
    setBusy(true);
    setProblem(null);
    try {
      const token = await joinApi.byCode(value);
      await navigate({ to: "/join/$token", params: { token }, replace: true });
    } catch (error) {
      setProblem(friendlyErrorMessage(error, "That code did not work. Check it and try again."));
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-[100svh] flex-col bg-primary text-primary-foreground">
      <header className="flex items-center justify-between gap-3 border-b border-primary-foreground/15 px-4 py-3">
        <img src={logoAsset} alt="HakiScribe" className="h-10 w-auto object-contain" />
        <span className="rounded-full border border-primary-foreground/20 bg-primary-foreground/10 px-3 py-1 text-xs">
          Room mic
        </span>
      </header>
      <main className="mx-auto flex w-full max-w-md flex-1 flex-col px-5 py-10 text-center">
        <h1 className="font-serif text-3xl font-semibold">Enter the room-mic code</h1>
        <p className="mt-3 leading-7 text-primary-foreground/80">
          The person recording sees a six-character code under their QR code.
        </p>
        <form
          className="mt-8"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <input
            value={code}
            onChange={(event) => setCode(event.target.value.toUpperCase().slice(0, 8))}
            inputMode="text"
            autoCapitalize="characters"
            autoComplete="one-time-code"
            autoCorrect="off"
            spellCheck={false}
            aria-label="Room-mic code"
            placeholder="K7M 2QX"
            className="h-16 w-full rounded-lg border border-primary-foreground/25 bg-primary-foreground/10 text-center font-mono text-3xl tracking-[0.3em] text-primary-foreground placeholder:text-primary-foreground/30 focus:outline-none focus:ring-2 focus:ring-action"
          />
          {problem ? <p className="mt-3 text-sm">{problem}</p> : null}
          <Button
            type="submit"
            variant="warm"
            className="mt-6 h-16 w-full text-lg"
            disabled={busy || clean.length !== 6}
          >
            {busy ? <Loader2 className="animate-spin" /> : null} Continue
          </Button>
        </form>
      </main>
    </div>
  );
}
