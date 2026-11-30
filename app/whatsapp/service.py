"""WhatsApp agent logic (Unaiza). SERVICE layer.

Understanding a message, resolving products and units, the confirm/cancel
dialogue and the reply text. Postgres goes through repository.py, Redis through
session.py and Meta through sender.py. No FastAPI, no SQL and no Redis calls here.
"""
import hashlib
import hmac
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from app.contracts import Intent, IntentItem, IntentType, Language
from app.identity import normalise_phone
from app.tasks.whatsapp_tasks import process_inbound
from app.whatsapp import embeddings, llm, prompts, repository, session
from app.whatsapp.menu import LATIN, URDU_SCRIPT, menu_parse
from app.whatsapp.sender import send_message
from app.whatsapp.types import UNITS, ConversationState, InboundMessage, Stage, StatusUpdate

log = logging.getLogger("orderwise.whatsapp")

# Intent types whose message names products; every other type has no items.
ITEM_TYPES = {IntentType.order, IntentType.reorder, IntentType.price_query, IntentType.negotiate}

SIGNATURE_PREFIX = "sha256="

# The reply to a number that is not one of this distributor's retailers (architecture map F1 step 3).
NOT_REGISTERED = "Sorry, this number is not registered with this distributor."


def verify_signature(raw_body: bytes, header: str, app_secret: str) -> bool:
    """True when `header` (X-Hub-Signature-256, "sha256=<hex>") is the HMAC-SHA256 of
    the raw request body keyed with the Meta app secret. Always False without a
    secret, because anyone can compute an HMAC with an empty key."""
    if not app_secret or not header.startswith(SIGNATURE_PREFIX):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header[len(SIGNATURE_PREFIX):].encode())


def verify_subscription(mode: Optional[str], token: Optional[str], verify_token: str) -> bool:
    """Meta's GET handshake: accept only hub.mode=subscribe carrying our verify token."""
    if not verify_token or mode != "subscribe" or token is None:
        return False
    return hmac.compare_digest(token.encode(), verify_token.encode())


# ---------------------------------------------------------------- inbound webhook
def parse_inbound(payload: dict) -> list[InboundMessage | StatusUpdate]:
    """Meta's webhook payload -> its text messages and status updates, in order.
    Leaves out echoes of our own number, other webhook fields (such as
    smb_message_echoes) and anything that is not a text message. Pure: no Redis."""
    found: list[InboundMessage | StatusUpdate] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            our_number = normalise_phone((value.get("metadata") or {}).get("display_phone_number", ""))
            for raw in value.get("messages") or []:
                if message := _inbound_message(raw, our_number):
                    found.append(message)
            for raw in value.get("statuses") or []:
                if status := _status_update(raw):
                    found.append(status)
    return found


def accept_webhook(payload: dict) -> list[InboundMessage]:
    """Runs inside the webhook request: logs the status updates and queues each
    message not received before (Meta retries deliveries). Returns what it queued."""
    queued: list[InboundMessage] = []
    for item in parse_inbound(payload):
        if isinstance(item, StatusUpdate):
            _log_status(item)
        elif not session.mark_seen(item.wamid):
            log.info("skipped %s: already received", item.wamid)
        else:
            _queue(item)
            queued.append(item)
    return queued


def handle_inbound(db: Session, msg: InboundMessage) -> None:
    """Runs on the worker for each new message: find who is writing and record the
    message in their conversation. A number that is not a retailer gets a short
    reply and nothing else happens."""
    retailer = repository.retailer_for_phone(db, msg.from_phone)
    if retailer is None:
        send_message(msg.from_phone, text=NOT_REGISTERED)
        return
    state = session.load_session(msg.from_phone)
    if state.last_inbound_at is None or msg.ts > state.last_inbound_at:
        state.last_inbound_at = msg.ts  # opens the 24-hour free-text window (G9)
    intent = understand(msg.text, state)
    if state.language is None or intent.type not in (IntentType.confirm, IntentType.cancel):
        state.language = intent.language  # a bare "haan" or "ok" doesn't switch the reply language
    session.save_session(msg.from_phone, state)
    log.info("message %s from retailer %s: %s, %s, %d item(s)", msg.wamid, retailer.id,
             intent.type.value, intent.language.value, len(intent.items))


