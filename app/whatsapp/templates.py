"""The WhatsApp message templates OrderWise asks Meta to approve (Unaiza). SERVICE layer, pure.

More than 24 hours after a retailer's last message, WhatsApp only delivers templates
Meta has approved (decision G9). Each template is defined here once, in English and
Urdu: scripts/meta_templates.py submits these definitions, and the code that sends
one builds its Template here, so the approved text and the parameters sent can't drift.

{{1}}, {{2}} ... in a body are filled from Template.params, in order. Meta rejects a
body that starts or ends with a parameter, and a parameter that is empty or holds a
newline, so the builders below never produce one.
"""
from dataclasses import dataclass
from typing import Optional

from app.contracts import Decision, Language, Template
from app.whatsapp.replies import PIECES, money

LANGUAGES = ("en", "ur")   # Meta's codes for English and Urdu


@dataclass(frozen=True)
class TemplateSpec:
    name: str
    category: str                 # UTILITY or MARKETING (Meta may re-categorise on review)
    params: tuple[str, ...]       # what each {{n}} holds, in order
    body: dict[str, str]          # language code -> body text
    example: tuple[str, ...]      # sample values Meta's reviewers see


# Sent by the reminder job with the engine's priced quote attached: the conversation then
# waits for "haan" / "nahi" on that quote exactly as for one the agent sent (G2).
REORDER_REMINDER = TemplateSpec(
    name="reorder_reminder",
    category="UTILITY",
    params=("shop name", "the order lines", "the total"),
    body={
        "en": "Assalam o Alaikum {{1}}! It is about time for your usual order: {{2}}. Total {{3}}. "
              "Reply *yes* to place this order, or *no* to skip it.",
        "ur": "السلام علیکم {{1}}! آپ کے معمول کے آرڈر کا وقت ہو گیا ہے: {{2}}۔ کل رقم {{3}}۔ "
              "یہ آرڈر دینے کے لیے *ہاں* لکھیں، یا رہنے دینے کے لیے *نہیں*۔",
    },
    example=("Bismillah Kiryana Store", "Surf Excel 1kg: 24 pcs, Lipton Yellow Label 190g: 48 pcs", "Rs 49,440"),
)

# An offer from the engine (suggest_discount). The retailer answers by typing an order.
OFFER = TemplateSpec(
    name="offer",
    category="MARKETING",
    params=("shop name", "product", "the offer"),
    body={
        "en": "Assalam o Alaikum {{1}}! Special offer this week on {{2}}: {{3}}. "
              "To order, just reply here, for example: 2 carton surf excel",
        "ur": "السلام علیکم {{1}}! اس ہفتے {{2}} پر خاص آفر: {{3}}۔ "
              "آرڈر کے لیے یہیں لکھ کر بھیج دیں، جیسے: 2 carton surf excel",
    },
    example=("Bismillah Kiryana Store", "Surf Excel 1kg", "10% off on 2 cartons or more"),
)

TEMPLATES = {spec.name: spec for spec in (REORDER_REMINDER, OFFER)}


def check(template: Template) -> None:
    """Raises ValueError unless `template` matches a defined template: its name, one of
    its languages, and one non-empty parameter per {{n}}. Meta would refuse it otherwise."""
    spec = TEMPLATES.get(template.name)
    if spec is None:
        raise ValueError(f"unknown template {template.name!r}; defined: {sorted(TEMPLATES)}")
    if template.language not in spec.body:
        raise ValueError(f"template {template.name!r} has no {template.language!r} version")
    if len(template.params) != len(spec.params):
        raise ValueError(f"template {template.name!r} takes {len(spec.params)} parameters "
                         f"({', '.join(spec.params)}), got {len(template.params)}")
    if any(not str(param).strip() for param in template.params):
        raise ValueError(f"template {template.name!r}: every parameter needs a value")


def template_language(language: Optional[Language]) -> str:
    """The template language for a retailer's conversation language: English for
    English, Urdu otherwise, and Urdu when they have never written to us."""
    return "en" if language is Language.en else "ur"


def reorder_reminder(shop: str, decision: Decision, language: str) -> Template:
    """`reorder_reminder` stating the engine's quote: each line in pieces, and the total."""
    lang = Language.ur if language == "ur" else Language.en
    lines = ", ".join(f"{item.name}: {_count(item.qty)} {PIECES[lang]}" for item in decision.items)
    template = Template(name=REORDER_REMINDER.name, language=language,
                        params=[shop, lines, money(decision.price)])
    check(template)
    return template


def offer(shop: str, product: str, offer_text: str, language: str) -> Template:
    template = Template(name=OFFER.name, language=language, params=[shop, product, offer_text])
    check(template)
    return template


def submission(spec: TemplateSpec, language: str) -> dict:
    """The JSON for POST /{whatsapp-business-account-id}/message_templates."""
    return {
        "name": spec.name,
        "language": language,
        "category": spec.category,
        "components": [{"type": "BODY", "text": spec.body[language],
                        "example": {"body_text": [list(spec.example)]}}],
    }


def _count(qty) -> str:
    return f"{int(qty):,}" if qty == int(qty) else f"{qty.normalize():f}"
