"""The engine's Celery jobs. Scheduled in `app/celery_app.py`."""
from app.celery_app import celery_app
from app.engine.reminders import run_reminders


@celery_app.task(name="engine.daily_reminders")
def daily_reminders() -> dict:
    """Every day at 09:00 Pakistan time: today's reorder reminders. Returns the run summary."""
    return run_reminders().model_dump()
