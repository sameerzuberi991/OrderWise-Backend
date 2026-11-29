import io
import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select

from app import models as m
from app.reconciliation.extract import extract_invoice, parse_item_line
from app.reconciliation.matching import normalise, similarity
from tests.conftest import RETAILER_PHONE

D = Decimal


# ---------------------------------------------------------------- reading lines
@pytest.mark.parametrize("line, desc, qty, price, total", [
    ("Biryani Masala 39g      6     150     900", "Biryani Masala 39g", 6, "150.00", "900.00"),
    ("1. Tomato Ketchup 800g  6  550.00  3,300/-", "Tomato Ketchup 800g", 6, "550.00", "3300.00"),
    ("6 x Chai Patti 600 3600", "Chai Patti", 6, "600.00", "3600.00"),
    ("Sabun 130g   12    1500", "Sabun 130g", 12, "125.00", "1500.00"),
    ("2 | Danedar Tea 190g | 4 | Rs 600 | Rs. 2,400", "Danedar Tea 190g", 4, "600.00", "2400.00"),
    ("اچار ۶ ۵۲۰ ۳۱۲۰", "اچار", 6, "520.00", "3120.00"),
    ("Ketchup 6pcs 550 3300", "Ketchup", 6, "550.00", "3300.00"),
])
def test_item_lines(line, desc, qty, price, total):
    item = parse_item_line(line)
    assert item is not None
    assert (item.description, item.quantity, item.unit_price, item.line_total) == (desc, D(qty), D(price), D(total))


@pytest.mark.parametrize("line", ["Item  Qty  Rate  Amount", "Thank you!", "12 500", "----", "Rs 900"])
def test_non_item_lines_are_ignored(line):
    assert parse_item_line(line) is None


def test_whole_invoice():
    text = """Al-Noor Distributors
    Invoice No: INV-2041        Date: 05/11/2026
    Item                 Qty   Rate   Amount
    Biryani Masala 39g    6    150     900
    Tomato Ketchup 800g   6    550    3,300
    Sub Total                         4,200
    Discount                            100
    Grand Total                       4,100
    """
    inv = extract_invoice(text)
    assert inv.invoice_number == "INV-2041"
    assert str(inv.invoice_date) == "2026-11-05"
    assert inv.total == D("4100.00")
    assert [l.description for l in inv.lines] == ["Biryani Masala 39g", "Tomato Ketchup 800g"]


def test_fuzzy_names():
    assert similarity(normalise("Natinal Biryani Masla"), normalise("National Biryani Masala 39g")) >= 0.6
    assert similarity(normalise("chai patti"), normalise("chai patti")) == 1.0
    assert similarity(normalise("sabun"), normalise("National Tomato Ketchup 800g")) < 0.6


# ---------------------------------------------------------------- matching
def _me(db):
    return db.scalar(select(m.Retailer).where(m.Retailer.phone == RETAILER_PHONE))


def _latest_order(db):
    return db.scalars(select(m.Order).where(m.Order.retailer_id == _me(db).id)
                      .order_by(m.Order.created_at.desc())).first()


def _lines_for(order, tweak=None):
    lines = []
    for i in order.items:
        line = {"description": i.product.name, "quantity": i.quantity, "unit_price": float(i.unit_price)}
        lines.append(tweak(i, line) if tweak else line)
    return lines


def test_clean_invoice_matches_everything(client, db, retailer_auth):
    order = _latest_order(db)
    res = client.post("/me/invoices/manual", headers=retailer_auth, json={"lines": _lines_for(order)})
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "reconciled" and body["order_id"] == order.id
    assert body["totals"]["flagged"] == 0 and body["totals"]["matched"] == len(order.items)
    assert {r["result"] for r in body["results"]} == {"matched"}


