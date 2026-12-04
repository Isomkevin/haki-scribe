"""Room mics: extra phones that join a session by QR code as positioned microphones.

A join token is the only credential a room mic has. It is HMAC-signed, expires,
can be revoked, and allows exactly four things for one track of one session:
read the session title and state, upload hashed segments, list what was received,
and complete the track. It cannot read the transcript, other tracks, or anything
else — a clerk's or colleague's phone gets a microphone, not access to the matter.

Registry: each issued mic is recorded on the session (`capture.room_mics`) so the
owner sees who joined and can revoke a mic. Presence (last seen, segments) is
kept in the shared kv_store for the live status dots only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

POSITIONS: dict[str, str] = {
    "bench": "Bench",
    "witness": "Witness box",
    "counsel_applicant": "Counsel for the Applicant",
    "counsel_respondent": "Counsel for the Respondent",
    "gallery": "Gallery",
    "client": "Client side",
    "table": "Table",
}
# What a speaker who is loudest on a mic at this position most likely is.
POSITION_ROLES: dict[str, str] = {
    "bench": "judge",
    "witness": "witness",
    "counsel_applicant": "counsel_applicant",
    "counsel_respondent": "counsel_respondent",
}
TOKEN_TTL_S = int(os.environ.get("HAKISCRIBE_JOIN_TTL_HOURS", "12")) * 3600
MAX_ROOM_MICS = 6
_dev_secret = secrets.token_bytes(32)


class JoinError(ValueError):
    pass


def _secret() -> bytes:
    value = os.environ.get("HAKISCRIBE_JOIN_SECRET") or os.environ.get("BACKEND_INTERNAL_SECRET")
    if value:
        return value.encode()
    logger.warning("HAKISCRIBE_JOIN_SECRET not set: room-mic links stop working when the server restarts")
    return _dev_secret


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True)
class JoinClaims:
    session_id: uuid.UUID
    track: str
    position: str
    nonce: str
    expires_at: int
    organisation_id: Optional[str]  # firm sessions only
    owner_id: Optional[str]  # firm user who issued the mic

    @property
    def scope(self) -> Optional[str]:
        return self.organisation_id


def issue_token(
    session_id: uuid.UUID, track: str, position: str, *, organisation_id: Optional[str] = None,
    owner_id: Optional[str] = None, ttl_s: int = TOKEN_TTL_S,
) -> tuple[str, JoinClaims]:
    claims = JoinClaims(
        session_id=session_id, track=track, position=position, nonce=secrets.token_hex(8),
        expires_at=int(time.time()) + ttl_s, organisation_id=organisation_id, owner_id=owner_id,
    )
    body = _b64(json.dumps({
        "s": str(claims.session_id), "t": claims.track, "p": claims.position, "n": claims.nonce,
        "x": claims.expires_at, "o": claims.organisation_id, "u": claims.owner_id,
    }, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest()[:20])
    return f"{body}.{sig}", claims


def verify_token(token: str) -> JoinClaims:
    try:
        body, sig = token.split(".", 1)
    except ValueError as exc:
        raise JoinError("This room-mic link is not valid") from exc
    expected = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest()[:20])
    if not hmac.compare_digest(sig, expected):
        raise JoinError("This room-mic link is not valid")
    try:
        data = json.loads(_unb64(body))
        claims = JoinClaims(
            session_id=uuid.UUID(data["s"]), track=str(data["t"]), position=str(data["p"]), nonce=str(data["n"]),
            expires_at=int(data["x"]), organisation_id=data.get("o"), owner_id=data.get("u"),
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise JoinError("This room-mic link is not valid") from exc
    if claims.expires_at < time.time():
        raise JoinError("This room-mic link has expired. Ask for a new QR code.")
    return claims


# ---------------------------------------------------------------------------
# Registry (lives in the session's capture metadata)
# ---------------------------------------------------------------------------


def registry(capture: Optional[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return dict((capture or {}).get("room_mics") or {})


def merge_entry(capture: Optional[dict[str, Any]], entry: dict[str, Any]) -> dict[str, Any]:
    out = dict(capture or {})
    mics = registry(out)
    mics[entry["nonce"]] = {**mics.get(entry["nonce"], {}), **entry}
    out["room_mics"] = mics
    return out


def merge_revoked(capture: Optional[dict[str, Any]], nonce: str) -> dict[str, Any]:
    out = dict(capture or {})
    mics = registry(out)
    if nonce in mics:
        mics[nonce] = {**mics[nonce], "revoked": True}
    out["room_mics"] = mics
    return out


def check_live(claims: JoinClaims, capture: Optional[dict[str, Any]]) -> dict[str, Any]:
    entry = registry(capture).get(claims.nonce)
    if not entry or entry.get("track") != claims.track:
        raise JoinError("This room mic is not part of the session any more")
    if entry.get("revoked"):
        raise JoinError("This room mic was removed by the session owner")
    return entry


def next_track(capture: Optional[dict[str, Any]], position: str) -> str:
    """Track id for a new mic at this position: 'witness', then 'witness_2'…"""
    if position not in POSITIONS:
        raise JoinError(f"Unknown position {position!r}")
    taken = {e.get("track") for e in registry(capture).values()} | {"primary"}
    taken |= set(((capture or {}).get("tracks") or {}).keys())
    if position not in taken:
        return position
    for n in range(2, 20):
        candidate = f"{position}_{n}"
        if candidate not in taken:
            return candidate
    raise JoinError("Too many mics at this position")


def active_count(capture: Optional[dict[str, Any]]) -> int:
    return sum(1 for e in registry(capture).values() if not e.get("revoked"))


def app_url(join_base: str, path: str) -> str:
    parsed = urlparse(join_base or "")
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise JoinError("join_base must be the app's http(s) origin")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def join_url(join_base: str, token: str) -> str:
    return app_url(join_base, f"/join/{token}")


def qr_svg(text: str) -> str:
    import segno  # type: ignore[import-not-found]

    buffer = io.BytesIO()
    segno.make(text, error="m").save(buffer, kind="svg", scale=6, border=2, xmldecl=False, dark="#0b3b2e")
    return buffer.getvalue().decode()


# ---------------------------------------------------------------------------
# Presence (in memory; only drives the owner's status dots)
# ---------------------------------------------------------------------------

_TRACK_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_PRESENCE_TTL_S = 6 * 3600


def touch(nonce: str, **fields: Any) -> None:
    """Shared across instances (kv_store), so any server can answer the owner's list."""
    from app.services import kv_store

    kv_store.update(f"presence:{nonce}", {**fields, "last_seen_ms": int(time.time() * 1000)}, _PRESENCE_TTL_S)


