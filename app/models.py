"""ORM models for every shared table. `schema.sql` is the source of truth for the
database itself; keep the two in step when you add a column."""
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (JSON, BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, UniqueConstraint,
                        Text, Uuid, func)
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

PK = BigInteger().with_variant(Integer, "sqlite")
Json = JSON().with_variant(JSONB, "postgresql")
Money = Numeric(12, 2)
Timestamp = DateTime(timezone=True)
EMBEDDING_DIM = 384  # intfloat/multilingual-e5-small (decision G10); changing the model changes this


# ---------------------------------------------------------------- core (from the prototype)
class Retailer(Base):
    __tablename__ = "retailers"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    phone: Mapped[str] = mapped_column(Text, unique=True)  # digits with country code: 923001234567
    area: Mapped[str] = mapped_column(Text)
    segment: Mapped[Optional[str]] = mapped_column(Text)  # e.g. gold / regular; used by offers
    whatsapp_opt_in_at: Mapped[Optional[datetime]] = mapped_column(Timestamp)  # no proactive message before this (G9)


class Product(Base):
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    sku: Mapped[str] = mapped_column(Text, unique=True)
    category: Mapped[Optional[str]] = mapped_column(Text)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2))  # list price, PKR
    price_floor: Mapped[Optional[Decimal]] = mapped_column(Numeric(10, 2))  # never sell below this
    stock_level: Mapped[int] = mapped_column(Integer, default=0)
    expiry_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    expiry_date: Mapped[Optional[date]] = mapped_column(Date)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    pack_size: Mapped[Optional[int]] = mapped_column(Integer)  # pieces per carton/peti; NULL = not sold by the carton (G3)


class ProductAlias(Base):
    """Other names a retailer might type for a product (Roman Urdu, shorthand)."""
    __tablename__ = "product_aliases"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    alias: Mapped[str] = mapped_column(Text)
    # Meaning of the alias as a vector (G10). NULL until refresh_aliases embeds it.
    embedding: Mapped[Optional[Any]] = mapped_column(Vector(EMBEDDING_DIM), nullable=True)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    retailer_id: Mapped[int] = mapped_column(ForeignKey("retailers.id"))
    status: Mapped[str] = mapped_column(Text, default="pending")  # pending | fulfilled
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())
    source: Mapped[str] = mapped_column(Text, default="whatsapp", server_default="whatsapp")  # whatsapp | web
    trace_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("decision_traces.id", ondelete="SET NULL"))  # decision that priced it

    retailer: Mapped["Retailer"] = relationship()
    items: Mapped[list["OrderItem"]] = relationship(cascade="all, delete-orphan", order_by="OrderItem.id")


class OrderItem(Base):
    __tablename__ = "order_items"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Optional[Decimal]] = mapped_column(Numeric(10, 2))  # price charged at order time

    product: Mapped["Product"] = relationship()


# ---------------------------------------------------------------- auth
class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    phone: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)  # retailer | distributor
    retailer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("retailers.id", ondelete="CASCADE"))
    pin_hash: Mapped[str] = mapped_column(Text)  # the PIN (seeded logins) or the password (signed up), hashed
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())
    email: Mapped[Optional[str]] = mapped_column(Text, unique=True)  # lower case; set by sign-up
    email_verified_at: Mapped[Optional[datetime]] = mapped_column(Timestamp)


class PendingSignup(Base):
    """A sign-up waiting for its emailed code. It becomes a User (and, for a retailer,
    a Retailer) only once the code is confirmed, so nothing is claimed before that."""
    __tablename__ = "pending_signups"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(Text, index=True)  # lower case
    phone: Mapped[str] = mapped_column(Text)              # normalised: 923001234567
    name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)               # retailer | distributor
    password_hash: Mapped[str] = mapped_column(Text)
    code_hash: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)  # wrong codes entered since the last one was sent
    sent_at: Mapped[datetime] = mapped_column(Timestamp)       # when the current code was emailed
    expires_at: Mapped[datetime] = mapped_column(Timestamp)
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())


# ---------------------------------------------------------------- engine (Faizan)
class Offer(Base):
    __tablename__ = "offers"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    product_id: Mapped[Optional[int]] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    category: Mapped[Optional[str]] = mapped_column(Text)  # applies to a category when product_id is null
    discount_type: Mapped[str] = mapped_column(Text)  # percent | flat
    discount_value: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    min_qty: Mapped[int] = mapped_column(Integer, default=1)
    retailer_segment: Mapped[Optional[str]] = mapped_column(Text)  # null = every retailer
    starts_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())
    ends_at: Mapped[Optional[datetime]] = mapped_column(Timestamp)
    stackable: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class DecisionTrace(Base):
    """One row per decision. Shared by the engine and by reconciliation."""
    __tablename__ = "decision_traces"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())
    kind: Mapped[str] = mapped_column(Text)  # engine | reconciliation
    action: Mapped[str] = mapped_column(Text)
    retailer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("retailers.id", ondelete="SET NULL"))
    inputs: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    rules_fired: Mapped[list[str]] = mapped_column(Json, default=list)
    outcome: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    explanation: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[Optional[str]] = mapped_column(Text)
    prompt_version: Mapped[Optional[str]] = mapped_column(Text)
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer)


