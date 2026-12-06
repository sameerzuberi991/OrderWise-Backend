"""Postgres reads and writes for the messaging agent (Unaiza). DATA ACCESS layer.

Queries only: no business rules, no FastAPI, no Redis.
"""
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Optional

import numpy as np
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts import Decision, IntentItem
# Phone -> retailer is shared with the web login, so it stays in app/identity.py
# and is re-exported here rather than copied. Only the distributor's simulator uses it.
from app.identity import retailer_for_phone  # noqa: F401
from app.models import AssistantMessage as AssistantRow
from app.models import DecisionTrace, DirectMessage, Message, MessageMark, Product, ProductAlias, Retailer, User
from app.services.orders import load_orders, place_order
from app.messaging import embeddings
from app.messaging.types import (ASSISTANT_NAME, AssistantMessage, ChatMessage, ChatRef, Contact, Conversation,
                                 InboxEntry, MarkedMessage, NoteReminder, PeerChat, PeerMessage, ProductMatch,
                                 ShopContact)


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


# ---------------------------------------------------------------- distributors a shop chats with
def house_distributor_id(db: Session) -> Optional[int]:
    """The first distributor login. Chats from before a shop could pick a distributor
    are with it, and a message that names no distributor goes to it."""
    return db.scalar(select(func.min(User.id)).where(User.role == "distributor", User.active.is_(True)))


def chat_scope(db: Session, distributor_id: Optional[int]) -> Optional[int]:
    """Which conversation state in Redis a chat uses: None for the house distributor
    (the key every chat had before), the distributor's id for any other."""
    if distributor_id is None or distributor_id == house_distributor_id(db):
        return None
    return distributor_id


def chat_partner(db: Session, user_id: int) -> Optional[int]:
    """The distributor this login chatted with last, else the house distributor: where
    a message we start (a reminder, an offer) goes."""
    latest = db.scalar(select(Message.distributor_id).where(Message.user_id == user_id,
                                                            Message.distributor_id.is_not(None))
                       .order_by(Message.id.desc()).limit(1))
    return latest if latest is not None else house_distributor_id(db)


def _contact(user: User) -> Contact:
    return Contact(id=user.id, name=user.name, phone=user.phone)


def distributor_contact(db: Session, distributor_id: int) -> Optional[Contact]:
    """An active distributor login, else None."""
    user = db.get(User, distributor_id)
    if user is None or user.role != "distributor" or not user.active:
        return None
    return _contact(user)


def _matching(query: str, phone, *texts):
    """A condition: one of `texts` contains `query`, or `phone` contains its digits
    (0300... also finds 92300...)."""
    conditions = [column.icontains(query, autoescape=True) for column in texts]
    digits = re.sub(r"\D", "", query)
    if len(digits) >= 3:
        conditions.append(phone.contains(digits, autoescape=True))
        if digits.startswith("0"):
            conditions.append(phone.contains("92" + digits[1:], autoescape=True))
    return or_(*conditions)


def find_distributors(db: Session, query: str, limit: int = 20, exclude: Optional[int] = None) -> list[Contact]:
    """Active distributors whose name contains `query`, or whose number contains its
    digits. An empty query lists them all. `exclude` leaves one out (the one asking)."""
    stmt = select(User).where(User.role == "distributor", User.active.is_(True))
    if exclude is not None:
        stmt = stmt.where(User.id != exclude)
    query = query.strip()
    if query:
        stmt = stmt.where(_matching(query, User.phone, User.name))
    return [_contact(user) for user in db.scalars(stmt.order_by(User.name, User.id).limit(limit))]


# ---------------------------------------------------------------- shops a distributor chats with
def _shop_contact(shop: Retailer) -> ShopContact:
    return ShopContact(retailer_id=shop.id, name=shop.name, phone=shop.phone, area=shop.area or "")


def _has_login():
    """The shop has an active retailer login, so it can read a chat."""
    return (select(User.id).where(User.retailer_id == Retailer.id, User.role == "retailer", User.active.is_(True))
            .exists())


def shop_contact(db: Session, retailer_id: int) -> Optional[ShopContact]:
    """A shop that can chat (it has an active login), else None."""
    shop = db.scalar(select(Retailer).where(Retailer.id == retailer_id, _has_login()))
    return _shop_contact(shop) if shop else None


