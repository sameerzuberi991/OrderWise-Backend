"""app.whatsapp.repository against the seeded test database (the `db` fixture)."""
from app import identity
from app.whatsapp import repository
from tests.whatsapp import payloads as p


def test_retailer_for_phone_is_the_shared_identity_rule_not_a_copy():
    assert repository.retailer_for_phone is identity.retailer_for_phone


def test_a_seeded_retailer_is_found_however_the_number_is_written(db):
    for phone in (p.RETAILER, "+92 300 1111111", "0300-1111111"):
        assert repository.retailer_for_phone(db, phone).phone == p.RETAILER


def test_an_unknown_number_finds_no_retailer(db):
    assert repository.retailer_for_phone(db, "923009999999") is None
