"""Unit tests for app.whatsapp.service. No database or network: the retailer lookup
and Groq are stubbed, Redis is the in-memory one from conftest.py, and everything
else is pure."""
import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.contracts import (Decision, DecisionAction, DecisionItem, Intent, IntentItem, IntentType, Language,
                           RetailerContext)
from app.whatsapp import llm, repository, sender, service
from app.whatsapp.service import (MATCH_MARGIN, MATCH_THRESHOLD, NOT_REGISTERED, NeedsAnswer, accept_webhook,
                                  accepted_match, handle_inbound, normalise_units, parse_inbound, resolve_products,
                                  understand, verify_signature, verify_subscription)
from app.whatsapp.service import placed_order, reply_problem, simulate
from app.whatsapp.session import load_session, save_session
from app.whatsapp.types import ConversationState, InboundMessage, ProductMatch, Stage, StatusUpdate
from tests.whatsapp import payloads as p

SECRET = "test-app-secret"
BODY = b'{"object":"whatsapp_business_account","entry":[]}'


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- verify_signature
def test_a_signature_made_with_the_app_secret_is_accepted():
    assert verify_signature(BODY, sign(BODY), SECRET)


def test_a_changed_body_or_another_secret_is_rejected():
    assert not verify_signature(BODY + b" ", sign(BODY), SECRET)
    assert not verify_signature(BODY, sign(BODY, "some-other-secret"), SECRET)


def test_a_missing_or_malformed_header_is_rejected():
    digest = sign(BODY).removeprefix("sha256=")
    for header in ("", digest, "sha1=" + digest, "sha256=", "sha256=not-hex", "sha256=é"):
        assert not verify_signature(BODY, header, SECRET), header


def test_nothing_is_accepted_without_an_app_secret():
    # Anyone can compute an HMAC with an empty key, so an unset secret rejects everything.
    assert not verify_signature(BODY, sign(BODY, ""), "")


# ---------------------------------------------------------------- verify_subscription
def test_the_handshake_needs_subscribe_mode_and_our_verify_token():
    assert verify_subscription("subscribe", "orderwise-verify", "orderwise-verify")
    assert not verify_subscription("subscribe", "wrong-token", "orderwise-verify")
    assert not verify_subscription("unsubscribe", "orderwise-verify", "orderwise-verify")
    assert not verify_subscription(None, None, "orderwise-verify")


def test_the_handshake_is_refused_when_no_verify_token_is_configured():
    assert not verify_subscription("subscribe", "", "")


# ---------------------------------------------------------------- parse_inbound (pure)
def test_a_text_message_is_parsed_with_a_normalised_phone_and_utc_time():
    [message] = parse_inbound(p.webhook(messages=[p.text("  Bhai 2 carton surf excel 1kg chahiye  ")]))
    assert message == InboundMessage(wamid="wamid.IN1", from_phone=p.RETAILER,
                                     text="Bhai 2 carton surf excel 1kg chahiye",
                                     ts=datetime.fromtimestamp(int(p.SENT_AT), tz=timezone.utc))


def test_status_updates_are_parsed_with_the_error_when_one_failed():
    failed = p.status("failed", wamid="wamid.OUT2",
                      errors=[{"code": 131047, "title": "Re-engagement message"}])
    delivered, read, fail = parse_inbound(p.webhook(statuses=[p.status("delivered"), p.status("read"), failed]))
    assert (delivered.status, read.status, fail.status) == ("delivered", "read", "failed")
    assert isinstance(delivered, StatusUpdate) and delivered.recipient_phone == p.RETAILER
    assert delivered.error is None
    assert fail.error == "131047: Re-engagement message"


def test_echoes_of_our_own_number_are_dropped():
    assert parse_inbound(p.webhook(messages=[p.text("our own reply", sender=p.OUR_NUMBER)])) == []
    assert parse_inbound(p.webhook(messages=[p.text("same, written with +", sender="+" + p.OUR_NUMBER)])) == []


def test_other_webhook_fields_are_ignored():
    assert parse_inbound(p.webhook(messages=[p.text("from the business app")], field="smb_message_echoes")) == []


def test_voice_notes_and_photos_are_kept_with_their_kind_and_no_text():
    found = parse_inbound(p.webhook(messages=[p.image(), p.audio(), p.text("haan", wamid="wamid.IN2")]))
    assert [(m.wamid, m.kind, m.text) for m in found] == [
        ("wamid.IMG1", "image", ""), ("wamid.AUD1", "audio", ""), ("wamid.IN2", "text", "haan")]


def test_reactions_and_system_notices_are_dropped():
    system = {"from": p.RETAILER, "id": "wamid.SYS1", "timestamp": p.SENT_AT, "type": "system",
              "system": {"body": "changed their number"}}
    assert parse_inbound(p.webhook(messages=[p.reaction(), system])) == []


def test_messages_with_no_id_or_only_spaces_are_dropped():
    no_id = p.text("hello")
    del no_id["id"]
    assert parse_inbound(p.webhook(messages=[no_id, p.text("   ", wamid="wamid.IN2")])) == []


def test_every_entry_and_change_is_read_in_order():
    first = p.webhook(messages=[p.text("one", wamid="wamid.1"), p.text("two", wamid="wamid.2")])
    second = p.webhook(messages=[p.text("three", wamid="wamid.3")])
    first["entry"] += second["entry"]
    assert [m.text for m in parse_inbound(first)] == ["one", "two", "three"]


def test_an_empty_or_unrelated_payload_gives_nothing():
    assert parse_inbound({}) == []
    assert parse_inbound({"object": "whatsapp_business_account", "entry": []}) == []
    assert parse_inbound(p.webhook()) == []


