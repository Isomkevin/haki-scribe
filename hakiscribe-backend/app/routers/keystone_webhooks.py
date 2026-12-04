"""Keystone webhooks → instant anchoring updates on sessions (optional; polling covers it)."""

from __future__ import annotations

import json

from fastapi import APIRouter, Header, HTTPException, Request

from app.services import anchoring, platform_sync

router = APIRouter()


@router.post("/keystone")
async def keystone_webhook(request: Request, keystone_signature: str = Header("", alias="Keystone-Signature")):
    body = await request.body()
    if not anchoring.verify_webhook(keystone_signature, body):
        raise HTTPException(status_code=401, detail="Bad or missing Keystone-Signature")
    try:
        payload = json.loads(body or b"{}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON") from exc
    event = str(payload.get("event") or "")
    if event not in {"record.anchored", "record.revoked", "record.created"}:
        return {"ok": True, "ignored": event or "no event"}
    return platform_sync.apply_webhook(event, payload.get("data") or {})
