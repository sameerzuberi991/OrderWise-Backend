"""Postgres reads and writes for the WhatsApp agent (Unaiza). DATA ACCESS layer.

Queries only: no business rules, no FastAPI, no Redis.
"""
import uuid
from decimal import Decimal
from typing import Optional

import numpy as np
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.contracts import Decision, IntentItem
# Phone -> retailer is shared with the web login, so it stays in app/identity.py
# and is re-exported here rather than copied.
from app.identity import retailer_for_phone  # noqa: F401
from app.models import DecisionTrace, Product, ProductAlias
from app.services.orders import load_orders, place_order
from app.whatsapp import embeddings
from app.whatsapp.types import ProductMatch


# ---------------------------------------------------------------- product matching (G10)
def match_product(db: Session, query: str, k: int = 3) -> list[ProductMatch]:
    """The k active products whose name or an alias is closest in meaning to
    `query`, best first, one entry per product. Empty while no alias is embedded."""
    [vector] = embeddings.embed([query])
    found = ProductAlias.embedding.is_not(None), Product.active.is_(True)
    if db.get_bind().dialect.name == "postgresql":
        distance = ProductAlias.embedding.cosine_distance(vector)
        rows = db.execute(select(ProductAlias.product_id, Product.name, 1 - distance)
                          .join(Product, Product.id == ProductAlias.product_id).where(*found)
                          .order_by(distance).limit(k * 10)).all()  # several aliases can share a product
    else:  # the SQLite test database has no pgvector: the same ranking, done in Python
        rows = db.execute(select(ProductAlias.product_id, Product.name, ProductAlias.embedding)
                          .join(Product, Product.id == ProductAlias.product_id).where(*found)).all()
        scores = np.array([np.asarray(e, dtype=float) for *_, e in rows]) @ np.asarray(vector) if rows else []
        rows = [(product_id, name, score) for (product_id, name, _), score in zip(rows, scores)]
    best: dict[int, ProductMatch] = {}
    for product_id, name, score in rows:
        if product_id not in best or score > best[product_id].score:
            best[product_id] = ProductMatch(product_id=product_id, name=name, score=round(float(score), 4))
    return sorted(best.values(), key=lambda match: match.score, reverse=True)[:k]


def products_by_id(db: Session, ids: list[int]) -> dict[int, Product]:
    if not ids:
        return {}
    return {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(ids)))}


def add_name_aliases(db: Session) -> int:
    """Give every product an alias that is its own name, so one search covers
    names and aliases (G10). Returns how many were added."""
    have = {(pid, alias.lower()) for pid, alias in db.execute(select(ProductAlias.product_id, ProductAlias.alias))}
    missing = [ProductAlias(product_id=p.id, alias=p.name) for p in db.scalars(select(Product))
               if (p.id, p.name.lower()) not in have]
    db.add_all(missing)
    db.flush()
    return len(missing)


def aliases_need_refresh(db: Session) -> bool:
    """True when some alias has no vector yet or some product has no alias for its
    own name: after a re-seed, or a product added or renamed in /inventory."""
    unembedded = select(ProductAlias.id).where(ProductAlias.embedding.is_(None)).exists()
    named = select(ProductAlias.id).where(ProductAlias.product_id == Product.id,
                                          func.lower(ProductAlias.alias) == func.lower(Product.name)).exists()
    unnamed = select(Product.id).where(~named).exists()
    return bool(db.scalar(select(or_(unembedded, unnamed))))


def aliases_without_embedding(db: Session) -> list[ProductAlias]:
    return list(db.scalars(select(ProductAlias).where(ProductAlias.embedding.is_(None)).order_by(ProductAlias.id)))


def save_alias_embeddings(db: Session, aliases: list[ProductAlias], vectors: list[list[float]]) -> None:
    for alias, vector in zip(aliases, vectors, strict=True):
        alias.embedding = vector
    db.commit()


# ---------------------------------------------------------------- orders (Sameer's helpers, F1 step 10)
def last_order_items(db: Session, retailer_id: int) -> list[IntentItem]:
    """The lines of the retailer's latest order, in pieces ("wohi pichla order").
    Empty when they have never ordered."""
    last = next(iter(load_orders(db, retailer_id=retailer_id, limit=1)), None)
    if last is None:
        return []
    return [IntentItem(product_id=item.product_id, qty=Decimal(item.quantity), unit="piece") for item in last.items]


def create_order(db: Session, retailer_id: int, decision: Decision) -> tuple[Optional[int], list[dict], list[dict]]:
    """The confirmed Decision as a pending WhatsApp order, through place_order, committed.
    Linked to the decision's trace when the engine saved one. Returns (order id, or
    None when nothing could be ordered; the lines added; the lines left out)."""
    wanted = [(item.product_id, int(item.qty)) for item in decision.items]
    order, added, skipped = place_order(db, retailer_id, wanted, source="whatsapp",
                                        trace_id=_saved_trace(db, decision.trace_id))
    if order is None:
        db.rollback()
        return None, added, skipped
    db.commit()
    return order.id, added, skipped


def _saved_trace(db: Session, trace_id: str) -> Optional[uuid.UUID]:
    """orders.trace_id references decision_traces, so only a trace that was saved is linked."""
    try:
        key = uuid.UUID(trace_id)
    except (TypeError, ValueError):
        return None
    return key if db.get(DecisionTrace, key) is not None else None
