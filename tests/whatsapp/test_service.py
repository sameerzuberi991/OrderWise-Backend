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

from app.contracts import Intent, IntentItem, IntentType, Language
from app.whatsapp import llm, repository, sender, service
from app.whatsapp.service import (MATCH_MARGIN, MATCH_THRESHOLD, NOT_REGISTERED, NeedsAnswer, accept_webhook,
                                  accepted_match, handle_inbound, normalise_units, parse_inbound, resolve_products,
                                  understand, verify_signature, verify_subscription)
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


def inbound(ts: datetime = SENT, sender_phone: str = p.RETAILER) -> InboundMessage:
    return InboundMessage(wamid="wamid.IN1", from_phone=sender_phone, text="haan", ts=ts)


@pytest.fixture()
def known_shop(monkeypatch):
    """The retailer lookup, stubbed: only p.RETAILER is a retailer."""
    monkeypatch.setattr(repository, "retailer_for_phone", lambda db, phone: SHOP if phone == p.RETAILER else None)


def test_an_unknown_number_is_told_it_is_not_registered_and_nothing_is_stored(known_shop, fake_redis):
    handle_inbound(None, inbound(sender_phone="923009999999"))
    assert [(m["to"], m["text"]) for m in sender.outbox] == [("923009999999", NOT_REGISTERED)]
    assert fake_redis.keys("wa:conv:*") == []


def test_a_retailer_message_opens_the_24_hour_window_and_sends_nothing(known_shop):
    handle_inbound(None, inbound())
    assert load_session(p.RETAILER).last_inbound_at == SENT
    assert sender.outbox == []


def test_an_older_message_processed_late_does_not_move_the_window_back(known_shop):
    handle_inbound(None, inbound(ts=SENT))
    handle_inbound(None, inbound(ts=SENT - timedelta(minutes=5)))
    assert load_session(p.RETAILER).last_inbound_at == SENT


def test_the_rest_of_the_conversation_is_kept(known_shop):
    save_session(p.RETAILER, ConversationState(stage=Stage.awaiting_confirm, language=Language.roman_ur))
    handle_inbound(None, inbound())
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
    assert (state.stage, state.pending_intent, state.pending_ask) == (Stage.idle, None, None)
    assert len(sender.outbox) == 1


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
    assert (state.stage, state.pending_ask) == (Stage.idle, None)
    assert len(sender.outbox) == 1


def test_a_clear_order_comes_back_settled_with_nothing_asked(known_shop, catalogue):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    assert say("2 carton surf chahiye").items == [line(24, "piece", "surf", product_id=SURF.id)]
    assert sender.outbox == []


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


@pytest.mark.parametrize("intent_type", ["price_query", "negotiate", "reorder"])
def test_only_orders_need_a_quantity(known_shop, catalogue, monkeypatch, intent_type):
    catalogue["surf"] = [found(SURF.id, 0.97, SURF.name)]
    order_without_quantity(monkeypatch, "surf", intent_type=intent_type)
    settled = say("surf ka rate?")
    assert settled.items == [line(None, None, "surf", product_id=SURF.id)]
    assert sender.outbox == []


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