def test_a_missing_timestamp_becomes_the_time_it_arrived():
    raw = p.text("hello")
    del raw["timestamp"]
    before = datetime.now(timezone.utc)
    [message] = parse_inbound(p.webhook(messages=[raw]))
    assert before <= message.ts <= datetime.now(timezone.utc)


# ---------------------------------------------------------------- accept_webhook (Redis + queue)
def test_each_new_message_is_queued_once_and_a_retried_delivery_is_not(queued):
    payload = p.webhook(messages=[p.text("2 carton surf", wamid="wamid.A"), p.text("aur 1 peti", wamid="wamid.B")])
    assert [m.wamid for m in accept_webhook(payload)] == ["wamid.A", "wamid.B"]
    assert accept_webhook(payload) == []   # Meta delivering the same payload again
    assert [q["wamid"] for q in queued] == ["wamid.A", "wamid.B"]


def test_the_queued_message_is_plain_json_that_reads_back_unchanged(queued):
    [sent] = accept_webhook(p.webhook(messages=[p.text("2 carton surf")]))
    [payload] = queued
    assert InboundMessage.model_validate(json.loads(json.dumps(payload))) == sent


def test_a_message_that_cannot_be_queued_is_not_marked_seen(monkeypatch, fake_redis):
    def broker_down(_payload):
        raise ConnectionError("Redis is down")
    monkeypatch.setattr(service, "process_inbound", SimpleNamespace(delay=broker_down))
    with pytest.raises(ConnectionError):
        accept_webhook(p.webhook(messages=[p.text("haan", wamid="wamid.X")]))
    assert not fake_redis.exists("wa:seen:wamid.X")   # so Meta's retry is processed


def test_status_updates_are_logged_not_returned(queued, caplog):
    failed = p.status("failed", wamid="wamid.OUT2", errors=[{"code": 131047, "title": "Re-engagement message"}])
    with caplog.at_level(logging.INFO, logger="orderwise.whatsapp"):
        assert accept_webhook(p.webhook(statuses=[p.status("read"), failed])) == []
    assert any(r.levelno == logging.INFO and "wamid.OUT1" in r.getMessage() and "read" in r.getMessage()
               for r in caplog.records)
    assert any(r.levelno == logging.WARNING and "131047: Re-engagement message" in r.getMessage()
               for r in caplog.records)
    assert queued == []


# ---------------------------------------------------------------- handle_inbound (worker side)
SENT = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
SHOP = SimpleNamespace(id=1, name="Al-Madina Store")


def inbound(ts: datetime = SENT, sender_phone: str = p.RETAILER, text: str = "haan") -> InboundMessage:
    return InboundMessage(wamid="wamid.IN1", from_phone=sender_phone, text=text, ts=ts)


# Stand-in engine prices per piece; the products are SURF and SYRUP further down.
PRICES = {20: Decimal(780), 11: Decimal(350)}
NAMES = {20: "Surf Excel 1kg", 11: "Rose Syrup 800ml"}


def priced(intent: Intent, discount: Decimal = Decimal(0)) -> Decision:
    items = [DecisionItem(product_id=i.product_id, name=NAMES[i.product_id], qty=i.qty,
                          unit_price=PRICES[i.product_id], net_unit_price=PRICES[i.product_id] - discount,
                          line_total=(PRICES[i.product_id] - discount) * i.qty)
             for i in intent.items if i.product_id in PRICES]
    return Decision(action=DecisionAction.assist_order, items=items, price=sum(i.line_total for i in items),
                    explanation="[fake] Priced at today's list price.", trace_id=f"trace-{len(items)}")


@pytest.fixture()
def known_shop(monkeypatch):
    """Only p.RETAILER is a retailer. The engine, the khata and placing an order are
    stood in for, and what they were given is recorded on the returned object."""
    shop = SimpleNamespace(decided=[], placed=[], last_order=[], balance=Decimal("12500.00"),
                           stock={20: 1000, 11: 1000})
    monkeypatch.setattr(repository, "retailer_for_phone", lambda db, phone: SHOP if phone == p.RETAILER else None)
    monkeypatch.setattr(service, "retailer_context", lambda retailer, db: RetailerContext(
        retailer_id=SHOP.id, phone=p.RETAILER, name=SHOP.name, area="Saddar", khata_balance=shop.balance))

    def decide(intent, retailer, db):
        shop.decided.append(intent)
        return priced(intent)

    def create_order(db, retailer_id, decision):
        shop.placed.append(decision)
        added = [{"product_id": i.product_id, "name": i.name, "quantity": min(int(i.qty), shop.stock[i.product_id]),
                  "requested": int(i.qty), "unit_price": i.unit_price} for i in decision.items
                 if shop.stock[i.product_id] > 0]
        skipped = [{"product_id": i.product_id, "name": i.name, "reason": "out of stock"} for i in decision.items
                   if shop.stock[i.product_id] <= 0]
        return (101 if added else None), added, skipped

    monkeypatch.setattr(service, "decide", decide)
    monkeypatch.setattr(repository, "create_order", create_order)
    monkeypatch.setattr(repository, "last_order_items", lambda db, retailer_id: shop.last_order)
    return shop


def test_an_unknown_number_is_told_it_is_not_registered_and_nothing_is_stored(known_shop, fake_redis):
    handle_inbound(None, inbound(sender_phone="923009999999"))
    assert [(m["to"], m["text"]) for m in sender.outbox] == [("923009999999", NOT_REGISTERED)]
    assert fake_redis.keys("wa:conv:*") == []


def test_a_retailer_message_opens_the_24_hour_window(known_shop):
    handle_inbound(None, inbound())
    assert load_session(p.RETAILER).last_inbound_at == SENT


def test_an_older_message_processed_late_does_not_move_the_window_back(known_shop):
    handle_inbound(None, inbound(ts=SENT))
    handle_inbound(None, inbound(ts=SENT - timedelta(minutes=5)))
    assert load_session(p.RETAILER).last_inbound_at == SENT


