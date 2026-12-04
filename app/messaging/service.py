"""Messaging agent logic (Unaiza). SERVICE layer.

Understanding a message, resolving products and units, the confirm/cancel
dialogue and the reply text. Postgres goes through repository.py, Redis through
session.py and Meta through sender.py. No FastAPI, no SQL and no Redis calls here.
"""
import logging
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from collections.abc import AsyncIterator
from typing import Optional

from sqlalchemy.orm import Session

from app.contracts import Decision, Intent, IntentItem, IntentType, Language
from app.engine import decide
from app.identity import retailer_context
from app.messaging import embeddings, llm, prompts, replies, repository, session
from app.messaging.menu import LATIN, URDU_SCRIPT, ascii_digits, bare_number, menu_parse
from app.messaging.replies import NOT_REGISTERED, ask_text
from app.messaging.sender import capture, send_message
from app.messaging.types import (UNITS, Ask, ChatMessage, ConversationState, InboundMessage, PlacedLine, PlacedOrder,
                                 PriceFact, ProductMatch, ReplyFacts, SimulateDebug, SimulateResult, Stage)

log = logging.getLogger("orderwise.messaging")

# Intent types whose message names products; every other type has no items.
ITEM_TYPES = {IntentType.order, IntentType.reorder, IntentType.price_query, IntentType.negotiate}

# Product matching (G10, decided 30 Nov 2026 after calibrating intfloat/multilingual-e5-small):
# take the best match only when it scores at least MATCH_THRESHOLD and beats the
# runner-up by MATCH_MARGIN; otherwise ask which product they meant.
MATCH_THRESHOLD = 0.90
MATCH_MARGIN = 0.03
# Below this the best match is a product we don't sell at all: the retailer is told
# so instead of being offered unrelated products (decided 4 Dec 2026). Calibrated on
# the seeded catalogue: items we don't stock (cement, sugar, atta, daal, chicken...)
# score 0.81-0.89 against it, names and aliases of what we sell 0.90-1.00.
NOT_STOCKED_BELOW = 0.88

# A model-written reply longer than this is not sent; chat replies here are 2-3 sentences.
MAX_REPLY_CHARS = 600
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def handle_inbound(db: Session, msg: InboundMessage) -> Optional[Intent]:
    """Runs on the worker for each new message: find whose shop it is, understand the
    message, match its products and answer it (F1 steps 3-10). Returns the settled
    Intent it answered (products matched, quantities in pieces), or None when it
    replied without one: a login that is not linked to a shop, or a line that needs
    one question answered first (awaiting_clarify)."""
    retailer = repository.retailer_for_user(db, msg.user_id)
    if retailer is None:
        send_message(msg.user_id, NOT_REGISTERED, db=db)
        return None
    state = session.load_session(msg.user_id)
    if state.last_inbound_at is None or msg.ts > state.last_inbound_at:
        state.last_inbound_at = msg.ts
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
    missing: list[str] = []
    if intent.type in ITEM_TYPES and intent.items:
        kept, missing = drop_unstocked(db, intent.items)
        if not kept:   # nothing in the message is something we sell
            state.stage = Stage.idle
            session.save_session(msg.user_id, state)
            send_message(msg.user_id, replies.not_stocked_text(missing, state.language), db=db)
            log.info("message %s from retailer %s: not stocked %s", msg.message_id, retailer.id, missing)
            return None
        intent = intent.model_copy(update={"items": kept})
        try:
            items = resolve_products(db, intent.items)
            if intent.type in (IntentType.order, IntentType.reorder):
                require_quantities(db, items)
            intent = intent.model_copy(update={"items": items})
        except NeedsAnswer as need:
            state.stage, state.pending_intent, state.pending_ask = (
                Stage.awaiting_clarify, intent.model_copy(update={"items": need.items}), need.ask)
            session.save_session(msg.user_id, state)
            send_message(msg.user_id, _with_not_stocked(missing, ask_text(need.ask, state.language), state.language),
                         db=db)
            log.info("message %s from retailer %s: asked %s about line %d", msg.message_id, retailer.id,
                     need.ask.kind, need.ask.item_index + 1)
            return None
    reply = _respond(db, retailer, state, intent)
    session.save_session(msg.user_id, state)
    if reply is not None:
        reply = _with_not_stocked(missing, reply, state.language)
        send_message(msg.user_id, reply, db=db)
    log.info("message %s from retailer %s: %s, %s, %d item(s), now %s", msg.message_id, retailer.id,
             intent.type.value, intent.language.value, len(intent.items), state.stage.value)
    return intent


