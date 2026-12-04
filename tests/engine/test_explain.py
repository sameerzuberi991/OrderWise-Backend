"""The fixed wording the retailer reads (agreed 4 Dec 2026)."""
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.contracts import DecisionTrace, Language, TraceKind
from app.engine.explain import TemplateExplainer, describe_offer, discount_label, reminder_message, rs
from tests.engine.builders import offer

D = Decimal


@pytest.mark.parametrize("amount, text", [
    ("14745.60", "Rs 14,745.60"), ("600.00", "Rs 600"), (D("0.50"), "Rs 0.50"), ("1234567", "Rs 1,234,567")])
def test_rs(amount, text):
    assert rs(amount) == text


# ---------------------------------------------------------------- dashboard offers
def test_discount_label():
    assert discount_label(offer(discount_value=D("5.00"))) == "5% off"
    assert discount_label(offer(discount_value=D("2.50"))) == "2.5% off"
    assert discount_label(offer(discount_type="flat", discount_value=D("30.00"))) == "Rs 30 off each"


def test_describe_product_offer_with_every_condition():
    tea = offer(discount_type="flat", discount_value=D("30"), min_qty=4, segment="gold",
                ends_at=datetime(2026, 12, 25, 18, 0, tzinfo=timezone.utc))  # 23:00 PKT, still the 25th
    assert describe_offer(tea, "Danedar Black Tea 190g", targets_one_product=True) == (
        "Rs 30 off each on Danedar Black Tea 190g when you order 4 or more. For gold retailers, till 25 Dec.")


def test_describe_category_offer_shows_the_date_in_pakistan_time():
    spices = offer(product_id=None, category="spices", discount_value=D("3"), min_qty=12,
                   ends_at=datetime(2026, 12, 25, 20, 0, tzinfo=timezone.utc))  # 01:00 PKT on the 26th
    assert describe_offer(spices, "All spices", targets_one_product=False) == (
        "3% off all spices when you order 12 or more. Till 26 Dec.")


def test_describe_offer_with_no_conditions():
    assert describe_offer(offer(product_id=None, category=None), "Everything", targets_one_product=False) == (
        "4% off everything.")


# ---------------------------------------------------------------- dashboard reorder suggestion "Why?"
def _suggestion(today: str, last: str, due: str) -> DecisionTrace:
    return DecisionTrace(kind=TraceKind.engine, action="send_reminder", outcome={
        "action": "send_reminder", "today": today,
        "prediction": {"product_id": 11, "name": "Danedar Black Tea 190g", "purchases": 5, "median_gap_days": 7,
                       "usual_qty": 48, "last_ordered_on": last, "next_due_on": due, "remind_on": due}})


@pytest.mark.parametrize("today, last, due, text", [
    ("2026-12-01", "2026-11-28", "2026-12-05",
     "Aap har 7 din baad Danedar Black Tea 190g lete hain, takreeban 48. "
     "Last order 3 din pehle tha, to 5 Dec tak stock khatam ho sakta hai."),
    ("2026-12-01", "2026-11-30", "2026-12-01",
     "Aap har 7 din baad Danedar Black Tea 190g lete hain, takreeban 48. "
     "Last order kal tha, to aaj stock khatam ho sakta hai."),
    ("2026-12-01", "2026-11-20", "2026-11-27",
     "Aap har 7 din baad Danedar Black Tea 190g lete hain, takreeban 48. "
     "Last order 11 din pehle tha, to stock jald khatam hone wala hai."),
])
def test_suggestion_in_roman_urdu(today, last, due, text):
    explained = TemplateExplainer().explain(_suggestion(today, last, due), Language.roman_ur)
    assert explained.text == text
    assert (explained.model, explained.prompt_version) == (None, "explain-template-v2")