class Reminder(Base):
    """One reorder reminder per retailer, product and predicted due date (decision G4)."""
    __tablename__ = "reminders"
    __table_args__ = (UniqueConstraint("retailer_id", "product_id", "due_on"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    retailer_id: Mapped[int] = mapped_column(ForeignKey("retailers.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    due_on: Mapped[date] = mapped_column(Date)     # predicted stock-out date
    remind_on: Mapped[date] = mapped_column(Date)  # day the message goes
    status: Mapped[str] = mapped_column(Text, default="scheduled")  # scheduled | sent | failed | ordered
    message_id: Mapped[Optional[str]] = mapped_column(Text)
    sent_at: Mapped[Optional[datetime]] = mapped_column(Timestamp)
    trace_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("decision_traces.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())


# ---------------------------------------------------------------- khata + reconciliation (Sameer)
class KhataEntry(Base):
    """Ledger line. Balance is always derived: debits - credits + adjustments."""
    __tablename__ = "khata_entries"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    retailer_id: Mapped[int] = mapped_column(ForeignKey("retailers.id", ondelete="CASCADE"))
    entry_type: Mapped[str] = mapped_column(Text)  # debit | credit | adjustment
    amount: Mapped[Decimal] = mapped_column(Money)  # positive for debit/credit; signed for adjustment
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id", ondelete="SET NULL"))
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())


class Invoice(Base):
    __tablename__ = "invoices"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    retailer_id: Mapped[int] = mapped_column(ForeignKey("retailers.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(Text)  # ocr | manual
    status: Mapped[str] = mapped_column(Text, default="uploaded")  # uploaded|processing|extracted|reconciled|failed
    file_path: Mapped[Optional[str]] = mapped_column(Text)
    invoice_number: Mapped[Optional[str]] = mapped_column(Text)
    invoice_date: Mapped[Optional[date]] = mapped_column(Date)
    total: Mapped[Optional[Decimal]] = mapped_column(Money)
    raw_text: Mapped[Optional[str]] = mapped_column(Text)
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id", ondelete="SET NULL"))  # order it was matched to
    error: Mapped[Optional[str]] = mapped_column(Text)  # why processing failed, shown to the retailer
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())

    lines: Mapped[list["InvoiceLine"]] = relationship(cascade="all, delete-orphan", order_by="InvoiceLine.line_no")
    results: Mapped[list["ReconciliationResult"]] = relationship(cascade="all, delete-orphan",
                                                                 order_by="ReconciliationResult.id")


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"))
    line_no: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text)
    product_id: Mapped[Optional[int]] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"))
    quantity: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    unit_price: Mapped[Optional[Decimal]] = mapped_column(Numeric(10, 2))
    line_total: Mapped[Optional[Decimal]] = mapped_column(Money)


class ReconciliationResult(Base):
    __tablename__ = "reconciliation_results"
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"))
    invoice_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("invoice_lines.id", ondelete="CASCADE"))
    order_id: Mapped[Optional[int]] = mapped_column(ForeignKey("orders.id", ondelete="SET NULL"))
    # matched | qty_mismatch | price_mismatch | missing_in_order | missing_in_invoice | total_mismatch
    result: Mapped[str] = mapped_column(Text)
    expected: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    actual: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    explanation: Mapped[str] = mapped_column(Text, default="")
    trace_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("decision_traces.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())


# ---------------------------------------------------------------- in-app messaging (Unaiza)
class Message(Base):
    """One chat message between a retailer's app login and the ordering agent."""
    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("user_id", "client_id"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    retailer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("retailers.id", ondelete="CASCADE"))
    direction: Mapped[str] = mapped_column(Text)  # in = from the retailer, out = from the distributor's side
    # The distributor the chat is with (a distributor login); the agent answers for them.
    distributor_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Who typed an "out" message: the distributor login, when they wrote it themselves; NULL = the agent (or a job).
    author_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    body: Mapped[str] = mapped_column(Text)
    client_id: Mapped[Optional[str]] = mapped_column(Text)  # the app's id for a message it sent; unique per login
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())
    forwarded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # forwarded from another chat


class DirectMessage(Base):
    """One message between two distributor logins. No agent in these chats."""
    __tablename__ = "direct_messages"
    __table_args__ = (UniqueConstraint("sender_id", "client_id"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    sender_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    body: Mapped[str] = mapped_column(Text)
    client_id: Mapped[Optional[str]] = mapped_column(Text)  # the app's id for the message; a retry is stored once
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())
    read_at: Mapped[Optional[datetime]] = mapped_column(Timestamp)  # when the recipient opened it
    forwarded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class AssistantMessage(Base):
    """One message in a login's own chat with its assistant: notes the user keeps,
    reminders, questions about their notes, and the assistant's answers. Only that
    login sees it."""
    __tablename__ = "assistant_messages"
    __table_args__ = (UniqueConstraint("user_id", "client_id"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    direction: Mapped[str] = mapped_column(Text)  # in = the user wrote it, out = the assistant
    body: Mapped[str] = mapped_column(Text)
    client_id: Mapped[Optional[str]] = mapped_column(Text)  # the app's id for a message it sent
    created_at: Mapped[datetime] = mapped_column(Timestamp, server_default=func.now())
    forwarded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # A note that asked for a reminder: when, and what to say. reminded_at is set once it has gone.
    remind_at: Mapped[Optional[datetime]] = mapped_column(Timestamp, index=True)
    remind_text: Mapped[Optional[str]] = mapped_column(Text)
    reminded_at: Mapped[Optional[datetime]] = mapped_column(Timestamp)


class MessageMark(Base):
    """A message one login starred or pinned. Marks are personal: the other side of the
    chat doesn't see them. `kind` says which table the message is in."""
    __tablename__ = "message_marks"
    __table_args__ = (UniqueConstraint("user_id", "kind", "message_id"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(Text)  # shop = messages, peer = direct_messages, assistant = assistant_messages
    message_id: Mapped[int] = mapped_column(PK)
    starred_at: Mapped[Optional[datetime]] = mapped_column(Timestamp)
    pinned_at: Mapped[Optional[datetime]] = mapped_column(Timestamp)
