"""WhatsApp agent logic (Unaiza). SERVICE layer.

Understanding a message, resolving products and units, the confirm/cancel
dialogue and the reply text. Postgres goes through repository.py, Redis through
session.py and Meta through sender.py. No FastAPI, no SQL and no Redis calls here.
"""
import hashlib
import hmac
import logging
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy.orm import Session

from app.contracts import Decision, Intent, IntentItem, IntentType, Language
from app.engine import decide
from app.identity import normalise_phone, retailer_context
from app.tasks.whatsapp_tasks import process_inbound
from app.whatsapp import embeddings, llm, prompts, replies, repository, session
from app.whatsapp.menu import LATIN, URDU_SCRIPT, ascii_digits, bare_number, menu_parse
from app.whatsapp.replies import NOT_REGISTERED, ask_text, follow_up_text
from app.whatsapp.sender import capture, send_message
from app.whatsapp.types import (UNITS, Ask, ConversationState, InboundMessage, PlacedLine, PlacedOrder, PriceFact,
                                ProductMatch, ReplyFacts, SimulateDebug, SimulateResult, Stage, StatusUpdate)

log = logging.getLogger("orderwise.whatsapp")

# Intent types whose message names products; every other type has no items.
ITEM_TYPES = {IntentType.order, IntentType.reorder, IntentType.price_query, IntentType.negotiate}

# Product matching (G10, decided 30 Nov 2026 after calibrating intfloat/multilingual-e5-small):
# take the best match only when it scores at least MATCH_THRESHOLD and beats the
# runner-up by MATCH_MARGIN; otherwise ask which product they meant.
MATCH_THRESHOLD = 0.90
MATCH_MARGIN = 0.03

SIGNATURE_PREFIX = "sha256="

