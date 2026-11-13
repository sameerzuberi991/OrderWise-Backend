"""Demo data for every shared table. Wipes and re-inserts, so it is safe to re-run:

    python -m app.seed

Replaces the prototype's `npm run seed`. Needs DATABASE_URL and SEED_PIN in .env.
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
    ("National Tomato Ketchup 800g", "NF-KET-800", "sauces", 550, 35, 18),
    ("National Mixed Pickle 1kg", "NF-PIC-1000", "sauces", 520, 90, 120),
    ("Danedar Black Tea 190g", "GT-TEA-190", "beverages", 600, 140, 210),
    ("Egg & Milk Biscuits Family Pack", "GT-BIS-FP", "snacks", 120, 300, 25),
    ("Beauty Bar Soap 130g", "GT-SOP-130", "personal care", 125, 220, None),
    ("Rose Syrup 800ml", "GT-SYR-800", "beverages", 400, 60, -6),  # already expired
]

# sku -> what a shopkeeper might actually type
ALIASES = {
    "NF-BIR-39": ["biryani masala", "biryani ka masala"],
    "NF-TIK-39": ["tikka masala"],
    "NF-QOR-39": ["qorma masala", "korma masala"],
    "NF-CHA-50": ["chaat masala", "chat masala"],
    "NF-KET-800": ["ketchup", "tamatar ketchup", "tomato sauce"],
    "NF-PIC-1000": ["achar", "achaar", "mixed achar"],
    "GT-TEA-190": ["chai", "chai patti", "chai ki patti", "tea"],
    "GT-BIS-FP": ["biskut", "biscuit", "anday wale biscuit"],
    "GT-SOP-130": ["sabun", "saban", "soap"],
    "GT-SYR-800": ["sharbat", "lal sharbat", "rose sharbat"],
}

# name, phone (None = DEMO_PHONE), area, segment, days between orders, days since the last order
RETAILERS = [
    ("Bismillah Kiryana Store", None, "Saddar", "gold", 7, 6),          # due to reorder tomorrow
    ("Al-Madina General Store", "923002222222", "Korangi", "regular", 10, 3),
    ("Karachi Super Mart", "923003333333", "Gulshan-e-Iqbal", "gold", 14, 13),
    ("Faisal Traders", "923004444444", "North Nazimabad", "regular", 7, 1),
    ("New Quetta Store", "923005555555", "Saddar", "regular", 10, 9),
]

HISTORY_DAYS = 56
FLOOR_RATIO = Decimal("0.85")  # price floor = 85% of list price


def wipe(db: Session) -> None:
    for model in (m.ReconciliationResult, m.InvoiceLine, m.Invoice, m.KhataEntry, m.DecisionTrace,
                  m.Offer, m.ProductAlias, m.OrderItem, m.Order, m.User, m.Product, m.Retailer):
        db.execute(delete(model))
    db.flush()


def seed(db: Session, *, demo_phone: str, pin: str, now: datetime | None = None) -> dict[str, int]:
    """Fill the database. Deterministic apart from dates, which are relative to `now`."""
    now = now or datetime.now(timezone.utc)
    rng = random.Random(42)
    pin_hash = hash_pin(pin)
    wipe(db)

    # ---- products and aliases
    products = []
    for name, sku, category, price, stock, expiry_days in PRODUCTS:
        price = Decimal(price)
        products.append(m.Product(
            name=name, sku=sku, category=category, unit_price=price,
            price_floor=(price * FLOOR_RATIO).quantize(Decimal("1")),
            stock_level=stock,
            expiry_date=(now + timedelta(days=expiry_days)).date() if expiry_days is not None else None,
            expiry_flag=expiry_days is not None and expiry_days <= 30,
            active=True,
        ))
    db.add_all(products)
    db.flush()
    by_sku = {p.sku: p for p in products}
    db.add_all(m.ProductAlias(product_id=by_sku[sku].id, alias=a) for sku, names in ALIASES.items() for a in names)

    # ---- retailers and logins
    retailers = [m.Retailer(name=name, phone=phone or demo_phone, area=area, segment=segment)
                 for name, phone, area, segment, _, _ in RETAILERS]
    db.add_all(retailers)
    db.flush()
    db.add(m.User(phone=DISTRIBUTOR_PHONE, name="OrderWise Distributor", role="distributor", pin_hash=pin_hash))
    db.add_all(m.User(phone=r.phone, name=r.name, role="retailer", retailer_id=r.id, pin_hash=pin_hash)
               for r in retailers)

    # ---- order history: each retailer reorders a usual basket on a steady rhythm,
    # so reorder prediction has a real pattern to find.
    order_count = 0
    for i, (retailer, spec) in enumerate(zip(retailers, RETAILERS)):
        cadence, last_gap = spec[4], spec[5]
        usual = [products[(i * 2 + k) % len(products)] for k in range(3)]
        usual_qty = {p.id: rng.randint(4, 10) for p in usual}

        days_ago = last_gap
        unpaid = []
        while days_ago <= HISTORY_DAYS:
            created = now - timedelta(days=days_ago, hours=rng.randint(0, 6))
            status = "pending" if days_ago < 2 else "fulfilled"
            order = m.Order(retailer_id=retailer.id, status=status, created_at=created)
            db.add(order)
            db.flush()
            order_count += 1

            basket = list(usual)
            if rng.random() < 0.3:  # the odd extra item
                basket.append(rng.choice([p for p in products if p not in usual and p.sku != "GT-SYR-800"]))
            total = Decimal(0)
            for p in basket:
                qty = max(1, usual_qty.get(p.id, 3) + rng.choice([-1, 0, 0, 1]))
                db.add(m.OrderItem(order_id=order.id, product_id=p.id, quantity=qty, unit_price=p.unit_price))
                total += p.unit_price * qty

            # ---- khata: delivery is a debit; older orders have been paid off.
            if status == "fulfilled":
                db.add(m.KhataEntry(retailer_id=retailer.id, entry_type="debit", amount=total,
                                    order_id=order.id, note=f"Order #{order.id} delivered", created_at=created))
                if len(unpaid) >= 2:  # everything except the two most recent deliveries is settled
                    db.add(m.KhataEntry(retailer_id=retailer.id, entry_type="credit", amount=total,
                                        order_id=order.id, note=f"Payment for order #{order.id}",
                                        created_at=created + timedelta(days=cadence)))
                else:
                    unpaid.append(order.id)
            days_ago += cadence + rng.choice([-1, 0, 0, 1])

    db.add(m.KhataEntry(retailer_id=retailers[3].id, entry_type="adjustment", amount=Decimal("-150.00"),
                        note="Damaged pack returned", created_at=now - timedelta(days=4)))

    # ---- offers: one of each kind the engine has to handle
    db.add_all([
        m.Offer(name="5% off ketchup, 6 or more", product_id=by_sku["NF-KET-800"].id, discount_type="percent",
                discount_value=Decimal(5), min_qty=6, starts_at=now - timedelta(days=10), ends_at=now + timedelta(days=20)),
        m.Offer(name="Rs 30 off tea for gold retailers", product_id=by_sku["GT-TEA-190"].id, discount_type="flat",
                discount_value=Decimal(30), min_qty=4, retailer_segment="gold",
                starts_at=now - timedelta(days=5), ends_at=now + timedelta(days=25)),
        m.Offer(name="3% off all spices, 12 or more", category="spices", discount_type="percent",
                discount_value=Decimal(3), min_qty=12, stackable=True, starts_at=now - timedelta(days=30)),
        m.Offer(name="10% off biscuits (ended)", product_id=by_sku["GT-BIS-FP"].id, discount_type="percent",
                discount_value=Decimal(10), min_qty=1, starts_at=now - timedelta(days=40), ends_at=now - timedelta(days=7)),
    ])

    db.commit()
    return {"products": len(products), "retailers": len(retailers), "orders": order_count,
            "users": len(retailers) + 1, "offers": 4}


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
