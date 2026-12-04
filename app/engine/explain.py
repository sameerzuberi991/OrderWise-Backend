"""What the retailer reads, written from the decision trace only.

`TemplateExplainer` is the fixed-wording explainer: it always works, needs no
network, and is what runs until the Claude explainer lands (then it stays as
the fallback when Claude is slow or down).

Wording rules for every explainer:
- Say only what the trace's outcome supports; never invent a reason.
- Never mention the price floor. It is the distributor's private limit.
- Casual Roman Urdu with everyday English words (discount, order, stock, per
  piece, total), the way a distributor's salesman texts (agreed 4 Dec 2026).

The order reply's prices, offers and total are laid out by the chat agent
(Unaiza's render_reply), so the explanation for a quote says only *why*: why an
offer applied, how close the next one is, what was capped or left out. With
nothing to explain it is empty.

Urdu-script (`ur`) and mixed messages get the Roman Urdu wording for now;
the Claude explainer will reply in the retailer's own script.
"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.contracts import DecisionTrace, Language
from app.engine.ports import PKT, Explanation
from app.engine.rules import LineSkip, OfferSkip
from app.engine.types import OfferFacts, ReminderMessage

PROMPT_VERSION = "explain-template-v2"


# ---------------------------------------------------------------- formatting
def rs(amount: str | Decimal) -> str:
    """'14745.60' -> 'Rs 14,745.60'; '600.00' -> 'Rs 600'."""
    value = Decimal(amount)
    return f"Rs {value:,.0f}" if value == value.to_integral_value() else f"Rs {value:,.2f}"


def _day(value: date) -> str:
    """'3 Dec'."""
    return f"{value.day} {value:%b}"


def _join_ur(parts: list[str]) -> str:
    """'a', 'a aur b', 'a, b aur c'."""
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " aur " + parts[-1]


# ---------------------------------------------------------------- the order reply: why only
@dataclass(frozen=True, slots=True)
class _Wording:
    offer_for_segment: str
    offer_for_quantity: str
    offer_running: str
    upsell: str
    capped: str
    negotiate: str
    empty: str
    skipped: dict[str, str]


_EN = _Wording(
    offer_for_segment="This {name} discount is for {segment} customers, so you've got it.",
    offer_for_quantity="You're ordering {min_qty} or more {name}, so the discount is applied.",
    offer_running="There's a discount on {name} right now, so it's applied.",
    upsell="Add just {more} more {name} and you'll get {saving} off every piece.",
    capped="Only {qty} {name} left in stock, so I've put {qty}.",
    negotiate="Can't change the rate yet, but this is today's best price.",
    empty="What do you need? Just type the item and how many.",
    skipped={LineSkip.UNKNOWN: "Couldn't find one item, could you type its name again?",
             LineSkip.INACTIVE: "We don't stock {name} any more, so it's not in the order.",
             LineSkip.OUT_OF_STOCK: "{name} is out of stock right now, so it's not in the order.",
             LineSkip.EXPIRED: "Our {name} stock has expired, so it's not in the order."},
)

_ROMAN_UR = _Wording(
    offer_for_segment="{name} pe yeh discount {segment} customers ke liye hai, aap ko mil gaya.",
    offer_for_quantity="Aap ne {name} {min_qty} ya zyada liye hain, isliye discount laga diya hai.",
    offer_running="{name} pe abhi discount chal raha hai, laga diya hai.",
    upsell="Bas {more} aur {name} le lein to har piece pe {saving} kam ho jayenge.",
    capped="{name} abhi sirf {qty} stock mein hain, isliye {qty} hi lagaye hain.",
    negotiate="Rate pe baat abhi nahi ho sakti, lekin yeh aaj ka best rate hai.",
    empty="Bataiye kya chahiye? Item ka naam aur kitne chahiye, bas yeh likh dein.",
    skipped={LineSkip.UNKNOWN: "Ek item humein list mein nahi mila, uska naam dobara likh dein?",
             LineSkip.INACTIVE: "{name} ab hum nahi rakhte, isliye order mein nahi dala.",
             LineSkip.OUT_OF_STOCK: "{name} abhi stock mein nahi hai, isliye order mein nahi dala.",
             LineSkip.EXPIRED: "{name} ka stock expire ho gaya hai, isliye order mein nahi dala."},
)


def _offer_reason(words: _Wording, line: dict, offer: dict) -> str:
    """Why this offer applied: the customer group it is for, else the quantity it needs."""
    if offer["segment"]:
        return words.offer_for_segment.format(name=line["name"], segment=offer["segment"])
    if offer["min_qty"] > 1:
        return words.offer_for_quantity.format(name=line["name"], min_qty=offer["min_qty"])
    return words.offer_running.format(name=line["name"])


def _explain_quote(outcome: dict, words: _Wording) -> str:
    lines, skipped = outcome["lines"], outcome["skipped"]
    parts: list[str] = []
    if outcome["action"] == "negotiate":
        parts.append(words.negotiate)
    for line in lines:
        if line["requested"] > line["qty"]:
            parts.append(words.capped.format(qty=line["qty"], name=line["name"]))
        parts.extend(_offer_reason(words, line, offer) for offer in line["offers"])
        for miss in line["near_misses"]:
            saving = Decimal(miss["saving_per_piece"])
            if miss["reason"] == OfferSkip.MIN_QTY and miss["min_qty"] > line["qty"] and saving > 0:
                parts.append(words.upsell.format(more=miss["min_qty"] - line["qty"], name=line["name"],
                                                 saving=rs(saving)))
    parts.extend(words.skipped[s["reason"]].format(name=s["name"]) for s in skipped)
    if not lines and not skipped:
        parts.append(words.empty)
    return " ".join(parts)


# ---------------------------------------------------------------- dashboard: reorder suggestion "Why?"
def _explain_suggestion(outcome: dict, language: Language) -> str:
    """'You usually order X every 7 days, about 12 at a time. Your last order was 5 days
    ago, so you may run out around 3 Dec.' Worded from the trace's prediction only."""
    p = outcome["prediction"]
    today = date.fromisoformat(outcome["today"])
    last, due = date.fromisoformat(p["last_ordered_on"]), date.fromisoformat(p["next_due_on"])
    ago = (today - last).days
    if language is Language.en:
        when = "today" if ago == 0 else "yesterday" if ago == 1 else f"{ago} days ago"
        run_out = ("you may be running low already" if due < today else
                   "you may run out today" if due == today else f"you may run out around {_day(due)}")
        return (f"You usually order {p['name']} every {p['median_gap_days']} days, about {p['usual_qty']} "
                f"at a time. Your last order was {when}, so {run_out}.")
    when = "aaj" if ago == 0 else "kal" if ago == 1 else f"{ago} din pehle"
    run_out = ("stock jald khatam hone wala hai" if due < today else
               "aaj stock khatam ho sakta hai" if due == today else f"{_day(due)} tak stock khatam ho sakta hai")
    return (f"Aap har {p['median_gap_days']} din baad {p['name']} lete hain, takreeban {p['usual_qty']}. "
            f"Last order {when} tha, to {run_out}.")


# ---------------------------------------------------------------- dashboard: offers
def discount_label(offer: OfferFacts) -> str:
    """'5% off', '2.5% off', 'Rs 30 off each'."""
    if offer.discount_type == "percent":
        return f"{offer.discount_value.normalize():f}% off"
    return f"{rs(offer.discount_value)} off each"


def describe_offer(offer: OfferFacts, applies_to: str, *, targets_one_product: bool) -> str:
    """The offer on the retailer's dashboard, e.g. 'Rs 30 off each on Danedar Black Tea
    190g when you order 4 or more. For gold retailers, till 25 Dec.' or '3% off all
    spices when you order 12 or more.' Dates are shown in Pakistan time."""
    target = f"on {applies_to}" if targets_one_product else applies_to.lower()
    text = f"{discount_label(offer)} {target}"
    if offer.min_qty > 1:
        text += f" when you order {offer.min_qty} or more"
    extras = []
    if offer.segment:
        extras.append(f"for {offer.segment} retailers")
    if offer.ends_at:
        extras.append(f"till {_day(offer.ends_at.astimezone(PKT).date())}")
    text += "."
    if extras:
        joined = ", ".join(extras)
        text += f" {joined[0].upper()}{joined[1:]}."
    return text


