"""app.whatsapp.repository against the seeded test database (the `db` fixture)."""
import pytest
from sqlalchemy import func, select

from app import identity
from app.models import Product, ProductAlias
from app.whatsapp import embeddings, repository
from tests.whatsapp import payloads as p


def test_retailer_for_phone_is_the_shared_identity_rule_not_a_copy():
    assert repository.retailer_for_phone is identity.retailer_for_phone


def test_a_seeded_retailer_is_found_however_the_number_is_written(db):
    for phone in (p.RETAILER, "+92 300 1111111", "0300-1111111"):
        assert repository.retailer_for_phone(db, phone).phone == p.RETAILER


def test_an_unknown_number_finds_no_retailer(db):
    assert repository.retailer_for_phone(db, "923009999999") is None


# ---------------------------------------------------------------- product matching (G10)
@pytest.fixture()
def embedded(db):
    """The seeded aliases plus every product's own name, all embedded (stand-in model)."""
    repository.add_name_aliases(db)
    pending = repository.aliases_without_embedding(db)
    repository.save_alias_embeddings(db, pending, embeddings.embed([alias.alias for alias in pending]))
    return db


def test_nothing_matches_until_aliases_are_embedded(db):
    assert repository.match_product(db, "surf excel") == []


def test_every_product_gets_its_own_name_as_an_alias_once(db):
    products = db.scalar(select(func.count()).select_from(Product))
    assert repository.add_name_aliases(db) == products
    assert repository.add_name_aliases(db) == 0


def test_a_fresh_seed_needs_a_refresh_and_a_fully_embedded_one_does_not(db):
    assert repository.aliases_need_refresh(db)
    repository.add_name_aliases(db)
    assert repository.aliases_need_refresh(db)          # names added, still no vectors
    pending = repository.aliases_without_embedding(db)
    repository.save_alias_embeddings(db, pending, embeddings.embed([a.alias for a in pending]))
    assert not repository.aliases_need_refresh(db)


def test_a_new_product_a_renamed_one_or_a_new_alias_needs_a_refresh(embedded):
    db = embedded
    db.add(Product(name="Tapal Danedar 950g", sku="TP-TEA-950", unit_price=1650, stock_level=5))
    db.flush()
    assert repository.aliases_need_refresh(db)
    db.rollback()
    assert not repository.aliases_need_refresh(db)

    db.scalar(select(Product).where(Product.sku == "SE-DTG-1KG")).name = "Surf Excel 1kg Pouch"
    db.flush()
    assert repository.aliases_need_refresh(db)
    db.rollback()

    surf = db.scalar(select(Product).where(Product.sku == "SE-DTG-1KG"))
    db.add(ProductAlias(product_id=surf.id, alias="sarf"))
    db.flush()
    assert repository.aliases_need_refresh(db)


def test_name_aliases_are_matched_whatever_the_case(embedded):
    surf = embedded.scalar(select(Product).where(Product.sku == "SE-DTG-1KG"))
    surf.name = surf.name.upper()
    embedded.flush()
    assert not repository.aliases_need_refresh(embedded)


def test_saved_embeddings_read_back_at_full_size(embedded):
    assert repository.aliases_without_embedding(embedded) == []
    assert len(embedded.scalar(select(ProductAlias)).embedding) == embeddings.DIMENSION


def test_the_closest_product_comes_first_and_each_product_once(embedded):
    matches = repository.match_product(embedded, "sarf", k=3)   # "sarf" is a seeded alias of Surf Excel
    assert matches[0].name == "Surf Excel 1kg" and matches[0].score == pytest.approx(1.0)
    assert len(matches) == 3 and len({m.product_id for m in matches}) == 3
    assert [m.score for m in matches] == sorted((m.score for m in matches), reverse=True)


def test_inactive_products_are_never_matched(embedded):
    surf = embedded.scalar(select(Product).where(Product.sku == "SE-DTG-1KG"))
    surf.active = False
    embedded.commit()
    assert surf.id not in {m.product_id for m in repository.match_product(embedded, "sarf", k=5)}


def test_products_are_fetched_by_id(db):
    surf = db.scalar(select(Product).where(Product.sku == "SE-DTG-1KG"))
    assert repository.products_by_id(db, [surf.id]) == {surf.id: surf}
    assert repository.products_by_id(db, []) == {}