def test_differences_are_flagged_explained_and_traced(client, db, retailer_auth):
    order = _latest_order(db)
    first = order.items[0]

    def tweak(item, line):
        if item.id == first.id:
            line.update(quantity=item.quantity + 2, unit_price=float(item.unit_price) + 10)
        return line

    lines = _lines_for(order, tweak)[:-1] if len(order.items) > 1 else _lines_for(order, tweak)
    lines.append({"description": "Mystery Gadget Pro", "quantity": 1, "unit_price": 999})
    body = client.post("/me/invoices/manual", headers=retailer_auth,
                       json={"order_id": order.id, "lines": lines}).json()
    by_result = {}
    for r in body["results"]:
        by_result.setdefault(r["result"], []).append(r)

    qty = by_result["qty_mismatch"][0]
    assert first.product.name in qty["explanation"] and "2 extra" in qty["explanation"]
    assert "Rs 10" in qty["explanation"] or "each" in qty["explanation"]  # price difference mentioned too
    assert "Couldn't match" in by_result["missing_in_order"][0]["explanation"]
    if len(order.items) > 1:
        assert by_result["missing_in_invoice"][0]["expected"]["product"] == order.items[-1].product.name
    assert by_result["total_mismatch"][0]["explanation"].startswith("The invoice total is")

    for r in body["results"]:
        if r["result"] == "matched":
            assert r["trace_id"] is None
        else:
            trace = db.get(m.DecisionTrace, __import__("uuid").UUID(r["trace_id"]))
            assert trace.kind == "reconciliation" and trace.action == r["result"]
            assert trace.explanation == r["explanation"] and trace.inputs["invoice_id"] == body["id"]


def test_total_mismatch_mentions_the_khata(client, db, retailer_auth):
    delivered = db.scalars(select(m.Order).where(m.Order.retailer_id == _me(db).id, m.Order.status == "fulfilled")
                           .order_by(m.Order.created_at.desc())).first()
    body = client.post("/me/invoices/manual", headers=retailer_auth,
                       json={"order_id": delivered.id, "total": 1, "lines": _lines_for(delivered)}).json()
    total = next(r for r in body["results"] if r["result"] == "total_mismatch")
    assert "Your khata was charged" in total["explanation"]
    assert body["totals"]["khata_charged"] > 0


def test_rematch_against_another_order_and_ownership(client, db, retailer_auth):
    mine = db.scalars(select(m.Order).where(m.Order.retailer_id == _me(db).id).order_by(m.Order.created_at.desc())).all()
    body = client.post("/me/invoices/manual", headers=retailer_auth, json={"lines": _lines_for(mine[0])}).json()
    again = client.post(f"/me/invoices/{body['id']}/reconcile", headers=retailer_auth, json={"order_id": mine[1].id})
    assert again.status_code == 200 and again.json()["order_id"] == mine[1].id

    other = db.scalar(select(m.Order).where(m.Order.retailer_id != _me(db).id))
    assert client.post(f"/me/invoices/{body['id']}/reconcile", headers=retailer_auth,
                       json={"order_id": other.id}).status_code == 404
    assert client.post("/me/invoices/manual", headers=retailer_auth,
                       json={"order_id": other.id, "lines": [{"description": "x", "quantity": 1}]}).status_code == 404
    listed = client.get("/me/invoices", headers=retailer_auth).json()
    assert listed[0]["id"] == body["id"] and listed[0]["source"] == "manual"


def test_another_retailer_cannot_see_my_invoice(client, retailer_auth):
    from tests.conftest import TEST_PIN
    body = client.post("/me/invoices/manual", headers=retailer_auth,
                       json={"lines": [{"description": "Ketchup", "quantity": 1}]}).json()
    token = client.post("/auth/login", json={"phone": "923002222222", "pin": TEST_PIN}).json()["access_token"]
    assert client.get(f"/me/invoices/{body['id']}", headers={"Authorization": f"Bearer {token}"}).status_code == 404


