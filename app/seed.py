"""Demo data for every shared table. Wipes and re-inserts, so it is safe to re-run:

    python -m app.seed

Needs DATABASE_URL and SEED_PIN in .env. All dates are relative to today, so
re-running before a demo makes "this week", "today’s orders" and expiry badges
look current. Everything is deterministic apart from those dates.
"""
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app import models as m
from app.security import hash_pin

DISTRIBUTOR_PHONE = "923000000000"

# name, sku, category, list price, stock, days until expiry (None = not tracked)
PRODUCTS = [
    ("National Biryani Masala 39g", "NF-BIR-39", "spices", 150, 240, None),
    ("National Tikka Masala 39g", "NF-TIK-39", "spices", 150, 180, None),
    ("National Qorma Masala 39g", "NF-QOR-39", "spices", 150, 200, None),
    ("National Chaat Masala 50g", "NF-CHA-50", "spices", 140, 160, None),
    ("Shan Nihari Masala 60g", "SH-NIH-60", "spices", 170, 120, None),
    ("National Tomato Ketchup 800g", "NF-KET-800", "sauces", 550, 35, 18),
    ("National Mixed Pickle 1kg", "NF-PIC-1000", "sauces", 520, 90, 120),
    ("Danedar Black Tea 190g", "GT-TEA-190", "beverages", 600, 140, 210),
    ("Tapal Family Mixture 190g", "TP-FAM-190", "beverages", 620, 150, 240),
    ("Lipton Yellow Label 190g", "LP-YL-190", "beverages", 640, 6, 200),      # nearly out of stock
    ("Rose Syrup 800ml", "GT-SYR-800", "beverages", 400, 60, -6),             # already expired
    ("Milkpak UHT Milk 1L", "NS-MPK-1L", "dairy", 290, 200, 12),
    ("Olpers Milk 1L", "OL-MLK-1L", "dairy", 285, 160, 9),
    ("Dalda Cooking Oil 1L", "DL-OIL-1L", "cooking oil", 620, 110, 300),
    ("Sufi Cooking Oil 5L", "SF-OIL-5L", "cooking oil", 2950, 40, 300),
    ("Rafhan Corn Flour 300g", "RF-CF-300", "baking", 210, 0, 180),           # out of stock
    ("Egg & Milk Biscuits Family Pack", "GT-BIS-FP", "snacks", 120, 300, 25),
    ("Sooper Biscuits 6-pack", "PF-SPR-6", "snacks", 180, 260, 60),
    ("Lays Classic Family Pack", "LY-CLS-FP", "snacks", 150, 240, 21),
    ("Surf Excel 1kg", "SE-DTG-1KG", "household", 780, 120, None),
    ("Beauty Bar Soap 130g", "GT-SOP-130", "personal care", 125, 220, None),
    ("Lifebuoy Soap 115g", "LB-SOP-115", "personal care", 130, 250, None),
    ("Colgate Toothpaste 100g", "CG-TP-100", "personal care", 260, 140, None),
    ("Head & Shoulders 185ml", "HS-SHP-185", "personal care", 690, 75, None),
]

