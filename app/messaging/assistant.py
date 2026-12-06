"""Each login's own assistant chat (Unaiza). SERVICE layer.

The first chat in every chat list, for shops and distributors alike. What the user
writes there is kept as a note. Like a chat with yourself, a plain note gets no
reply; the assistant answers when there is something to do:
- a note that asks to be reminded ("kal 10 baje yaad dilana Al-Noor ko call karna")
  gets a confirmation, and the reminder itself arrives in this chat at that time;
- "my reminders" lists the ones still to come;
- a question ("Al-Noor ka number kya tha?") is answered from their own notes.
Groq reads a reminder's time and answers questions; the rules here take over when
Groq can't be used. Notes forwarded here from another chat are only kept.
No FastAPI, no SQL and no Redis calls here.
"""
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from sqlalchemy.orm import Session

from app.contracts import Language
from app.messaging import llm, prompts, replies, repository, session
from app.messaging.menu import detect_language
from app.messaging.types import AssistantMessage, NoteReminder

log = logging.getLogger("orderwise.messaging")

PAKISTAN = timezone(timedelta(hours=5), "PKT")   # no daylight saving since 2009
MAX_REPLY_CHARS = 600
DEFAULT_HOUR = 10          # a reminder for a day with no time
NOTES_SHOWN = 60           # how many of their latest notes a question is answered from

NoteKind = Literal["note", "reminder", "reminders", "question"]

_WORD = re.compile(r"[^\W\d_]+|\d+")
_LIST = re.compile(r"\b(?:(?:my|meri|mere|all|sab|saare|sare|upcoming)\s+reminders?"
                   r"|reminders?\s+(?:list|dikhao|batao|show|kya\s+hain?))\b|^\s*reminders?\s*[?؟]?\s*$", re.IGNORECASE)
_REMIND = re.compile(r"\b(?:remind\w*|reminder|alarm|yaa?d\s+(?:dila\w*|kara\w*))\b|یاد\s*دلا", re.IGNORECASE)
_QUESTION_START = {"what", "when", "where", "who", "which", "how", "kya", "kab", "kahan", "kaun", "kon", "kis",
                   "kitna", "kitne", "kitni", "konsa", "kaunsa", "کیا", "کب", "کہاں", "کون", "کتنا", "کتنے"}
# Roman Urdu words common in notes that menu.ROMAN_URDU (made for orders) doesn't list.
_ROMAN_NOTE_WORDS = {"yaad", "yad", "dilana", "dila", "baje", "kal", "subah", "shaam", "sham", "raat", "parson",
                     "karna", "karni", "leni", "lena", "dena", "tha", "thi", "wala", "wali"}

# Reading a time by rules (when Groq can't): "in 10 minutes", "2 ghante baad", "5 baje", "5:30 pm", "kal", "shaam".
_AFTER = re.compile(r"\b(\d{1,3})\s*(minutes?|mins?|minat|hours?|hrs?|ghant[ae]|ghanta)\b", re.IGNORECASE)
_CLOCK = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.|baje|bje|bajay|بجے)", re.IGNORECASE)
_COLON = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_AT = re.compile(r"\bat\s+(\d{1,2})\b", re.IGNORECASE)
_DAYS = {"aaj": 0, "today": 0, "kal": 1, "tomorrow": 1, "tmrw": 1, "parson": 2, "parso": 2,
         "آج": 0, "کل": 1, "پرسوں": 2}
_PARTS = {"subah": 9, "morning": 9, "dopahar": 13, "dopehar": 13, "afternoon": 13, "shaam": 18, "sham": 18,
          "evening": 18, "raat": 21, "night": 21, "tonight": 21, "صبح": 9, "دوپہر": 13, "شام": 18, "رات": 21}
_REMIND_WORDS = re.compile(r"\b(?:please\s+)?(?:remind\s+me\s+(?:to\s+|about\s+|that\s+)?|set\s+a\s+reminder\s+"
                           r"(?:to\s+|for\s+)?|reminder\s*:?|(?:mujhe\s+)?yaa?d\s+(?:dila|kara)\w*"
                           r"(?:\s+(?:dena|dein|do))?)", re.IGNORECASE)
# Words a question shares with every note, so they don't count when searching the notes.
_COMMON = {"what", "when", "where", "who", "which", "how", "the", "and", "for", "was", "were", "did", "from",
           "with", "about", "that", "this", "kya", "kab", "kahan", "kaun", "kon", "kis", "tha", "thi", "the",
           "hai", "hain", "mera", "meri", "mere", "number", "kitna", "kitne", "kitni", "konsa", "kaunsa",
           "yeh", "woh", "aur", "wala", "wali", "note", "notes", "likha", "bataya", "my"}


