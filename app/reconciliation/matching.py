"""Compare an invoice's lines with the retailer's order and khata.

1. Resolve each line's wording to a product (name, Roman Urdu aliases, SKU),
   with fuzzy matching for spelling and OCR errors.
2. Pick the order the invoice belongs to: the one the retailer chose, else the
   recent order sharing the most products (nearest the invoice date on a tie).
3. Flag quantity and price differences, lines not in the order, ordered items
   missing from the invoice, and a total that differs from the order and khata.

Every flagged difference gets a plain-language explanation and a decision trace
in the shared trace format. The explanations come from templates (no LLM).
"""
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import models as m
from app.services.orders import line_price, load_orders, order_total

MATCH_THRESHOLD = 0.6
PREFER_BONUS = 0.05  # products already in the matched order win close calls
PRICE_TOLERANCE = Decimal("0.50")   # rupees per unit
TOTAL_TOLERANCE = Decimal("1.00")
CANDIDATE_ORDERS = 30
PROMPT_VERSION = "reconcile-template-v1"


# ---------------------------------------------------------------- wording -> product
def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^\w]+", " ", text)).strip()


def similarity(query: str, candidate: str) -> float:
    """0..1. Whole-string likeness, or how much of the candidate's words appear."""
    if not query or not candidate:
        return 0.0
    ratio = SequenceMatcher(None, query, candidate).ratio()
    cand_words = candidate.split()
    query_words = query.split()
    hits = sum(1 for w in cand_words
               if any(w == q or (len(w) > 3 and SequenceMatcher(None, w, q).ratio() >= 0.85) for q in query_words))
    return max(ratio, 0.95 * hits / len(cand_words))


@dataclass
class ProductIndex:
    products: dict[int, m.Product]
    names: list[tuple[int, str, str]]  # (product_id, normalised name, how it matched)

    @classmethod
    def load(cls, db: Session) -> "ProductIndex":
        products = {p.id: p for p in db.scalars(select(m.Product)).all()}
        names = [(p.id, normalise(p.name), "name") for p in products.values()]
        names += [(p.id, normalise(p.sku), "sku") for p in products.values()]
        names += [(a.product_id, normalise(a.alias), "alias") for a in db.scalars(select(m.ProductAlias)).all()]
        return cls(products, names)

    def resolve(self, description: str, prefer: frozenset[int] | set[int] = frozenset()) -> tuple[Optional[int], float, str]:
        """Best product for the wording: (product_id or None, score, rule).
        Products in `prefer` (the matched order's) win close calls."""
        query = normalise(description)
        best, best_key = (None, 0.0, ""), None
        for pid, name, how in self.names:
            score = similarity(query, name)
            key = (score + (PREFER_BONUS if pid in prefer else 0.0), self.products[pid].active)
            if best_key is None or key > best_key:
                best, best_key = (pid, score, how), key
        pid, score, how = best
        return (pid, score, how) if pid is not None and score >= MATCH_THRESHOLD else (None, score, "")


# ---------------------------------------------------------------- formatting
def rs(value: Decimal) -> str:
    return f"Rs {value:,.0f}" if value == value.to_integral_value() else f"Rs {value:,.2f}"


def qty_text(value: Decimal) -> str:
    return f"{value:,.0f}" if value == value.to_integral_value() else f"{value.normalize():f}"


