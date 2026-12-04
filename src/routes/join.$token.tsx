import { createFileRoute } from "@tanstack/react-router";
import { JoinPage } from "@/components/hakiscribe/join-page";

// Public on purpose: a room-mic phone has no account. The signed link is its only key.
export const Route = createFileRoute("/join/$token")({
  head: () => ({
    meta: [
      { title: "Room mic — HakiScribe" },
      { name: "description", content: "This phone is a room mic for a HakiScribe recording." },
      { name: "robots", content: "noindex, nofollow" },
      { name: "referrer", content: "no-referrer" },
    ],
  }),
  component: JoinRoute,
});

function JoinRoute() {
  const { token } = Route.useParams();
  return <JoinPage token={token} />;
}
