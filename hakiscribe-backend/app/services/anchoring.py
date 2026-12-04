"""Record-integrity anchoring as a plug-in connector.

HakiScribe always keeps its own integrity evidence: a SHA-256 per 10-second segment,
a chain hash over them, and a SHA-256 of the stored file. An anchoring connector
publishes those fingerprints to a public ledger so anyone can later prove the
recording (or the record transcript) existed unchanged at that time.

Providers implement `AnchorProvider`. Keystone is the first; it is used only when the
"keystone" connector is set up (Settings → Connectors) or KEYSTONE_API_URL and
KEYSTONE_API_KEY are set. With no provider, everything still works: anchoring simply
reports "not connected".

Keystone API used (KeyStone apps/api):
  POST /v1/records          {fingerprint, title, credentialType, metadata, visibility,
                             anchor?, externalRef}  → record (201 created / 200 existing)
  GET  /v1/records/:id      → {status: pending|submitted|anchored|revoked, anchor{...}}
  GET  /v1/orgs/current/stats → record counts for the API key's org (connector check)
  Webhook record.anchored   header Keystone-Signature: t=<unix>,v1=<hmac_sha256(secret, t.body)>
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

import httpx

logger = logging.getLogger(__name__)


@dataclass
class AnchorReceipt:
    provider: str
    record_id: str
    status: str  # pending | submitted | anchored | revoked | failed
    fingerprint: str
    anchor: Optional[dict[str, Any]] = None  # chain, network, txid, explorerUrl, timestamp…
    verify_url: Optional[str] = None
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider, "record_id": self.record_id, "status": self.status,
            "fingerprint": self.fingerprint, "anchor": self.anchor, "verify_url": self.verify_url,
            "checked_at": int(time.time() * 1000), **self.extra,
        }


class AnchorError(RuntimeError):
    pass


class AnchorProvider(Protocol):
    name: str

    async def anchor(self, *, fingerprint: str, title: str, kind: str, metadata: dict[str, Any],
                     external_ref: str) -> AnchorReceipt: ...

    async def status(self, record_id: str, fingerprint: str) -> AnchorReceipt: ...


def _flat(metadata: dict[str, Any]) -> dict[str, Any]:
    """Keystone metadata values must be scalars and the whole object ≤ 8 KB."""
    out: dict[str, Any] = {}
    for key, value in metadata.items():
        if value is None or isinstance(value, (str, int, float, bool)):
            out[str(key)[:60]] = value if not isinstance(value, str) else value[:300]
    return out


class KeystoneProvider:
    name = "keystone"

    def __init__(self, base_url: str, api_key: str, *, anchor_target: Optional[str] = None,
                 visibility: str = "private", web_url: Optional[str] = None, timeout: float = 20):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.anchor_target = anchor_target or None
        self.visibility = visibility if visibility in {"public", "private"} else "private"
        self.web_url = (web_url or "").rstrip("/") or None
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def _receipt(self, body: dict[str, Any], fingerprint: str) -> AnchorReceipt:
        record_id = str(body.get("id") or "")
        verify_url = f"{self.web_url}/r/{record_id}" if self.web_url and record_id else None
        return AnchorReceipt(
            provider=self.name, record_id=record_id, status=str(body.get("status") or "pending"),
            fingerprint=str(body.get("fingerprint") or fingerprint), anchor=body.get("anchor") or None,
            verify_url=verify_url, extra={"anchor_target": body.get("anchorTarget")},
        )

    async def _call(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.request(method, f"{self.base_url}{path}", headers=self._headers(), **kwargs)
        except httpx.HTTPError as exc:
            raise AnchorError(f"Keystone unreachable: {exc}") from exc
        if resp.status_code >= 400:
            try:
                body = resp.json()
                detail = body.get("message") or body.get("error") or resp.text
            except ValueError:
                detail = resp.text
            raise AnchorError(f"Keystone {resp.status_code}: {str(detail)[:200]}")
        return resp.json() if resp.content else {}

    async def anchor(self, *, fingerprint: str, title: str, kind: str, metadata: dict[str, Any],
                     external_ref: str) -> AnchorReceipt:
        payload: dict[str, Any] = {
            "fingerprint": fingerprint,
            "title": title[:300],
            "credentialType": kind[:100],
            "metadata": _flat(metadata),
            "visibility": self.visibility,
            "externalRef": external_ref[:200],  # idempotent: the same ref returns the same record
        }
        if self.anchor_target:
            payload["anchor"] = self.anchor_target
        return self._receipt(await self._call("POST", "/v1/records", json=payload), fingerprint)

    async def status(self, record_id: str, fingerprint: str) -> AnchorReceipt:
        return self._receipt(await self._call("GET", f"/v1/records/{record_id}"), fingerprint)

    async def check(self) -> dict[str, Any]:
        stats = await self._call("GET", "/v1/orgs/current/stats")  # needs records:read
        total = stats.get("total") if isinstance(stats, dict) else None
        return {"ok": True, "account": f"{total} records" if isinstance(total, int) else "Connected"}


def _creds() -> dict[str, Any]:
    try:
        from app.services import integrations

        return dict(integrations.get_creds("keystone") or {})
    except Exception:  # noqa: BLE001
        return {}


def provider() -> Optional[AnchorProvider]:
    """The configured anchoring provider, or None (standalone: hashes kept locally only)."""
    creds = _creds()
    base = str(creds.get("base_url") or os.environ.get("KEYSTONE_API_URL") or "").strip()
    key = str(creds.get("api_key") or os.environ.get("KEYSTONE_API_KEY") or "").strip()
    if not base or not key:
        return None
    return KeystoneProvider(
        base, key,
        anchor_target=str(creds.get("anchor_target") or os.environ.get("KEYSTONE_ANCHOR_TARGET") or "").strip() or None,
        visibility=str(creds.get("visibility") or os.environ.get("KEYSTONE_VISIBILITY") or "private"),
        web_url=str(creds.get("web_url") or os.environ.get("KEYSTONE_WEB_URL") or "").strip() or None,
    )


def configured() -> bool:
    return provider() is not None


def webhook_secret() -> str:
    return str(_creds().get("webhook_secret") or os.environ.get("KEYSTONE_WEBHOOK_SECRET") or "").strip()


def verify_webhook(signature_header: str, body: bytes, *, tolerance_s: int = 600) -> bool:
    """Keystone-Signature: t=<unix>,v1=<hex hmac_sha256(secret, f"{t}.{body}")>."""
    secret = webhook_secret()
    if not secret:
        return False
    parts = dict(item.split("=", 1) for item in (signature_header or "").split(",") if "=" in item)
    try:
        stamp = int(parts.get("t", ""))
    except ValueError:
        return False
    if abs(time.time() - stamp) > tolerance_s:
        return False
    expected = hmac.new(secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts.get("v1", ""))


def transcript_fingerprint(segments: list[dict[str, Any]]) -> tuple[str, str]:
    """Canonical text of the record transcript and its SHA-256 (what gets anchored).

    One line per passage: [start-end ms] Speaker: text. Redacted (privileged) passages are
    represented by their timing and a marker only, so the anchor never depends on — or
    reveals — privileged words, and the same transcript always hashes the same.
    """
    lines = []
    for seg in sorted(segments, key=lambda s: (int(s.get("start_ms") or 0), int(s.get("end_ms") or 0))):
        text = "[redacted]" if seg.get("redacted") else " ".join(str(seg.get("text") or "").split())
        lines.append(f"[{int(seg.get('start_ms') or 0)}-{int(seg.get('end_ms') or 0)}] {seg.get('speaker') or 'Speaker'}: {text}")
    canonical = "HakiScribe record transcript v1\n" + "\n".join(lines) + "\n"
    return canonical, hashlib.sha256(canonical.encode("utf-8")).hexdigest()