def plain(value: Any) -> Any:
    """JSON-safe copy (Decimals become numbers)."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


# ---------------------------------------------------------------- choosing the order
def _when(order: m.Order) -> datetime:
    return order.created_at if order.created_at.tzinfo else order.created_at.replace(tzinfo=timezone.utc)


def choose_order(orders: list[m.Order], lines: list[m.InvoiceLine],
                 invoice_date: Optional[date]) -> Optional[m.Order]:
    """The order this invoice most likely bills: most lines agreeing exactly (product and
    quantity), then most products in common, then nearest the invoice date, then newest."""
    billed = {(l.product_id, l.quantity) for l in lines if l.product_id is not None}
    wanted = {pid for pid, _ in billed}
    best, best_key = None, None
    for order in orders:
        ordered = {(i.product_id, Decimal(i.quantity)) for i in order.items}
        shared = len(wanted & {pid for pid, _ in ordered})
        if shared == 0:
            continue
        exact = len(billed & ordered)
        gap = abs((_when(order).date() - invoice_date).days) if invoice_date else 0
        key = (exact, shared, -gap, _when(order))
        if best_key is None or key > best_key:
            best, best_key = order, key
    return best


# ---------------------------------------------------------------- the comparison
@dataclass
class Finding:
    result: str
    explanation: str
    expected: dict
    actual: dict
    line: Optional[m.InvoiceLine] = None
    rules: tuple[str, ...] = ()


def _line_total(line: m.InvoiceLine) -> Optional[Decimal]:
    if line.line_total is not None:
        return line.line_total
    return line.unit_price * line.quantity if line.unit_price is not None else None


def compare(invoice: m.Invoice, order: Optional[m.Order], index: ProductIndex,
            match_rules: dict[int, str], khata_charged: Optional[Decimal]) -> list[Finding]:
    findings: list[Finding] = []
    items = {i.product_id: i for i in order.items} if order else {}
    seen: set[int] = set()
    ref = f"order #{order.id}" if order else "any of your recent orders"

    for line in invoice.lines:
        actual = {"description": line.description, "quantity": line.quantity,
                  "unit_price": line.unit_price, "line_total": _line_total(line)}
        rule = match_rules.get(line.id, "")
        if line.product_id is None:
            findings.append(Finding("missing_in_order",
                                    f"Couldn't match \"{line.description}\" to any product we sell. "
                                    f"Check this line by hand.", {}, actual, line, ("product_match:none",)))
            continue
        name = index.products[line.product_id].name
        item = items.get(line.product_id)
        if item is None:
            charged = f" ({rs(actual['line_total'])})" if actual["line_total"] is not None else ""
            findings.append(Finding("missing_in_order",
                                    f"The invoice charges for {name}{charged}, but it was not in {ref}.",
                                    {"product": name}, actual, line, (rule, "order_lookup:absent")))
            continue

        seen.add(line.product_id)
        price = line_price(item)
        expected = {"product": name, "quantity": Decimal(item.quantity), "unit_price": price,
                    "line_total": price * item.quantity}
        problems, rules = [], [rule]
        if line.quantity != item.quantity:
            more = line.quantity - item.quantity
            problems.append(("qty_mismatch",
                             f"The invoice lists {qty_text(line.quantity)} × {name}, but {ref} had "
                             f"{item.quantity}" + (f", so you may be charged for {qty_text(more)} extra." if more > 0
                                                  else f", so {qty_text(-more)} may not have been billed.")))
            rules.append("compare:quantity")
        if line.unit_price is not None and abs(line.unit_price - price) > PRICE_TOLERANCE:
            diff = (line.unit_price - price) * line.quantity
            problems.append(("price_mismatch",
                             f"The invoice charges {rs(line.unit_price)} each for {name}, but the order price was "
                             f"{rs(price)}, so this line is {rs(abs(diff))} {'more' if diff > 0 else 'less'} than agreed."))
            rules.append("compare:unit_price")
        if problems:
            findings.append(Finding(problems[0][0], " ".join(p[1] for p in problems), expected, actual, line, tuple(rules)))
        else:
            findings.append(Finding("matched", f"{name} matches {ref}.", expected, actual, line, tuple(rules)))

    if order:
        for pid, item in items.items():
            if pid in seen:
                continue
            price = line_price(item)
            findings.append(Finding("missing_in_invoice",
                                    f"{ref.capitalize()} included {item.quantity} × {item.product.name}, "
                                    f"but the invoice does not list it.",
                                    {"product": item.product.name, "quantity": Decimal(item.quantity),
                                     "unit_price": price, "line_total": price * item.quantity},
                                    {}, None, ("compare:order_item_absent",)))

        billed = invoice.total if invoice.total is not None else sum(
            (t for t in (_line_total(l) for l in invoice.lines) if t is not None), Decimal(0))
        expected_total = order_total(order)
        if abs(billed - expected_total) > TOTAL_TOLERANCE:
            diff = billed - expected_total
            khata = (f" Your khata was charged {rs(khata_charged)} for this order." if khata_charged
                     else " This order is not on your khata yet.")
            findings.append(Finding("total_mismatch",
                                    f"The invoice total is {rs(billed)}, but {ref} comes to {rs(expected_total)} "
                                    f"({rs(abs(diff))} {'more' if diff > 0 else 'less'}).{khata}",
                                    {"order_total": expected_total, "khata_charged": khata_charged or Decimal(0)},
                                    {"invoice_total": billed}, None, ("compare:total", "khata_lookup")))
    return findings


def khata_charged_for(db: Session, retailer_id: int, order_id: int) -> Decimal:
    return db.scalar(select(func.coalesce(func.sum(m.KhataEntry.amount), 0))
                     .where(m.KhataEntry.retailer_id == retailer_id, m.KhataEntry.order_id == order_id,
                            m.KhataEntry.entry_type == "debit")) or Decimal(0)


def reconcile(db: Session, invoice: m.Invoice, order_id: Optional[int] = None) -> None:
    """Match the invoice's lines, (re)write its results and traces. The caller commits.
    `order_id` forces a specific order (it must be the same retailer's)."""
    index = ProductIndex.load(db)
    orders = list(load_orders(db, retailer_id=invoice.retailer_id, limit=CANDIDATE_ORDERS))
    if order_id is not None and all(o.id != order_id for o in orders):
        orders += list(load_orders(db, retailer_id=invoice.retailer_id, order_id=order_id))

    match_rules: dict[int, str] = {}
    db.flush()  # give new lines their ids
    for line in invoice.lines:
        if line.product_id is not None and line.product_id in index.products:
            match_rules[line.id] = "product_match:chosen"
            continue
        pid, score, how = index.resolve(line.description)
        line.product_id = pid
        match_rules[line.id] = f"product_match:{how}:{score:.2f}" if pid else "product_match:none"

    if order_id is not None:
        order = next((o for o in orders if o.id == order_id), None)
    else:
        order = choose_order(orders, list(invoice.lines), invoice.invoice_date)
    # second pass: prefer products in the chosen order for close calls
    if order:
        in_order = {i.product_id for i in order.items}
        for line in invoice.lines:
            if match_rules[line.id] == "product_match:chosen" or line.product_id in in_order:
                continue
            pid, score, how = index.resolve(line.description, prefer=in_order)
            if pid in in_order:
                line.product_id, match_rules[line.id] = pid, f"product_match:{how}:{score:.2f}"

    khata = khata_charged_for(db, invoice.retailer_id, order.id) if order else None
    invoice.order_id = order.id if order else None
    invoice.results.clear()
    db.flush()
    findings = compare(invoice, order, index, match_rules, khata)
    trace_ids: list[Optional[uuid.UUID]] = []
    for f in findings:
        if f.result == "matched":
            trace_ids.append(None)
            continue
        trace_ids.append(uuid.uuid4())
        db.add(m.DecisionTrace(
            id=trace_ids[-1], kind="reconciliation", action=f.result, retailer_id=invoice.retailer_id,
            inputs=plain({"invoice_id": invoice.id, "source": invoice.source,
                          "order_id": order.id if order else None,
                          "invoice_line": f.actual or None, "expected": f.expected or None}),
            rules_fired=[r for r in f.rules if r], outcome=plain({"result": f.result}),
            explanation=f.explanation, model=None, prompt_version=PROMPT_VERSION))
    db.flush()  # traces exist before results point at them
    for f, trace_id in zip(findings, trace_ids):
        invoice.results.append(m.ReconciliationResult(
            invoice_line_id=f.line.id if f.line else None, order_id=order.id if order else None,
            result=f.result, expected=plain(f.expected), actual=plain(f.actual),
            explanation=f.explanation, trace_id=trace_id))
    invoice.status = "reconciled"
    invoice.error = None