def test_the_rest_of_the_conversation_is_kept(known_shop):
    save_session(p.RETAILER, ConversationState(stage=Stage.awaiting_confirm, language=Language.roman_ur))
    handle_inbound(None, inbound(text="salam"))   # a greeting does not drop a waiting order
    state = load_session(p.RETAILER)
    assert (state.stage, state.language, state.last_inbound_at) == (Stage.awaiting_confirm, Language.roman_ur, SENT)


def test_the_conversation_remembers_the_language_of_the_last_real_message(known_shop):
    handle_inbound(None, inbound())   # Groq is off in tests, so the rules read "haan" as Roman Urdu
    assert load_session(p.RETAILER).language is Language.roman_ur


def test_a_bare_yes_does_not_switch_the_reply_language(known_shop):
    save_session(p.RETAILER, ConversationState(stage=Stage.awaiting_confirm, language=Language.ur))
    handle_inbound(None, inbound())   # "haan": a confirm, in Roman Urdu
    assert load_session(p.RETAILER).language is Language.ur


# ---------------------------------------------------------------- understand (Groq stubbed)
def model_answers(monkeypatch, answer):
    """Stand in for Groq: complete_json returns `answer` (or raises it). Returns the user messages sent."""
    sent = []

    def complete_json(system, user, schema, name):
        sent.append(user)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(llm, "complete_json", complete_json)
    return sent


def test_the_models_answer_becomes_an_intent_with_the_raw_text(monkeypatch):
    model_answers(monkeypatch, {"type": "order", "language": "roman_ur",
                                "items": [{"query": " surf excel 1kg ", "qty": 2, "unit": "carton"}]})
    text = "Bhai 2 carton surf excel 1kg chahiye"
    assert understand(text, ConversationState()) == Intent(
        type=IntentType.order, language=Language.roman_ur, raw_text=text,
        items=[IntentItem(query="surf excel 1kg", qty=Decimal(2), unit="carton")])


def test_items_are_dropped_for_types_that_name_no_products(monkeypatch):
    model_answers(monkeypatch, {"type": "greeting", "language": "roman_ur",
                                "items": [{"query": "surf", "qty": 1, "unit": None}]})
    assert understand("salam", ConversationState()).items == []


def test_a_zero_qty_and_an_unknown_unit_are_cleared_and_empty_queries_dropped(monkeypatch):
    model_answers(monkeypatch, {"type": "order", "language": "en", "items": [
        {"query": "surf", "qty": 0, "unit": "box"}, {"query": "  ", "qty": 2, "unit": "carton"}]})
    [item] = understand("surf", ConversationState()).items
    assert (item.query, item.qty, item.unit) == ("surf", None, None)


def test_the_script_overrules_a_wrong_language_label(monkeypatch):
    model_answers(monkeypatch, {"type": "khata_query", "language": "ur", "items": []})
    assert understand("mera khata kitna hai?", ConversationState()).language is Language.roman_ur
    model_answers(monkeypatch, {"type": "khata_query", "language": "roman_ur", "items": []})
    assert understand("میرا کھاتہ", ConversationState()).language is Language.ur
    model_answers(monkeypatch, {"type": "order", "language": "mixed", "items": []})   # code-switched Latin text
    assert understand("Please send 2 cartons, aur rate bhi batao", ConversationState()).language is Language.roman_ur


def test_confirm_counts_only_while_an_order_is_waiting_and_the_model_is_told_the_stage(monkeypatch):
    sent = model_answers(monkeypatch, {"type": "confirm", "language": "roman_ur", "items": []})
    assert understand("haan", ConversationState(stage=Stage.awaiting_confirm)).type is IntentType.confirm
    assert understand("haan", ConversationState()).type is IntentType.other
    assert "awaiting_confirm" in sent[0] and "idle" in sent[1]


def test_when_groq_fails_the_rules_answer(monkeypatch):
    model_answers(monkeypatch, llm.LLMError("timed out"))
    intent = understand("2 carton surf excel", ConversationState())
    assert intent.type is IntentType.order and intent.items[0].query == "surf excel"


@pytest.mark.parametrize("answer", [
    {"type": "buy", "language": "en", "items": []},        # not an intent type
    {"language": "en", "items": []},                       # no type at all
    {"type": "order", "language": "en", "items": [{"query": "surf", "qty": "two", "unit": None}]},
])
def test_an_unusable_answer_also_falls_back_to_the_rules(monkeypatch, answer):
    model_answers(monkeypatch, answer)
    assert understand("2 carton surf excel", ConversationState()).type is IntentType.order


# ---------------------------------------------------------------- normalise_units (pure, G3)
def line(qty=None, unit=None, query="surf", product_id=None) -> IntentItem:
    return IntentItem(query=query, product_id=product_id, unit=unit,
                      qty=None if qty is None else Decimal(str(qty)))


@pytest.mark.parametrize("qty, unit, pack_size, pieces", [
    (2, "carton", 12, 24), ("0.5", "carton", 12, 6), (2, "peti", 4, 8), ("1.5", "dozen", None, 18),
    (3, None, None, 3), (3, "piece", 12, 3),
    (2, "carton", None, None),      # carton of unknown size
    ("0.5", "carton", 25, None),    # 12.5 pieces
    ("1.5", None, None, None),      # part of a piece
])
def test_quantities_become_whole_pieces(qty, unit, pack_size, pieces):
    result = normalise_units(line(qty, unit), pack_size)
    if pieces is None:
        assert result is None
    else:
        assert (result.qty, result.unit) == (Decimal(pieces), "piece")


def test_a_line_with_no_quantity_is_left_as_it_is():
    assert normalise_units(line(None, "carton"), 12) == line(None, "carton")


# ---------------------------------------------------------------- accepted_match (pure, G10)
def found(product_id: int, score: float, name: str = "x") -> ProductMatch:
    return ProductMatch(product_id=product_id, name=name, score=score)


