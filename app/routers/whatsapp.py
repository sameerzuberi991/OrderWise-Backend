"""WhatsApp webhook routes (Unaiza). PRESENTATION layer.

Only: check Meta's signature, parse the request, call app.whatsapp.service and
answer fast. No business rules, no SQL, no Redis and no outbound HTTP here.
"""
import json
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse

from app.config import Settings, get_settings
from app.whatsapp.service import accept_webhook, verify_signature, verify_subscription

log = logging.getLogger("orderwise.whatsapp")

router = APIRouter(tags=["whatsapp"])

SIGNATURE_HEADER = "X-Hub-Signature-256"


@router.get("/webhook", response_class=PlainTextResponse)
def verify_webhook(mode: Optional[str] = Query(None, alias="hub.mode"),
                   token: Optional[str] = Query(None, alias="hub.verify_token"),
                   challenge: str = Query("", alias="hub.challenge"),
                   settings: Settings = Depends(get_settings)):
    """Meta's handshake when the webhook URL is saved: echo hub.challenge back."""
    if not verify_subscription(mode, token, settings.whatsapp_verify_token):
        raise HTTPException(403, "Webhook verification failed")
    return PlainTextResponse(challenge)


@router.post("/webhook")
async def receive_webhook(request: Request, settings: Settings = Depends(get_settings)):
    """Every message and status update from Meta. The signature is checked before
    anything reads the body, and the answer is immediate so Meta never retries."""
    raw_body = await request.body()
    if not verify_signature(raw_body, request.headers.get(SIGNATURE_HEADER, ""), settings.whatsapp_app_secret):
        log.warning("webhook rejected: bad or missing %s", SIGNATURE_HEADER)
        raise HTTPException(401, "Invalid signature")
    try:
        payload = json.loads(raw_body)
    except ValueError:
        raise HTTPException(400, "Body is not JSON")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Body is not a JSON object")
    accept_webhook(payload)
    return Response(status_code=200)
