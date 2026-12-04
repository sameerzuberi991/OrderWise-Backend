from decimal import Decimal

from sqlalchemy import func, select

from app import models as m


def test_distributor_endpoints_are_closed_to_retailers_and_strangers(client, retailer_auth):
    for path in ("/orders", "/orders/products", "/inventory", "/analytics/summary"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=retailer_auth).status_code == 403


def test_order_desk_lists_orders_with_totals(client, db, distributor_auth):
    from sqlalchemy import func, select

    from app import models as m
    orders = client.get("/orders", headers=distributor_auth).json()
    assert len(orders) == min(60, db.scalar(select(func.count()).select_from(m.Order)))
    first = orders[0]
    assert set(first) == {"id", "status", "source", "created_at", "retailer", "area", "items", "total", "trace_id"}
    assert first["total"] > 0 and first["items"][0]["quantity"] > 0


def test_fulfil_takes_stock_and_charges_the_khata(client, db, distributor_auth):
    pending = db.scalar(select(m.Order).where(m.Order.status == "pending"))
    items = list(pending.items)
    before = {i.product_id: i.product.stock_level for i in items}
    expected = sum((i.unit_price * i.quantity for i in items), Decimal(0))

    res = client.post(f"/orders/{pending.id}/fulfill", headers=distributor_auth)
    assert res.status_code == 200 and res.json()["status"] == "fulfilled"
    db.expire_all()
    for i in items:
        assert db.get(m.Product, i.product_id).stock_level == max(0, before[i.product_id] - i.quantity)
    debit = db.scalar(select(m.KhataEntry).where(m.KhataEntry.order_id == pending.id))
    assert debit.entry_type == "debit" and debit.amount == expected
    assert client.post(f"/orders/{pending.id}/fulfill", headers=distributor_auth).status_code == 409
    assert client.post("/orders/999999/fulfill", headers=distributor_auth).status_code == 404


def test_inventory_add_edit_restock_and_remove(client, distributor_auth):
    h = distributor_auth
    created = client.post("/inventory", headers=h, json={"name": " Shan Karahi ", "sku": "SH-KAR-50",
                                                         "unit_price": "180", "stock_level": "40",
                                                         "expiry_date": ""})
    assert created.status_code == 201, created.text
    p = created.json()
    assert p["name"] == "Shan Karahi" and p["unit_price"] == 180 and p["expiry_date"] is None

    assert client.post("/inventory", headers=h, json={"name": "x", "sku": "SH-KAR-50", "unit_price": 1}).status_code == 409
    assert client.post("/inventory", headers=h, json={"name": "x", "sku": "Y", "unit_price": "-5"}).status_code == 400
    assert client.post("/inventory", headers=h, json={"name": "", "sku": "Y", "unit_price": 5}).status_code == 400

    edited = client.patch(f"/inventory/{p['id']}", headers=h, json={"unit_price": 200, "expiry_date": "2020-01-01"}).json()
    assert edited["unit_price"] == 200 and edited["expiry_flag"] is True
    assert client.patch(f"/inventory/{p['id']}", headers=h, json={}).status_code == 400
    assert client.patch(f"/inventory/{p['id']}", headers=h, json={"stock_level": -1}).status_code == 400

    assert client.post(f"/inventory/{p['id']}/restock", headers=h, json={"amount": 10}).json()["stock_level"] == 50
    assert client.post(f"/inventory/{p['id']}/restock", headers=h, json={"amount": -999}).json()["stock_level"] == 0
    assert client.post(f"/inventory/{p['id']}/restock", headers=h, json={"amount": 0}).status_code == 400

    removed = client.post("/inventory/remove-expired", headers=h).json()
    assert set(removed["items"]) == {"Shan Karahi", "Rose Syrup 800ml"} and removed["removed"] == 2
    names = [x["name"] for x in client.get("/inventory", headers=h).json()]
    assert "Shan Karahi" not in names and "Rose Syrup 800ml" not in names
    assert client.delete("/inventory/999999", headers=h).status_code == 404


