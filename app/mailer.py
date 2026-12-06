"""Sending email (today: the sign-up codes).

SMTP settings come from .env (SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD,
SMTP_FROM). With no SMTP_HOST outside production, the email is written to the API's
log instead, so sign-up works on a laptop with no mail account set up.
"""
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr

from app.config import Settings, get_settings

log = logging.getLogger("orderwise.mailer")

_TIMEOUT_SECONDS = 15


class MailError(Exception):
    """The email could not be sent."""


def send_email(to: str, subject: str, body: str) -> None:
    """Send a plain-text email. Raises MailError when it cannot be sent."""
    settings = get_settings()
    if not settings.smtp_host:
        if settings.env == "production":
            raise MailError("SMTP_HOST is not set")
        log.warning("SMTP_HOST is not set, so this email was not sent. It would have said:\n"
                    "To: %s\nSubject: %s\n\n%s", to, subject, body)
        return

    msg = build_message(settings, to, subject, body)
    try:
        if settings.smtp_port == 465:
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port,
                                  context=ssl.create_default_context(), timeout=_TIMEOUT_SECONDS) as smtp:
                _login_and_send(smtp, settings, msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=_TIMEOUT_SECONDS) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                _login_and_send(smtp, settings, msg)
    except (smtplib.SMTPException, OSError) as exc:
        log.error("Could not send email to %s: %s", to, exc)
        raise MailError(str(exc)) from exc


def build_message(settings: Settings, to: str, subject: str, body: str) -> EmailMessage:
    """The email with every header Gmail insists on: a well-formed From, Date and Message-ID."""
    name, address = sender(settings)
    msg = EmailMessage()
    msg["From"] = formataddr((name, address))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=address.rpartition("@")[2] or None)
    msg.set_content(body)
    return msg


def sender(settings: Settings) -> tuple[str, str]:
    """(display name, address) from SMTP_FROM, falling back to SMTP_USER. Accepts
    'OrderWise <me@gmail.com>', 'OrderWise me@gmail.com' (no brackets) or 'me@gmail.com'."""
    raw = settings.smtp_from.strip()
    if "<" in raw:
        name, address = parseaddr(raw)
    else:
        *words, last = raw.split() or [""]
        name, address = (" ".join(words), last) if "@" in last else (raw, "")
    return name, address or settings.smtp_user


def _login_and_send(smtp: smtplib.SMTP, settings: Settings, msg: EmailMessage) -> None:
    if settings.smtp_user:
        smtp.login(settings.smtp_user, settings.smtp_password)
    smtp.send_message(msg)
