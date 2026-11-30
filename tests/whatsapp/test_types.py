"""The WhatsApp module's own types."""
from datetime import datetime, timezone
from decimal import Decimal

from app.contracts import Decision, DecisionItem, Language
from app.whatsapp.types import ConversationState, Stage


def test_a_new_conversation_starts_idle_and_empty():
    state = ConversationState()
    assert state.stage is Stage.idle
    assert state.language is None and state.pending_decision is None and state.last_inbound_at is None


def test_the_stages_are_the_ones_in_the_architecture_map():
    assert {s.value for s in Stage} == {"idle", "awaiting_confirm", "awaiting_clarify", "menu"}


def test_a_pending_decision_survives_the_trip_through_json_with_exact_money():
    decision = Decision(action="suggest_discount", price=Decimal("14745.60"), explanation="4% off",
                        trace_id="9b2e41c7-5d0a-4f3e-9a61-2f8c0d7e1b55",
                        items=[DecisionItem(product_id=14, name="Surf Excel 1kg", qty=Decimal(24),
                                            unit_price=Decimal("640.00"), net_unit_price=Decimal("614.40"),
                                            line_total=Decimal("14745.60"))])
    state = ConversationState(stage=Stage.awaiting_confirm, language=Language.roman_ur,
                              pending_decision=decision, last_inbound_at=datetime(2026, 11, 30, 9, tzinfo=timezone.utc))

    back = ConversationState.model_validate_json(state.model_dump_json())

    assert back == state
    assert back.pending_decision.items[0].net_unit_price == Decimal("614.40")
    assert isinstance(back.pending_decision.price, Decimal)