def test_the_best_match_is_taken_only_when_clear():
    assert MATCH_THRESHOLD == 0.90 and MATCH_MARGIN == 0.03
    assert accepted_match([found(1, 0.95), found(2, 0.80)]).product_id == 1
    assert accepted_match([found(1, 0.90), found(2, 0.87)]).product_id == 1   # exactly at both limits
    assert accepted_match([found(1, 0.89), found(2, 0.70)]) is None            # not similar enough
    assert accepted_match([found(1, 0.96), found(2, 0.94)]) is None            # two too close to call
    assert accepted_match([found(1, 0.91)]).product_id == 1
    assert accepted_match([]) is None


# ---------------------------------------------------------------- resolve_products (repository stubbed)
SURF = SimpleNamespace(id=20, name="Surf Excel 1kg", pack_size=12)
SYRUP = SimpleNamespace(id=11, name="Rose Syrup 800ml", pack_size=None)


@pytest.fixture()
def catalogue(monkeypatch):
    """Stand-in product data. Tests put what match_product should find for a query in the dict returned."""
    matches: dict[str, list[ProductMatch]] = {}
    products = {SURF.id: SURF, SYRUP.id: SYRUP}
    monkeypatch.setattr(repository, "products_by_id", lambda db, ids: {i: products[i] for i in ids if i in products})
    monkeypatch.setattr(repository, "match_product", lambda db, query, k=3: matches.get(query, []))
    monkeypatch.setattr(repository, "aliases_need_refresh", lambda db: False)
    return matches


def test_a_clear_match_gets_its_product_and_pieces(catalogue):
    catalogue["surf excel"] = [found(SURF.id, 0.95, SURF.name), found(SYRUP.id, 0.80, SYRUP.name)]
    assert resolve_products(None, [line(2, "carton", "surf excel")]) == [
        line(24, "piece", "surf excel", product_id=SURF.id)]


@pytest.mark.parametrize("matches", [[found(SURF.id, 0.85, SURF.name)],
                                     [found(SURF.id, 0.95, SURF.name), found(SYRUP.id, 0.94, SYRUP.name)], []],
                         ids=["not-similar-enough", "too-close-to-call", "nothing-found"])
def test_an_unclear_match_asks_which_product_with_the_options(catalogue, matches):
    catalogue["surf"] = matches
    with pytest.raises(NeedsAnswer) as asked:
        resolve_products(None, [line(2, "carton", "surf")])
    assert (asked.value.ask.kind, asked.value.ask.query, asked.value.ask.options) == ("which_product", "surf", matches)


def test_a_carton_of_unknown_size_asks_for_its_pieces_and_keeps_the_product(catalogue):
    catalogue["sharbat"] = [found(SYRUP.id, 0.97, SYRUP.name)]
    with pytest.raises(NeedsAnswer) as asked:
        resolve_products(None, [line(2, "carton", "sharbat")])
    ask = asked.value.ask
    assert (ask.kind, ask.product_name, ask.unit) == ("pack_size", SYRUP.name, "carton")
    assert asked.value.items[0].product_id == SYRUP.id


def test_part_of_a_piece_asks_how_many_pieces(catalogue):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    with pytest.raises(NeedsAnswer) as asked:
        resolve_products(None, [line("1.5", None, "surf")])
    assert asked.value.ask.kind == "pieces"


def test_lines_are_settled_in_order_and_the_first_problem_is_asked(catalogue):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    with pytest.raises(NeedsAnswer) as asked:
        resolve_products(None, [line(1, "carton", "surf"), line(1, None, "cement")])
    assert asked.value.ask.item_index == 1
    assert asked.value.items[0] == line(12, "piece", "surf", product_id=SURF.id)


def test_a_line_that_already_has_its_product_is_not_matched_again(catalogue, monkeypatch):
    monkeypatch.setattr(repository, "match_product", lambda *a, **k: pytest.fail("matched again"))
    monkeypatch.setattr(repository, "aliases_need_refresh", lambda db: pytest.fail("checked with nothing to match"))
    assert resolve_products(None, [line(1, "carton", "surf", product_id=SURF.id)])[0].qty == Decimal(12)


def test_missing_vectors_are_filled_in_before_matching_and_only_then(catalogue, monkeypatch):
    catalogue["surf excel"] = [found(SURF.id, 0.95, SURF.name)]
    refreshed = []
    monkeypatch.setattr(service, "refresh_aliases", refreshed.append)
    monkeypatch.setattr(repository, "aliases_need_refresh", lambda db: True)
    resolve_products("db", [line(1, "carton", "surf excel")])
    monkeypatch.setattr(repository, "aliases_need_refresh", lambda db: False)
    resolve_products("db", [line(1, "carton", "surf excel")])
    assert refreshed == ["db"]


def test_after_a_reseed_the_first_order_matches_with_no_manual_step(db, monkeypatch):
    """The seeded test database has aliases but no vectors, as after a re-seed."""
    calls = []
    real_embed = service.embeddings.embed
    monkeypatch.setattr(service.embeddings, "embed", lambda texts: calls.append(len(texts)) or real_embed(texts))
    first = resolve_products(db, [line(1, "carton", "surf excel 1kg")])
    second = resolve_products(db, [line(1, "carton", "surf excel 1kg")])
    assert first == second and first[0].product_id is not None and first[0].qty == Decimal(12)
    assert calls[0] > 1 and calls[1:] == [1, 1]   # aliases embedded once; afterwards only the query


# ---------------------------------------------------------------- asking back and the answer (handle_inbound)
def say(text: str, n: int = 1):
    return handle_inbound(None, InboundMessage(wamid=f"wamid.C{n}", from_phone=p.RETAILER, text=text, ts=SENT))


