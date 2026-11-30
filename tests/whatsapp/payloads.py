"""Meta webhook payloads for tests, in the shape the Cloud API sends them."""
OUR_NUMBER = "15550001111"     # the business number, as metadata.display_phone_number
RETAILER = "923001111111"      # the seeded demo retailer
SENT_AT = "1764500000"         # Unix seconds, as Meta sends them


def webhook(*, messages=(), statuses=(), field="messages") -> dict:
    value = {"messaging_product": "whatsapp",
             "metadata": {"display_phone_number": OUR_NUMBER, "phone_number_id": "PHONE_NUMBER_ID"}}
    if messages:
        value["contacts"] = [{"profile": {"name": "Shop"}, "wa_id": RETAILER}]
        value["messages"] = list(messages)
    if statuses:
        value["statuses"] = list(statuses)
    return {"object": "whatsapp_business_account",
            "entry": [{"id": "WABA_ID", "changes": [{"field": field, "value": value}]}]}


def text(body: str, wamid: str = "wamid.IN1", sender: str = RETAILER, ts: str = SENT_AT) -> dict:
    return {"from": sender, "id": wamid, "timestamp": ts, "type": "text", "text": {"body": body}}


def image(wamid: str = "wamid.IMG1", sender: str = RETAILER) -> dict:
    return {"from": sender, "id": wamid, "timestamp": SENT_AT, "type": "image",
            "image": {"id": "MEDIA_ID", "mime_type": "image/jpeg"}}


def audio(wamid: str = "wamid.AUD1", sender: str = RETAILER) -> dict:
    """A voice note."""
    return {"from": sender, "id": wamid, "timestamp": SENT_AT, "type": "audio",
            "audio": {"id": "MEDIA_ID", "mime_type": "audio/ogg; codecs=opus", "voice": True}}


def reaction(wamid: str = "wamid.RCT1", sender: str = RETAILER) -> dict:
    return {"from": sender, "id": wamid, "timestamp": SENT_AT, "type": "reaction",
            "reaction": {"message_id": "wamid.OUT1", "emoji": "👍"}}


def status(state: str, wamid: str = "wamid.OUT1", errors: list | None = None) -> dict:
    raw = {"id": wamid, "status": state, "timestamp": SENT_AT, "recipient_id": RETAILER}
    if errors:
        raw["errors"] = errors
    return raw