# sku -> what a shopkeeper might actually type. Generic words ("oil", "detergent")
# matter too: a word that matches nothing well enough is answered "we don't have it".
ALIASES = {
    "NF-BIR-39": ["biryani masala", "biryani ka masala"],
    "NF-TIK-39": ["tikka masala"],
    "NF-QOR-39": ["qorma masala", "korma masala"],
    "NF-CHA-50": ["chaat masala", "chat masala"],
    "SH-NIH-60": ["nihari masala", "nihari"],
    "NF-KET-800": ["ketchup", "tamatar ketchup", "tomato sauce"],
    "NF-PIC-1000": ["achar", "achaar", "mixed achar"],
    "GT-TEA-190": ["chai", "chai patti", "chai ki patti", "tea"],
    "TP-FAM-190": ["tapal", "tapal chai"],
    "LP-YL-190": ["lipton", "lipton chai"],
    "GT-SYR-800": ["sharbat", "lal sharbat", "rose sharbat"],
    "NS-MPK-1L": ["milkpak", "doodh", "dabba doodh"],
    "OL-MLK-1L": ["olpers", "olpers doodh"],
    "DL-OIL-1L": ["dalda", "tail", "tel", "ghee tail", "oil", "cooking oil"],
    "SF-OIL-5L": ["sufi", "sufi tail", "5 litre tail", "oil", "cooking oil"],
    "RF-CF-300": ["corn flour", "makai ka atta"],
    "GT-BIS-FP": ["biskut", "biscuit", "anday wale biscuit"],
    "PF-SPR-6": ["sooper", "sooper biskut"],
    "LY-CLS-FP": ["lays", "chips"],
    "SE-DTG-1KG": ["surf", "sarf", "kapre dhone ka powder", "washing powder", "detergent"],
    "GT-SOP-130": ["sabun", "saban", "soap"],
    "LB-SOP-115": ["lifebuoy", "laal sabun"],
    "CG-TP-100": ["colgate", "manjan", "toothpaste"],
    "HS-SHP-185": ["shampoo", "head and shoulders"],
}

# name, phone (None = DEMO_PHONE), area, segment, days between orders, days since the last order, usual SKUs
RETAILERS = [
    ("Bismillah Kiryana Store", None, "Saddar", "gold", 7, 0,
     ["NF-BIR-39", "NF-TIK-39", "NF-QOR-39", "NF-KET-800", "GT-TEA-190"]),
    ("Al-Madina General Store", "923002222222", "Korangi", "regular", 10, 1,
     ["NF-QOR-39", "NF-CHA-50", "NF-KET-800", "NS-MPK-1L"]),
    ("Karachi Super Mart", "923003333333", "Gulshan-e-Iqbal", "gold", 6, 0,
     ["DL-OIL-1L", "SF-OIL-5L", "SE-DTG-1KG", "HS-SHP-185", "TP-FAM-190"]),
    ("Faisal Traders", "923004444444", "North Nazimabad", "regular", 7, 3,
     ["GT-TEA-190", "GT-BIS-FP", "GT-SOP-130", "LY-CLS-FP"]),
    ("New Quetta Store", "923005555555", "Saddar", "regular", 10, 5,
     ["GT-TEA-190", "NS-MPK-1L", "PF-SPR-6", "GT-BIS-FP"]),
    ("Clifton Daily Needs", "923006666666", "Clifton", "gold", 5, 1,
     ["OL-MLK-1L", "LP-YL-190", "CG-TP-100", "HS-SHP-185", "LY-CLS-FP"]),
    ("Lyari Corner Shop", "923007777777", "Lyari", "regular", 8, 2,
     ["LB-SOP-115", "GT-SOP-130", "NF-BIR-39", "NF-PIC-1000"]),
    ("Malir Cash & Carry", "923008888888", "Malir", "gold", 12, 0,
     ["SF-OIL-5L", "DL-OIL-1L", "TP-FAM-190", "SE-DTG-1KG", "NF-PIC-1000"]),
    ("Jauhar Mini Mart", "923014444444", "Gulistan-e-Jauhar", "regular", 9, 4,
     ["NS-MPK-1L", "OL-MLK-1L", "PF-SPR-6", "NF-CHA-50"]),
    ("Nazimabad Grocers", "923011111111", "Nazimabad", "regular", 7, 6,
     ["SH-NIH-60", "NF-TIK-39", "NF-KET-800", "GT-BIS-FP"]),
    ("Orangi Super Store", "923012222222", "Orangi Town", "regular", 14, 2,
     ["DL-OIL-1L", "GT-SOP-130", "GT-TEA-190", "LY-CLS-FP"]),
    ("DHA Gourmet Kiryana", "923013333333", "Defence (DHA)", "gold", 6, 1,
     ["LP-YL-190", "CG-TP-100", "HS-SHP-185", "OL-MLK-1L", "SH-NIH-60"]),
]

