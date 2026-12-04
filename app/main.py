"""OrderWise API.  Run: uvicorn app.main:app --reload --port 8000  (docs at /docs)"""
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.routers import analytics, auth, dev, inventory, invoices, me, messages, orders, retailers, traces

settings = get_settings()

app = FastAPI(title="OrderWise API", version="0.2.0")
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