# ---------------------------------------------------------------- understanding a message
def understand(text: str, state: ConversationState) -> Intent:
    """The retailer's message as an Intent: Groq first, the rules in menu.py when
    Groq is unavailable, slower than the timeout, or answers something unusable.
    "haan" / "nahi" count as confirm / cancel only while an order is waiting (G2)."""
    try:
        answer = llm.complete_json(prompts.INTENT_SYSTEM, prompts.intent_user_message(text, state.stage),
                                   prompts.INTENT_SCHEMA, "intent")
        intent = _intent_from_model(answer, text)
    except (llm.LLMError, KeyError, TypeError, ValueError) as exc:  # pydantic's ValidationError is a ValueError
        log.warning("intent model unavailable, using the rules fallback: %s", exc)
        intent = menu_parse(text, state)
    if intent.type in (IntentType.confirm, IntentType.cancel) and state.stage is not Stage.awaiting_confirm:
        intent = intent.model_copy(update={"type": IntentType.other})
    return intent


def _intent_from_model(answer: dict, text: str) -> Intent:
    kind = IntentType(answer["type"])
    items = []
    if kind in ITEM_TYPES:
        for raw in answer["items"]:
            query, qty, unit = (raw.get("query") or "").strip(), raw.get("qty"), raw.get("unit")
            if query:
                items.append(IntentItem(query=query, qty=qty if qty is not None and qty > 0 else None,
                                        unit=unit if unit in UNITS else None))
    return Intent(type=kind, items=items, language=_match_script(Language(answer["language"]), text), raw_text=text)


def _match_script(language: Language, text: str) -> Language:
    """The script is certain even when the model's label is not: text only in Urdu
    script is `ur`, and text with no Urdu script is never `ur`."""
    has_urdu, has_latin = bool(URDU_SCRIPT.search(text)), bool(LATIN.search(text))
    if has_urdu and not has_latin:
        return Language.ur
    if language is Language.ur and not has_urdu:
        return Language.roman_ur
    return language


# ---------------------------------------------------------------- product aliases (G10)
def refresh_aliases(db: Session) -> int:
    """Give every product an alias for its own name and embed every alias that has
    no vector yet. Run after seeding or adding products. Returns how many it embedded."""
    added = repository.add_name_aliases(db)
    pending = repository.aliases_without_embedding(db)
    repository.save_alias_embeddings(db, pending, embeddings.embed([alias.alias for alias in pending]))
    log.info("product aliases: %d name alias(es) added, %d embedded", added, len(pending))
    return len(pending)


def _queue(msg: InboundMessage) -> None:
    try:
        process_inbound.delay(msg.model_dump(mode="json"))
    except Exception:
        session.forget_seen(msg.wamid)  # so Meta's retry of this delivery is processed
        raise


def _inbound_message(raw: dict, our_number: str) -> Optional[InboundMessage]:
    sender = normalise_phone(raw.get("from", ""))
    if not sender or sender == our_number:
        return None  # an echo of a message we sent
    if raw.get("type") != "text":
        log.info("ignored a %s message from %s: only text is handled", raw.get("type"), sender)
        return None
    text = ((raw.get("text") or {}).get("body") or "").strip()
    if not raw.get("id") or not text:
        return None
    return InboundMessage(wamid=raw["id"], from_phone=sender, text=text, ts=_timestamp(raw.get("timestamp")))


def _status_update(raw: dict) -> Optional[StatusUpdate]:
    if not raw.get("id") or not raw.get("status"):
        return None
    error = None
    if raw.get("errors"):
        first = raw["errors"][0]
        error = f"{first.get('code')}: {first.get('title') or first.get('message')}"
    return StatusUpdate(wamid=raw["id"], status=raw["status"],
                        recipient_phone=normalise_phone(raw.get("recipient_id", "")),
                        ts=_timestamp(raw.get("timestamp")), error=error)


def _timestamp(value) -> datetime:
    """Meta sends Unix seconds as a string. A missing or unreadable one becomes now."""
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.now(timezone.utc)


def _log_status(status: StatusUpdate) -> None:
    if status.status == "failed":
        log.warning("message %s to %s failed: %s", status.wamid, status.recipient_phone, status.error)
    else:
        log.info("message %s to %s: %s", status.wamid, status.recipient_phone, status.status)