def test_the_question_is_sent_in_their_language_and_the_order_kept_for_the_answer(known_shop, catalogue):
    catalogue["rose sharbat"] = [found(SYRUP.id, 0.97, SYRUP.name)]
    assert say("2 carton rose sharbat chahiye") is None   # nothing settled yet: a question went out
    assert [m["text"] for m in sender.outbox] == [
        "Rose Syrup 800ml ke ek carton mein kitne piece hain? Sirf number likh dein."]
    state = load_session(p.RETAILER)
    assert state.stage is Stage.awaiting_clarify
    assert state.pending_ask.kind == "pack_size" and state.pending_intent.items[0].product_id == SYRUP.id


def test_a_number_answers_the_pack_size_question(known_shop, catalogue):
    catalogue["rose sharbat"] = [found(SYRUP.id, 0.97, SYRUP.name)]
    say("2 carton rose sharbat chahiye")
    settled = say("12", 2)                     # 12 pieces a carton, 2 cartons
    assert settled.items == [line(24, "piece", "rose sharbat", product_id=SYRUP.id)]
    assert settled.raw_text == "2 carton rose sharbat chahiye"
    state = load_session(p.RETAILER)
    assert (state.stage, state.pending_intent, state.pending_ask) == (Stage.awaiting_confirm, None, None)
    assert len(sender.outbox) == 2 and sender.outbox[-1]["text"].startswith("Aap ka order:")


def test_a_number_picks_the_product_then_the_next_question_follows(known_shop, catalogue):
    catalogue["sharbat"] = [found(SURF.id, 0.86, SURF.name), found(SYRUP.id, 0.85, SYRUP.name)]
    say("2 carton sharbat chahiye")
    assert "1. Surf Excel 1kg\n2. Rose Syrup 800ml" in sender.outbox[-1]["text"]
    say("2", 2)                               # Rose Syrup: its carton size is unknown, so that is asked next
    assert load_session(p.RETAILER).pending_ask.kind == "pack_size"
    assert sender.outbox[-1]["text"].startswith("Rose Syrup 800ml ke ek carton")


@pytest.mark.parametrize("reply", ["kya?", "9"])   # not a number, or no option 9
def test_anything_but_an_answer_is_read_as_a_new_message(known_shop, catalogue, reply):
    catalogue["sharbat"] = [found(SURF.id, 0.86, SURF.name), found(SYRUP.id, 0.85, SYRUP.name)]
    say("2 carton sharbat chahiye")
    say(reply, 2)
    state = load_session(p.RETAILER)
    assert (state.pending_intent, state.pending_ask) == (None, None)
    assert len(sender.outbox) == 2 and sender.outbox[-1]["text"].startswith("Maaf kijiye, samajh nahi aaya.")


def test_a_clear_order_is_priced_and_waits_for_haan(known_shop, catalogue):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    assert say("2 carton surf chahiye").items == [line(24, "piece", "surf", product_id=SURF.id)]
    assert known_shop.decided[0].items == [line(24, "piece", "surf", product_id=SURF.id)]
    assert [m["text"] for m in sender.outbox] == [
        "Aap ka order:\n1. Surf Excel 1kg: 24 piece × Rs 780 = Rs 18,720\nTotal: *Rs 18,720*\n\n"
        "Confirm karne ke liye *haan* likhein, cancel ke liye *nahi*."]
    state = load_session(p.RETAILER)
    assert state.stage is Stage.awaiting_confirm and state.pending_decision.price == Decimal(18720)


# ---------------------------------------------------------------- an order with no quantity (decided 30 Nov)
def order_without_quantity(monkeypatch, query, intent_type="order", unit=None):
    """Groq stubbed to read the message as `intent_type` for `query` with no quantity."""
    model_answers(monkeypatch, {"type": intent_type, "language": "roman_ur",
                                "items": [{"query": query, "qty": None, "unit": unit}]})


def test_no_quantity_asks_how_many_cartons_stating_the_carton_size(known_shop, catalogue, monkeypatch):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    order_without_quantity(monkeypatch, "surf")
    assert say("surf chahiye") is None
    assert sender.outbox[-1]["text"] == ("Surf Excel 1kg: ek carton mein 12 piece hain. Kitne carton chahiye? "
                                         "Sirf number likh dein.")
    assert say("3", 2).items == [line(36, "piece", "surf", product_id=SURF.id)]


def test_no_quantity_and_unknown_carton_size_asks_both_one_at_a_time(known_shop, catalogue, monkeypatch):
    catalogue["rose sharbat"] = [found(SYRUP.id, 0.97, SYRUP.name)]
    order_without_quantity(monkeypatch, "rose sharbat")
    assert say("rose sharbat chahiye") is None
    assert sender.outbox[-1]["text"] == "Rose Syrup 800ml ke kitne carton chahiye? Sirf number likh dein."
    assert say("2", 2) is None                                     # 2 cartons ... of what size?
    assert sender.outbox[-1]["text"].startswith("Rose Syrup 800ml ke ek carton mein kitne piece")
    assert say("6", 3).items == [line(12, "piece", "rose sharbat", product_id=SYRUP.id)]


def test_a_peti_without_a_number_is_asked_in_petis(known_shop, catalogue, monkeypatch):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    order_without_quantity(monkeypatch, "surf", unit="peti")
    say("surf ki peti chahiye")
    assert "Kitne peti chahiye" in sender.outbox[-1]["text"]


@pytest.mark.parametrize("intent_type", ["price_query", "negotiate"])
def test_price_questions_and_haggling_need_no_quantity(known_shop, catalogue, monkeypatch, intent_type):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    order_without_quantity(monkeypatch, "surf", intent_type=intent_type)
    settled = say("surf ka rate?")
    assert settled.items == [line(None, None, "surf", product_id=SURF.id)]
    assert "Surf Excel 1kg: Rs 780 fi piece, 12 piece ka carton Rs 9,360" in sender.outbox[-1]["text"]


