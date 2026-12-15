"""Webhooks reached through the public tunnel (PUBLIC_BASE_URL):

* POST /webhooks/ack       ElevenLabs agent tool body: {"bed": "04", "incident_id": "<alert id>"},
                            header x-silentsignal-token: <WEBHOOK_SECRET>
* POST /webhooks/telegram  Telegram webhook mode (optional; long polling is used by default),
                            header X-Telegram-Bot-Api-Secret-Token: <WEBHOOK_SECRET>
"""
from __future__ import annotations

import hmac
import logging

from fastapi import APIRouter, Header, HTTPException, Request

from silentsignal.config import settings

log = logging.getLogger(__name__)


def _check(token: str | None) -> None:
    secret = settings.webhook_secret
    if not secret:
        if settings.mock_apis:
            return  # local demo without a secret
        raise HTTPException(503, "WEBHOOK_SECRET is not set")
    if not token or not hmac.compare_digest(token, secret):
        raise HTTPException(401, "bad token")


def make_router(get_ward) -> APIRouter:
    r = APIRouter()

    @r.post("/webhooks/ack")
    async def ack(request: Request, x_silentsignal_token: str | None = Header(default=None)):
        _check(x_silentsignal_token)
        try:
            body = await request.json()
        except Exception:
            body = {}
        bed = str(body.get("bed") or settings.live_bed).strip()
        bed = bed.zfill(2) if bed.isdigit() else bed
        who = str(body.get("by") or body.get("callee") or "nurse (phone)")
        incident_id = body.get("incident_id")
        ok = bool(isinstance(incident_id, str) and incident_id and
                  get_ward().acknowledge(bed, by=who, channel="phone", incident_id=incident_id))
        log.info("phone ack for bed %s: %s", bed, ok)
        return {"ok": ok, "bed": bed, "message": "Alert acknowledged. Thank you." if ok else "No active alert for this bed."}

    @r.post("/webhooks/telegram")
    async def telegram(request: Request, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
        _check(x_telegram_bot_api_secret_token)
        upd = await request.json()
        cq = upd.get("callback_query") or {}
        data = str(cq.get("data", ""))
        chat = str(((cq.get("message") or {}).get("chat") or {}).get("id", ""))
        prefix, bed, incident_id = (data.split(":", 2) + ["", ""])[:3]
        if prefix == "ack" and incident_id and chat == str(settings.telegram_chat_id):
            who = (cq.get("from") or {}).get("first_name") or "telegram user"
            get_ward().acknowledge(bed, by=who, channel="telegram", incident_id=incident_id)
        return {"ok": True}

    return r