# sku -> pieces per carton/peti (decision G3); products not listed are not sold by the carton
PACK_SIZES = {"NF-BIR-39": 144, "NF-TIK-39": 144, "NF-QOR-39": 144, "NF-CHA-50": 120, "SH-NIH-60": 120,
              "NF-KET-800": 12, "NF-PIC-1000": 12, "GT-TEA-190": 48, "TP-FAM-190": 48, "LP-YL-190": 48,
              "NS-MPK-1L": 12, "OL-MLK-1L": 12, "DL-OIL-1L": 12, "SF-OIL-5L": 4, "GT-BIS-FP": 24,
              "PF-SPR-6": 24, "LY-CLS-FP": 24, "SE-DTG-1KG": 12, "GT-SOP-130": 72, "LB-SOP-115": 72,
              "CG-TP-100": 72, "HS-SHP-185": 24}

HISTORY_DAYS = 90
FLOOR_RATIO = Decimal("0.85")  # price floor = 85% of list price
UNPAID_DELIVERIES = 2           # the latest deliveries per retailer are still owed


def wipe(db: Session) -> None:
    for model in (m.MessageMark, m.AssistantMessage, m.Message, m.DirectMessage, m.Reminder, m.ReconciliationResult, m.InvoiceLine, m.Invoice, m.KhataEntry, m.DecisionTrace,
                  m.Offer, m.ProductAlias, m.OrderItem, m.Order, m.User, m.Product, m.Retailer):
        db.execute(delete(model))
    db.flush()


def _products(db: Session, now: datetime) -> dict[str, m.Product]:
    products = []
    for name, sku, category, price, stock, expiry_days in PRODUCTS:
        price = Decimal(price)
        products.append(m.Product(
            name=name, sku=sku, category=category, unit_price=price,
            price_floor=(price * FLOOR_RATIO).quantize(Decimal("1")), stock_level=stock,
            expiry_date=(now + timedelta(days=expiry_days)).date() if expiry_days is not None else None,
            expiry_flag=expiry_days is not None and expiry_days <= 30, active=True, pack_size=PACK_SIZES.get(sku)))
    db.add_all(products)
    db.flush()
    by_sku = {p.sku: p for p in products}
    db.add_all(m.ProductAlias(product_id=by_sku[sku].id, alias=a) for sku, names in ALIASES.items() for a in names)
    return by_sku


def _orders(retailer: m.Retailer, spec, by_sku, rng: random.Random, now: datetime) -> list[m.Order]:
    """A steady reorder rhythm on a usual basket, so reorder prediction has a pattern to find."""
    cadence, last_gap, usual_skus = spec[4], spec[5], spec[6]
    usual = [by_sku[s] for s in usual_skus]
    usual_qty = {p.sku: rng.randint(3, 12) for p in usual}
    extras = [p for p in by_sku.values() if p not in usual and p.stock_level > 0 and p.sku != "GT-SYR-800"]
    orders, days_ago = [], last_gap
    while days_ago <= HISTORY_DAYS:
        created = now - timedelta(days=days_ago, hours=rng.randint(0, 9), minutes=rng.randint(0, 59))
        basket = rng.sample(usual, k=max(2, len(usual) - rng.choice([0, 0, 1])))
        if rng.random() < 0.35:
            basket.append(rng.choice(extras))
        items = [m.OrderItem(product=p, quantity=max(1, usual_qty.get(p.sku, 3) + rng.choice([-2, -1, 0, 0, 1, 2])),
                             unit_price=p.unit_price) for p in basket]
        orders.append(m.Order(retailer_id=retailer.id, status="pending" if days_ago < 2 else "fulfilled",
                              created_at=created, source="web" if rng.random() < 0.25 else "whatsapp", items=items))
        days_ago += cadence + rng.choice([-1, 0, 0, 1])
    return orders