# ---------------------------------------------------------------- photo upload
def _png(text: str = "hello") -> bytes:
    img = Image.new("RGB", (400, 200), "white")
    ImageDraw.Draw(img).text((10, 10), text, fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_upload_reads_matches_and_rejects_bad_files(client, db, retailer_auth, monkeypatch):
    order = _latest_order(db)
    text = "\n".join(f"{i.product.name}  {i.quantity}  {i.unit_price}  {i.unit_price * i.quantity}" for i in order.items)
    monkeypatch.setattr("app.reconciliation.ocr.image_to_text", lambda path: text)

    res = client.post("/me/invoices", headers=retailer_auth, files={"file": ("bill.png", _png(), "image/png")})
    assert res.status_code == 202, res.text
    body = res.json()
    assert body["status"] == "reconciled" and body["source"] == "ocr"
    assert body["order_id"] == order.id and body["totals"]["flagged"] == 0

    assert client.post("/me/invoices", headers=retailer_auth,
                       files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")}).status_code == 415
    assert client.post("/me/invoices", headers=retailer_auth,
                       files={"file": ("a.png", b"not an image", "image/png")}).status_code == 415


def test_unreadable_photo_fails_with_a_helpful_message(client, retailer_auth, monkeypatch):
    monkeypatch.setattr("app.reconciliation.ocr.image_to_text", lambda path: "blurry nothing here")
    body = client.post("/me/invoices", headers=retailer_auth, files={"file": ("b.png", _png(), "image/png")}).json()
    assert body["status"] == "failed" and "enter the lines by hand" in body["error"]

    monkeypatch.setattr("app.reconciliation.ocr.image_to_text", lambda path: "Tomato Ketchup 800g 6 550 3300")
    retried = client.post(f"/me/invoices/{body['id']}/retry", headers=retailer_auth).json()
    assert retried["status"] == "reconciled" and retried["lines"][0]["product_name"] == "National Tomato Ketchup 800g"


def test_missing_tesseract_is_reported_not_crashed(client, retailer_auth, monkeypatch):
    from app.reconciliation.ocr import OcrUnavailable

    def boom(path):
        raise OcrUnavailable("Invoice reading (OCR) is not set up on the server yet.")
    monkeypatch.setattr("app.reconciliation.ocr.image_to_text", boom)
    body = client.post("/me/invoices", headers=retailer_auth, files={"file": ("c.png", _png(), "image/png")}).json()
    assert body["status"] == "failed" and "OCR" in body["error"]


FONT = Path("/System/Library/Fonts/Supplemental/Arial.ttf")


@pytest.mark.skipif(shutil.which("tesseract") is None or not FONT.exists(), reason="needs Tesseract and Arial")
def test_real_ocr_on_a_tilted_photo():
    from app.reconciliation.ocr import image_to_text
    img = Image.new("L", (1400, 600), 235)
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(str(FONT), 34)
    rows = ["Invoice No: INV-77   Date: 12/11/2026",
            "National Biryani Masala 39g    6    150    900",
            "National Tomato Ketchup 800g   6    550    3300",
            "Grand Total                              4200"]
    for n, row in enumerate(rows):
        draw.text((60, 60 + n * 110), row, fill=20, font=font)
    tilted = img.rotate(3, expand=True, fillcolor=235)
    path = Path(__import__("tempfile").mkdtemp()) / "tilted.png"
    tilted.save(path)

    inv = extract_invoice(image_to_text(path))
    assert inv.total == D("4200.00")
    assert [(l.quantity, l.line_total) for l in inv.lines] == [(D(6), D("900.00")), (D(6), D("3300.00"))]


def test_auto_match_prefers_the_order_whose_quantities_agree(client, db, retailer_auth):
    older = db.scalars(select(m.Order).where(m.Order.retailer_id == _me(db).id)
                       .order_by(m.Order.created_at.asc())).first()
    # a newer order with the same products but different quantities
    client.post(f"/me/orders/{older.id}/reorder", headers=retailer_auth)
    newest = db.scalars(select(m.Order).where(m.Order.retailer_id == _me(db).id)
                        .order_by(m.Order.created_at.desc(), m.Order.id.desc())).first()
    for item in newest.items:
        item.quantity += 3
    db.commit()
    body = client.post("/me/invoices/manual", headers=retailer_auth, json={"lines": _lines_for(older)}).json()
    assert body["order_id"] == older.id and body["totals"]["flagged"] == 0
