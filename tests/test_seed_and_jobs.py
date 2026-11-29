from decimal import Decimal

from sqlalchemy import func, select

from app import models as m
from app.security import hash_pin, verify_pin
from app.tasks import ping


def test_every_product_has_a_floor_at_or_below_its_price(db):
    products = db.scalars(select(m.Product)).all()
    from app.seed import PRODUCTS
    assert len(products) == len(PRODUCTS)
    assert all(p.price_floor is not None and p.price_floor <= p.unit_price for p in products)


def test_every_retailer_has_a_login_and_a_regular_order_history(db):
    for retailer in db.scalars(select(m.Retailer)).all():
        assert db.scalar(select(m.User).where(m.User.retailer_id == retailer.id)) is not None
        orders = db.scalar(select(func.count()).select_from(m.Order).where(m.Order.retailer_id == retailer.id))
        assert orders >= 4


def test_order_items_record_the_price_charged(db):
    assert db.scalar(select(func.count()).select_from(m.OrderItem).where(m.OrderItem.unit_price.is_(None))) == 0


def test_khata_leaves_each_retailer_owing_something(db):
    for retailer in db.scalars(select(m.Retailer)).all():
        entries = db.scalars(select(m.KhataEntry).where(m.KhataEntry.retailer_id == retailer.id)).all()
        balance = sum((-e.amount if e.entry_type == "credit" else e.amount for e in entries), Decimal(0))
        assert balance > 0, retailer.name


def test_seed_can_be_rerun(db):
    from app.seed import seed
    seed(db, demo_phone="923001111111", pin="4321")
    from app.seed import RETAILERS
    assert db.scalar(select(func.count()).select_from(m.Retailer)) == len(RETAILERS)


def test_pin_hashing():
    stored = hash_pin("4321")
    assert "4321" not in stored
    assert verify_pin("4321", stored)
    assert not verify_pin("4322", stored)
    assert not verify_pin("4321", "garbage")


def test_celery_runs_a_task_inline_when_eager():
    assert ping.delay().get(timeout=5) == "pong"


def test_blank_jwt_secret_falls_back_to_the_dev_secret_and_production_refuses_it(monkeypatch):
    import pytest

    from app.config import DEV_JWT_SECRET, Settings, get_settings
    assert Settings(jwt_secret="", _env_file=None).jwt_secret == DEV_JWT_SECRET

    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("JWT_SECRET", "")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError):
            get_settings()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_seed_gives_every_screen_something_to_show(db):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    orders = db.scalars(select(m.Order)).all()
    recent = [o for o in orders if (o.created_at.replace(tzinfo=None) if o.created_at.tzinfo else o.created_at) > now - timedelta(days=7)]
    assert sum(o.status == "pending" for o in orders) >= 5  # a busy order desk
    assert len(recent) >= 10                                # "this week" figures are not empty
    invoices = db.scalars(select(m.Invoice)).all()
    assert len(invoices) == 6 and all(i.status == "reconciled" for i in invoices)
    results = {r.result for r in db.scalars(select(m.ReconciliationResult)).all()}
    assert {"matched", "qty_mismatch", "price_mismatch", "missing_in_order", "missing_in_invoice", "total_mismatch"} <= results
    flagged = db.scalar(select(func.count()).select_from(m.ReconciliationResult).where(m.ReconciliationResult.result != "matched"))
    assert db.scalar(select(func.count()).select_from(m.DecisionTrace)) == flagged
    assert db.scalar(select(m.Product).where(m.Product.stock_level == 0)) is not None   # an out-of-stock item


def test_decision_columns_are_seeded(db):
    assert all(r.whatsapp_opt_in_at is not None for r in db.scalars(select(m.Retailer)))
    ketchup = db.scalar(select(m.Product).where(m.Product.sku == "NF-KET-800"))
    assert ketchup.pack_size == 12
    assert db.scalar(select(m.Product).where(m.Product.sku == "GT-SYR-800")).pack_size is None


def test_reminders_are_unique_per_retailer_product_and_due_date(db):
    import pytest
    from datetime import date
    from sqlalchemy.exc import IntegrityError
    r = db.scalar(select(m.Retailer))
    p = db.scalar(select(m.Product))
    db.add(m.Reminder(retailer_id=r.id, product_id=p.id, due_on=date(2026, 12, 9), remind_on=date(2026, 12, 7)))
    db.commit()
    db.add(m.Reminder(retailer_id=r.id, product_id=p.id, due_on=date(2026, 12, 9), remind_on=date(2026, 12, 7)))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
