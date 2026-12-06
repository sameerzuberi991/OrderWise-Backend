"""OrderWise API.  Run: uvicorn app.main:app --reload --port 8000  (docs at /docs)"""
import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_db
from app.messaging import assistant, embeddings
from app.routers import analytics, auth, dev, inventory, invoices, me, messages, orders, retailers, traces

settings = get_settings()
log = logging.getLogger("orderwise.messaging")

REMINDER_CHECK_SECONDS = 20   # how late a reminder in the assistant chat can be


def _send_due_reminders() -> int:
    with SessionLocal() as db:
        return assistant.send_due_reminders(db)


async def _remind_forever() -> None:
    """Every few seconds, write the reminders that are due into their assistant chats.
    Each reminder is claimed in the database first, so with several API processes it
    still goes once."""
    while True:
        await asyncio.sleep(REMINDER_CHECK_SECONDS)
        try:
            await run_in_threadpool(_send_due_reminders)
        except Exception:   # the database was unreachable: try again next time
            log.warning("could not send due reminders", exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    reminders = None
    if settings.env != "test":
        embeddings.preload()   # in the background: the API answers at once, the first chat needn't wait
        reminders = asyncio.create_task(_remind_forever())
    yield
    if reminders is not None:
        reminders.cancel()
        with suppress(asyncio.CancelledError):
            await reminders


app = FastAPI(title="OrderWise API", version="0.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(retailers.router)
app.include_router(me.router)
app.include_router(invoices.router)
app.include_router(orders.router)
app.include_router(inventory.router)
app.include_router(analytics.router)
app.include_router(messages.router)
app.include_router(traces.router)
if settings.env != "production":
    app.include_router(dev.router)
if settings.env == "development" and settings.demo_login:
    app.include_router(dev.demo_router)  # TEMPORARY: one-click demo login


@app.get("/", tags=["health"])
def root():
    return {"ok": True, "service": "orderwise-api"}


@app.get("/health", tags=["health"])
def health(db: Session = Depends(get_db)):
    """Also checks the database is reachable."""
    db.execute(text("select 1"))
    return {"ok": True, "database": "up"}