def chat_history(db: Session, user_id: int, before: Optional[int] = None, limit: int = 50) -> list[ChatMessage]:
    """The login's chat, oldest first (GET /messages)."""
    return repository.messages_for_user(db, user_id, before, limit)


def chat_events(user_id: int, on_subscribed=None) -> AsyncIterator[dict]:
    """New chat messages for this login as they are written, from any process (the WebSocket)."""
    return session.events(user_id, on_subscribed)


def simulate(db: Session, phone: str, text: str) -> SimulateResult:
    """/dev/simulate, the demo backup: a message typed as if the shop with this phone
    number sent it from the app. It goes through handle_inbound exactly as the worker
    runs it (the same conversation in Redis, the same orders), but the replies are
    returned instead of being written into the shop's chat."""
    retailer = repository.retailer_for_phone(db, phone)
    user = repository.user_for_retailer(db, retailer.id) if retailer else None
    if user is None:
        return SimulateResult(replies=[NOT_REGISTERED], debug=SimulateDebug())
    msg = InboundMessage(message_id=f"sim-{uuid.uuid4()}", user_id=user.id, text=text.strip(),
                         ts=datetime.now(timezone.utc))
    with capture() as sent:
        settled = handle_inbound(db, msg)
    state = session.load_session(user.id)
    intent = settled or state.pending_intent
    named = [item.query for item in (intent.items if intent else []) if item.query]
    return SimulateResult(
        replies=[m["text"] for m in sent],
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
    db.commit()   # keep the engine's decision trace; decide() does not commit
    if not decision.items:   # the engine's explanation says why (out of stock, expired, ...)
        return f"{replies.NOTHING_PRICED[lang]} {decision.explanation}".strip()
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
    decision = decide(intent.model_copy(update={"type": IntentType.order, "items": items}),
                      retailer_context(retailer, db), db)
    db.commit()   # keep the engine's decision trace; decide() does not commit
    return decision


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
def _with_not_stocked(missing: list[str], reply: str, language: Optional[Language]) -> str:
    """The reply, after a line saying which of the items asked for we don't sell."""
    return f"{replies.not_stocked_text(missing, language)}\n\n{reply}" if missing else reply


def drop_unstocked(db: Session, items: list[IntentItem]) -> tuple[list[IntentItem], list[str]]:
    """(the lines that are something we sell, the queries that are not). A line whose
    best match scores below NOT_STOCKED_BELOW is dropped; a line matched well enough
    to take without asking comes back with its product_id set, so resolve_products
    does not match it again. Lines in between are left for resolve_products to ask about."""
    if all(item.product_id is not None or not item.query for item in items):
        return list(items), []
    if repository.aliases_need_refresh(db):
        refresh_aliases(db)   # a re-seed or an /inventory change left names unembedded
    kept, missing = [], []
    for item in items:
        if item.product_id is not None or not item.query:
            kept.append(item)
            continue
        matches = repository.match_product(db, item.query, k=3)
        if not matches or matches[0].score < NOT_STOCKED_BELOW:
            missing.append(item.query)
            continue
        best = accepted_match(matches)
        kept.append(item.model_copy(update={"product_id": best.product_id}) if best else item)
    return kept, missing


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