# ---------------------------------------------------------------- the chat
def assistant_thread(db: Session, user_id: int, before: Optional[int] = None,
                     limit: int = 50) -> list[AssistantMessage]:
    """The login's assistant chat, oldest first (GET /messages/assistant)."""
    return repository.assistant_thread(db, user_id, before, limit)


def handle_note(db: Session, user_id: int, note_id: int, text: str,
                now: Optional[datetime] = None) -> Optional[str]:
    """Runs on the worker for each note the user writes. Returns the assistant's reply
    (stored and shown live), or None for a plain note, which gets no reply."""
    now = now or datetime.now(timezone.utc)
    kind = note_kind(text)
    if kind == "note":
        return None
    lang = replies.reply_language(note_language(text))
    if kind == "reminders":
        reply = reminders_text(repository.upcoming_reminders(db, user_id), now, lang)
    elif kind == "reminder":
        reminder = read_reminder(text, now)
        if reminder.at is None:
            reply = replies.REMINDER_NO_TIME[lang]
        else:
            repository.set_reminder(db, note_id, reminder.at, reminder.what)
            reply = replies.REMINDER_SET[lang].format(when=when_text(reminder.at, now, lang), what=reminder.what)
    else:
        reply = answer_from_notes(db, user_id, note_id, text, lang)
    _say(db, user_id, reply)
    log.info("note %s from user %s: %s", note_id, user_id, kind)
    return reply


def send_due_reminders(db: Session, now: Optional[datetime] = None) -> int:
    """Write each reminder that is due into its owner's assistant chat. Returns how
    many went. The API runs this every few seconds."""
    due = repository.claim_due_reminders(db, now or datetime.now(timezone.utc))
    for user_id, what in due:
        lang = replies.reply_language(note_language(what))
        _say(db, user_id, replies.REMINDER_DUE[lang].format(what=what))
    return len(due)


def _say(db: Session, user_id: int, text: str) -> None:
    stored, _ = repository.save_assistant_message(db, user_id, "out", text)
    try:
        session.publish_assistant(user_id, stored)
    except Exception:   # stored: the app shows it on its next load
        log.warning("assistant reply for user %s not pushed live", user_id, exc_info=True)


# ---------------------------------------------------------------- what a note is
def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def note_kind(text: str) -> NoteKind:
    if _LIST.search(text):
        return "reminders"
    if _REMIND.search(text):
        return "reminder"
    stripped = text.strip()
    words = _words(stripped)
    if stripped.endswith(("?", "؟")) or (words and words[0] in _QUESTION_START):
        return "question"
    return "note"


def note_language(text: str) -> Language:
    words = _words(text)
    language = detect_language(text, words)
    if language is Language.en and any(w in _ROMAN_NOTE_WORDS for w in words):
        return Language.roman_ur
    return language


# ---------------------------------------------------------------- reminders
def read_reminder(text: str, now: datetime) -> NoteReminder:
    """When to remind and what about: Groq first, the rules below when Groq can't be
    used or finds no time."""
    rules = rules_reminder(text, now)
    try:
        answer = llm.complete_json(prompts.REMINDER_SYSTEM,
                                   prompts.reminder_user_message(text, local_time(now).strftime("%A %d %B %Y, %H:%M")),
                                   prompts.REMINDER_SCHEMA, "reminder")
        at = _model_time(answer["remind_at"], now)
        what = str(answer["what"]).strip()[:300] or rules.what
    except (llm.LLMError, KeyError, TypeError, ValueError) as exc:
        log.warning("reminder model unavailable, reading the time by rules: %s", exc)
        return rules
    return NoteReminder(at=at or rules.at, what=what)


def _model_time(value: Optional[str], now: datetime) -> Optional[datetime]:
    """Groq's "YYYY-MM-DD HH:MM" (Pakistan time) in UTC; a time earlier today means
    the same time tomorrow; anything else in the past is not used."""
    if not value:
        return None
    at = datetime.strptime(value.strip()[:16], "%Y-%m-%d %H:%M").replace(tzinfo=PAKISTAN)
    if at <= now and now - at < timedelta(days=1):
        at += timedelta(days=1)
    return at.astimezone(timezone.utc) if at > now else None