# A model-written reply longer than this is not sent; WhatsApp replies here are 2-3 sentences.
MAX_REPLY_CHARS = 600
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")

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
    message, match its products and answer it (F1 steps 3-10). Returns the settled
    Intent it answered (products matched, quantities in pieces), or None when it
    replied without one: a number that is not a retailer, a message that isn't text,
    or a line that needs one question answered first (awaiting_clarify)."""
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
        if state.stage is Stage.menu:
            state.stage = Stage.idle  # the *1* on the menu counts for one message only
    if state.language is None or (intent.type not in (IntentType.confirm, IntentType.cancel)
                                  and _has_letters(msg.text)):
        state.language = intent.language  # "haan", "ok" or a bare "1" doesn't switch the reply language
    if intent.type in ITEM_TYPES and intent.items:
        try:
            items = resolve_products(db, intent.items)
            if intent.type in (IntentType.order, IntentType.reorder):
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
    reply = _respond(db, retailer, state, intent)
    session.save_session(msg.from_phone, state)
    if reply is not None:
        send_message(msg.from_phone, text=reply)
    log.info("message %s from retailer %s: %s, %s, %d item(s), now %s", msg.wamid, retailer.id,
             intent.type.value, intent.language.value, len(intent.items), state.stage.value)
    return intent


def simulate(db: Session, phone: str, text: str) -> SimulateResult:
    """/dev/simulate, the demo backup: a message typed as if `phone` sent it on WhatsApp
    goes through handle_inbound exactly as the worker runs it (same conversation in
    Redis, same orders), but the replies are returned instead of sent."""
    msg = InboundMessage(wamid=f"sim-{uuid.uuid4()}", from_phone=normalise_phone(phone), text=text.strip(),
                         ts=datetime.now(timezone.utc))
    with capture() as sent:
        settled = handle_inbound(db, msg)
    state = session.load_session(msg.from_phone)
    intent = settled or state.pending_intent
    named = [item.query for item in (intent.items if intent else []) if item.query]
    return SimulateResult(
        replies=[m["text"] for m in sent if m["text"] is not None],
        debug=SimulateDebug(language=state.language, stage=state.stage, intent=intent, ask=state.pending_ask,
                            matches={query: repository.match_product(db, query, k=3) for query in named},
                            decision=state.pending_decision))


# ---------------------------------------------------------------- answering (Task 7)
def _respond(db: Session, retailer, state: ConversationState, intent: Intent) -> Optional[str]:
    """The reply to a settled Intent, with the conversation state moved on to match.
    None means no reply: another worker is already placing this order."""
    lang = replies.reply_language(state.language)
    if intent.type is IntentType.confirm:
        return _confirm(db, retailer, state)
    if intent.type is IntentType.cancel:
        state.stage, state.pending_decision = Stage.idle, None
        return replies.CANCELLED[lang]
    if intent.type is IntentType.reorder or (intent.type is IntentType.order and intent.items):
        return _quote(db, retailer, state, intent)
    if intent.type is IntentType.order:   # an order that named nothing: not understood
        intent = intent.model_copy(update={"type": IntentType.other})
    return _free_reply(db, retailer, state, intent)


def _quote(db: Session, retailer, state: ConversationState, intent: Intent) -> str:
    """F1 steps 6-8: the engine prices the order and the quote waits for "haan".
    A reorder that names nothing repeats the lines of their last order."""
    lang = replies.reply_language(state.language)
    if not intent.items:
        items = repository.last_order_items(db, retailer.id)
        if not items:
            return f"{replies.NO_LAST_ORDER[lang]} {replies.HOW_TO_ORDER[lang]}"
        intent = intent.model_copy(update={"items": items})
    decision = decide(intent, retailer_context(retailer, db), db)
    if not decision.items:
        return replies.NOTHING_PRICED[lang]
    state.stage, state.pending_decision = Stage.awaiting_confirm, decision
    return replies.render_reply(decision, lang)


def _confirm(db: Session, retailer, state: ConversationState) -> Optional[str]:
    """F1 step 10: "haan" turns the waiting quote into an order, and the reply says
    how the order differs from the quote, if it does (stock, or a different price
    while place_order still charges the list price)."""
    lang = replies.reply_language(state.language)
    decision = state.pending_decision
    state.stage, state.pending_decision = Stage.idle, None
    if decision is None or not decision.items:
        return f"{replies.NOTHING_TO_CONFIRM[lang]} {replies.HOW_TO_ORDER[lang]}"
    if not session.claim_decision(decision.trace_id):
        log.info("quote %s is already being placed; this confirm gets no reply", decision.trace_id)
        return None
    try:
        order_id, added, skipped = repository.create_order(db, retailer.id, decision)
    except Exception:
        session.release_decision(decision.trace_id)   # so the retailer's next "haan" can try again
        raise
    return replies.receipt_text(placed_order(decision, order_id, added, skipped), lang)


def placed_order(decision: Decision, order_id: Optional[int], added: list[dict], skipped: list[dict]) -> PlacedOrder:
    """What place_order did, line by line next to the quote."""
    quoted: dict[int, tuple[int, Decimal]] = {}
    for item in decision.items:   # place_order merges repeated products, so the quote is merged too
        qty, price = quoted.get(item.product_id, (0, item.net_unit_price))
        quoted[item.product_id] = (qty + int(item.qty), price)
    lines = []
    for line in added:
        quoted_qty, quoted_price = quoted.get(line["product_id"], (line["requested"], line["unit_price"]))
        lines.append(PlacedLine(name=line["name"], quoted_qty=quoted_qty, quoted_price=quoted_price,
                                qty=line["quantity"], price=line["unit_price"]))
    for line in skipped:
        quoted_qty, quoted_price = quoted.get(line["product_id"], (0, Decimal(0)))
        lines.append(PlacedLine(name=line["name"], quoted_qty=quoted_qty, quoted_price=quoted_price,
                                reason=line["reason"]))
    total = sum((Decimal(line.price) * line.qty for line in lines if line.price is not None), Decimal(0))
    return PlacedOrder(order_id=order_id, total=total, lines=lines)


def _free_reply(db: Session, retailer, state: ConversationState, intent: Intent) -> str:
    """A greeting, khata or price question, haggling or a message not understood:
    Groq writes a short reply from our own facts (decided 30 Nov 2026), checked by
    reply_problem; the fixed text in replies.py goes out when Groq can't be used."""
    kind, lang = intent.type, replies.reply_language(state.language)
    facts = ReplyFacts(shop=retailer.name)
    if kind is IntentType.khata_query:
        facts.khata_balance = retailer_context(retailer, db).khata_balance
    elif kind in (IntentType.price_query, IntentType.negotiate):
        if intent.items:
            facts.prices = _price_facts(db, _price_quote(db, retailer, intent))
        elif kind is IntentType.negotiate and state.pending_decision is not None:
            facts.prices = _price_facts(db, state.pending_decision)
    reply = _model_reply(kind, lang, facts, intent.raw_text) or replies.fallback_reply(kind, facts, lang)
    if kind in (IntentType.greeting, IntentType.other) and state.stage is Stage.idle:
        state.stage = Stage.menu   # the reply offers *1* to repeat the last order
    return reply


