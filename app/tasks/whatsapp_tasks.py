"""Celery tasks for WhatsApp (Unaiza). Thin wrappers: each one calls
app.whatsapp.service and holds no logic of its own.
"""
from app.celery_app import celery_app


@celery_app.task
def process_inbound(msg: dict) -> None:
    """One new message from the webhook, as InboundMessage JSON."""
    # Imported here, not at the top: the service imports this module to queue the task.
    from app.db import SessionLocal
    from app.whatsapp.service import handle_inbound
    from app.whatsapp.types import InboundMessage

    with SessionLocal() as db:
        handle_inbound(db, InboundMessage.model_validate(msg))


@celery_app.task
def refresh_aliases() -> int:
    """Embed the product aliases that have no vector yet; returns how many. Run it
    after `python -m app.seed` or after adding products:
        python -c "from app.tasks.whatsapp_tasks import refresh_aliases; print(refresh_aliases())"
    """
    from app.db import SessionLocal
    from app.whatsapp.service import refresh_aliases as refresh

    with SessionLocal() as db:
        return refresh(db)
