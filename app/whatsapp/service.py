"""WhatsApp agent logic (Unaiza). SERVICE layer.

Understanding a message, resolving products and units, the confirm/cancel
dialogue and the reply text. Postgres goes through repository.py, Redis through
session.py and Meta through sender.py. No FastAPI, no SQL and no Redis calls here.
"""
import hashlib
import hmac
import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy.orm import Session

from app.contracts import Intent, IntentItem, IntentType, Language
from app.identity import normalise_phone
from app.tasks.whatsapp_tasks import process_inbound
from app.whatsapp import embeddings, llm, prompts, repository, session
from app.whatsapp.menu import LATIN, URDU_SCRIPT, bare_number, menu_parse
from app.whatsapp.replies import NOT_REGISTERED, ask_text, follow_up_text
from app.whatsapp.sender import send_message
from app.whatsapp.types import (UNITS, Ask, ConversationState, InboundMessage, ProductMatch, Stage,
                                StatusUpdate)

log = logging.getLogger("orderwise.whatsapp")

# Intent types whose message names products; every other type has no items.
ITEM_TYPES = {IntentType.order, IntentType.reorder, IntentType.price_query, IntentType.negotiate}

# Product matching (G10, decided 30 Nov 2026 after calibrating intfloat/multilingual-e5-small):
# take the best match only when it scores at least MATCH_THRESHOLD and beats the
# runner-up by MATCH_MARGIN; otherwise ask which product they meant.
MATCH_THRESHOLD = 0.90
MATCH_MARGIN = 0.03

SIGNATURE_PREFIX = "sha256="

# Message types that get no reply: an emoji reaction, or a WhatsApp system notice.
# Every other type that isn't text (voice note, photo, sticker ...) gets a follow-up question.
NOT_ANSWERED = {"reaction", "system"}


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


def handle_inbound(db: Session, msg: InboundMessage) -> Optional[Intent]:
    """Runs on the worker for each new message: find who is writing, understand the
    message and match its products. Returns the settled Intent (products matched,
    quantities in pieces), or None when it replied instead: a number that is not a
    retailer, or a line that needs one question answered first (awaiting_clarify)."""
    retailer = repository.retailer_for_phone(db, msg.from_phone)
    if retailer is None:
        send_message(msg.from_phone, text=NOT_REGISTERED)
        return None
    state = session.load_session(msg.from_phone)
    if state.last_inbound_at is None or msg.ts > state.last_inbound_at:
        state.last_inbound_at = msg.ts  # opens the 24-hour free-text window (G9)
    if msg.kind != "text":  # a voice note, photo, sticker ...: ask them to type it (decided 30 Nov 2026)
        session.save_session(msg.from_phone, state)
        send_message(msg.from_phone, text=follow_up_text(msg.kind, state.language))
        log.info("message %s from retailer %s: a %s message, asked to type it", msg.wamid, retailer.id, msg.kind)
        return None
    if state.stage is Stage.awaiting_clarify:
        # A bare number answers the question; anything else is read as a new message.
        intent = _apply_answer(state, msg.text) or understand(msg.text, state)
        state.stage, state.pending_intent, state.pending_ask = Stage.idle, None, None
    else:
        intent = understand(msg.text, state)
    if state.language is None or intent.type not in (IntentType.confirm, IntentType.cancel):
        state.language = intent.language  # a bare "haan" or "ok" doesn't switch the reply language
    if intent.type in ITEM_TYPES and intent.items:
        try:
            items = resolve_products(db, intent.items)
            if intent.type is IntentType.order:
                require_quantities(db, items)
            intent = intent.model_copy(update={"items": items})
        except NeedsAnswer as need:
            state.stage, state.pending_intent, state.pending_ask = (
                Stage.awaiting_clarify, intent.model_copy(update={"items": need.items}), need.ask)
            session.save_session(msg.from_phone, state)
            send_message(msg.from_phone, text=ask_text(need.ask, state.language))
            log.info("message %s from retailer %s: asked %s about line %d", msg.wamid, retailer.id,
                     need.ask.kind, need.ask.item_index + 1)
            return None
    session.save_session(msg.from_phone, state)
    log.info("message %s from retailer %s: %s, %s, %d item(s)", msg.wamid, retailer.id,
             intent.type.value, intent.language.value, len(intent.items))
    return intent


# ---------------------------------------------------------------- products and units
class NeedsAnswer(Exception):
    """resolve_products could not settle a line: `ask` is the question for the
    retailer, `items` the lines as far as they were resolved."""
    def __init__(self, ask: Ask, items: list[IntentItem]):
        super().__init__(ask.kind)
        self.ask, self.items = ask, items