def _price_quote(db: Session, retailer, intent: Intent) -> Decision:
    """The engine's prices for the items asked about: priced as an order would be,
    so offers count (decided 30 Nov 2026), but never kept or placed. A line with no
    amount is priced for one piece."""
    items = [item if item.qty is not None else item.model_copy(update={"qty": Decimal(1), "unit": "piece"})
             for item in intent.items]
    return decide(intent.model_copy(update={"type": IntentType.order, "items": items}),
                  retailer_context(retailer, db), db)


def _price_facts(db: Session, decision: Decision) -> list[PriceFact]:
    products = repository.products_by_id(db, [item.product_id for item in decision.items])
    facts = []
    for item in decision.items:
        pack = getattr(products.get(item.product_id), "pack_size", None)
        asked = int(item.qty) if item.qty > 1 else None
        facts.append(PriceFact(
            product=item.name, per_piece=item.net_unit_price,
            list_per_piece=item.unit_price if item.unit_price > item.net_unit_price else None,
            pack_size=pack, per_carton=item.net_unit_price * pack if pack else None,
            pieces=asked, total=item.line_total if asked else None))
    return facts


def _model_reply(kind: IntentType, lang: Language, facts: ReplyFacts, text: str) -> Optional[str]:
    """Groq's reply, or None when Groq is unavailable or its reply fails the guard."""
    user = prompts.reply_user_message(kind, lang, facts, text)
    try:
        reply = str(llm.complete_json(prompts.REPLY_SYSTEM, user, prompts.REPLY_SCHEMA, "reply")["reply"]).strip()
    except (llm.LLMError, KeyError, TypeError, ValueError) as exc:
        log.warning("reply model unavailable, sending the fixed reply: %s", exc)
        return None
    problem = reply_problem(reply, lang, prompts.REPLY_SYSTEM + user)
    if problem:
        log.warning("model reply rejected (%s), sending the fixed reply: %r", problem, reply)
        return None
    return reply


def reply_problem(reply: str, language: Language, given: str) -> Optional[str]:
    """Why a model-written reply must not be sent, or None when it may be. `given` is
    everything the model was shown: every number in the reply must come from it."""
    if not reply:
        return "empty"
    if len(reply) > MAX_REPLY_CHARS:
        return "too long"
    if re.search(r"https?://|www\.", reply, re.IGNORECASE):
        return "a link"
    unknown = _numbers(reply) - _numbers(given)
    if unknown:
        return f"numbers not in the facts: {sorted(unknown)}"
    has_urdu = bool(URDU_SCRIPT.search(ascii_digits(reply)))   # Urdu digits are not Urdu words
    if language is Language.ur and not has_urdu:
        return "not in Urdu script"
    if language is not Language.ur and has_urdu:
        return "Urdu script in a Latin-letter reply"
    return None


def _numbers(text: str) -> set[str]:
    """Each number in the text, written plainly: "Rs 18,720.00" and "۱۸۷۲۰" are both "18720"."""
    found = set()
    for raw in _NUMBER.findall(ascii_digits(text)):
        value = Decimal(raw.replace(",", "")).normalize()
        found.add(f"{value:f}")
    return found


def _has_letters(text: str) -> bool:
    return bool(LATIN.search(text) or URDU_SCRIPT.search(text))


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
    "haan" / "nahi" count as confirm / cancel only while an order is waiting (G2),
    and a bare 1 repeats the last order right after a reply that offered it."""
    if state.stage is Stage.menu and bare_number(text) == 1:
        return menu_parse(text, state)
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
