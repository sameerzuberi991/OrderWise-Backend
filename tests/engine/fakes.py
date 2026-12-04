"""In-memory stand-ins for the Engine's dependencies."""
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime

from app.contracts import DecisionTrace
from app.engine.types import EngineFacts, OfferFacts, ProductFacts


class InMemoryStore:
    def __init__(self, products: Iterable[ProductFacts] = (), offers: Iterable[OfferFacts] = ()):
        self.products = {p.id: p for p in products}
        self.offers = tuple(offers)
        self.calls: list[tuple[list[int], str | None, datetime]] = []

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
