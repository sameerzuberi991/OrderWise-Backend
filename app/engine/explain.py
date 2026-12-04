"""Explanations for the retailer, written from the decision trace only.

`TemplateExplainer` is the fixed-wording fallback: it always works, needs no
network, and is what runs until the Claude explainer lands (then it stays as
the fallback when Claude is slow or down).

Wording rules for every explainer:
- Say only what the trace's outcome supports; never invent a reason.
- Never mention the price floor. It is the distributor's private limit.

Urdu-script (`ur`) and mixed messages get the Roman Urdu wording for now;
the Claude explainer will reply in the retailer's own script.
"""
from dataclasses import dataclass
from decimal import Decimal

from app.contracts import DecisionTrace, Language
from app.engine.ports import PKT, Explanation
from app.engine.rules import LineSkip, OfferSkip
from app.engine.types import OfferFacts

PROMPT_VERSION = "explain-template-v1"


@dataclass(frozen=True, slots=True)
class _Wording:
    offer: str
    upsell: str
    capped: str
    list_price: str
    total: str
    negotiate: str
    empty: str
    skipped: dict[str, str]


_EN = _Wording(
    offer="{offer}: you save {amount}.",
    upsell="Add {more} more {name} to get {offer}.",
    capped="Only {qty} {name} in stock, so {qty} are priced.",
    list_price="Priced at today's list price.",
    total="Total {total}.",
    negotiate="Bargaining on WhatsApp is coming soon; this is today's best price.",
    empty="Tell us which products you need.",
    skipped={LineSkip.UNKNOWN: "One item isn't in our catalogue.",
             LineSkip.INACTIVE: "{name} is no longer sold.",
             LineSkip.OUT_OF_STOCK: "{name} is out of stock right now."},
)

_ROMAN_UR = _Wording(
    offer="{offer} se aap ki {amount} ki bachat hui.",
    upsell="{more} aur {name} lein to {offer} mil jayega.",
    capped="{name} sirf {qty} stock mein hain, is liye {qty} ka hisaab lagaya.",
    list_price="Aaj ke list rate par hisaab lagaya gaya.",
    total="Kul {total}.",
    negotiate="Rate par baat-cheet jald WhatsApp par shuru hogi; abhi yeh aaj ka behtareen rate hai.",
    empty="Bataiye kaun si cheezein chahiye.",
    skipped={LineSkip.UNKNOWN: "Ek cheez hamari list mein nahi mili.",
             LineSkip.INACTIVE: "{name} ab nahi milta.",
             LineSkip.OUT_OF_STOCK: "{name} abhi stock mein nahi hai."},
)


def rs(amount: str | Decimal) -> str:
    """'14745.60' -> 'Rs 14,745.60'; '600.00' -> 'Rs 600'."""
    value = Decimal(amount)
    return f"Rs {value:,.0f}" if value == value.to_integral_value() else f"Rs {value:,.2f}"


def discount_label(offer: OfferFacts) -> str:
    """'5% off', '2.5% off', 'Rs 30 off each'."""
    if offer.discount_type == "percent":
        return f"{offer.discount_value.normalize():f}% off"
    return f"{rs(offer.discount_value)} off each"


def describe_offer(offer: OfferFacts, applies_to: str, *, targets_one_product: bool) -> str:
    """Why an offer is on the retailer's dashboard, e.g. 'Rs 30 off each on Danedar
    Black Tea 190g when you order 4 or more because you are a gold retailer until 25 Dec.'
    Dates are shown in Pakistan time."""
    parts = [f"{discount_label(offer)} on {applies_to if targets_one_product else applies_to.lower()}"]
    if offer.min_qty > 1:
        parts.append(f"when you order {offer.min_qty} or more")
    if offer.segment:
        parts.append(f"because you are a {offer.segment} retailer")
    if offer.ends_at:
        parts.append(f"until {offer.ends_at.astimezone(PKT):%d %b}")
    return " ".join(parts) + "."


class TemplateExplainer:
    def explain(self, trace: DecisionTrace, language: Language) -> Explanation:
        words = _EN if language is Language.en else _ROMAN_UR
        outcome = trace.outcome
        lines, skipped = outcome["lines"], outcome["skipped"]
        parts: list[str] = []

        if outcome["action"] == "negotiate":
            parts.append(words.negotiate)
        for line in lines:
            if line["requested"] > line["qty"]:
                parts.append(words.capped.format(qty=line["qty"], name=line["name"]))
            parts.extend(words.offer.format(offer=o["name"], amount=rs(o["amount"])) for o in line["offers"])
            for miss in line["near_misses"]:
                if miss["reason"] == OfferSkip.MIN_QTY and miss["min_qty"] > line["qty"]:
                    parts.append(words.upsell.format(more=miss["min_qty"] - line["qty"], name=line["name"],
                                                     offer=miss["name"]))
        parts.extend(words.skipped[s["reason"]].format(name=s["name"]) for s in skipped)

        if lines:
            if not any(line["offers"] for line in lines):
                parts.append(words.list_price)
            parts.append(words.total.format(total=rs(outcome["price"])))
        elif not skipped:
            parts.append(words.empty)
        return Explanation(text=" ".join(parts), model=None, prompt_version=PROMPT_VERSION)
