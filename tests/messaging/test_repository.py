"""app.messaging.repository against the seeded test database (the `db` fixture)."""
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, select

from app import identity
from app.contracts import Decision, DecisionAction, DecisionItem, IntentItem
from app.models import DecisionTrace, Message, Order, Product, ProductAlias, Retailer, User
from app.services.orders import load_orders
from app.messaging import embeddings, repository

RETAILER = "923001111111"   # the seeded demo retailer's phone


def test_retailer_for_phone_is_the_shared_identity_rule_not_a_copy():
    assert repository.retailer_for_phone is identity.retailer_for_phone


def test_a_seeded_retailer_is_found_however_the_number_is_written(db):
    for phone in (RETAILER, "+92 300 1111111", "0300-1111111"):
        assert repository.retailer_for_phone(db, phone).phone == RETAILER


def test_an_unknown_number_finds_no_retailer(db):
    assert repository.retailer_for_phone(db, "923009999999") is None


# ---------------------------------------------------------------- app logins (in-app messaging)
def _login(db, phone=RETAILER) -> User:
    return db.scalar(select(User).where(User.phone == phone))


def test_a_retailer_login_leads_to_its_shop_and_back(db):
    user = _login(db)
    shop = repository.retailer_for_user(db, user.id)
    assert shop.phone == RETAILER
    assert repository.user_for_retailer(db, shop.id).id == user.id


@pytest.mark.parametrize("change", ["distributor", "inactive", "unknown"])
def test_only_an_active_retailer_login_has_a_shop(db, change):
    if change == "distributor":
        user_id = db.scalar(select(User.id).where(User.role == "distributor"))
    elif change == "inactive":
        user = _login(db)
        user.active = False
        db.commit()
        user_id = user.id
    else:
        user_id = 999_999
    assert repository.retailer_for_user(db, user_id) is None


def test_a_shop_without_a_login_has_no_user(db):
    shop = Retailer(name="New Shop", phone="923009990000", area="Saddar")
    db.add(shop)
    db.commit()
    assert repository.user_for_retailer(db, shop.id) is None


def test_messages_are_stored_and_read_back_oldest_first_in_pages(db):
    user = _login(db)
    shop_id = repository.retailer_for_user(db, user.id).id
    sent = [repository.save_message(db, user.id, shop_id, "in" if n % 2 else "out", f"message {n}") for n in range(5)]
    assert [m.text for m in repository.messages_for_user(db, user.id)] == [f"message {n}" for n in range(5)]
    assert [m.text for m in repository.messages_for_user(db, user.id, limit=2)] == ["message 3", "message 4"]
    assert [m.text for m in repository.messages_for_user(db, user.id, before=sent[3].id, limit=2)] == [
        "message 1", "message 2"]
    assert all(m.created_at is not None for m in sent)


def test_a_retried_client_id_is_stored_once_per_login(db):
    user = _login(db)
    first = repository.save_message(db, user.id, None, "in", "2 carton surf", client_id="client-0001")
    again = repository.save_message(db, user.id, None, "in", "2 carton surf", client_id="client-0001")
    assert again.id == first.id
    assert db.scalar(select(func.count()).select_from(Message).where(Message.user_id == user.id)) == 1
    other = _login(db, "923002222222")
    assert repository.save_message(db, other.id, None, "in", "hi", client_id="client-0001").id != first.id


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


# ---------------------------------------------------------------- orders
def shop(db):
    return repository.retailer_for_phone(db, RETAILER)


def test_the_last_order_comes_back_as_lines_in_pieces(db):
    [last] = load_orders(db, retailer_id=shop(db).id, limit=1)
    assert repository.last_order_items(db, shop(db).id) == [
        IntentItem(product_id=i.product_id, qty=Decimal(i.quantity), unit="piece") for i in last.items]


def test_a_retailer_who_never_ordered_has_no_last_order(db):
    retailer = shop(db)
    db.execute(delete(Order).where(Order.retailer_id == retailer.id))
    assert repository.last_order_items(db, retailer.id) == []


def quote(db, *lines: tuple[str, int], trace_id: str = "not-a-saved-trace") -> Decision:
    items = []
    for sku, qty in lines:
        product = db.scalar(select(Product).where(Product.sku == sku))
        items.append(DecisionItem(product_id=product.id, name=product.name, qty=qty, unit_price=product.unit_price,
                                  net_unit_price=product.unit_price, line_total=product.unit_price * qty))
    return Decision(action=DecisionAction.assist_order, items=items, price=sum(i.line_total for i in items),
                    explanation="", trace_id=trace_id)


def test_a_confirmed_quote_becomes_a_committed_chat_order(db):
    order_id, added, skipped = repository.create_order(db, shop(db).id, quote(db, ("SE-DTG-1KG", 24)))
    db.rollback()   # it was committed, so it survives a rollback
    order = db.get(Order, order_id)
    assert (order.source, order.status, order.trace_id) == ("whatsapp", "pending", None)
    assert [(i.quantity, i.unit_price) for i in order.items] == [(24, Decimal(780))]
    assert ([a["quantity"] for a in added], skipped) == ([24], [])


def test_the_order_is_linked_to_the_trace_only_when_the_engine_saved_one(db):
    saved = DecisionTrace(kind="engine", action="assist_order")
    db.add(saved)
    db.commit()
    order_id, _, _ = repository.create_order(db, shop(db).id, quote(db, ("SE-DTG-1KG", 1), trace_id=str(saved.id)))
    assert db.get(Order, order_id).trace_id == saved.id
    order_id, _, _ = repository.create_order(db, shop(db).id, quote(db, ("SE-DTG-1KG", 1), trace_id=str(uuid.uuid4())))
    assert db.get(Order, order_id).trace_id is None


def test_nothing_in_stock_creates_no_order(db):
    corn_flour = quote(db, ("RF-CF-300", 6))   # seeded with no stock
    before = db.scalar(select(func.count()).select_from(Order))
    order_id, added, skipped = repository.create_order(db, shop(db).id, corn_flour)
    assert (order_id, added, [s["reason"] for s in skipped]) == (None, [], ["out of stock"])
    assert db.scalar(select(func.count()).select_from(Order)) == before
