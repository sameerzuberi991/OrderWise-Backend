"""Invoice reconciliation for the logged-in retailer: upload a photo (read by
OCR in the background) or type the lines in, then see what matches the order
and what does not, with an explanation for each difference."""
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.contracts import Money, Quantity
from app.db import get_db
from app.deps import current_retailer_id
from app.models import Invoice, InvoiceLine, Order, Product, ReconciliationResult
from app.reconciliation.matching import khata_charged_for, reconcile
from app.routers.me import OrderOut, order_out
from app.services.orders import load_orders, order_total
from app.tasks import process_invoice

router = APIRouter(prefix="/me/invoices", tags=["retailer"])

IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
FLAGGED = ("qty_mismatch", "price_mismatch", "missing_in_order", "missing_in_invoice", "total_mismatch")
CHUNK = 1024 * 1024


# ---------------------------------------------------------------- shapes
class InvoiceSummary(BaseModel):
    id: int
    created_at: datetime
    source: str
    status: str
    invoice_number: Optional[str]
    invoice_date: Optional[date]
    total: Optional[Money]
    order_id: Optional[int]
    flagged: int
    error: Optional[str]


class LineOut(BaseModel):
    id: int
    line_no: int
    description: str
    product_id: Optional[int]
    product_name: Optional[str]
    quantity: Quantity
    unit_price: Optional[Money]
    line_total: Optional[Money]


class ResultOut(BaseModel):
    id: int
    invoice_line_id: Optional[int]
    result: str
    expected: dict
    actual: dict
    explanation: str
    trace_id: Optional[uuid.UUID]


class Totals(BaseModel):
    invoice_total: Optional[Money]
    order_total: Optional[Money]
    khata_charged: Optional[Money]
    matched: int
    flagged: int


class InvoiceDetail(InvoiceSummary):
    lines: list[LineOut]
    results: list[ResultOut]
    order: Optional[OrderOut]
    totals: Totals


class ManualLineIn(BaseModel):
    description: str = Field(min_length=1, max_length=200)
    product_id: Optional[int] = None
    quantity: Decimal = Field(gt=0, le=100_000)
    unit_price: Optional[Decimal] = Field(default=None, ge=0, le=10_000_000)
    line_total: Optional[Decimal] = Field(default=None, ge=0, le=1_000_000_000)


class ManualInvoiceIn(BaseModel):
    invoice_number: Optional[str] = Field(default=None, max_length=60)
    invoice_date: Optional[date] = None
    total: Optional[Decimal] = Field(default=None, ge=0, le=1_000_000_000)
    order_id: Optional[int] = None
    lines: list[ManualLineIn] = Field(min_length=1, max_length=200)


class ReconcileIn(BaseModel):
    order_id: Optional[int] = None  # null = pick the best-matching order automatically


# ---------------------------------------------------------------- helpers
def _summary_fields(inv: Invoice, flagged: int) -> dict:
    return dict(id=inv.id, created_at=inv.created_at, source=inv.source, status=inv.status,
                invoice_number=inv.invoice_number, invoice_date=inv.invoice_date, total=inv.total,
                order_id=inv.order_id, flagged=flagged, error=inv.error)


def _own_invoice(db: Session, retailer_id: int, invoice_id: int) -> Invoice:
    inv = db.scalar(select(Invoice).where(Invoice.id == invoice_id, Invoice.retailer_id == retailer_id)
                    .options(selectinload(Invoice.lines), selectinload(Invoice.results)))
    if inv is None:
        raise HTTPException(404, "Invoice not found.")
    return inv


def _check_order(db: Session, retailer_id: int, order_id: Optional[int]) -> None:
    if order_id is not None and db.scalar(select(Order.id).where(Order.id == order_id,
                                                                 Order.retailer_id == retailer_id)) is None:
        raise HTTPException(404, "Order not found.")


def _detail(db: Session, inv: Invoice) -> InvoiceDetail:
    names = dict(db.execute(select(Product.id, Product.name)
                            .where(Product.id.in_([l.product_id for l in inv.lines if l.product_id]))).all())
    order = next(iter(load_orders(db, retailer_id=inv.retailer_id, order_id=inv.order_id)), None) \
        if inv.order_id else None
    flagged = sum(r.result in FLAGGED for r in inv.results)
    lines_total = sum((l.line_total if l.line_total is not None else (l.unit_price or 0) * l.quantity
                       for l in inv.lines), Decimal(0))
    return InvoiceDetail(
        **_summary_fields(inv, flagged),
        lines=[LineOut(id=l.id, line_no=l.line_no, description=l.description, product_id=l.product_id,
                       product_name=names.get(l.product_id), quantity=l.quantity, unit_price=l.unit_price,
                       line_total=l.line_total) for l in inv.lines],
        results=[ResultOut(id=r.id, invoice_line_id=r.invoice_line_id, result=r.result, expected=r.expected,
                           actual=r.actual, explanation=r.explanation, trace_id=r.trace_id) for r in inv.results],
        order=order_out(order) if order else None,
        totals=Totals(invoice_total=inv.total if inv.total is not None else (lines_total if inv.lines else None),
                      order_total=order_total(order) if order else None,
                      khata_charged=khata_charged_for(db, inv.retailer_id, order.id) if order else None,
                      matched=sum(r.result == "matched" for r in inv.results), flagged=flagged))


