"""Celery tasks. Add yours here (or in your own module, listed in celery_app `include`)."""
import logging
from pathlib import Path

from app.celery_app import celery_app
from app.config import get_settings

log = logging.getLogger("orderwise.tasks")

READ_FAILED = ("We couldn't read any item lines from this photo. Try a clearer, straight-on photo "
               "in good light, or enter the lines by hand.")
CRASHED = "Something went wrong while reading this invoice. Try again, or enter the lines by hand."


@celery_app.task
def ping() -> str:
    """Proves the worker is alive: `ping.delay().get(timeout=5)` returns 'pong'."""
    return "pong"


@celery_app.task
def process_invoice(invoice_id: int) -> str:
    """OCR an uploaded invoice photo, extract its lines and reconcile it. Returns the final status."""
    from app.db import SessionLocal
    from app.models import Invoice, InvoiceLine
    from app.reconciliation.extract import extract_invoice
    from app.reconciliation.matching import reconcile
    from app.reconciliation.ocr import OcrUnavailable, image_to_text

    with SessionLocal() as db:
        invoice = db.get(Invoice, invoice_id)
        if invoice is None or invoice.source != "ocr" or invoice.status not in ("uploaded", "failed"):
            return invoice.status if invoice else "missing"
        invoice.status, invoice.error = "processing", None
        db.commit()
        try:
            text = image_to_text(Path(get_settings().upload_dir) / invoice.file_path)
            found = extract_invoice(text)
            invoice.raw_text = text
            invoice.invoice_number = invoice.invoice_number or found.invoice_number
            invoice.invoice_date = invoice.invoice_date or found.invoice_date
            invoice.total = found.total
            invoice.lines.clear()
            for n, line in enumerate(found.lines, start=1):
                invoice.lines.append(InvoiceLine(line_no=n, description=line.description[:200],
                                                 quantity=line.quantity, unit_price=line.unit_price,
                                                 line_total=line.line_total))
            if found.lines:
                reconcile(db, invoice, order_id=invoice.order_id)
            else:
                invoice.status, invoice.error = "failed", READ_FAILED
            db.commit()
        except OcrUnavailable as exc:
            db.rollback()
            invoice.status, invoice.error = "failed", str(exc)
            db.commit()
        except Exception:
            log.exception("processing invoice %s failed", invoice_id)
            db.rollback()
            invoice.status, invoice.error = "failed", CRASHED
            db.commit()
        return invoice.status
