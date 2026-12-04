"""What the Engine depends on, as small interfaces.

The Engine never imports SQLAlchemy, an LLM client or the system clock. It is
handed objects that satisfy these Protocols: the SQL versions in production
(`app/engine/sql.py`), in-memory fakes in tests, and later a store that replays
a saved trace for the FYP-II evaluation.
"""
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Protocol
from uuid import UUID

from app.contracts import DecisionTrace, Language
from app.engine.types import EngineFacts, OrderLine

Clock = Callable[[], datetime]
PKT = timezone(timedelta(hours=5), "PKT")  # business days are Pakistan days; no daylight saving


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True, slots=True)
class Explanation:
    text: str
    model: str | None        # None = written by a template, not an LLM
    prompt_version: str


class EngineStore(Protocol):
    """Read-only access to what a decision needs."""

    def pricing_facts(self, product_ids: Sequence[int], segment: str | None, at: datetime) -> EngineFacts:
        """The requested products, and the offers that could apply to them at `at`."""
        ...

    def offer_catalogue(self, segment: str | None, at: datetime) -> EngineFacts:
        """Every offer live for this segment at `at`, and the active products they target."""
        ...

    def order_history(self, retailer_id: int, since: datetime) -> list[OrderLine]:
        """Every product line on the retailer's orders placed at or after `since`."""
        ...

    def reminded_dues(self, retailer_id: int, since: date) -> set[tuple[int, date]]:
        """(product_id, due_on) of every reminder already recorded with a due date on or
        after `since`, whatever its status, so a due date is never reminded twice."""
        ...


class TraceSink(Protocol):
    def save(self, trace: DecisionTrace) -> UUID:
        """Store one trace in the caller's unit of work and return its id. Never commits."""
        ...

    def get(self, trace_id: UUID) -> DecisionTrace | None:
        ...

    def save_once(self, trace: DecisionTrace) -> UUID:
        """Like save(), for a trace whose id is derived from what it decides: if a trace
        with that id already exists (even one saved concurrently), keep it. Never commits."""
        ...


class Explainer(Protocol):
    def explain(self, trace: DecisionTrace, language: Language) -> Explanation:
        """Word the decision in `trace` for the retailer. Sees only the trace."""
        ...
