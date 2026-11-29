from decimal import Decimal

from sqlalchemy import select

from app import models as m
from tests.conftest import RETAILER_PHONE


def _me(db):
    return db.scalar(select(m.Retailer).where(m.Retailer.phone == RETAILER_PHONE))


def test_retailer_endpoints_need_a_retailer_login(client, distributor_auth):
    for path in ("/me/orders", "/me/khata", "/me/offers", "/me/reorder-suggestions", "/me/invoices"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=distributor_auth).status_code == 403


def test_order_history_is_only_mine_and_newest_first(client, db, retailer_auth):
    orders = client.get("/me/orders", headers=retailer_auth).json()
    mine = {o.id for o in db.scalars(select(m.Order).where(m.Order.retailer_id == _me(db).id))}
    assert {o["id"] for o in orders} == mine
    assert [o["created_at"] for o in orders] == sorted((o["created_at"] for o in orders), reverse=True)
    line = orders[0]["items"][0]
    assert line["line_total"] == line["unit_price"] * line["quantity"]
    assert orders[0]["total"] == sum(i["line_total"] for i in orders[0]["items"])


def test_one_tap_reorder_copies_items_at_todays_price(client, db, retailer_auth):
    past = client.get("/me/orders", headers=retailer_auth).json()[-1]
    res = client.post(f"/me/orders/{past['id']}/reorder", headers=retailer_auth)
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["order"]["status"] == "pending"
    assert {(a["product_id"], a["quantity"]) for a in body["added"]} == {(i["product_id"], i["quantity"]) for i in past["items"]}
    assert body["skipped"] == []
    assert client.get("/me/orders", headers=retailer_auth).json()[0]["id"] == body["order"]["id"]


def test_reorder_caps_at_stock_and_skips_what_cannot_be_sold(client, db, retailer_auth):
    past = client.get("/me/orders", headers=retailer_auth).json()[0]
    first, *rest = past["items"]
    db.get(m.Product, first["product_id"]).stock_level = 1
    for item in rest:
        db.get(m.Product, item["product_id"]).active = False
    db.commit()
    body = client.post(f"/me/orders/{past['id']}/reorder", headers=retailer_auth).json()
    assert [(a["product_id"], a["quantity"], a["requested"]) for a in body["added"]] == [(first["product_id"], 1, first["quantity"])]
    assert {s["reason"] for s in body["skipped"]} <= {"no longer sold"} and len(body["skipped"]) == len(rest)

    db.get(m.Product, first["product_id"]).stock_level = 0
    db.commit()
    blocked = client.post(f"/me/orders/{past['id']}/reorder", headers=retailer_auth)
    assert blocked.status_code == 409 and "out of stock" in blocked.json()["detail"]


def test_cannot_reorder_someone_elses_order(client, db, retailer_auth):
    other = db.scalar(select(m.Order).where(m.Order.retailer_id != _me(db).id))
    assert client.post(f"/me/orders/{other.id}/reorder", headers=retailer_auth).status_code == 404


def test_place_order_merges_duplicates_and_validates(client, db, retailer_auth):
    soap = db.scalar(select(m.Product).where(m.Product.sku == "GT-SOP-130"))
    res = client.post("/me/orders", headers=retailer_auth,
                      json={"items": [{"product_id": soap.id, "quantity": 2}, {"product_id": soap.id, "quantity": 3}]})
    assert res.status_code == 201
    assert [(i["product_id"], i["quantity"]) for i in res.json()["order"]["items"]] == [(soap.id, 5)]
    assert client.post("/me/orders", headers=retailer_auth, json={"items": []}).status_code == 422
    assert client.post("/me/orders", headers=retailer_auth,
                       json={"items": [{"product_id": soap.id, "quantity": 0}]}).status_code == 422


def test_khata_statement_runs_to_the_balance(client, db, retailer_auth):
    k = client.get("/me/khata", headers=retailer_auth).json()
    entries = db.scalars(select(m.KhataEntry).where(m.KhataEntry.retailer_id == _me(db).id)).all()
    expected = sum((-e.amount if e.entry_type == "credit" else e.amount for e in entries), Decimal(0))
    assert Decimal(str(k["balance"])) == expected > 0
    assert k["entries"][0]["balance_after"] == k["balance"]
    assert all(e["amount"] < 0 for e in k["entries"] if e["entry_type"] == "credit")


def test_offers_respect_segment_and_dates(client, retailer_auth):
    names = {o["name"] for o in client.get("/me/offers", headers=retailer_auth).json()}
    # demo retailer is "gold": sees the gold-only tea offer, never the ended biscuit offer
    assert names == {"5% off ketchup, 6 or more", "Rs 30 off tea for gold retailers", "3% off all spices, 12 or more"}


def test_offers_hide_gold_offer_from_regular_retailers(client, db):
    from tests.conftest import TEST_PIN
    token = client.post("/auth/login", json={"phone": "923002222222", "pin": TEST_PIN}).json()["access_token"]
    names = {o["name"] for o in client.get("/me/offers", headers={"Authorization": f"Bearer {token}"}).json()}
    assert names == {"5% off ketchup, 6 or more", "3% off all spices, 12 or more", "Rs 15 off cooking oil, 6 or more"}


def test_reorder_suggestions_explain_themselves(client, retailer_auth):
    s = client.get("/me/reorder-suggestions", headers=retailer_auth).json()
    assert 0 < len(s) <= 4
    assert all(x["quantity"] >= 1 and "usually" in x["explanation"] for x in s)


def test_web_orders_are_marked_web(client, retailer_auth):
    past = client.get("/me/orders", headers=retailer_auth).json()[-1]
    body = client.post(f"/me/orders/{past['id']}/reorder", headers=retailer_auth).json()
    assert body["order"]["source"] == "web"


def test_khata_since_limits_lines_not_balance(client, retailer_auth):
    full = client.get("/me/khata", headers=retailer_auth).json()
    recent = client.get("/me/khata?since=2999-01-01", headers=retailer_auth).json()
    assert recent["entries"] == [] and recent["balance"] == full["balance"]
    assert client.get("/me/khata?since=not-a-date", headers=retailer_auth).status_code == 422