def test_price_cannot_go_below_the_floor(client, db, distributor_auth):
    ketchup = db.scalar(select(m.Product).where(m.Product.sku == "NF-KET-800"))
    res = client.patch(f"/inventory/{ketchup.id}", headers=distributor_auth, json={"unit_price": 100})
    assert res.status_code == 400 and "floor" in res.json()["detail"]


def test_analytics(client, distributor_auth):
    h = distributor_auth
    s = client.get("/analytics/summary", headers=h).json()
    assert set(s) == {"ordersThisWeek", "valueThisWeek", "activeRetailers"}
    days = client.get("/analytics/orders-per-day", headers=h).json()
    assert len(days) == 14 and sum(d["orders"] for d in days) > 0
    top = client.get("/analytics/top-products", headers=h).json()
    assert 0 < len(top) <= 5 and top[0]["quantity"] >= top[-1]["quantity"]


def test_order_desk_filters_by_status_and_shows_source(client, distributor_auth):
    pending = client.get("/orders?status=pending", headers=distributor_auth).json()
    done = client.get("/orders?status=fulfilled", headers=distributor_auth).json()
    assert pending and all(o["status"] == "pending" for o in pending)
    assert done and all(o["status"] == "fulfilled" for o in done)
    assert {o["source"] for o in pending + done} <= {"whatsapp", "web"}
    assert client.get("/orders?status=shipped", headers=distributor_auth).status_code == 422


def test_payment_is_a_khata_credit_and_lowers_the_balance(client, db, distributor_auth, retailer_auth):
    from app.seed import DISTRIBUTOR_PHONE  # noqa: F401
    me = client.get("/retailers/me", headers=retailer_auth).json()
    before = client.get("/me/khata", headers=retailer_auth).json()["balance"]
    res = client.post(f"/retailers/{me['id']}/payments", headers=distributor_auth, json={"amount": 500, "note": "Cash"})
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["entry_type"] == "credit" and body["amount"] == 500 and body["balance"] == before - 500
    khata = client.get("/me/khata", headers=retailer_auth).json()
    assert khata["balance"] == before - 500 and khata["entries"][0]["note"] == "Cash"
    assert client.post(f"/retailers/{me['id']}/payments", headers=distributor_auth, json={"amount": 0}).status_code == 422
    assert client.post("/retailers/999999/payments", headers=distributor_auth, json={"amount": 5}).status_code == 404
    assert client.post(f"/retailers/{me['id']}/payments", headers=retailer_auth, json={"amount": 5}).status_code == 403


def test_retailer_list_carries_each_khata_balance(client, distributor_auth, retailer_auth):
    me = client.get("/retailers/me", headers=retailer_auth).json()
    mine = client.get("/me/khata", headers=retailer_auth).json()["balance"]
    listed = {r["id"]: r for r in client.get("/retailers", headers=distributor_auth).json()}
    assert listed[me["id"]]["balance"] == mine
    client.post(f"/retailers/{me['id']}/payments", headers=distributor_auth, json={"amount": 250})
    listed = {r["id"]: r for r in client.get("/retailers", headers=distributor_auth).json()}
    assert listed[me["id"]]["balance"] == mine - 250


def test_pack_size_can_be_set_and_cleared(client, db, distributor_auth):
    from sqlalchemy import select

    from app import models as m
    p = db.scalar(select(m.Product).where(m.Product.sku == "NF-KET-800"))
    h = distributor_auth
    assert client.patch(f"/inventory/{p.id}", headers=h, json={"pack_size": 24}).json()["pack_size"] == 24
    assert client.patch(f"/inventory/{p.id}", headers=h, json={"pack_size": ""}).json()["pack_size"] is None
    assert client.patch(f"/inventory/{p.id}", headers=h, json={"pack_size": 0}).status_code == 400