def test_suggestion_in_english():
    assert TemplateExplainer().explain(_suggestion("2026-12-01", "2026-11-26", "2026-12-03"), Language.en).text == (
        "You usually order Danedar Black Tea 190g every 7 days, about 48 at a time. "
        "Your last order was 5 days ago, so you may run out around 3 Dec.")
    assert TemplateExplainer().explain(_suggestion("2026-12-01", "2026-12-01", "2026-11-30"), Language.en).text == (
        "You usually order Danedar Black Tea 190g every 7 days, about 48 at a time. "
        "Your last order was today, so you may be running low already.")


# ---------------------------------------------------------------- the reorder reminder
def _line(name, qty, offers=()):
    """A trace outcome line; offers are (discount per piece, amount for the line)."""
    return {"name": name, "qty": qty,
            "offers": [{"name": "offer", "discount_per_piece": per, "amount": amount} for per, amount in offers]}


def _reminder(due_dates, lines, price, today="2026-12-01", shop="Bismillah Kiryana Store") -> dict:
    return {"action": "send_reminder", "today": today, "shop": shop, "price": price, "lines": lines,
            "skipped": [], "reminder": [{"next_due_on": d} for d in due_dates]}


def test_reminder_message_in_both_channel_forms():
    outcome = _reminder(["2026-12-04", "2026-12-03", "2026-12-05"],
                        [_line("Ketchup 800g", 12, [("27.50", "330.00")]), _line("Chai 190g", 5, [("30.00", "150.00")]),
                         _line("Biryani Masala", 24)], price="8757.50")
    message = reminder_message(outcome)
    assert message.params == ("Bismillah Kiryana Store", "3 Dec tak",
                              "Ketchup 800g (12 pcs), Chai 190g (5 pcs), Biryani Masala (24 pcs)",
                              "Is baar Ketchup 800g pe Rs 27.50 aur Chai 190g pe Rs 30 per piece discount hai, "
                              "aap ke Rs 480 bachenge.", "Rs 8,757.50")
    assert message.text == (
        "Assalam o Alaikum Bismillah Kiryana Store!\n"
        "Lagta hai aap ka yeh stock 3 Dec tak khatam ho jayega:\n"
        "Ketchup 800g (12 pcs), Chai 190g (5 pcs), Biryani Masala (24 pcs)\n"
        "Is baar Ketchup 800g pe Rs 27.50 aur Chai 190g pe Rs 30 per piece discount hai, aap ke Rs 480 bachenge.\n"
        "Total: Rs 8,757.50\n"
        'Order karna ho to bas "haan" likh dein, hum bhej denge.')
    trace = DecisionTrace(kind=TraceKind.engine, action="send_reminder", outcome=outcome)
    assert TemplateExplainer().explain(trace, Language.en).text == message.text  # one fixed Roman Urdu message


def test_reminder_without_offers_due_today_or_overdue():
    message = reminder_message(_reminder(["2026-11-30"], [_line("Chai 190g", 48)], price="28800.00"))
    assert message.params[1:] == ("jald", "Chai 190g (48 pcs)", "Rates aaj ke hisaab se lagaye hain.", "Rs 28,800")
    assert "Lagta hai aap ka yeh stock jald khatam ho jayega:" in message.text


def test_stacked_offers_on_one_item_add_up_per_piece():
    outcome = _reminder(["2026-12-04"], [_line("Masala", 24, [("4.50", "108.00"), ("3.00", "72.00")])], "3420.00")
    assert reminder_message(outcome).params[3] == (
        "Is baar Masala pe Rs 7.50 per piece discount hai, aap ke Rs 180 bachenge.")


def test_reminder_placeholders_never_break_lines_and_long_lists_end_at_a_whole_item():
    lines = [_line(f"Product number {i} 500g", 12) for i in range(40)]
    message = reminder_message(_reminder(["2026-12-04"], lines, "1000.00", shop="Shop\nName"))
    assert all("\n" not in p and "    " not in p for p in message.params)
    assert message.params[0] == "Shop Name"
    assert len(message.params[2]) <= 400 and message.params[2].endswith("(12 pcs)…")