def _khata(retailer: m.Retailer, orders: list[m.Order], cadence: int, rng: random.Random) -> list[m.KhataEntry]:
    """Delivery is a debit; older deliveries have been paid; one recent part-payment."""
    entries, delivered = [], [o for o in orders if o.status == "fulfilled"]  # newest first
    for n, order in enumerate(delivered):
        total = sum((i.unit_price * i.quantity for i in order.items), Decimal(0))
        entries.append(m.KhataEntry(retailer_id=retailer.id, entry_type="debit", amount=total, order_id=order.id,
                                    note=f"Order #{order.id} delivered", created_at=order.created_at))
        if n >= UNPAID_DELIVERIES:
            entries.append(m.KhataEntry(retailer_id=retailer.id, entry_type="credit", amount=total, order_id=order.id,
                                        note=f"Payment for order #{order.id}",
                                        created_at=order.created_at + timedelta(days=min(cadence, 4), hours=3)))
    if len(delivered) > UNPAID_DELIVERIES and rng.random() < 0.6:
        owed = delivered[UNPAID_DELIVERIES - 1]
        part = (sum((i.unit_price * i.quantity for i in owed.items), Decimal(0)) * Decimal("0.4")).quantize(Decimal("10"))
        if part > 0:
            entries.append(m.KhataEntry(retailer_id=retailer.id, entry_type="credit", amount=part,
                                        note="Part payment (cash)", created_at=owed.created_at + timedelta(days=1, hours=2)))
    return entries


def _offers(by_sku, now: datetime) -> list[m.Offer]:
    d = lambda n: now + timedelta(days=n)  # noqa: E731
    return [
        m.Offer(name="5% off ketchup, 6 or more", product_id=by_sku["NF-KET-800"].id, discount_type="percent",
                discount_value=Decimal(5), min_qty=6, starts_at=d(-10), ends_at=d(20)),
        m.Offer(name="Rs 30 off tea for gold retailers", product_id=by_sku["GT-TEA-190"].id, discount_type="flat",
                discount_value=Decimal(30), min_qty=4, retailer_segment="gold", starts_at=d(-5), ends_at=d(25)),
        m.Offer(name="3% off all spices, 12 or more", category="spices", discount_type="percent",
                discount_value=Decimal(3), min_qty=12, stackable=True, starts_at=d(-30)),
        m.Offer(name="Rs 15 off cooking oil, 6 or more", category="cooking oil", discount_type="flat",
                discount_value=Decimal(15), min_qty=6, retailer_segment="regular", starts_at=d(-3), ends_at=d(11)),
        m.Offer(name="10% off biscuits (ended)", product_id=by_sku["GT-BIS-FP"].id, discount_type="percent",
                discount_value=Decimal(10), min_qty=1, starts_at=d(-40), ends_at=d(-7)),
        m.Offer(name="Winter tea week (starts soon)", category="beverages", discount_type="percent",
                discount_value=Decimal(4), min_qty=10, starts_at=d(6), ends_at=d(13)),
    ]


def _invoices(db: Session, retailer: m.Retailer, orders: list[m.Order], plans) -> int:
    """Reconciled invoices against delivered orders; each plan tweaks the lines to show a kind of difference."""
    from app.reconciliation.matching import reconcile

    delivered = [o for o in orders if o.status == "fulfilled"]
    made = 0
    for k, (number, source, tweak) in enumerate(plans):
        if k >= len(delivered):
            break
        order = delivered[k]
        lines = [{"description": i.product.name, "quantity": Decimal(i.quantity), "unit_price": i.unit_price}
                 for i in order.items]
        lines, stated_total = tweak(lines)
        inv = m.Invoice(retailer_id=retailer.id, source=source, status="extracted", invoice_number=number,
                        invoice_date=order.created_at.date(), total=stated_total,
                        created_at=order.created_at + timedelta(days=1, hours=1),
                        raw_text="\n".join(f"{l['description']}  {l['quantity']}  {l['unit_price']}" for l in lines)
                        if source == "ocr" else None)
        for n, l in enumerate(lines, start=1):
            inv.lines.append(m.InvoiceLine(line_no=n, description=l["description"], quantity=l["quantity"],
                                           unit_price=l["unit_price"], line_total=l["unit_price"] * l["quantity"]))
        db.add(inv)
        reconcile(db, inv, order_id=order.id)
        made += 1
    return made


def _clean(lines):
    return lines, None


def _extra_units(lines):
    lines[0] = {**lines[0], "quantity": lines[0]["quantity"] + 2}
    return lines, None


