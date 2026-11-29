"""Turn invoice text (from OCR) into line items, using rules for common layouts:

    Biryani Masala 39g      6     150     900     (item, qty, rate, amount)
    1. Tomato Ketchup 800g  6  550.00  3,300/-    (serial numbers are ignored)
    6 x Chai Patti          600    3600           (quantity first)
    Sabun 130g              12          1500      (qty and amount only)

Lines with words like Total, Tax or Invoice are read as header/footer data,
not items. Urdu/Arabic digits are converted first.
"""
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫٬", "01234567890123456789.,")
_NUMBER = re.compile(r"^(?:rs\.?|pkr)?(\d{1,3}(?:,\d{2,3})+|\d+)(\.\d+)?(?:/-|/=|-)?$", re.I)
_QTY_UNIT = re.compile(r"^(\d+)(?:pcs?|ctns?|box(?:es)?|dz|doz|pkts?|nos?)$", re.I)
_SKIP_TOKENS = {"x", "×", "@", "=", "rs", "rs.", "pkr", "|", ":", "-"}
_SERIAL = re.compile(r"^\s*\d{1,3}\s*[.)]\s+")
_META = re.compile(r"\b(sub\s*-?\s*total|grand\s*total|total|tax|gst|vat|discount|balance|paid|cash|change|"
                   r"invoice|inv\s*#|bill\s*(?:no|#)|date|phone|tel|mobile|ntn|strn|thank)\b", re.I)
_TOTAL = re.compile(r"\b(grand\s*total|net\s*total|total\s*amount|total)\b", re.I)
_SUBTOTAL = re.compile(r"\bsub\s*-?\s*total\b", re.I)
_INVOICE_NO = re.compile(r"\b(?:invoice|inv|bill)\s*(?:no\.?|number|#)\s*[:#-]?\s*([A-Za-z0-9][\w/-]{0,30})", re.I)
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DMY_DATE = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b")
_MAX_QTY = Decimal(100_000)
_CENT = Decimal("0.01")


@dataclass
class ExtractedLine:
    description: str
    quantity: Decimal
    unit_price: Optional[Decimal]
    line_total: Optional[Decimal]


@dataclass
class ExtractedInvoice:
    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    total: Optional[Decimal] = None
    lines: list[ExtractedLine] = field(default_factory=list)


def parse_number(token: str) -> Optional[Decimal]:
    m = _NUMBER.match(token.strip())
    if not m:
        return None
    try:
        return Decimal(m.group(1).replace(",", "") + (m.group(2) or ""))
    except InvalidOperation:
        return None


def _close(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= max(Decimal(1), b * Decimal("0.01"))


def _q(value: Decimal) -> Decimal:
    return value.quantize(_CENT)


def _parse_date(text: str) -> Optional[date]:
    for m in _ISO_DATE.finditer(text):
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            pass
    for m in _DMY_DATE.finditer(text):
        year = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        try:
            return date(year, int(m[2]), int(m[1]))  # day first, as written in Pakistan
        except ValueError:
            pass
    return None


def _last_number(line: str) -> Optional[Decimal]:
    for token in reversed(line.split()):
        value = parse_number(token)
        if value is not None:
            return value
    return None


def parse_item_line(line: str) -> Optional[ExtractedLine]:
    text = _SERIAL.sub("", line.translate(_DIGITS)).replace("|", " ")
    tokens = text.split()

    trailing: list[Decimal] = []
    while tokens:
        tok = tokens[-1]
        if tok.lower() in _SKIP_TOKENS:
            tokens.pop()
            continue
        value = parse_number(tok)
        if value is None:
            unit = _QTY_UNIT.match(tok)
            value = Decimal(unit.group(1)) if unit else None
        if value is None:
            break
        trailing.insert(0, value)
        tokens.pop()

    leading: Optional[Decimal] = None
    if tokens:
        first = tokens[0]
        value = parse_number(first) if not first.lower().startswith(("rs", "pkr")) else None
        unit = _QTY_UNIT.match(first)
        if value is None and unit:
            value = Decimal(unit.group(1))
        if value is not None and len(tokens) > 1:
            leading = value
            tokens = tokens[1:]
            if tokens and tokens[0].lower() in {"x", "×"}:
                tokens = tokens[1:]

    description = " ".join(t for t in tokens if t.lower() not in _SKIP_TOKENS).strip(" -:.,")
    if sum(ch.isalpha() for ch in description) < 3:
        return None

    qty = price = total = None
    if len(trailing) >= 3:
        a, b, c = trailing[-3:]
        if not _close(a * b, c) and leading is not None and _close(leading * b, c):
            a = leading
        qty, price, total = a, b, c
        if qty != qty.to_integral_value() and price == price.to_integral_value():
            qty, price = price, qty  # rate written before quantity
    elif len(trailing) == 2:
        a, b = trailing
        if leading is not None and _close(leading * a, b):
            qty, price, total = leading, a, b  # "6 x Chai 600 3600"
        else:  # "Sabun 12 1500": quantity and amount; a leading number was a serial
            qty, total = a, b
            price = b / a if a else None
    elif len(trailing) == 1 and leading is not None:
        qty, total = leading, trailing[0]
        price = total / qty if qty else None
    else:
        return None

    if qty is None or qty <= 0 or qty > _MAX_QTY:
        return None
    return ExtractedLine(description=re.sub(r"\s+", " ", description), quantity=qty,
                         unit_price=_q(price) if price is not None else None,
                         line_total=_q(total) if total is not None else None)


def extract_invoice(text: str) -> ExtractedInvoice:
    out = ExtractedInvoice()
    normalised = text.translate(_DIGITS)
    if m := _INVOICE_NO.search(normalised):
        out.invoice_number = m.group(1)
    out.invoice_date = _parse_date(normalised)

    grand: Optional[Decimal] = None
    for raw in normalised.splitlines():
        line = raw.strip()
        if not line:
            continue
        if _META.search(line):
            if _TOTAL.search(line) and not _SUBTOTAL.search(line):
                value = _last_number(line)
                if value is not None:
                    grand = value  # the last total line wins (grand total comes after the rest)
            continue
        item = parse_item_line(line)
        if item is not None:
            out.lines.append(item)
    out.total = _q(grand) if grand is not None else None
    return out