def find_shops(db: Session, query: str, limit: int = 50) -> list[ShopContact]:
    """Shops with a login whose name or area contains `query`, or whose number contains
    its digits. An empty query lists them all."""
    stmt = select(Retailer).where(_has_login())
    query = query.strip()
    if query:
        stmt = stmt.where(_matching(query, Retailer.phone, Retailer.name, Retailer.area))
    return [_shop_contact(shop) for shop in db.scalars(stmt.order_by(Retailer.name, Retailer.id).limit(limit))]


def _in_chats_of(db: Session, distributor_id: int):
    """Messages in this distributor's chats. The house distributor's also include old
    ones that name no distributor."""
    if distributor_id == house_distributor_id(db):
        return or_(Message.distributor_id == distributor_id, Message.distributor_id.is_(None))
    return Message.distributor_id == distributor_id


def conversations_for_user(db: Session, user_id: int) -> list[Conversation]:
    """This login's chats, one per distributor, the latest first."""
    house = house_distributor_id(db)
    latest: dict[int, int] = {}   # distributor -> id of the newest message
    for distributor_id, last_id in db.execute(select(Message.distributor_id, func.max(Message.id))
                                              .where(Message.user_id == user_id).group_by(Message.distributor_id)):
        partner = distributor_id if distributor_id is not None else house
        if partner is not None:
            latest[partner] = max(last_id, latest.get(partner, 0))
    if not latest:
        return []
    rows = {row.id: row for row in db.scalars(select(Message).where(Message.id.in_(latest.values())))}
    people = {user.id: user for user in db.scalars(select(User).where(User.id.in_(latest.keys())))}
    chats = [Conversation(distributor=_contact(people[d]), last_message=chat_message(rows[m]))
             for d, m in latest.items() if d in people]
    return sorted(chats, key=lambda chat: chat.last_message.id, reverse=True)


def inbox(db: Session, distributor_id: int) -> list[InboxEntry]:
    """The shops chatting with this distributor, the latest chat first."""
    latest = dict(db.execute(select(Message.retailer_id, func.max(Message.id))
                             .where(_in_chats_of(db, distributor_id), Message.retailer_id.is_not(None))
                             .group_by(Message.retailer_id)).all())
    if not latest:
        return []
    rows = {row.id: row for row in db.scalars(select(Message).where(Message.id.in_(latest.values())))}
    shops = {shop.id: shop for shop in db.scalars(select(Retailer).where(Retailer.id.in_(latest.keys())))}
    entries = [InboxEntry(**_shop_contact(shops[r]).model_dump(), last_message=chat_message(rows[m]))
               for r, m in latest.items() if r in shops]
    return sorted(entries, key=lambda entry: entry.last_message.id, reverse=True)


def inbox_thread(db: Session, distributor_id: int, retailer_id: int, before: Optional[int] = None,
                 limit: int = 50) -> list[ChatMessage]:
    """One shop's chat with this distributor, oldest first; `before` pages back."""
    query = select(Message).where(_in_chats_of(db, distributor_id), Message.retailer_id == retailer_id)
    if before is not None:
        query = query.where(Message.id < before)
    rows = list(db.scalars(query.order_by(Message.id.desc()).limit(limit)))
    return [chat_message(row) for row in reversed(rows)]


