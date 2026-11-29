"""Distributor stock room (ported from the Node prototype's routes/inventory.js).

The web form sends raw text values, so fields are parsed here with the same
messages the prototype used."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts import Money
from app.db import get_db
from app.deps import require_role
from app.models import Product

router = APIRouter(prefix="/inventory", tags=["distributor"], dependencies=[Depends(require_role("distributor"))])

EXPIRY_WARNING_DAYS = 30


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    sku: str
    category: Optional[str]
    unit_price: Money
    price_floor: Optional[Money]
    stock_level: int
    expiry_flag: bool
    expiry_date: Optional[date]
    active: bool
    pack_size: Optional[int]  # pieces per carton/peti


class RemovedOut(BaseModel):
    removed: int
    items: list[str]


def expiry_flag(due: Optional[date]) -> bool:
    """'Expiring soon' badge: due within 30 days, or already past."""
    return due is not None and due <= date.today() + timedelta(days=EXPIRY_WARNING_DAYS)


def _price(value: Any, message: str) -> Decimal:
    try:
        price = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise HTTPException(400, message)
    if not price.is_finite() or price <= 0:
        raise HTTPException(400, message)
    return price.quantize(Decimal("0.01"))


def _int(value: Any, message: str) -> int:
    try:
        return int(Decimal(str(value).strip()))
    except (InvalidOperation, ValueError):
        raise HTTPException(400, message)


def _date(value: Any) -> Optional[date]:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise HTTPException(400, "Due date must be a date (YYYY-MM-DD).")


def _pack(value: Any) -> Optional[int]:
    """Pieces per carton/peti; '' or null clears it."""
    if value in (None, ""):
        return None
    n = _int(value, "Pack size must be a whole number.")
    if n <= 0:
        raise HTTPException(400, "Pack size must be at least 1.")
    return n


def _get(db: Session, product_id: int) -> Product:
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(404, "Product not found.")
    return product


def _check_floor(product: Product) -> None:
    if product.price_floor is not None and product.unit_price < product.price_floor:
        raise HTTPException(400, f"Unit price cannot go below this product's price floor "
                                 f"(Rs {product.price_floor:,.0f}).")


@router.get("", response_model=list[ProductOut])
def list_products(db: Session = Depends(get_db)):
    """Every active product, soonest due date first."""
    return db.scalars(select(Product).where(Product.active.is_(True))
                      .order_by(Product.expiry_date.asc().nulls_last(), Product.name)).all()


@router.post("", response_model=ProductOut, status_code=201)
def add_product(body: dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    name, sku = str(body.get("name") or "").strip(), str(body.get("sku") or "").strip()
    if not name or not sku:
        raise HTTPException(400, "Name and SKU are required.")
    price = _price(body.get("unit_price"), "Unit price must be a positive number.")
    raw_stock = body.get("stock_level")
    stock = 0 if raw_stock in (None, "") else max(0, _int(raw_stock, "Stock must be a whole number."))
    due = _date(body.get("expiry_date"))

    product = Product(name=name, sku=sku, unit_price=price, stock_level=stock, expiry_date=due,
                      expiry_flag=expiry_flag(due), active=True, pack_size=_pack(body.get("pack_size")))
    db.add(product)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f'SKU "{sku}" already exists.')
    return product


@router.post("/remove-expired", response_model=RemovedOut)
def remove_expired(db: Session = Depends(get_db)):
    """Pull everything past its due date off the shelf at once."""
    rows = db.execute(update(Product)
                      .where(Product.active.is_(True), Product.expiry_date < date.today())
                      .values(active=False).returning(Product.name)).scalars().all()
    db.commit()
    return RemovedOut(removed=len(rows), items=list(rows))


@router.post("/{product_id}/restock", response_model=ProductOut)
def restock(product_id: int, body: dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    """Add (or, with a negative amount, remove) units."""
    amount = _int(body.get("amount"), "Restock amount must be a non-zero number.")
    if amount == 0:
        raise HTTPException(400, "Restock amount must be a non-zero number.")
    product = _get(db, product_id)
    product.stock_level = max(0, product.stock_level + amount)
    db.commit()
    return product


@router.patch("/{product_id}", response_model=ProductOut)
def edit_product(product_id: int, body: dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    """Edit name, price, stock or due date. Send only the fields that change."""
    product = _get(db, product_id)
    changed = False
    if "name" in body:
        name = str(body["name"] or "").strip()
        if not name:
            raise HTTPException(400, "Name cannot be empty.")
        product.name, changed = name, True
    if "unit_price" in body:
        product.unit_price, changed = _price(body["unit_price"], "Unit price must be positive."), True
        _check_floor(product)
    if "stock_level" in body:
        stock = _int(body["stock_level"], "Stock must be a whole number.")
        if stock < 0:
            raise HTTPException(400, "Stock cannot be negative.")
        product.stock_level, changed = stock, True
    if "expiry_date" in body:
        product.expiry_date = _date(body["expiry_date"])  # '' clears the date
        product.expiry_flag, changed = expiry_flag(product.expiry_date), True
    if "pack_size" in body:
        product.pack_size, changed = _pack(body["pack_size"]), True
    if not changed:
        raise HTTPException(400, "No fields to update.")
    db.commit()
    return product


@router.delete("/{product_id}")
def remove_product(product_id: int, db: Session = Depends(get_db)):
    """Pull an item off the shelf. Soft delete: order history keeps referencing it."""
    _get(db, product_id).active = False
    db.commit()
    return {"ok": True}