def rules_reminder(text: str, now: datetime) -> NoteReminder:
    """The time by rules: "in 10 minutes", "2 ghante baad", "kal", "parson", "shaam",
    "5 baje", "5:30 pm", "at 5". A day with no time is 10:00; a time with no day is
    the next time it comes round."""
    what, lower = reminder_subject(text), text.lower()
    if (after := _AFTER.search(lower)) and int(after.group(1)) > 0:
        n, unit = int(after.group(1)), after.group(2).lower()
        return NoteReminder(at=now + (timedelta(hours=n) if unit[0] in "hg" else timedelta(minutes=n)), what=what)
    words = _words(lower)
    day = next((_DAYS[w] for w in words if w in _DAYS), None)
    part = next((_PARTS[w] for w in words if w in _PARTS), None)
    hour = minute = None
    if (clock := _CLOCK.search(lower) or _COLON.search(lower) or _AT.search(lower)) is not None:
        hour, minute = int(clock.group(1)), int(clock.group(2) or 0) if clock.re.groups >= 2 else 0
        suffix = (clock.group(3) or "").replace(".", "") if clock.re.groups >= 3 else ""
        if suffix == "pm" and hour < 12:
            hour += 12
        elif suffix == "am" and hour == 12:
            hour = 0
        elif suffix not in ("am", "pm") and hour < 12 and (part in (13, 18, 21) or (part is None and hour < 7)):
            hour += 12   # "5 baje", "shaam 7 baje": shops mean the afternoon or evening
        if hour > 23 or minute > 59:
            hour = None
    if hour is None and part is not None:
        hour, minute = part, 0
    if hour is None and day is None:
        return NoteReminder(at=None, what=what)
    if hour is None:
        hour, minute = DEFAULT_HOUR, 0
    local = local_time(now)
    at = local.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=day or 0)
    if at <= local:
        if day:   # "kal" or "parson" can't be in the past; a past "aaj 9 baje" is unusable
            return NoteReminder(at=None, what=what)
        at += timedelta(days=1)
    return NoteReminder(at=at.astimezone(timezone.utc), what=what)


def reminder_subject(text: str) -> str:
    """The note without "remind me" / "yaad dilana"."""
    cleaned = re.sub(r"\s+", " ", _REMIND_WORDS.sub(" ", text)).strip(" ,.:;-")
    return cleaned or text.strip()


def local_time(at: datetime) -> datetime:
    """Pakistan time. A time with no zone (SQLite gives those back) is UTC, as stored."""
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(PAKISTAN)


def when_text(at: datetime, now: datetime, lang: Language) -> str:
    """"today at 5:00 PM", "tomorrow at 10:00 AM", "on Mon 8 Dec at 9:00 AM" (Pakistan time)."""
    local, today = local_time(at), local_time(now).date()
    time = local.strftime("%I:%M %p").lstrip("0")
    if local.date() == today:
        return replies.TODAY[lang].format(time=time)
    if local.date() == today + timedelta(days=1):
        return replies.TOMORROW[lang].format(time=time)
    day = f"{local.strftime('%a')} {local.day} {local.strftime('%b')}"
    return replies.ON_DAY[lang].format(day=day, time=time)


def reminders_text(reminders: list[NoteReminder], now: datetime, lang: Language) -> str:
    if not reminders:
        return replies.NO_REMINDERS[lang]
    lines = []
    for reminder in reminders:
        when = when_text(reminder.at, now, lang)
        lines.append(f"• {when[:1].upper()}{when[1:]}: {reminder.what}")
    return "\n".join([replies.REMINDERS_HEAD[lang], *lines])


# ---------------------------------------------------------------- questions about their notes
def answer_from_notes(db: Session, user_id: int, note_id: int, question: str, lang: Language) -> str:
    """Groq answers from the user's latest notes, checked so that it states no number
    the notes don't have; else the notes that share a word with the question."""
    notes = [n for n in repository.recent_notes(db, user_id, NOTES_SHOWN)
             if n.id != note_id and note_kind(n.text) in ("note", "reminder")]
    shown = [(local_time(n.created_at).strftime("%d %b %Y"), n.text) for n in notes]
    try:
        answer = llm.complete_json(prompts.NOTES_SYSTEM, prompts.notes_user_message(question, lang, shown),
                                   prompts.NOTES_SCHEMA, "notes_answer")
        reply = str(answer["reply"]).strip()
        if reply and len(reply) <= MAX_REPLY_CHARS and numbers_known(reply, [question, *(f"{d} {t}" for d, t in shown)]):
            return reply
        log.warning("notes answer not used: %r", reply[:200])
    except (llm.LLMError, KeyError, TypeError, ValueError) as exc:
        log.warning("notes model unavailable, searching the notes by words: %s", exc)
    return search_notes(question, notes, lang)


def numbers_known(reply: str, sources: list[str]) -> bool:
    """Every number in the reply is (part of) a number in the sources."""
    known = " ".join(re.findall(r"\d+", " ".join(sources).replace(",", "")))
    return all(n in known for n in re.findall(r"\d+", reply.replace(",", "")))


def search_notes(question: str, notes: list[AssistantMessage], lang: Language) -> str:
    """The notes (up to 3, newest first) that share a word with the question."""
    asked = {w for w in _words(question) if len(w) >= 3 and w not in _COMMON}
    hits = [n for n in notes if asked & set(_words(n.text))][:3]
    if not hits:
        return replies.NOT_IN_NOTES[lang]
    return "\n".join([replies.FROM_NOTES[lang], *(f"• {n.text}" for n in hits)])
