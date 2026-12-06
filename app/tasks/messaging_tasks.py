"""Celery tasks for in-app messaging (Unaiza). Thin wrappers: each one calls
app.messaging.service and holds no logic of its own.
"""
from app.celery_app import celery_app


@celery_app.task
def process_inbound(msg: dict) -> None:
    """One new chat message from the app, as InboundMessage JSON."""
    # Imported here, not at the top: the service imports this module to queue the task.
    from app.db import SessionLocal
    from app.messaging.service import handle_inbound
    from app.messaging.types import InboundMessage

    with SessionLocal() as db:
        handle_inbound(db, InboundMessage.model_validate(msg))


@celery_app.task
def process_note(user_id: int, note_id: int, text: str) -> None:
    """One new note in a login's assistant chat."""
    from app.db import SessionLocal
    from app.messaging.assistant import handle_note

    with SessionLocal() as db:
        handle_note(db, user_id, note_id, text)


@celery_app.task
def refresh_aliases() -> int:
    """Embed the product aliases that have no vector yet; returns how many. Run it
    after `python -m app.seed` or after adding products:
        python -c "from app.tasks.messaging_tasks import refresh_aliases; print(refresh_aliases())"
    """
    from app.db import SessionLocal
    from app.messaging.service import refresh_aliases as refresh

    with SessionLocal() as db:
        return refresh(db)