async def _save_upload(file: UploadFile, retailer_id: int) -> str:
    """Stream to disk with a size cap; returns the path relative to the upload folder."""
    settings = get_settings()
    suffix = IMAGE_TYPES.get((file.content_type or "").lower())
    if suffix is None:
        raise HTTPException(415, "Upload a photo of the invoice (JPG, PNG or WebP).")
    relative = f"{retailer_id}/{uuid.uuid4().hex}{suffix}"
    target = Path(settings.upload_dir) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    limit, size = settings.max_upload_mb * CHUNK, 0
    try:
        with target.open("wb") as out:
            while chunk := await file.read(CHUNK):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"The photo is too large. The limit is {settings.max_upload_mb} MB.")
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "The uploaded file is empty.")
        with Image.open(target) as img:
            img.verify()
    except UnidentifiedImageError:
        target.unlink(missing_ok=True)
        raise HTTPException(415, "That file is not a readable image.")
    except HTTPException:
        target.unlink(missing_ok=True)
        raise
    return relative


# ---------------------------------------------------------------- endpoints
@router.get("", response_model=list[InvoiceSummary])
def list_invoices(retailer_id: int = Depends(current_retailer_id), db: Session = Depends(get_db)):
    flagged = (select(ReconciliationResult.invoice_id, func.count().label("n"))
               .where(ReconciliationResult.result.in_(FLAGGED)).group_by(ReconciliationResult.invoice_id).subquery())
    rows = db.execute(select(Invoice, func.coalesce(flagged.c.n, 0))
                      .outerjoin(flagged, flagged.c.invoice_id == Invoice.id)
                      .where(Invoice.retailer_id == retailer_id)
                      .order_by(Invoice.created_at.desc(), Invoice.id.desc()).limit(50)).all()
    return [InvoiceSummary(**_summary_fields(inv, n)) for inv, n in rows]


@router.get("/{invoice_id}", response_model=InvoiceDetail)
def get_invoice(invoice_id: int, retailer_id: int = Depends(current_retailer_id), db: Session = Depends(get_db)):
    return _detail(db, _own_invoice(db, retailer_id, invoice_id))


@router.post("", response_model=InvoiceDetail, status_code=202)
async def upload_invoice(file: UploadFile = File(...), order_id: Optional[int] = Form(None),
                         retailer_id: int = Depends(current_retailer_id), db: Session = Depends(get_db)):
    """Upload a photo. Reading it runs in the background: poll GET /me/invoices/{id}
    until status is 'reconciled' or 'failed'."""
    await run_in_threadpool(_check_order, db, retailer_id, order_id)
    relative = await _save_upload(file, retailer_id)
    return await run_in_threadpool(_create_and_queue, db, retailer_id, relative, order_id)


def _create_and_queue(db: Session, retailer_id: int, relative: str, order_id: Optional[int]) -> InvoiceDetail:
    # Database work and (in eager mode) the OCR job are blocking: kept off the event loop.
    inv = Invoice(retailer_id=retailer_id, source="ocr", status="uploaded", file_path=relative, order_id=order_id)
    db.add(inv)
    db.commit()
    process_invoice.delay(inv.id)
    db.expire_all()  # in eager mode the job has already run in another session
    return _detail(db, _own_invoice(db, retailer_id, inv.id))


@router.post("/manual", response_model=InvoiceDetail, status_code=201)
def manual_invoice(body: ManualInvoiceIn, retailer_id: int = Depends(current_retailer_id),
                   db: Session = Depends(get_db)):
    """Type the invoice lines in. Reconciled straight away."""
    _check_order(db, retailer_id, body.order_id)
    inv = Invoice(retailer_id=retailer_id, source="manual", status="extracted", invoice_number=body.invoice_number,
                  invoice_date=body.invoice_date, total=body.total, order_id=body.order_id)
    for n, l in enumerate(body.lines, start=1):
        price = l.unit_price if l.unit_price is not None else (
            (l.line_total / l.quantity).quantize(Decimal("0.01")) if l.line_total is not None else None)
        total = l.line_total if l.line_total is not None else (
            (price * l.quantity).quantize(Decimal("0.01")) if price is not None else None)
        inv.lines.append(InvoiceLine(line_no=n, description=l.description.strip(), product_id=l.product_id,
                                     quantity=l.quantity, unit_price=price, line_total=total))
    db.add(inv)
    reconcile(db, inv, order_id=body.order_id)
    db.commit()
    return _detail(db, _own_invoice(db, retailer_id, inv.id))


@router.post("/{invoice_id}/reconcile", response_model=InvoiceDetail)
def rerun(invoice_id: int, body: ReconcileIn, retailer_id: int = Depends(current_retailer_id),
          db: Session = Depends(get_db)):
    """Match again, against a chosen order or the best match."""
    inv = _own_invoice(db, retailer_id, invoice_id)
    if not inv.lines:
        raise HTTPException(409, "This invoice has no lines to match yet.")
    _check_order(db, retailer_id, body.order_id)
    reconcile(db, inv, order_id=body.order_id)
    db.commit()
    return _detail(db, _own_invoice(db, retailer_id, inv.id))


@router.post("/{invoice_id}/retry", response_model=InvoiceDetail, status_code=202)
def retry(invoice_id: int, retailer_id: int = Depends(current_retailer_id), db: Session = Depends(get_db)):
    """Read a failed photo again (e.g. after OCR was fixed on the server)."""
    inv = _own_invoice(db, retailer_id, invoice_id)
    if inv.source != "ocr" or inv.status != "failed":
        raise HTTPException(409, "Only a photo that failed to read can be retried.")
    process_invoice.delay(inv.id)
    db.expire_all()
    return _detail(db, _own_invoice(db, retailer_id, inv.id))
