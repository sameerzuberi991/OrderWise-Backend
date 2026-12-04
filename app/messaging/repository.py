"""Postgres reads and writes for the messaging agent (Unaiza). DATA ACCESS layer.

Queries only: no business rules, no FastAPI, no Redis.
"""
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

import numpy as np
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts import Decision, IntentItem
# Phone -> retailer is shared with the web login, so it stays in app/identity.py
# and is re-exported here rather than copied. Only the distributor's simulator uses it.
from app.identity import retailer_for_phone  # noqa: F401
from app.models import DecisionTrace, Message, Product, ProductAlias, Retailer, User
from app.services.orders import load_orders, place_order
from app.messaging import embeddings
from app.messaging.types import ChatMessage, ProductMatch


# ---------------------------------------------------------------- who is writing
def retailer_for_user(db: Session, user_id: int) -> Optional[Retailer]:
    """The shop behind an app login: an active retailer login linked to a retailer,
    else None (a distributor, a disabled login, or one not linked to a shop)."""
    user = db.get(User, user_id)
    if user is None or not user.active or user.role != "retailer" or user.retailer_id is None:
        return None
    return db.get(Retailer, user.retailer_id)


def user_for_retailer(db: Session, retailer_id: int) -> Optional[User]:
    """The shop's active retailer login (the oldest, when it has several), else None."""
    return db.scalar(select(User).where(User.retailer_id == retailer_id, User.role == "retailer",
                                        User.active.is_(True)).order_by(User.id).limit(1))


# ---------------------------------------------------------------- chat messages
def save_message(db: Session, user_id: int, retailer_id: Optional[int], direction: str, text: str,
                 client_id: Optional[str] = None) -> ChatMessage:
    """Store one chat message, committed. For a client_id this login already used,
    nothing new is stored and the earlier message comes back."""
    if client_id is not None and (earlier := message_by_client_id(db, user_id, client_id)) is not None:
        return earlier
    row = Message(user_id=user_id, retailer_id=retailer_id, direction=direction, body=text, client_id=client_id,
                  created_at=datetime.now(timezone.utc))   # set here: sessions don't reload server defaults
    db.add(row)
    try:
        db.commit()
    except IntegrityError:   # the same message, stored by a request that ran at the same moment
        db.rollback()
        earlier = message_by_client_id(db, user_id, client_id) if client_id is not None else None
        if earlier is None:
            raise
        return earlier
    return chat_message(row)


def message_by_client_id(db: Session, user_id: int, client_id: str) -> Optional[ChatMessage]:
    row = db.scalar(select(Message).where(Message.user_id == user_id, Message.client_id == client_id))
    return chat_message(row) if row else None


def messages_for_user(db: Session, user_id: int, before: Optional[int] = None, limit: int = 50) -> list[ChatMessage]:
    """The login's latest messages, oldest first; `before` pages back through older ones."""
    query = select(Message).where(Message.user_id == user_id)
    if before is not None:
        query = query.where(Message.id < before)
    rows = list(db.scalars(query.order_by(Message.id.desc()).limit(limit)))
    return [chat_message(row) for row in reversed(rows)]


def chat_message(row: Message) -> ChatMessage:
    return ChatMessage(id=row.id, client_id=row.client_id, direction=row.direction, text=row.body,
                       created_at=row.created_at)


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
    """The confirmed Decision as a pending chat order, through place_order, at the
    prices it quoted, committed.
    Linked to the decision's trace when the engine saved one. Returns (order id, or
    None when nothing could be ordered; the lines added; the lines left out)."""
    wanted = [(item.product_id, int(item.qty)) for item in decision.items]
    prices = {item.product_id: item.net_unit_price for item in decision.items}   # the quoted price (G7)
    order, added, skipped = place_order(db, retailer_id, wanted, source="whatsapp",
                                        trace_id=_saved_trace(db, decision.trace_id), prices=prices)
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