def presence(nonce: str) -> dict[str, Any]:
    from app.services import kv_store

    entry = dict(kv_store.get(f"presence:{nonce}") or {})
    seen = entry.get("last_seen_ms")
    entry["online"] = bool(seen and time.time() * 1000 - seen < 20_000)
    return entry


# ---------------------------------------------------------------------------
# Short join codes: for a phone that cannot scan (old camera, cracked lens, no QR app).
# Typed at <app>/j as e.g. "K7M 2QX". 31^6 ≈ 887 million codes, each live only while
# its mic is, and lookups are rate-limited per client.
# ---------------------------------------------------------------------------

CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"  # no 0/O, 1/I/L
CODE_LENGTH = 6
_code_attempts: dict[str, list[float]] = {}
CODE_LOOKUPS_PER_MINUTE = 20


def normalise_code(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", text or "").upper()


def issue_code(token: str, expires_at_s: int) -> str:
    from app.services import kv_store

    ttl = max(60, expires_at_s - time.time())
    for _ in range(8):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        if kv_store.get(f"joincode:{code}") is None:
            kv_store.put(f"joincode:{code}", {"token": token}, ttl)
            return code
    raise JoinError("Could not make a join code; try again")


def resolve_code(code: str, client: str = "anon") -> Optional[str]:
    from app.services import kv_store

    now = time.time()
    recent = [t for t in _code_attempts.get(client, []) if now - t < 60]
    if len(recent) >= CODE_LOOKUPS_PER_MINUTE:
        raise JoinError("Too many tries. Wait a minute and check the code.")
    recent.append(now)
    _code_attempts[client] = recent
    code = normalise_code(code)
    if len(code) != CODE_LENGTH or any(ch not in CODE_ALPHABET for ch in code):
        return None
    item = kv_store.get(f"joincode:{code}")
    return (item or {}).get("token")


def drop_code(code: Optional[str]) -> None:
    from app.services import kv_store

    if code:
        kv_store.delete(f"joincode:{normalise_code(code)}")


def format_code(code: str) -> str:
    return f"{code[:3]} {code[3:]}" if len(code) == CODE_LENGTH else code


def public_entry(entry: dict[str, Any], capture: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Registry entry + presence + upload status for the owner's list (never the token)."""
    track = entry.get("track")
    done = bool(((capture or {}).get("tracks") or {}).get(track))
    return {k: v for k, v in entry.items() if k != "token"} | {"presence": presence(entry["nonce"]), "uploaded": done}


def state(capture: Optional[dict[str, Any]]) -> str:
    return "stopped" if (capture or {}).get("room_mics_state") == "stopped" else "recording"
