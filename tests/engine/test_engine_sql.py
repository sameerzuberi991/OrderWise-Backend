"""The Engine against the seeded test database and through the API."""
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select

from app.contracts import DecisionAction, Intent, IntentItem, RetailerContext
from app.engine import build_engine
from app.models import DecisionTrace, Product, Retailer

D = Decimal


def _product(db, sku):
    return db.scalar(select(Product).where(Product.sku == sku))


def _context(db, segment):
    retailer = db.scalar(select(Retailer).where(Retailer.segment == segment).order_by(Retailer.id))
    return RetailerContext(retailer_id=retailer.id, phone=retailer.phone, name=retailer.name, area=retailer.area,
                           segment=segment)


def _order(product_id, qty):
    return Intent(type="order", raw_text="x", items=[IntentItem(product_id=product_id, qty=D(qty))])


def test_seeded_ketchup_offer_applies_from_six_and_the_trace_is_saved(db):
    ketchup = _product(db, "NF-KET-800")  # Rs 550, "5% off ketchup, 6 or more"
    decision = build_engine(db).decide(_order(ketchup.id, 6), _context(db, "regular"))
    db.commit()

    assert decision.action is DecisionAction.suggest_discount
    assert decision.items[0].net_unit_price == D("522.50")
    row = db.get(DecisionTrace, UUID(decision.trace_id))
    assert row.kind == "engine" and row.explanation == decision.explanation
    assert row.outcome["price"] == str(decision.price)


def test_store_loads_only_offers_that_could_apply(db):
    tea = _product(db, "GT-TEA-190")      # gold-only Rs 30 off tea; "winter tea week" has not started
    biscuits = _product(db, "GT-BIS-FP")  # its 10% offer has ended
    engine = build_engine(db)
    regular = engine.decide(_order(tea.id, 4), _context(db, "regular"))
    gold = engine.decide(_order(tea.id, 4), _context(db, "gold"))
    ended = engine.decide(_order(biscuits.id, 1), _context(db, "regular"))

    def loaded_offers(decision):
        return [o["name"] for o in db.get(DecisionTrace, UUID(decision.trace_id)).inputs["offers"]]

    assert regular.applied_offers == [] and gold.applied_offers[0].name == "Rs 30 off tea for gold retailers"
    assert loaded_offers(regular) == []
    assert "10% off biscuits (ended)" not in loaded_offers(ended)


def test_reorder_suggestions_are_traced_once_and_reused_on_refresh(client, retailer_auth, db):
    def trace_count():
        return db.scalar(select(func.count()).select_from(DecisionTrace))

    before = trace_count()
    first = client.get("/me/reorder-suggestions", headers=retailer_auth).json()
    after_first = trace_count()
    again = client.get("/me/reorder-suggestions", headers=retailer_auth).json()

    assert first and all(s["trace_id"] for s in first)
    assert after_first == before + len(first)
    assert trace_count() == after_first  # a refresh writes nothing new
    assert [s["trace_id"] for s in again] == [s["trace_id"] for s in first]
    saved = db.get(DecisionTrace, UUID(first[0]["trace_id"]))
    assert saved.action == "send_reminder" and saved.explanation == first[0]["explanation"]


def test_dev_decide_saves_the_trace_and_rejects_unsupported_intents(client, distributor_auth, db):
    retailer_id = db.scalar(select(Retailer.id).order_by(Retailer.id))
    ketchup = _product(db, "NF-KET-800")
    before = db.scalar(select(func.count()).select_from(DecisionTrace))

    ok = client.post("/dev/decide", headers=distributor_auth, json={
        "retailer_id": retailer_id,
        "intent": {"type": "order", "raw_text": "6 ketchup", "items": [{"product_id": ketchup.id, "qty": 6}]}})
    assert ok.status_code == 200, ok.text
    assert ok.json()["action"] == "suggest_discount"
    assert db.scalar(select(func.count()).select_from(DecisionTrace)) == before + 1

    rejected = client.post("/dev/decide", headers=distributor_auth,
                           json={"retailer_id": retailer_id, "intent": {"type": "confirm", "raw_text": "haan"}})
    assert rejected.status_code == 422
