import { createFileRoute } from "@tanstack/react-router";
import { z } from "zod";
import { JoinCodePage } from "@/components/hakiscribe/join-code-page";

// Public: a room-mic phone that could not scan types its code here.
export const Route = createFileRoute("/j")({
  validateSearch: z.object({ code: z.string().optional() }),
  head: () => ({
    meta: [
      { title: "Room mic code — HakiScribe" },
      { name: "robots", content: "noindex, nofollow" },
    ],
  }),
  component: JoinCodeRoute,
});

function JoinCodeRoute() {
  const { code } = Route.useSearch();
  return <JoinCodePage initialCode={code ?? ""} />;
}