# ---------------------------------------------------------------- the reorder reminder
# One message, two forms: the in-app chat sends `text`; WhatsApp (when it is back)
# sends the template below with `params`. Placeholders may not contain line breaks;
# the fixed text around them may. Agreed 4 Dec 2026.
REMINDER_TEMPLATE = (
    "Assalam o Alaikum {{1}}!\n"
    "Lagta hai aap ka yeh stock {{2}} khatam ho jayega:\n"
    "{{3}}\n"
    "{{4}}\n"
    "Total: {{5}}\n"
    'Order karna ho to bas "haan" likh dein, hum bhej denge.')
_PARAM_LIMITS = (60, 20, 400, 400, 30)


def _template_param(text: str, limit: int) -> str:
    """WhatsApp rejects parameters with line breaks, tabs or 4+ spaces in a row. Over
    `limit`, cut at the last whole item (or word) that fits."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = text[: limit - 1]
    cut = max(head.rfind(", "), head.rfind(". "))
    return (head[:cut] if cut > 0 else head[: head.rfind(" ")]).rstrip(" ,.") + "…"


def reminder_message(outcome: dict) -> ReminderMessage:
    """The reorder reminder, built from a `send_reminder` trace outcome only: shop name,
    soonest run-out day, the items at their usual quantities, the per-piece discounts
    and the total. Items left out (not orderable) are not mentioned; the trace keeps them."""
    today = date.fromisoformat(outcome["today"])
    soonest = min(date.fromisoformat(p["next_due_on"]) for p in outcome["reminder"])
    lines = outcome["lines"]

    def off_per_piece(line: dict) -> Decimal:  # stacked offers on one line add up
        return sum((Decimal(o["discount_per_piece"]) for o in line["offers"]), Decimal(0))

    discounted = [line for line in lines if line["offers"]]
    if discounted:
        per_piece = [f"{line['name']} pe {rs(off_per_piece(line))}" for line in discounted]
        saved = sum((Decimal(o["amount"]) for line in discounted for o in line["offers"]), Decimal(0))
        offers = f"Is baar {_join_ur(per_piece)} per piece discount hai, aap ke {rs(saved)} bachenge."
    else:
        offers = "Rates aaj ke hisaab se lagaye hain."

    raw = (outcome["shop"], "jald" if soonest <= today else f"{_day(soonest)} tak",
           ", ".join(f"{line['name']} ({line['qty']} pcs)" for line in lines), offers, rs(outcome["price"]))
    params = tuple(_template_param(value, limit) for value, limit in zip(raw, _PARAM_LIMITS))
    text = REMINDER_TEMPLATE
    for number, value in enumerate(params, start=1):
        text = text.replace("{{" + str(number) + "}}", value)
    return ReminderMessage(params=params, text=text)


# ---------------------------------------------------------------- the explainer
class TemplateExplainer:
    def explain(self, trace: DecisionTrace, language: Language) -> Explanation:
        outcome = trace.outcome
        if "prediction" in outcome:
            text = _explain_suggestion(outcome, language)
        elif "reminder" in outcome:  # one fixed Roman Urdu message, whatever the language
            text = reminder_message(outcome).text
        else:
            text = _explain_quote(outcome, _EN if language is Language.en else _ROMAN_UR)
        return Explanation(text=text, model=None, prompt_version=PROMPT_VERSION)
