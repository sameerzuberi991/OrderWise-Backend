"""Celery tasks. Add yours here (or in your own module, listed in celery_app `include`)."""
from app.celery_app import celery_app


@celery_app.task
def ping() -> str:
    """Proves the worker is alive: `ping.delay().get(timeout=5)` returns 'pong'."""
    return "pong"
