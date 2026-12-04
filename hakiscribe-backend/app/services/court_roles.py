"""Suggest who each diarized speaker is (Judge, Counsel for the Applicant, Witness…).

Deliberately rule-based and explainable: every suggestion carries the exact line and
time that triggered it, so the advocate confirming the record can check it in a
second. Nothing here renames anyone — the Speakers screen asks a person to confirm.

Phrases follow Kenyan court practice in English with common Kiswahili forms.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

ROLES: dict[str, str] = {
    "judge": "Judge / Magistrate",
    "court_assistant": "Court Assistant",
    "counsel_applicant": "Counsel for the Applicant / Plaintiff / Prosecution",
    "counsel_respondent": "Counsel for the Respondent / Defendant / Defence",
    "counsel": "Counsel",
    "witness": "Witness",
    "accused": "Accused",
    "interpreter": "Interpreter",
    "advocate": "Advocate",
    "client": "Client",
    "other": "Other",
}

_APPLICANT = r"(applicant|plaintiff|petitioner|prosecution|state|republic|claimant|appellant|complainant)s?"
_RESPONDENT = r"(respondent|defendant|accused|defen[cs]e|appellee|interested part(y|ies))s?"


@dataclass(frozen=True)
class Rule:
    role: str
    pattern: re.Pattern[str]
    weight: float


def _r(role: str, pattern: str, weight: float) -> Rule:
    return Rule(role, re.compile(pattern, re.IGNORECASE), weight)


RULES: list[Rule] = [
    # Counsel announcing appearance — the strongest signal in a hearing.
    _r("counsel_applicant", rf"\b(i|we) (appear|act|am appearing|are appearing) for (the )?{_APPLICANT}\b", 5),
    _r("counsel_applicant", rf"\bon behalf of (the )?{_APPLICANT}\b", 3),
    _r("counsel_applicant", rf"\bnaonekana kwa niaba ya (mlalamishi|mwombaji|serikali)\b", 5),
    _r("counsel_respondent", rf"\b(i|we) (appear|act|am appearing|are appearing) for (the )?{_RESPONDENT}\b", 5),
    _r("counsel_respondent", rf"\bon behalf of (the )?{_RESPONDENT}\b", 3),
    _r("counsel_respondent", r"\bnaonekana kwa niaba ya (mshtakiwa|mjibu ?maombi)\b", 5),
    # Counsel generally: addressing the bench, praying, seeking leave.
    _r("counsel", r"\b(my lord|my lady|your honou?r|your worship|your lordship|your ladyship)\b", 1),
    _r("counsel", r"\bmheshimiwa\b", 0.7),
    _r("counsel", r"\b(i|we) (pray|humbly pray|seek|submit|urge)\b", 1.5),
    _r("counsel", r"\bwith (your|the court'?s) (leave|indulgence)\b", 2),
    _r("counsel", r"\b(written )?submissions?\b", 0.5),
    _r("counsel", r"\bno further questions\b|\bthat is (all|the case) for the\b", 2),
    # The bench.
    _r("judge", r"\b(the )?(matter|case|suit|application) (is|will be|shall be|be) (adjourned|stood over|mentioned|fixed|heard)\b", 4),
    _r("judge", r"\b(mention|hearing|ruling|judgment) (on|is fixed for|will be (delivered )?on)\b", 3),
    _r("judge", r"\b(the )?court (directs|orders|finds|rules|holds|is satisfied|will)\b", 3),
    _r("judge", r"\bi (direct|order|find|hold|allow|dismiss|grant|decline)\b", 2.5),
    _r("judge", r"\b(file|serve) (your )?(written )?submissions within\b", 3),
    _r("judge", r"\b(call your (next )?witness|swear the witness|proceed,? counsel|you may proceed)\b", 3),
    _r("judge", r"\b(application|objection) (is )?(allowed|dismissed|sustained|overruled)\b", 4),
    _r("judge", r"\bmahakama (inaamuru|imeamua)\b|\bkesi (itatajwa|itasikizwa)\b", 4),
    # Court assistant / clerk.
    _r("court_assistant", r"\b(all rise|court rise|silence in court)\b", 4),
    _r("court_assistant", r"\b(calling|call) (the )?(matter|case|file)\b|\b(case|file|cause) (number|no\.?)\b", 2),
    # Witness.
    _r("witness", r"\bi (swear|solemnly (swear|affirm|declare)|do solemnly)\b|\bnaapa\b", 5),
    _r("witness", r"\bmy name is\b.{0,60}\bi (live|reside|work)\b", 4),
    _r("witness", r"\bi (live|reside) (in|at)\b|\bi work (as|at|with)\b|\bnaishi\b|\bnafanya kazi\b", 1.5),
    _r("witness", r"\b(i saw|i heard|i recall|i remember|i was (there|present))\b", 1),
    _r("witness", r"\bi (identify|recogni[sz]e) (him|her|the accused|this)\b", 2.5),
    # Accused (plea).
    _r("accused", r"\bi plead (not )?guilty\b|\b(si kweli|ni kweli)\b", 4),
    # Interpreter: reporting someone else's words.
    _r("interpreter", r"^\s*(the witness|he|she|the accused) (says|said|states)\b", 3),
    _r("interpreter", r"\b(interpreter|interpretation|translat(e|ing|ion))\b", 1),
]

# Roles only one person normally holds in a sitting.
_SINGLE = {"judge", "court_assistant"}


@dataclass
class Suggestion:
    role: str
    label: str
    confidence: str  # high | medium | low
    score: float
    evidence: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "label": self.label,
            "confidence": self.confidence,
            "score": round(self.score, 2),
            "evidence": self.evidence,
        }


def _snippet(text: str, start: int, end: int, context: int = 60) -> str:
    """The matched words with whole-word context either side, ellipsised when cut."""
    lo = max(0, start - context)
    hi = min(len(text), end + context)
    if lo > 0:
        space = text.find(" ", lo)
        lo = space + 1 if 0 <= space < start else lo
    if hi < len(text):
        space = text.rfind(" ", end, hi)
        hi = space if space > end else hi
    return ("…" if lo > 0 else "") + text[lo:hi].strip() + ("…" if hi < len(text) else "")


def _segments(transcript: Iterable[Any]) -> list[tuple[str, str, int]]:
    out = []
    for seg in transcript:
        speaker = seg.get("speaker") if isinstance(seg, dict) else getattr(seg, "speaker", None)
        text = seg.get("text") if isinstance(seg, dict) else getattr(seg, "text", "")
        start = seg.get("start_ms") if isinstance(seg, dict) else getattr(seg, "start_ms", 0)
        if speaker and text:
            out.append((str(speaker), str(text), int(start or 0)))
    return out


# Speaking loudest into the mic at a position is good evidence of the role there.
POSITION_ROLES = {"bench": "judge", "witness": "witness", "counsel_applicant": "counsel_applicant",
                  "counsel_respondent": "counsel_respondent"}
POSITION_LABELS = {"bench": "Bench", "witness": "Witness box", "counsel_applicant": "Counsel for the Applicant",
                   "counsel_respondent": "Counsel for the Respondent", "gallery": "Gallery", "client": "Client side",
                   "table": "Table", "call": "call audio"}
POSITION_WEIGHT = 3.0


def suggest(
    transcript: Iterable[Any],
    *,
    room_mode: Optional[str] = None,
    positions: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, dict[str, Any]]:
    """{speaker label: suggestion} for speakers with enough evidence.

    positions: {speaker: {position, margin_db}} from room mics (who was loudest where).
    """
    scores: dict[str, dict[str, float]] = {}
    evidence: dict[tuple[str, str], list[dict[str, Any]]] = {}
    words: dict[str, int] = {}
    for speaker, where in (positions or {}).items():
        role = POSITION_ROLES.get(where.get("position", ""))
        if not role:
            continue
        scores.setdefault(speaker, {})
        scores[speaker][role] = scores[speaker].get(role, 0) + POSITION_WEIGHT
        label = POSITION_LABELS.get(where["position"], where["position"])
        evidence.setdefault((speaker, role), []).append(
            {"start_ms": None, "text": f"Loudest on the {label} mic (+{where.get('margin_db', 0)} dB)", "source": "room_mic"}
        )
    for speaker, text, start in _segments(transcript):
        words[speaker] = words.get(speaker, 0) + len(text.split())
        for rule in RULES:
            match = rule.pattern.search(text)
            if not match:
                continue
            scores.setdefault(speaker, {})
            scores[speaker][rule.role] = scores[speaker].get(rule.role, 0) + rule.weight
            bucket = evidence.setdefault((speaker, rule.role), [])
            if len(bucket) < 3:
                bucket.append({"start_ms": start, "text": _snippet(text, match.start(), match.end())})

    meeting = room_mode in {"meeting", "virtual"} and not any(
        s.get("judge", 0) >= 3 for s in scores.values()
    )
    out: dict[str, dict[str, Any]] = {}
    taken: set[str] = set()
    # Strongest claims first so single-holder roles go to the clearest speaker.
    ranked = sorted(
        ((speaker, role, score) for speaker, roles in scores.items() for role, score in roles.items()),
        key=lambda item: item[2],
        reverse=True,
    )
    for speaker, role, score in ranked:
        if speaker in out:
            continue
        if role in _SINGLE and role in taken:
            continue
        side = scores[speaker]
        # Addressing the bench alone means counsel or witness; prefer a side if one was declared.
        if role == "counsel":
            if side.get("counsel_applicant", 0) >= 3:
                role, score = "counsel_applicant", side["counsel_applicant"] + score
            elif side.get("counsel_respondent", 0) >= 3:
                role, score = "counsel_respondent", side["counsel_respondent"] + score
            elif side.get("witness", 0) >= score:
                role, score = "witness", side["witness"]
        if meeting and role.startswith("counsel"):
            role = "advocate"
        if score < 2:
            continue
        confidence = "high" if score >= 5 else "medium" if score >= 3 else "low"
        ev = evidence.get((speaker, role)) or next(
            (evidence[(speaker, r)] for r in side if (speaker, r) in evidence), []
        )
        out[speaker] = Suggestion(role, ROLES[role], confidence, score, ev).as_dict()
        taken.add(role)
    return out
