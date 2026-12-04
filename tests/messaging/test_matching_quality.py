"""How well the REAL embedding model matches products under the production rule
(MATCH_THRESHOLD, MATCH_MARGIN). It loads intfloat/multilingual-e5-small, which is
downloaded the first time (about 470 MB), so it only runs when asked:

    RUN_MODEL_TESTS=1 pytest tests/messaging/test_matching_quality.py

Run it again whenever the model, the threshold, the margin or the aliases change.
"""
import os

import pytest
from sqlalchemy import select

from app.models import Product
from app.messaging import embeddings, service
from app.messaging.embeddings import get_model as real_get_model  # taken before conftest's stand-in
from app.messaging.repository import match_product

pytestmark = pytest.mark.skipif(os.environ.get("RUN_MODEL_TESTS") != "1",
                                reason="loads the real model; set RUN_MODEL_TESTS=1")

# What a shopkeeper might type -> the product meant. None of these is a seeded alias.
STOCKED = [
    ("surf excel", "SE-DTG-1KG"), ("sarf excel 1 kilo", "SE-DTG-1KG"), ("kapray dhonay wala powder", "SE-DTG-1KG"),
    ("national ketchup", "NF-KET-800"), ("tomato ketchup 800g", "NF-KET-800"), ("national biryani", "NF-BIR-39"),
    ("korma", "NF-QOR-39"), ("tikka", "NF-TIK-39"), ("chaat masala 50g", "NF-CHA-50"), ("shan nihari", "SH-NIH-60"),
    ("milk pack", "NS-MPK-1L"), ("olpers milk 1 litre", "OL-MLK-1L"), ("dalda oil", "DL-OIL-1L"),
    ("sufi oil 5 litre", "SF-OIL-5L"), ("lifeboy", "LB-SOP-115"), ("lifebuoy sabun", "LB-SOP-115"),
    ("colgate", "CG-TP-100"), ("toothpaste", "CG-TP-100"), ("head and shoulders shampoo", "HS-SHP-185"),
    ("lays chips family", "LY-CLS-FP"), ("sooper", "PF-SPR-6"), ("mix achar", "NF-PIC-1000"),
    ("lipton yellow", "LP-YL-190"), ("tapal family", "TP-FAM-190"), ("corn flour", "RF-CF-300"),
    ("سرف", "SE-DTG-1KG"), ("کیچپ", "NF-KET-800"), ("لپٹن چائے", "LP-YL-190"),
]
NOT_STOCKED = ["cement", "petrol", "mobile charger", "chawal", "cheeni", "aata 10 kilo", "pampers", "سیمنٹ"]


@pytest.fixture()
def real_catalogue(db, monkeypatch):
    monkeypatch.setattr(embeddings, "get_model", real_get_model)
    service.refresh_aliases(db)
    return db


def accepted_sku(db, query):
    best = service.accepted_match(match_product(db, query))
    return db.scalar(select(Product.sku).where(Product.id == best.product_id)) if best else None


def test_stocked_products_are_matched_and_never_to_the_wrong_product(real_catalogue):
    answers = [(query, sku, accepted_sku(real_catalogue, query)) for query, sku in STOCKED]
    wrong = [(query, got) for query, sku, got in answers if got not in (None, sku)]
    taken = sum(1 for _, sku, got in answers if got == sku)
    assert wrong == []
    assert taken >= 24, f"only {taken}/{len(STOCKED)} matched without asking"


def test_products_we_do_not_stock_are_never_accepted(real_catalogue):
    assert [(q, accepted_sku(real_catalogue, q)) for q in NOT_STOCKED if accepted_sku(real_catalogue, q)] == []
