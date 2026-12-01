"""Messages we start, not replies: reminders and offers (Unaiza). SERVICE layer.

Two WhatsApp rules (decision G9):
- only shops that opted in (retailers.whatsapp_opt_in_at) get a message we start;
- free text only reaches a shop within 24 hours of its last message (last_inbound_at
  in the conversation); after that, only an approved template does.

Faizan's reminder job calls send_proactive; replies to a retailer's own message
keep using send_message directly, since they are always inside the window.
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.contracts import Decision, Language, SendResult, Template
from app.whatsapp import session, templates
from app.whatsapp.sender import send_message
from app.whatsapp.types import Stage

log = logging.getLogger("orderwise.whatsapp")

FREE_TEXT_WINDOW = timedelta(hours=24)
# A message can wait in the queue before Meta gets it: stop using free text a little early.
WINDOW_MARGIN = timedelta(minutes=15)


def is_opted_in(retailer, now: Optional[datetime] = None) -> bool:
    """True when the shop agreed to messages we start (G9)."""
    opted_in = _utc(retailer.whatsapp_opt_in_at)
    return opted_in is not None and opted_in <= (now or datetime.now(timezone.utc))


def in_free_text_window(phone: str, now: Optional[datetime] = None) -> bool:
    """True when the shop wrote to us recently enough for free text to reach it."""
    last = _utc(session.load_session(phone).last_inbound_at)
    now = now or datetime.now(timezone.utc)
    return last is not None and now - last < FREE_TEXT_WINDOW - WINDOW_MARGIN


def preferred_template_language(phone: str) -> str:
    """"en" or "ur": the template language for this shop's conversation so far."""
    return templates.template_language(session.load_session(phone).language)


def send_proactive(retailer, template: Template, text: Optional[str] = None,
                   decision: Optional[Decision] = None, now: Optional[datetime] = None) -> Optional[SendResult]:
    """Send a message we start to `retailer` (anything with .phone and .whatsapp_opt_in_at).

    `text` goes as free text when given and the shop wrote to us in the last 24 hours;
    otherwise `template`, which must be one defined in templates.py. Returns None, and
    sends nothing, when the shop has not opted in.

    With `decision` (the priced quote the message states), the conversation then waits
    for "haan" / "nahi" on it, as for a quote the agent sent, so "haan" places exactly
    that order (G2). It is left alone when the shop is in the middle of something else.
    """
    templates.check(template)   # a wrong name or parameter count is a bug: fail before sending
    now = now or datetime.now(timezone.utc)
    if not is_opted_in(retailer, now):
        log.info("not messaging %s: no WhatsApp opt-in", retailer.phone)
        return None

    free_text = text is not None and in_free_text_window(retailer.phone, now)
    result = send_message(retailer.phone, text=text) if free_text else None
    if result is None or not result.ok:   # outside the window, or the free text was refused
        free_text = False
        result = send_message(retailer.phone, template=template)
    log.info("proactive %s to %s: %s", "text" if free_text else f"template:{template.name}", retailer.phone,
             "sent" if result.ok else f"failed ({result.error})")
    if result.ok and decision is not None and decision.items:
        _await_confirm(retailer.phone, decision, template.language)
    return result


def _await_confirm(phone: str, decision: Decision, template_language: str) -> None:
    state = session.load_session(phone)
    if state.stage not in (Stage.idle, Stage.menu):
        log.info("%s is mid-conversation (%s): the reminder's quote is not kept", phone, state.stage.value)
        return
    state.stage, state.pending_decision = Stage.awaiting_confirm, decision
    if state.language is None:
        state.language = Language.en if template_language == "en" else Language.ur
    session.save_session(phone, state)


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    """SQLite gives back timestamps without a zone; they were stored as UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value
