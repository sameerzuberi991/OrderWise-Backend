"""Background jobs (webhook processing, daily reminders, invoice OCR).

    worker:    celery -A app.celery_app worker --loglevel=info
    scheduler: celery -A app.celery_app beat --loglevel=info

Set CELERY_EAGER=true to run tasks inline with no Redis and no worker.
"""
from celery import Celery
from celery.schedules import crontab

from app.config import get_settings

settings = get_settings()

celery_app = Celery("orderwise", broker=settings.redis_url, backend=settings.redis_url,
                    include=["app.tasks", "app.tasks.messaging_tasks", "app.engine.tasks"])
celery_app.conf.update(
    task_always_eager=settings.celery_eager,
    task_eager_propagates=True,
    timezone="Asia/Karachi",
    task_acks_late=True,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        # Reorder reminders (Faizan): 09:00 in Karachi, every day.
        "daily-reminders": {"task": "engine.daily_reminders", "schedule": crontab(hour=9, minute=0)},
    },
)