def test_a_reorder_naming_a_product_without_an_amount_is_asked_like_an_order(known_shop, catalogue, monkeypatch):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    order_without_quantity(monkeypatch, "surf", intent_type="reorder")
    assert say("wohi surf dobara") is None
    assert load_session(p.RETAILER).pending_ask.kind == "cartons"


# ---------------------------------------------------------------- voice notes and photos (decided 30 Nov)
def test_a_voice_note_is_queued_like_any_new_message(queued):
    assert [m.kind for m in accept_webhook(p.webhook(messages=[p.audio()]))] == ["audio"]
    assert queued[0]["kind"] == "audio"


def test_a_voice_note_gets_a_follow_up_question_in_the_conversations_language(known_shop):
    save_session(p.RETAILER, ConversationState(language=Language.roman_ur))
    msg = InboundMessage(wamid="wamid.V1", from_phone=p.RETAILER, kind="audio", text="", ts=SENT)
    assert handle_inbound(None, msg) is None
    assert sender.outbox[-1]["text"].startswith("Maaf kijiye, hum abhi voice note nahi sun sakte.")
    assert load_session(p.RETAILER).last_inbound_at == SENT   # it still opens the 24-hour window


def test_a_photo_from_a_new_conversation_is_answered_in_english(known_shop):
    handle_inbound(None, InboundMessage(wamid="wamid.P1", from_phone=p.RETAILER, kind="image", text="", ts=SENT))
    assert sender.outbox[-1]["text"].startswith("Thanks! We can only read typed messages for now.")


def test_a_photo_while_a_question_is_open_keeps_the_question(known_shop, catalogue):
    catalogue["rose sharbat"] = [found(SYRUP.id, 0.97, SYRUP.name)]
    say("2 carton rose sharbat chahiye")
    handle_inbound(None, InboundMessage(wamid="wamid.P2", from_phone=p.RETAILER, kind="image", text="", ts=SENT))
    assert load_session(p.RETAILER).pending_ask.kind == "pack_size"
    assert say("12", 3).items[0].qty == Decimal(24)   # the number still answers it


def test_an_unknown_number_sending_a_photo_is_told_it_is_not_registered(known_shop):
    handle_inbound(None, InboundMessage(wamid="wamid.P3", from_phone="923009999999", kind="image", text="", ts=SENT))
    assert [m["text"] for m in sender.outbox] == [NOT_REGISTERED]


# ---------------------------------------------------------------- quote, "haan" and "nahi" (Task 7)
def quote_waiting(catalogue, text="2 carton surf chahiye"):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    say(text)
    assert load_session(p.RETAILER).stage is Stage.awaiting_confirm


def test_haan_places_the_quoted_order_and_clears_it(known_shop, catalogue):
    quote_waiting(catalogue)
    say("haan", 2)
    assert [d.price for d in known_shop.placed] == [Decimal(18720)]
    assert sender.outbox[-1]["text"] == "✅ Order #101 confirm ho gaya. Total: *Rs 18,720*."
    state = load_session(p.RETAILER)
    assert (state.stage, state.pending_decision) == (Stage.idle, None)


def test_two_haan_handled_at_the_same_time_place_one_order(known_shop, catalogue):
    quote_waiting(catalogue)
    waiting = load_session(p.RETAILER)
    say("haan", 2)
    save_session(p.RETAILER, waiting)   # the second worker read the session before the first saved it
    say("haan", 3)
    assert len(known_shop.placed) == 1
    assert len(sender.outbox) == 2      # the quote and one receipt; the second "haan" gets no reply


def test_when_placing_fails_the_next_haan_tries_again(known_shop, catalogue, monkeypatch):
    quote_waiting(catalogue)
    working = repository.create_order

    def broken(*args):
        raise RuntimeError("database down")
    monkeypatch.setattr(repository, "create_order", broken)
    with pytest.raises(RuntimeError):
        say("haan", 2)
    monkeypatch.setattr(repository, "create_order", working)
    say("haan", 3)
    assert len(known_shop.placed) == 1 and sender.outbox[-1]["text"].startswith("✅ Order #101")


def test_the_receipt_says_what_stock_changed(known_shop, catalogue):
    known_shop.stock[SURF.id] = 20
    quote_waiting(catalogue)
    say("haan", 2)
    assert sender.outbox[-1]["text"] == ("✅ Order #101 confirm ho gaya. Total: *Rs 15,600*.\nQuote se tabdeeliyan:\n"
                                         "• Surf Excel 1kg: 24 ki jagah 20 piece (stock mein itna hi hai)")


def test_nothing_in_stock_means_no_order_and_says_why(known_shop, catalogue):
    known_shop.stock[SURF.id] = 0
    quote_waiting(catalogue)
    say("haan", 2)
    assert sender.outbox[-1]["text"] == "Maaf kijiye, order nahi ban saka:\n• Surf Excel 1kg: nahi lagaya (stock khatam)"


def test_a_price_different_from_the_quote_is_pointed_out(known_shop, catalogue, monkeypatch):
    monkeypatch.setattr(service, "decide", lambda intent, retailer, db: priced(intent, discount=Decimal(39)))
    quote_waiting(catalogue)
    assert "~Rs 780~ Rs 741" in sender.outbox[-1]["text"]   # the offer shows in the quote ...
    say("haan", 2)                                         # ... but place_order still charges list price
    assert "• Surf Excel 1kg: rate Rs 780 fi piece laga (Rs 741 bataya tha)" in sender.outbox[-1]["text"]


def test_nahi_drops_the_quote(known_shop, catalogue):
    quote_waiting(catalogue)
    say("nahi", 2)
    assert known_shop.placed == []
    assert sender.outbox[-1]["text"] == "Theek hai, order cancel kar diya."
    assert load_session(p.RETAILER).pending_decision is None


