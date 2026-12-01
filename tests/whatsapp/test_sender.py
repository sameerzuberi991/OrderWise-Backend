"""app.whatsapp.sender: the stand-in outbox, capture() for /dev/simulate, and the
Meta Cloud API call against a stand-in HTTP transport (no network)."""
import json

import httpx
import pytest

from app.config import Settings
from app.contracts import Template
from app.whatsapp import sender
from app.whatsapp.sender import capture, message_body, send_message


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


# ---------------------------------------------------------------- the Meta Cloud API
@pytest.fixture()
def meta(monkeypatch):
    """Meta credentials set, and Meta played by a stand-in transport. Set `meta.reply`
    to the (status, JSON) Meta should answer, or an exception to raise."""
    state = type("Meta", (), {})()
    state.requests, state.reply = [], (200, {"messaging_product": "whatsapp",
                                             "contacts": [{"input": "923001111111", "wa_id": "923001111111"}],
                                             "messages": [{"id": "wamid.OUT1"}]})

    def handle(request: httpx.Request) -> httpx.Response:
        state.requests.append(request)
        if isinstance(state.reply, Exception):
            raise state.reply
        status, body = state.reply
        return httpx.Response(status, json=body)

    monkeypatch.setattr(sender, "get_settings", lambda: Settings(
        _env_file=None, whatsapp_token="TOKEN", whatsapp_phone_number_id="1234567890", whatsapp_api_version="v26.0"))
    monkeypatch.setattr(sender, "get_http_client", lambda: httpx.Client(transport=httpx.MockTransport(handle)))
    return state


def test_text_goes_to_the_phone_numbers_messages_endpoint_with_the_token(meta):
    result = send_message("0300-1111111", text="Aap ka order:\n1. Surf")
    assert (result.ok, result.provider, result.message_id) == (True, "meta", "wamid.OUT1")
    [request] = meta.requests
    assert str(request.url) == "https://graph.facebook.com/v26.0/1234567890/messages"
    assert request.headers["Authorization"] == "Bearer TOKEN"
    assert json.loads(request.content) == {
        "messaging_product": "whatsapp", "recipient_type": "individual", "to": "923001111111",
        "type": "text", "text": {"preview_url": False, "body": "Aap ka order:\n1. Surf"}}
    assert sender.outbox == []   # the stand-in is not used once Meta is configured


def test_a_template_is_sent_with_its_language_and_body_parameters(meta):
    send_message("923001111111", template=Template(name="offer", language="ur",
                                                   params=["Bismillah Store", "Surf Excel 1kg", "10%\noff"]))
    body = json.loads(meta.requests[0].content)
    assert body["type"] == "template"
    assert body["template"] == {"name": "offer", "language": {"code": "ur"}, "components": [{
        "type": "body", "parameters": [{"type": "text", "text": "Bismillah Store"},
                                       {"type": "text", "text": "Surf Excel 1kg"},
                                       {"type": "text", "text": "10% off"}]}]}   # no newline in a parameter


def test_a_template_without_parameters_has_no_components():
    body = message_body("923001111111", template=Template(name="hello_world", language="en"))
    assert body["template"] == {"name": "hello_world", "language": {"code": "en"}}


def test_metas_error_comes_back_with_its_code_and_a_hint(meta):
    meta.reply = (400, {"error": {"message": "Re-engagement message", "type": "OAuthException", "code": 131047,
                                  "error_data": {"messaging_product": "whatsapp",
                                                 "details": "Message failed to send because more than 24 hours "
                                                            "have passed since the customer last replied"}}})
    result = send_message("923001111111", text="hi")
    assert not result.ok and result.provider == "meta"
    assert result.error.startswith("131047: Re-engagement message (Message failed to send")
    assert "send an approved template instead" in result.error


@pytest.mark.parametrize("reply", [httpx.ConnectTimeout("timed out"), httpx.ConnectError("refused"),
                                   (502, None), (200, {"unexpected": True})],
                         ids=["timeout", "no-connection", "bad-gateway", "no-message-id"])
def test_a_failed_send_is_a_failed_result_not_an_exception(meta, reply):
    meta.reply = reply
    result = send_message("923001111111", text="hi")
    assert not result.ok and result.error


def test_capture_still_keeps_messages_away_from_meta(meta):
    with capture() as sent:
        assert send_message("923001111111", text="simulated").provider == "fake"
    assert meta.requests == [] and [m["text"] for m in sent] == ["simulated"]


def test_production_without_credentials_fails_instead_of_using_the_outbox(monkeypatch):
    monkeypatch.setattr(sender, "get_settings", lambda: Settings(_env_file=None, env="production",
                                                                 jwt_secret="x" * 40))
    result = send_message("923001111111", text="hi")
    assert not result.ok and sender.outbox == []
