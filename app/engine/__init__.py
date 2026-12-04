"""Core engine (Faizan): prices a basket, applies offers within the floor, explains
the result and records a decision trace.

    engine: Engine = Depends(get_engine)          # FastAPI route
    engine = build_engine(db)                     # Celery job or script
    decision = engine.decide(intent, retailer)    # the caller commits

`decide()` prices order, reorder, price_query and negotiate intents. confirm,
cancel, greeting, khata_query and other are routed elsewhere; passing one raises
UnsupportedIntent. Items must arrive resolved to a product and counted in pieces.
"""
from sqlalchemy.orm import Session

from app.contracts import Decision, Intent, RetailerContext
from app.engine.core import (HANDLED_INTENTS, Engine, EngineError, InvalidQuantity, UnresolvedItem,
                             UnsupportedIntent)
from app.engine.wiring import build_engine, get_engine

__all__ = ["HANDLED_INTENTS", "Engine", "EngineError", "InvalidQuantity", "UnresolvedItem", "UnsupportedIntent",
           "build_engine", "decide", "get_engine"]


def decide(intent: Intent, retailer: RetailerContext, db: Session) -> Decision:
    """Kept for callers written against `decide(intent, retailer, db)` (decision G1).
    Prefer `Depends(get_engine)` or `build_engine(db)`. Does not commit."""
    return build_engine(db).decide(intent, retailer)