def resolve_products(db: Session, items: list[IntentItem]) -> list[IntentItem]:
    """Each line matched to a product (G10) and its quantity in whole pieces (G3).
    Lines with a product_id already keep it. Raises NeedsAnswer for the first line
    that needs the retailer: which product, the pieces in their carton, or how many."""
    resolved = list(items)
    if any(item.product_id is None for item in items) and repository.aliases_need_refresh(db):
        refresh_aliases(db)   # a re-seed or an /inventory change left names unembedded
    known = repository.products_by_id(db, [item.product_id for item in items if item.product_id])
    for index, item in enumerate(items):
        product = known.get(item.product_id)
        if product is None:
            matches = repository.match_product(db, item.query or "", k=3)
            best = accepted_match(matches)
            if best is None:
                raise NeedsAnswer(Ask(kind="which_product", item_index=index, query=item.query or "",
                                      options=matches), resolved)
            product = repository.products_by_id(db, [best.product_id])[best.product_id]
            item = resolved[index] = item.model_copy(update={"product_id": product.id})
        converted = normalise_units(item, product.pack_size)
        if converted is None:
            kind = "pack_size" if item.unit in ("carton", "peti") and not product.pack_size else "pieces"
            raise NeedsAnswer(Ask(kind=kind, item_index=index, query=item.query or product.name,
                                  product_name=product.name, unit=item.unit), resolved)
        resolved[index] = converted
    return resolved


def require_quantities(db: Session, items: list[IntentItem]) -> None:
    """An order line with no quantity is asked about in cartons, stating the carton
    size when it is known (decided 30 Nov 2026). An unknown carton size is asked
    next, once the number of cartons is in. Raises NeedsAnswer for the first such line."""
    for index, item in enumerate(items):
        if item.qty is None:
            product = repository.products_by_id(db, [item.product_id])[item.product_id]
            raise NeedsAnswer(Ask(kind="cartons", item_index=index, query=item.query or product.name,
                                  product_name=product.name, pack_size=product.pack_size,
                                  unit=item.unit if item.unit in ("carton", "peti") else "carton"), items)


def normalise_units(item: IntentItem, pack_size: Optional[int]) -> Optional[IntentItem]:
    """`item` with its quantity in whole pieces and unit "piece" (G3), or None when
    that can't be worked out: a carton or peti of unknown size, or part of a piece.
    A line with no quantity comes back unchanged."""
    if item.qty is None:
        return item
    if item.unit in ("carton", "peti"):
        per_unit = pack_size
    else:
        per_unit = 12 if item.unit == "dozen" else 1
    if not per_unit:
        return None
    pieces = item.qty * per_unit
    if pieces <= 0 or pieces != pieces.to_integral_value():
        return None
    return item.model_copy(update={"qty": pieces.to_integral_value(), "unit": "piece"})


def accepted_match(matches: list[ProductMatch]) -> Optional[ProductMatch]:
    """The best match when it is good enough to take without asking, else None."""
    if not matches or matches[0].score < MATCH_THRESHOLD:
        return None
    if len(matches) > 1 and matches[0].score - matches[1].score < MATCH_MARGIN:
        return None
    return matches[0]


def _apply_answer(state: ConversationState, text: str) -> Optional[Intent]:
    """The pending Intent with the retailer's numbered answer filled in, or None when
    the message isn't an answer to the question asked."""
    number, ask, pending = bare_number(text), state.pending_ask, state.pending_intent
    if number is None or number < 1 or ask is None or pending is None or ask.item_index >= len(pending.items):
        return None
    items = list(pending.items)
    item = items[ask.item_index]
    if ask.kind == "which_product":
        if number > len(ask.options):
            return None
        items[ask.item_index] = item.model_copy(update={"product_id": ask.options[number - 1].product_id})
    elif ask.kind == "pack_size":
        items[ask.item_index] = item.model_copy(update={"qty": item.qty * number, "unit": "piece"})
    elif ask.kind == "cartons":   # converted to pieces when the lines are resolved again
        items[ask.item_index] = item.model_copy(update={"qty": Decimal(number), "unit": ask.unit})
    else:
        items[ask.item_index] = item.model_copy(update={"qty": Decimal(number), "unit": "piece"})
    return pending.model_copy(update={"items": items})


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
    script is `ur`; text with no Urdu script is never `ur`, and code-switched text
    in Latin letters is `roman_ur`, never `mixed` (decided 30 Nov 2026)."""
    has_urdu, has_latin = bool(URDU_SCRIPT.search(text)), bool(LATIN.search(text))
    if has_urdu and not has_latin:
        return Language.ur
    if language in (Language.ur, Language.mixed) and not has_urdu:
        return Language.roman_ur
    return language


# ---------------------------------------------------------------- product aliases (G10)
def refresh_aliases(db: Session) -> int:
    """Give every product an alias for its own name and embed every alias that has
    no vector yet. resolve_products runs it whenever something is missing, so a
    re-seed or a new product needs no manual step. Returns how many it embedded."""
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
    kind = raw.get("type") or "unsupported"
    if not raw.get("id") or kind in NOT_ANSWERED:
        return None
    text = ((raw.get("text") or {}).get("body") or "").strip() if kind == "text" else ""
    if kind == "text" and not text:
        return None
    return InboundMessage(wamid=raw["id"], from_phone=sender, kind=kind, text=text,
                          ts=_timestamp(raw.get("timestamp")))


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
