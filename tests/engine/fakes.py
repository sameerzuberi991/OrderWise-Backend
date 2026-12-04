"""In-memory stand-ins for the Engine's dependencies."""
import uuid
from collections.abc import Iterable, Sequence
from datetime import date, datetime

from app.contracts import DecisionTrace
from app.engine.types import EngineFacts, OfferFacts, OrderLine, ProductFacts


class InMemoryStore:
    def __init__(self, products: Iterable[ProductFacts] = (), offers: Iterable[OfferFacts] = (),
                 history: Iterable[OrderLine] = (), reminded: Iterable[tuple[int, date]] = ()):
        self.products = {p.id: p for p in products}
        self.offers = tuple(offers)
        self.history = list(history)
        self.reminded = set(reminded)
        self.calls: list[tuple[list[int], str | None, datetime]] = []

    def order_history(self, retailer_id: int, since: datetime) -> list[OrderLine]:
        return [line for line in self.history if line.ordered_at >= since]

    def reminded_dues(self, retailer_id: int, since: date) -> set[tuple[int, date]]:
        return {(product_id, due) for product_id, due in self.reminded if due >= since}

    def pricing_facts(self, product_ids: Sequence[int], segment: str | None, at: datetime) -> EngineFacts:
        self.calls.append((list(product_ids), segment, at))
        return EngineFacts(products={i: self.products[i] for i in product_ids if i in self.products},
                           offers=self.offers)

    def offer_catalogue(self, segment: str | None, at: datetime) -> EngineFacts:
        return EngineFacts(products=dict(self.products), offers=self.offers)


class RecordingSink:
    def __init__(self):
        self.saved: list[DecisionTrace] = []

    def save(self, trace: DecisionTrace) -> uuid.UUID:
        self.saved.append(trace)
        return trace.id or uuid.uuid4()

    def get(self, trace_id: uuid.UUID) -> DecisionTrace | None:
        return next((t for t in self.saved if t.id == trace_id), None)

    def save_once(self, trace: DecisionTrace) -> uuid.UUID:
        if self.get(trace.id) is None:
            self.saved.append(trace)
        return trace.id
