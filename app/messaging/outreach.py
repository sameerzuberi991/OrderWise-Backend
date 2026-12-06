"""Messages we start, not replies: reminders and offers (Unaiza). SERVICE layer.

In the app's own chat there is no 24-hour window and no template approval (plan of
1 Dec 2026): a reminder is a chat message like any other. Gating push
notifications on an opt-in (push_opt_in_at, replacing whatsapp_opt_in_at) is G9's
open question; it is wired once the team confirms it.

Faizan's reminder job calls send_proactive; replies to a retailer's own message use
send_message directly.
"""
import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.contracts import Decision, SendResult
from app.messaging import repository, session
from app.messaging.sender import send_message
from app.messaging.types import Stage

log = logging.getLogger("orderwise.messaging")


def send_proactive(db: Session, retailer, text: str, decision: Optional[Decision] = None) -> Optional[SendResult]:
    """Send `text` into the chat of `retailer` (anything with .id). Returns None, and
    sends nothing, when the shop has no app login.

    With `decision` (the priced quote the message states), the conversation then waits
    for "haan" / "nahi" on it, as for a quote the agent sent, so "haan" places exactly
    that order (G2). It is left alone when the shop is in the middle of something else.
    """
    user = repository.user_for_retailer(db, retailer.id)
    if user is None:
        log.info("not messaging retailer %s: no app login", retailer.id)
        return None
    # Into the chat the shop used last (else the house distributor's), where "haan" answers it.
    partner = repository.chat_partner(db, user.id)
    result = send_message(user.id, text, db=db, distributor_id=partner)
    log.info("proactive message to retailer %s: %s", retailer.id, "sent" if result.ok else f"failed ({result.error})")
    if result.ok and decision is not None and decision.items:
        _await_confirm(user.id, decision, repository.chat_scope(db, partner))
    return result


def _await_confirm(user_id: int, decision: Decision, scope: Optional[int] = None) -> None:
    state = session.load_session(user_id, scope)
    if state.stage not in (Stage.idle, Stage.menu):
        log.info("user %s is mid-conversation (%s): the reminder's quote is not kept", user_id, state.stage.value)
        return
    state.stage, state.pending_decision = Stage.awaiting_confirm, decision
    session.save_session(user_id, state, scope)