def _price_and_missing(lines):
    lines[0] = {**lines[0], "unit_price": lines[0]["unit_price"] + 10}
    lines = lines[:-1] + [{"description": "Natinal Mixd Pickle 1kg", "quantity": Decimal(2), "unit_price": Decimal(520)}]
    return lines, None


def _misspelled(lines):
    # OCR-style spelling errors that still match, plus a wrong grand total
    out = [{**l, "description": l["description"].replace("National", "Natinal").replace("Masala", "Masla")} for l in lines]
    stated = sum((l["unit_price"] * l["quantity"] for l in out), Decimal(0)) + Decimal(200)
    return out, stated


def seed(db: Session, *, demo_phone: str, pin: str, now: datetime | None = None) -> dict[str, int]:
    """Fill the database. Deterministic apart from dates, which are relative to `now`."""
    now = now or datetime.now(timezone.utc)
    rng = random.Random(42)
    pin_hash = hash_pin(pin)
    wipe(db)

    by_sku = _products(db, now)

    # every demo shop has opted in (decision G9; the column may become push_opt_in_at)
    retailers = [m.Retailer(name=s[0], phone=s[1] or demo_phone, area=s[2], segment=s[3],
                            whatsapp_opt_in_at=now - timedelta(days=HISTORY_DAYS)) for s in RETAILERS]
    db.add_all(retailers)
    db.flush()
    db.add(m.User(phone=DISTRIBUTOR_PHONE, name="OrderWise Distributor", role="distributor", pin_hash=pin_hash))
    db.add_all(m.User(phone=r.phone, name=r.name, role="retailer", retailer_id=r.id, pin_hash=pin_hash)
               for r in retailers)

    orders_by_retailer = {r.id: _orders(r, s, by_sku, rng, now) for r, s in zip(retailers, RETAILERS)}
    db.add_all(o for os in orders_by_retailer.values() for o in os)
    db.flush()  # order ids for khata notes

    for r, s in zip(retailers, RETAILERS):
        db.add_all(_khata(r, orders_by_retailer[r.id], s[4], rng))
    db.add(m.KhataEntry(retailer_id=retailers[3].id, entry_type="adjustment", amount=Decimal("-150.00"),
                        note="Damaged pack returned", created_at=now - timedelta(days=4)))
    offers = _offers(by_sku, now)
    db.add_all(offers)
    db.flush()

    invoices = _invoices(db, retailers[0], orders_by_retailer[retailers[0].id], [
        ("INV-2041", "manual", _clean), ("INV-2035", "ocr", _extra_units),
        ("INV-2029", "manual", _price_and_missing), ("INV-2022", "ocr", _misspelled)])
    invoices += _invoices(db, retailers[2], orders_by_retailer[retailers[2].id], [("KSM-118", "ocr", _extra_units)])
    invoices += _invoices(db, retailers[5], orders_by_retailer[retailers[5].id], [("CDN-77", "manual", _clean)])

    db.commit()
    return {"products": len(by_sku), "retailers": len(retailers),
            "orders": sum(len(v) for v in orders_by_retailer.values()),
            "pending orders": sum(o.status == "pending" for v in orders_by_retailer.values() for o in v),
            "users": len(retailers) + 1, "offers": len(offers), "invoices": invoices}


def main() -> None:
    from app.config import get_settings
    from app.db import SessionLocal

    settings = get_settings()
    if settings.env == "production":
        raise SystemExit("Refusing to wipe a production database.")
    if not settings.seed_pin:
        raise SystemExit("Set SEED_PIN in .env first: it becomes the PIN for every demo login.")

    with SessionLocal() as db:
        counts = seed(db, demo_phone=settings.demo_phone, pin=settings.seed_pin)
    print("Seeded:", ", ".join(f"{v} {k}" for k, v in counts.items()))
    print(f"Distributor login: {DISTRIBUTOR_PHONE}")
    print(f"Demo retailer login: {settings.demo_phone}  (other retailers: see RETAILERS in app/seed.py)")
    print("PIN for all of them: the SEED_PIN in your .env")


if __name__ == "__main__":
    main()
