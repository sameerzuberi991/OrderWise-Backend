"""WhatsApp webhook routes (Unaiza). PRESENTATION layer.

Only: check Meta's signature, parse the request, call app.whatsapp.service and
answer fast. No business rules, no SQL, no Redis and no outbound HTTP here.
"""
from fastapi import APIRouter

router = APIRouter(tags=["whatsapp"])
