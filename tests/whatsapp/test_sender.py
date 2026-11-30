"""app.whatsapp.sender while it is the stand-in: the outbox, and capture() for /dev/simulate."""
import pytest

from app.contracts import Template
from app.whatsapp import sender
from app.whatsapp.sender import capture, send_message


def test_a_message_goes_to_the_outbox_with_the_number_normalised():
    result = send_message("0300-1111111", text="Salam")
    assert result.ok and result.provider == "fake"
    assert [(m["to"], m["text"]) for m in sender.outbox] == [("923001111111", "Salam")]


def test_exactly_one_of_text_or_template_is_needed():
    with pytest.raises(ValueError):
        send_message("923001111111")
    with pytest.raises(ValueError):
        send_message("923001111111", text="x", template=Template(name="reorder_reminder"))


def test_captured_messages_stay_out_of_the_outbox_and_capture_ends_with_the_block():
    with capture() as sent:
        assert send_message("923001111111", text="Aap ka order:").ok
    send_message("923001111111", text="after")
    assert [m["text"] for m in sent] == ["Aap ka order:"]
    assert [m["text"] for m in sender.outbox] == ["after"]