# ---------------------------------------------------------------- chat messages
def save_message(db: Session, user_id: int, retailer_id: Optional[int], direction: str, text: str,
                 client_id: Optional[str] = None, distributor_id: Optional[int] = None,
                 author_id: Optional[int] = None, forwarded: bool = False) -> ChatMessage:
    """Store one chat message, committed. For a client_id this login already used,
    nothing new is stored and the earlier message comes back. `author_id` is the
    distributor who typed an "out" message themselves (None: the agent)."""
    if client_id is not None and (earlier := message_by_client_id(db, user_id, client_id)) is not None:
        return earlier
    row = Message(user_id=user_id, retailer_id=retailer_id, direction=direction, body=text, client_id=client_id,
                  distributor_id=distributor_id, author_id=author_id, forwarded=forwarded,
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


def messages_for_user(db: Session, user_id: int, before: Optional[int] = None, limit: int = 50,
                      distributor_id: Optional[int] = None) -> list[ChatMessage]:
    """The login's latest messages, oldest first; `before` pages back through older ones.
    With `distributor_id`, only the chat with that distributor."""
    query = select(Message).where(Message.user_id == user_id)
    if distributor_id is not None:
        query = query.where(_in_chats_of(db, distributor_id))
    if before is not None:
        query = query.where(Message.id < before)
    rows = list(db.scalars(query.order_by(Message.id.desc()).limit(limit)))
    return [chat_message(row) for row in reversed(rows)]


def chat_message(row: Message) -> ChatMessage:
    return ChatMessage(id=row.id, client_id=row.client_id, direction=row.direction, text=row.body,
                       created_at=row.created_at, distributor_id=row.distributor_id, retailer_id=row.retailer_id,
                       author_id=row.author_id, forwarded=bool(row.forwarded))


# ---------------------------------------------------------------- distributor to distributor
def peer_message(row: DirectMessage) -> PeerMessage:
    return PeerMessage(id=row.id, client_id=row.client_id, sender_id=row.sender_id, recipient_id=row.recipient_id,
                       text=row.body, created_at=row.created_at, read_at=row.read_at, forwarded=bool(row.forwarded))


def _peer_by_client_id(db: Session, sender_id: int, client_id: str) -> Optional[PeerMessage]:
    row = db.scalar(select(DirectMessage).where(DirectMessage.sender_id == sender_id,
                                                DirectMessage.client_id == client_id))
    return peer_message(row) if row else None


def save_peer_message(db: Session, sender_id: int, recipient_id: int, text: str, client_id: str,
                      forwarded: bool = False) -> PeerMessage:
    """Store one message between distributors, committed. A client_id the sender
    already used stores nothing new and returns the earlier message."""
    if (earlier := _peer_by_client_id(db, sender_id, client_id)) is not None:
        return earlier
    row = DirectMessage(sender_id=sender_id, recipient_id=recipient_id, body=text, client_id=client_id,
                        forwarded=forwarded, created_at=datetime.now(timezone.utc))
    db.add(row)
    try:
        db.commit()
    except IntegrityError:   # the same message, stored by a request that ran at the same moment
        db.rollback()
        earlier = _peer_by_client_id(db, sender_id, client_id)
        if earlier is None:
            raise
        return earlier
    return peer_message(row)


def _between(a: int, b: int):
    return or_(and_(DirectMessage.sender_id == a, DirectMessage.recipient_id == b),
               and_(DirectMessage.sender_id == b, DirectMessage.recipient_id == a))


def peer_thread(db: Session, me: int, peer: int, before: Optional[int] = None, limit: int = 50) -> list[PeerMessage]:
    """The chat between two distributors, oldest first; `before` pages back."""
    query = select(DirectMessage).where(_between(me, peer))
    if before is not None:
        query = query.where(DirectMessage.id < before)
    rows = list(db.scalars(query.order_by(DirectMessage.id.desc()).limit(limit)))
    return [peer_message(row) for row in reversed(rows)]


def mark_peer_read(db: Session, me: int, peer: int) -> Optional[int]:
    """Mark what `peer` sent `me` as read, committed. Returns the newest id marked,
    or None when there was nothing unread."""
    unread = list(db.scalars(select(DirectMessage).where(DirectMessage.sender_id == peer,
                                                         DirectMessage.recipient_id == me,
                                                         DirectMessage.read_at.is_(None))))
    if not unread:
        return None
    now = datetime.now(timezone.utc)
    for row in unread:
        row.read_at = now
    db.commit()
    return max(row.id for row in unread)


def peer_chats(db: Session, me: int) -> list[PeerChat]:
    """This distributor's chats with other distributors, the latest first."""
    latest: dict[int, int] = {}   # the other distributor -> id of the newest message
    for theirs, mine in ((DirectMessage.recipient_id, DirectMessage.sender_id),
                         (DirectMessage.sender_id, DirectMessage.recipient_id)):
        for peer, last_id in db.execute(select(theirs, func.max(DirectMessage.id)).where(mine == me)
                                        .group_by(theirs)):
            latest[peer] = max(last_id, latest.get(peer, 0))
    if not latest:
        return []
    rows = {row.id: row for row in db.scalars(select(DirectMessage).where(DirectMessage.id.in_(latest.values())))}
    people = {user.id: user for user in db.scalars(select(User).where(User.id.in_(latest.keys())))}
    chats = [PeerChat(distributor=_contact(people[p]), last_message=peer_message(rows[m]))
             for p, m in latest.items() if p in people]
    return sorted(chats, key=lambda chat: chat.last_message.id, reverse=True)


# ---------------------------------------------------------------- each login's assistant chat
def assistant_message(row: AssistantRow) -> AssistantMessage:
    return AssistantMessage(id=row.id, client_id=row.client_id, direction=row.direction, text=row.body,
                            created_at=row.created_at, forwarded=bool(row.forwarded), remind_at=row.remind_at,
                            reminded_at=row.reminded_at)


def _note_by_client_id(db: Session, user_id: int, client_id: str) -> Optional[AssistantRow]:
    return db.scalar(select(AssistantRow).where(AssistantRow.user_id == user_id, AssistantRow.client_id == client_id))


def save_assistant_message(db: Session, user_id: int, direction: str, text: str, client_id: Optional[str] = None,
                           forwarded: bool = False) -> tuple[AssistantMessage, bool]:
    """Store one message in the login's assistant chat, committed. Returns it and
    whether it is new: a client_id the login already used stores nothing new."""
    if client_id is not None and (earlier := _note_by_client_id(db, user_id, client_id)) is not None:
        return assistant_message(earlier), False
    row = AssistantRow(user_id=user_id, direction=direction, body=text, client_id=client_id, forwarded=forwarded,
                       created_at=datetime.now(timezone.utc))
    db.add(row)
    try:
        db.commit()
    except IntegrityError:   # the same message, stored by a request that ran at the same moment
        db.rollback()
        earlier = _note_by_client_id(db, user_id, client_id) if client_id is not None else None
        if earlier is None:
            raise
        return assistant_message(earlier), False
    return assistant_message(row), True


def assistant_thread(db: Session, user_id: int, before: Optional[int] = None,
                     limit: int = 50) -> list[AssistantMessage]:
    """The login's assistant chat, oldest first; `before` pages back."""
    query = select(AssistantRow).where(AssistantRow.user_id == user_id)
    if before is not None:
        query = query.where(AssistantRow.id < before)
    rows = list(db.scalars(query.order_by(AssistantRow.id.desc()).limit(limit)))
    return [assistant_message(row) for row in reversed(rows)]


def recent_notes(db: Session, user_id: int, limit: int = 60) -> list[AssistantMessage]:
    """What the login wrote in its assistant chat, the newest first."""
    rows = db.scalars(select(AssistantRow).where(AssistantRow.user_id == user_id, AssistantRow.direction == "in")
                      .order_by(AssistantRow.id.desc()).limit(limit))
    return [assistant_message(row) for row in rows]


def set_reminder(db: Session, note_id: int, at: datetime, what: str) -> None:
    """The note asks to be reminded `at`, about `what`. Committed."""
    row = db.get(AssistantRow, note_id)
    if row is not None:
        row.remind_at, row.remind_text, row.reminded_at = at, what, None
        db.commit()


def upcoming_reminders(db: Session, user_id: int) -> list[NoteReminder]:
    """The login's reminders that have not gone yet, the soonest first."""
    rows = db.scalars(select(AssistantRow).where(AssistantRow.user_id == user_id, AssistantRow.remind_at.is_not(None),
                                                 AssistantRow.reminded_at.is_(None))
                      .order_by(AssistantRow.remind_at).limit(20))
    return [NoteReminder(at=row.remind_at, what=row.remind_text or row.body) for row in rows]


def claim_due_reminders(db: Session, now: datetime, limit: int = 50) -> list[tuple[int, str]]:
    """Reminders due by `now`, marked as gone and committed: (login, what) each. Rows
    another process is claiming at the same moment are skipped, so each goes once."""
    rows = list(db.scalars(select(AssistantRow).where(AssistantRow.remind_at <= now,
                                                      AssistantRow.reminded_at.is_(None))
                           .order_by(AssistantRow.remind_at).limit(limit).with_for_update(skip_locked=True)))
    for row in rows:
        row.reminded_at = now
    db.commit()
    return [(row.user_id, row.remind_text or row.body) for row in rows]


# ---------------------------------------------------------------- stars and pins (per login)
_TABLES = {"shop": Message, "peer": DirectMessage, "assistant": AssistantRow}


def _chat_of(viewer: User, kind: str, row, house: Optional[int]) -> Optional[tuple[ChatRef, bool]]:
    """The chat a message is in as `viewer` names it, and whether they wrote it; None
    when it isn't in one of their chats."""
    if kind == "assistant":
        return (ChatRef(kind="assistant"), row.direction == "in") if row.user_id == viewer.id else None
    if kind == "peer":
        if viewer.id not in (row.sender_id, row.recipient_id):
            return None
        other = row.recipient_id if row.sender_id == viewer.id else row.sender_id
        return ChatRef(kind="distributor", id=other), row.sender_id == viewer.id
    if viewer.role == "retailer" and row.user_id == viewer.id:
        return ChatRef(kind="distributor", id=row.distributor_id or house), row.direction == "in"
    in_their_chats = row.distributor_id == viewer.id or (row.distributor_id is None and viewer.id == house)
    if viewer.role == "distributor" and in_their_chats and row.retailer_id is not None:
        return ChatRef(kind="shop", id=row.retailer_id), row.author_id == viewer.id
    return None


def _seen_by(db: Session, user_id: int, kind: str, message_id: int):
    """(the row, its chat, written by them) for a message in one of this login's chats, else None."""
    viewer, table = db.get(User, user_id), _TABLES.get(kind)
    row = db.get(table, message_id) if viewer is not None and table is not None else None
    seen = _chat_of(viewer, kind, row, house_distributor_id(db)) if row is not None else None
    return (row, *seen) if seen else None


def visible_text(db: Session, user_id: int, kind: str, message_id: int) -> Optional[str]:
    """A message's text, if it is in one of this login's chats (for forwarding it)."""
    seen = _seen_by(db, user_id, kind, message_id)
    return seen[0].body if seen else None


def _chat_names(db: Session, chats: list[ChatRef]) -> dict[tuple[str, Optional[int]], str]:
    people = {c.id for c in chats if c.kind == "distributor"}
    shops = {c.id for c in chats if c.kind == "shop"}
    names: dict[tuple[str, Optional[int]], str] = {("assistant", None): ASSISTANT_NAME}
    if people:
        names.update({("distributor", u.id): u.name for u in db.scalars(select(User).where(User.id.in_(people)))})
    if shops:
        names.update({("shop", r.id): r.name for r in db.scalars(select(Retailer).where(Retailer.id.in_(shops)))})
    return names


def _marked(mark, row, chat: ChatRef, mine: bool, name: str) -> MarkedMessage:
    """`mark` is a MessageMark, or anything with the same kind, message_id, starred_at and pinned_at."""
    return MarkedMessage(kind=mark.kind, message_id=mark.message_id, chat=chat, chat_name=name, text=row.body,
                         created_at=row.created_at, mine=mine, forwarded=bool(row.forwarded),
                         starred_at=mark.starred_at, pinned_at=mark.pinned_at)


def marks_for_user(db: Session, user_id: int) -> list[MarkedMessage]:
    """The messages this login starred or pinned, the latest marked first. Marks on
    messages no longer in their chats are left out."""
    viewer = db.get(User, user_id)
    marks = list(db.scalars(select(MessageMark).where(MessageMark.user_id == user_id)))
    if viewer is None or not marks:
        return []
    rows = {}
    for kind, table in _TABLES.items():
        ids = [m.message_id for m in marks if m.kind == kind]
        if ids:
            rows.update({(kind, row.id): row for row in db.scalars(select(table).where(table.id.in_(ids)))})
    house, found = house_distributor_id(db), []
    for mark in marks:
        row = rows.get((mark.kind, mark.message_id))
        seen = _chat_of(viewer, mark.kind, row, house) if row is not None else None
        if seen:
            found.append((mark, row, *seen))
    names = _chat_names(db, [chat for _, _, chat, _ in found])
    marked = [_marked(mark, row, chat, mine, names.get((chat.kind, chat.id), "")) for mark, row, chat, mine in found]
    return sorted(marked, key=lambda m: max(t for t in (m.starred_at, m.pinned_at) if t), reverse=True)


def mark_message(db: Session, user_id: int, kind: str, message_id: int, starred: Optional[bool] = None,
             pinned: Optional[bool] = None) -> Optional[MarkedMessage]:
    """Star or unstar, pin or unpin one message for this login (None leaves that one
    as it is), committed. None when the message isn't in one of their chats."""
    seen = _seen_by(db, user_id, kind, message_id)
    if seen is None:
        return None
    row, chat, mine = seen
    mark = db.scalar(select(MessageMark).where(MessageMark.user_id == user_id, MessageMark.kind == kind,
                                               MessageMark.message_id == message_id))
    if mark is None:
        mark = MessageMark(user_id=user_id, kind=kind, message_id=message_id)
    now = datetime.now(timezone.utc)
    if starred is not None:
        mark.starred_at = (mark.starred_at or now) if starred else None
    if pinned is not None:
        mark.pinned_at = (mark.pinned_at or now) if pinned else None
    state = SimpleNamespace(kind=kind, message_id=message_id, starred_at=mark.starred_at, pinned_at=mark.pinned_at)
    if mark.starred_at is None and mark.pinned_at is None:
        if mark.id is not None:
            db.delete(mark)
    else:
        db.add(mark)
    db.commit()   # a deleted mark can't be read after this, hence `state`
    return _marked(state, row, chat, mine, _chat_names(db, [chat]).get((chat.kind, chat.id), ""))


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
