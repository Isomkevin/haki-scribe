"""Stand-ins for HakiChain's hakiscribe-ingress and Keystone's API, for browser E2E runs.

Same request/response shapes as the real services (hakichain-demo-suite
supabase/functions/hakiscribe-ingress and KeyStone apps/api), stored in memory.

  uvicorn fake_platforms:app --port 8100
  HAKICHAIN_API_BASE=http://127.0.0.1:8100/hakichain HAKICHAIN_SUPABASE_ANON_KEY=anon
  KEYSTONE: API URL http://127.0.0.1:8100/keystone/api, key ks_live_e2e
  GET  /inspect            what each platform received
  POST /keystone/flush     confirm every pending Keystone record (one ledger batch)
"""

import re
import uuid

from fastapi import FastAPI, HTTPException, Request

app = FastAPI()
STATE = {"hakichain": [], "keystone": {}}
TOKEN = "hkc_e2e_token"


@app.post("/hakichain")
async def hakichain(request: Request):
    if request.headers.get("authorization") != f"Bearer {TOKEN}" or not request.headers.get("apikey"):
        raise HTTPException(status_code=401, detail="Invalid token")
    body = await request.json()
    action = body.get("action")
    STATE["hakichain"].append(body)
    if action == "me":
        return {"user_id": "u-1", "account": "advocate@firm.test"}
    if action == "finalize_transcript":
        if not (body.get("workspace_id") or body.get("client_id")):
            return {"error": "workspace_id or client_id required"}
        return {"ok": True, "hearing_id": "hc-hearing-1", "workspace_id": body.get("workspace_id") or "ws-e2e",
                "client_id": body.get("client_id") or "c-e2e",
                "workspace_url": f"https://hakichain.test/workspace?ws={body.get('client_id') or 'c-e2e'}",
                "contract_version": "2026-11"}
    if action == "list_matters":
        return {"matters": [{"workspace_id": "ws-e2e", "client_id": "c-e2e", "name": "ELC 112 of 2025", "client": "Wanjiru"}]}
    return {"ok": True, "client_id": "c-e2e", "workspace_id": "ws-e2e", "workspace_url": "https://hakichain.test/workspace?ws=c-e2e"}


def _auth(request: Request):
    if request.headers.get("authorization") != "Bearer ks_live_e2e":
        raise HTTPException(status_code=401, detail="Invalid API key")


@app.post("/keystone/api/v1/records")
async def ks_create(request: Request):
    _auth(request)
    body = await request.json()
    if not re.fullmatch(r"[0-9a-f]{64}", body.get("fingerprint", "")):
        raise HTTPException(status_code=400, detail="fingerprint: 64 hex characters")
    for rec in STATE["keystone"].values():
        if rec["externalRef"] == body.get("externalRef"):
            return rec
    rid = str(uuid.uuid4())
    STATE["keystone"][rid] = {"id": rid, "status": "pending", "fingerprint": body["fingerprint"], "anchor": None,
                              "title": body.get("title"), "externalRef": body.get("externalRef"),
                              "credentialType": body.get("credentialType"), "anchorTarget": body.get("anchor") or "stellar"}
    return STATE["keystone"][rid]


@app.get("/keystone/api/v1/records/{rid}")
async def ks_get(rid: str, request: Request):
    _auth(request)
    return STATE["keystone"][rid]


@app.get("/keystone/api/v1/orgs/current/stats")
async def ks_stats(request: Request):
    _auth(request)
    return {"total": len(STATE["keystone"])}


@app.post("/keystone/flush")
async def ks_flush():
    for rec in STATE["keystone"].values():
        rec["status"] = "anchored"
        rec["anchor"] = {"chain": "stellar", "network": "testnet", "txid": "e2e" + rec["id"][:8],
                         "explorerUrl": f"https://stellar.expert/explorer/testnet/tx/e2e{rec['id'][:8]}"}
    return {"anchored": len(STATE["keystone"])}


@app.get("/inspect")
async def inspect():
    return STATE