def test_haan_with_no_quote_says_nothing_is_waiting(known_shop):
    save_session(p.RETAILER, ConversationState(stage=Stage.awaiting_confirm, language=Language.en))
    handle_inbound(None, inbound(text="yes"))
    assert sender.outbox[-1]["text"].startswith("There is no order waiting to be confirmed. To order, type")


def test_a_new_order_while_one_waits_replaces_the_quote(known_shop, catalogue):
    quote_waiting(catalogue)
    say("3 carton surf chahiye", 2)
    assert load_session(p.RETAILER).pending_decision.price == Decimal(28080)


def test_an_order_that_names_nothing_is_read_as_not_understood(known_shop, monkeypatch):
    groq_says(monkeypatch, {"type": "order", "language": "en", "items": []})
    handle_inbound(None, inbound(text="I want to order"))
    assert known_shop.decided == []
    assert sender.outbox[-1]["text"].startswith("Sorry, I didn't understand.")


# ---------------------------------------------------------------- "wohi pichla order" and the *1* menu
def test_a_reorder_quotes_the_last_order(known_shop):
    known_shop.last_order = [IntentItem(product_id=SURF.id, qty=Decimal(24), unit="piece")]
    handle_inbound(None, inbound(text="wohi pichla order bhej do"))
    assert sender.outbox[-1]["text"].startswith("Aap ka order:\n1. Surf Excel 1kg: 24 piece × Rs 780")
    assert load_session(p.RETAILER).stage is Stage.awaiting_confirm


def test_a_reorder_with_no_past_order_says_how_to_order(known_shop):
    handle_inbound(None, inbound(text="wohi pichla order bhej do"))
    assert sender.outbox[-1]["text"] == ("Aap ka koi pichla order nahi hai. "
                                         "Order ke liye items likhein, jaise: *2 carton surf excel*.")


def test_1_after_the_menu_repeats_the_last_order_and_keeps_the_language(known_shop, monkeypatch):
    known_shop.last_order = [IntentItem(product_id=SURF.id, qty=Decimal(24), unit="piece")]
    groq_says(monkeypatch, {"type": "other", "language": "roman_ur", "items": []})   # Groq can't know what 1 means
    handle_inbound(None, inbound(text="kya scene hai bhai"))   # not understood: the menu offers *1*
    assert load_session(p.RETAILER).stage is Stage.menu
    handle_inbound(None, inbound(text="1"))
    state = load_session(p.RETAILER)
    assert (state.stage, state.language) == (Stage.awaiting_confirm, Language.roman_ur)


def test_1_without_the_menu_is_not_a_reorder(known_shop):
    known_shop.last_order = [IntentItem(product_id=SURF.id, qty=Decimal(24), unit="piece")]
    handle_inbound(None, inbound(text="1"))
    assert known_shop.decided == []


# ---------------------------------------------------------------- short replies: Groq with a guard, or fixed text
def groq_says(monkeypatch, intent: dict, reply=None):
    """Groq stubbed: the intent call answers `intent`; the reply call answers `reply`,
    or fails when it is None. Returns the user messages the reply calls were sent."""
    asked = []

    def complete_json(system, user, schema, name):
        if name == "intent":
            return intent
        asked.append(user)
        if reply is None:
            raise llm.LLMError("no reply model in this test")
        return {"reply": reply}
    monkeypatch.setattr(llm, "complete_json", complete_json)
    return asked


KHATA = {"type": "khata_query", "language": "roman_ur", "items": []}


def test_a_khata_question_is_answered_from_the_balance(known_shop, monkeypatch):
    asked = groq_says(monkeypatch, KHATA, reply="Al-Madina Store, aap ka khata baqaya Rs 12,500 hai.")
    handle_inbound(None, inbound(text="mera khata batao"))
    assert '"khata_balance": "Rs 12,500"' in asked[0]
    assert sender.outbox[-1]["text"] == "Al-Madina Store, aap ka khata baqaya Rs 12,500 hai."


def test_a_reply_with_an_invented_number_is_replaced_by_the_fixed_text(known_shop, monkeypatch, caplog):
    groq_says(monkeypatch, KHATA, reply="Aap ka baqaya Rs 15,000 hai, 5 din mein ada karein.")
    with caplog.at_level(logging.WARNING, logger="orderwise.whatsapp"):
        handle_inbound(None, inbound(text="mera khata batao"))
    assert sender.outbox[-1]["text"] == "Al-Madina Store, aap ka khata baqaya *Rs 12,500* hai."
    assert "numbers not in the facts: ['15000', '5']" in caplog.text


def test_a_reply_in_the_wrong_script_is_replaced(known_shop, monkeypatch):
    groq_says(monkeypatch, {**KHATA, "language": "ur"}, reply="Aap ka baqaya Rs 12,500 hai.")
    handle_inbound(None, inbound(text="میرا کھاتہ بتائیں"))
    assert sender.outbox[-1]["text"] == "Al-Madina Store، آپ کا کھاتہ بقایا *Rs 12,500* ہے۔"


def test_when_groq_is_down_the_khata_still_gets_the_fixed_reply(known_shop):
    known_shop.balance = Decimal(0)
    handle_inbound(None, inbound(text="mera khata batao"))   # Groq is off in tests
    assert sender.outbox[-1]["text"] == "Al-Madina Store, aap ka khata clear hai, koi baqaya nahi."


def test_a_greeting_offers_the_menu_and_its_1(known_shop, monkeypatch):
    groq_says(monkeypatch, {"type": "greeting", "language": "en", "items": []},
              reply="Hello Al-Madina Store! Type the items to order, or reply 1 to repeat your last order.")
    handle_inbound(None, inbound(text="hello"))
    assert sender.outbox[-1]["text"].startswith("Hello Al-Madina Store!")
    assert load_session(p.RETAILER).stage is Stage.menu


