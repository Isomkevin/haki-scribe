/**
 * Microphone options from free to firm-standard, for the setup sheet and the docs.
 * Prices are approximate Nairobi retail (Dec 2026) and change often: show them as a
 * guide, never as a quote. Every option is wired or USB — Bluetooth mics record at
 * telephone quality and are not suitable for a record.
 */

import type { RoomMode } from "./presets";

export interface MicOption {
  id: string;
  title: string;
  example: string;
  priceKsh: string;
  why: string;
  needs?: string;
  bestFor: RoomMode[];
}

export const MIC_OPTIONS: MicOption[] = [
  {
    id: "placement",
    title: "Better placement",
    example: "The phone you already have",
    priceKsh: "Free",
    why: "Put the phone nearest the quietest party (witness box or bench), not in front of the loudest advocate. Lay it on a folded cloth to stop table knocks, keep it away from fans and air-con, and point the bottom of the phone toward the room.",
    bestFor: ["courtroom", "chambers", "meeting", "virtual"],
  },
  {
    id: "second-phone",
    title: "A second phone as a room mic",
    example: "Any spare Android or iPhone",
    priceKsh: "Free",
    why: "Each extra phone is another microphone in a different part of the room, kept as its own track so speakers are easier to tell apart. Join by QR is being built next.",
    bestFor: ["courtroom", "meeting"],
  },
  {
    id: "lav-long-cable",
    title: "Clip-on mic with a long cable",
    example: "Boya BY-M1 type (about 6 m cable)",
    priceKsh: "about KSh 1,900–3,200",
    why: "The best value for court: clip the mic at the witness box or bench while the phone stays with you. A mic close to the quiet speaker beats any software.",
    needs: "A headphone jack, or a USB-C / Lightning headphone adapter",
    bestFor: ["courtroom", "chambers"],
  },
  {
    id: "dual-lav",
    title: "Two clip-on mics, one plug",
    example: "Boya BY-M1DM type",
    priceKsh: "about KSh 2,300",
    why: "Two people close-miked into one phone, for example the witness and the bench, or advocate and client.",
    needs: "A headphone jack, or a USB-C / Lightning headphone adapter",
    bestFor: ["courtroom", "meeting"],
  },
  {
    id: "usb-speakerphone",
    title: "USB table speakerphone",
    example: "Anker PowerConf S330 type",
    priceKsh: "about KSh 11,000",
    why: "Picks up everyone round a table from the middle. Ideal for chambers, client meetings and virtual hearings on a laptop.",
    needs: "USB-C on the phone or laptop",
    bestFor: ["chambers", "meeting", "virtual"],
  },
  {
    id: "premium-speakerphone",
    title: "Firm-standard speakerphone",
    example: "Jabra Speak 510 / 750 type",
    priceKsh: "about KSh 22,500–35,000",
    why: "Larger pickup and sturdier build for a firm's meeting rooms.",
    needs: "USB",
    bestFor: ["meeting", "virtual"],
  },
];

export function micOptionsFor(room: RoomMode): MicOption[] {
  return MIC_OPTIONS.filter((option) => option.bestFor.includes(room));
}