def test_a_price_question_is_quoted_by_the_engine_for_one_piece_and_never_kept(known_shop, catalogue, monkeypatch):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    groq_says(monkeypatch, {"type": "price_query", "language": "en",
                            "items": [{"query": "surf", "qty": None, "unit": None}]})
    handle_inbound(None, inbound(text="surf rate?"))
    [quoted] = known_shop.decided
    assert quoted.type is IntentType.order and quoted.items[0].qty == Decimal(1)
    assert sender.outbox[-1]["text"] == "Today's rates:\nSurf Excel 1kg: Rs 780 a piece, Rs 9,360 for a carton of 12"
    assert load_session(p.RETAILER).pending_decision is None


def test_a_price_question_with_an_amount_gives_its_total(known_shop, catalogue, monkeypatch):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    groq_says(monkeypatch, {"type": "price_query", "language": "en",
                            "items": [{"query": "surf", "qty": 2, "unit": "carton"}]})
    handle_inbound(None, inbound(text="2 carton surf ka kitna banega?"))
    assert sender.outbox[-1]["text"].endswith("Rs 9,360 for a carton of 12 (24 pcs: Rs 18,720)")


def test_haggling_over_a_waiting_quote_uses_its_prices(known_shop, catalogue, monkeypatch):
    quote_waiting(catalogue)
    groq_says(monkeypatch, {"type": "negotiate", "language": "roman_ur", "items": []})
    say("thora kam karo", 2)
    assert sender.outbox[-1]["text"] == ("Maaf kijiye, abhi chat par rate kam nahi ho sakta.\n"
                                         "Surf Excel 1kg: Rs 780 fi piece, 12 piece ka carton Rs 9,360 "
                                         "(24 piece: Rs 18,720)")
    assert load_session(p.RETAILER).stage is Stage.awaiting_confirm   # the quote still waits


# ---------------------------------------------------------------- reply_problem (pure)
GIVEN = 'Facts: {"shop": "Al-Madina Store", "khata_balance": "Rs 18,720.50"}, reply 1'


@pytest.mark.parametrize("reply", ["Aap ka baqaya Rs 18,720.50 hai.", "Baqaya Rs 18720.5 hai, ya 1 likhein.",
                                   "Baqaya ۱۸۷۲۰.۵ rupay hai."])
def test_a_reply_using_only_the_given_numbers_passes(reply):
    assert reply_problem(reply, Language.roman_ur, GIVEN) is None


@pytest.mark.parametrize("reply, language, problem", [
    ("", Language.en, "empty"),
    ("x" * 601, Language.en, "too long"),
    ("Pay at https://pay.example.com", Language.en, "a link"),
    ("Order 2 cartons for Rs 18,000", Language.en, "numbers not in the facts: ['18000', '2']"),
    ("Aap ka baqaya hai", Language.ur, "not in Urdu script"),
    ("آپ کا بقایا ہے", Language.roman_ur, "Urdu script in a Latin-letter reply"),
])
def test_a_reply_is_rejected_with_the_reason(reply, language, problem):
    assert reply_problem(reply, language, GIVEN) == problem


# ---------------------------------------------------------------- simulate (/dev/simulate)
def test_a_simulated_message_returns_the_replies_and_sends_nothing(known_shop, catalogue):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    result = simulate(None, "0300-1111111", " 2 carton surf chahiye ")
    assert sender.outbox == []
    assert len(result.replies) == 1 and result.replies[0].startswith("Aap ka order:\n1. Surf Excel 1kg: 24 piece")
    debug = result.debug
    assert (debug.language, debug.stage, debug.decision.price) == (Language.roman_ur, Stage.awaiting_confirm,
                                                                   Decimal(18720))
    assert debug.intent.items == [line(24, "piece", "surf", product_id=SURF.id)]
    assert debug.matches == {"surf": catalogue["surf"]}
    assert load_session(p.RETAILER).stage is Stage.awaiting_confirm   # the same conversation as WhatsApp

    assert simulate(None, p.RETAILER, "haan").replies == ["✅ Order #101 confirm ho gaya. Total: *Rs 18,720*."]


def test_a_simulated_question_shows_the_order_waiting_on_it(known_shop, catalogue):
    catalogue["rose sharbat"] = [found(SYRUP.id, 0.97, SYRUP.name)]
    debug = simulate(None, p.RETAILER, "2 carton rose sharbat chahiye").debug
    assert (debug.stage, debug.ask.kind) == (Stage.awaiting_clarify, "pack_size")
    assert debug.intent.items[0].product_id == SYRUP.id


def test_a_simulated_unknown_number_is_told_it_is_not_registered(known_shop):
    result = simulate(None, "923009999999", "salam")
    assert result.replies == [NOT_REGISTERED] and result.debug.intent is None


# ---------------------------------------------------------------- placed_order (pure)
def test_placed_order_lines_up_what_was_ordered_with_the_quote():
    quote = priced(Intent(type=IntentType.order, raw_text="x", items=[
        IntentItem(product_id=20, qty=Decimal(12)), IntentItem(product_id=20, qty=Decimal(12)),
        IntentItem(product_id=11, qty=Decimal(6))]))
    added = [{"product_id": 20, "name": "Surf Excel 1kg", "quantity": 20, "requested": 24, "unit_price": Decimal(780)}]
    skipped = [{"product_id": 11, "name": "Rose Syrup 800ml", "reason": "out of stock"}]
    placed = placed_order(quote, 7, added, skipped)
    assert (placed.order_id, placed.total) == (7, Decimal(15600))
    assert [(line.name, line.quoted_qty, line.qty, line.reason) for line in placed.lines] == [
        ("Surf Excel 1kg", 24, 20, None), ("Rose Syrup 800ml", 6, 0, "out of stock")]
