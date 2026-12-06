"""The rules fallback for when Groq is unavailable (Unaiza). SERVICE layer, pure.

menu_parse(text, state) -> Intent, built from the old Node bot's word lists and
its quantity rule (a leading number or "x 2" is a quantity; the "1kg" in a
product name is not), plus units and Roman Urdu / Urdu number words. It only
recognises clear cases; anything else is `other`, and the reply then shows the
numbered menu.
"""
import re
from decimal import Decimal
from typing import Optional

from app.contracts import Intent, IntentItem, IntentType, Language
from app.messaging.types import ConversationState, Stage

URDU_SCRIPT = re.compile(r"[؀-ۿ]")
LATIN = re.compile(r"[a-z]", re.IGNORECASE)

MENU_REORDER = "1"  # "1 · Reorder my last order" on the numbered menu

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_TOKEN = re.compile(r"\d+(?:\.\d+)?[^\W\d_]*|[^\W\d_]+")
_NUMBER = re.compile(r"(\d+(?:\.\d+)?)([^\W\d_]*)")
_PUNCTUATION = re.compile(r"[,،;\n!?؟۔]+")
_JOIN = re.compile(r"\s+(?:aur|and|اور)\s+|\s*[&+]\s*")

UNIT_WORDS = {
    **dict.fromkeys(("piece", "pieces", "pc", "pcs", "adad", "dana", "عدد", "دانہ"), "piece"),
    **dict.fromkeys(("dozen", "dozens", "darjan", "darjen", "درجن"), "dozen"),
    **dict.fromkeys(("peti", "petti", "petis", "پیٹی"), "peti"),
    **dict.fromkeys(("carton", "cartons", "ctn", "ctns", "kartoon", "کارٹن"), "carton"),
}
NUMBER_WORDS = {
    **dict.fromkeys(("ek", "aik", "one", "ایک"), "1"), **dict.fromkeys(("do", "two", "دو"), "2"),
    **dict.fromkeys(("teen", "three", "تین"), "3"), **dict.fromkeys(("char", "chaar", "four", "چار"), "4"),
    **dict.fromkeys(("panch", "paanch", "five", "پانچ"), "5"), **dict.fromkeys(("chay", "chhe", "six", "چھ"), "6"),
    **dict.fromkeys(("saat", "seven", "سات"), "7"), **dict.fromkeys(("aath", "eight", "آٹھ"), "8"),
    **dict.fromkeys(("nau", "nine"), "9"), **dict.fromkeys(("das", "ten", "دس"), "10"),
    **dict.fromkeys(("barah", "twelve", "بارہ"), "12"),
    **dict.fromkeys(("adha", "aadha", "adhi", "aadhi", "half", "آدھا", "آدھی"), "0.5"),
    **dict.fromkeys(("dedh", "derh", "ڈیڑھ"), "1.5"), **dict.fromkeys(("dhai", "dhaai", "ڈھائی"), "2.5"),
}
# "do" is 2 only right before a unit ("do carton"); otherwise it is the verb ("bhej do").
ONLY_BEFORE_A_UNIT = {"do", "دو"}

FILLER = {
    "bhai", "bhaijan", "yaar", "yar", "please", "plz", "pls", "kindly", "sir", "ji", "jee", "janab",
    "mujhe", "mujhay", "muje", "hamein", "humein", "hume", "mere", "liye",
    "chahiye", "chahye", "chahie", "chaiye", "chahiyen", "chahiyay", "chahyein",
    "bhej", "bhejo", "bhejein", "bhijwa", "bhijwado", "dedo", "de", "dena", "dein", "dijiye", "karo", "kardo", "kar",
    "ka", "ke", "ki", "ko", "se", "bhi", "aur", "and", "send", "need", "want", "give", "me", "i", "we", "of",
    "the", "a", "an",
    "مجھے", "ہمیں", "چاہیے", "چاہئے", "چاہئیں", "چاہیں", "بھیج", "بھیجیں", "دیں", "دے", "کے", "کی", "کا", "بھی", "اور",
}
PRICE_WORDS = {"rate", "price", "prices", "qeemat", "keemat", "قیمت", "ریٹ"}
QUESTION_WORDS = {"kya", "kitna", "kitne", "kitni", "hai", "hain", "batao", "bata", "btao", "what", "is", "how",
                  "much", "کیا", "ہے", "کتنے", "کتنا", "بتائیں"}
KHATA_WORDS = {"khata", "khaata", "balance", "baqaya", "baqi", "baaki", "udhaar", "udhar", "hisaab", "hisab",
               "کھاتہ", "ادھار", "حساب", "بقایا"}
REORDER = re.compile(r"\b(?:re-?order|pichh?la order|pichle order|last order|(?:wohi|wahi|same) order"
                     r"|same as last|(?:wohi|wahi) (?:bhej|dobara))\b")
NEGOTIATE = re.compile(r"\b(?:kam karo|kam kar do|kam kardo|thora kam|thoda kam|discount|last price"
                       r"|aa?khri price|best price|rate kam)\b")
GREETING = re.compile(r"\b(?:salaa?m|slam|assalam\w*|asalam\w*|aoa|hi|hello|hey)\b|السلام")

YES = {"haan", "han", "haa", "ji", "jee", "g", "yes", "y", "yeah", "ok", "okay", "okk", "confirm", "confirmed",
       "theek", "thik", "thek", "pakka", "done", "sure", "ہاں", "جی", "ٹھیک"}
NO = {"nahi", "nahin", "nai", "nhi", "na", "no", "nope", "cancel", "stop", "exit", "reset", "discard", "mat",
      "rehne", "rehnay", "نہیں", "نہ", "مت"}
GLUE = {"hai", "bhai", "sir", "kar", "karo", "kardo", "do", "de", "dein", "please", "plz", "yaar", "bas",
        "ہے", "کر", "دو", "دیں"}

ROMAN_URDU = {"hai", "hain", "kya", "chahiye", "bhai", "karo", "kar", "nahi", "haan", "mera", "meri", "mujhe", "aur",
              "bhej", "bhejo", "ka", "ki", "ke", "kitna", "kitne", "theek", "wohi", "yaar", "salam", "aoa", "ji",
              "jee", "dena", "dedo", "batao", "bhi", "ho", "se", "ko", "pichla", "dobara", "thora", "kam", "khata",
              "adha", "darjan", "peti", "rehne"}


def menu_parse(text: str, state: ConversationState) -> Intent:
    """The retailer's message as an Intent, by rules alone."""
    clean = text.lower().translate(_DIGITS).replace("×", " x ")
    words = _TOKEN.findall(clean)
    language = detect_language(text, words)

    def intent(kind: IntentType, items: list[IntentItem] = ()) -> Intent:
        return Intent(type=kind, items=list(items), language=language, raw_text=text)

    # yes / no: while a quote waits, or right after a price answer that offered "haan" to order
    if (state.stage is Stage.awaiting_confirm or state.offered is not None) and (answer := _yes_or_no(words)):
        return intent(answer)
    if state.stage is Stage.menu and words == [MENU_REORDER]:
        return intent(IntentType.reorder)
    items = [item for segment in _segments(clean) if (item := _item(_TOKEN.findall(segment)))]
    if items:
        return intent(IntentType.order, items)
    if REORDER.search(clean):
        return intent(IntentType.reorder)
    if any(w in KHATA_WORDS for w in words):
        return intent(IntentType.khata_query)
    if NEGOTIATE.search(clean):
        return intent(IntentType.negotiate)
    if any(w in PRICE_WORDS for w in words):
        query = " ".join(w for w in words if w not in FILLER | PRICE_WORDS | QUESTION_WORDS)
        return intent(IntentType.price_query, [IntentItem(query=query)] if len(query) >= 2 else [])
    if GREETING.search(clean):
        return intent(IntentType.greeting)
    return intent(IntentType.other)


def ascii_digits(text: str) -> str:
    """Urdu and Arabic digits written as 0-9."""
    return text.translate(_DIGITS)


def bare_number(text: str) -> Optional[int]:
    """A reply that is only a whole number ("2", "#2", "۲"), else None."""
    match = re.fullmatch(r"\s*#?\s*(\d{1,4})\s*[.)]?\s*", text.translate(_DIGITS))
    return int(match.group(1)) if match else None


def detect_language(text: str, words: list[str]) -> Language:
    """Urdu script is `ur` (`mixed` with Roman Urdu words too). Latin text with any
    Roman Urdu word is `roman_ur`, however much English it mixes in (decided
    30 Nov 2026); otherwise `en`."""
    roman = any(w in ROMAN_URDU for w in words)
    if URDU_SCRIPT.search(text):
        return Language.mixed if roman else Language.ur
    return Language.roman_ur if roman else Language.en


def _yes_or_no(words: list[str]) -> Optional[IntentType]:
    core = [w for w in words if w not in GLUE]
    if core and all(w in YES for w in core):
        return IntentType.confirm
    if core and all(w in NO for w in core):
        return IntentType.cancel
    return None


def _segments(clean: str):
    """One segment per order line. Punctuation always separates; "aur", "and" and
    "&" only when what follows has its own quantity, so "2 carton head & shoulders"
    stays one line while "do peti coke aur adha carton lux" becomes two."""
    for part in _PUNCTUATION.split(clean):
        pieces = _JOIN.split(part)
        segment = pieces[0]
        for piece in pieces[1:]:
            if _item(_TOKEN.findall(piece)):
                yield segment
                segment = piece
            else:
                segment += " " + piece
        yield segment


def _item(tokens: list[str]) -> Optional[IntentItem]:
    """One order line from one segment, or None when it has no clear quantity."""
    qty, unit = None, None
    for i, token in enumerate(tokens):  # "2 carton", "do peti", "2carton", anywhere in the segment
        number, suffix = _split_number(token)
        if number is not None and suffix in UNIT_WORDS:
            qty, unit = number, UNIT_WORDS[suffix]
            del tokens[i]
            break
        is_number = (number is not None and suffix in ("", "x")) or token in NUMBER_WORDS
        if is_number and i + 1 < len(tokens) and tokens[i + 1] in UNIT_WORDS:
            qty, unit = number if number is not None else Decimal(NUMBER_WORDS[token]), UNIT_WORDS[tokens[i + 1]]
            del tokens[i:i + 2]
            break
    tokens = [t for t in tokens if t not in FILLER | PRICE_WORDS | QUESTION_WORDS | ONLY_BEFORE_A_UNIT]
    if qty is None and tokens and (leading := _plain_number(tokens[0])) is not None:   # "3 surf"
        qty, tokens = leading, tokens[1:]
    elif qty is None and len(tokens) >= 3 and tokens[-2] == "x" and (trailing := _plain_number(tokens[-1])):
        qty, tokens = trailing, tokens[:-2]                                          # "surf x 3"
    query = " ".join(tokens)
    if qty is None or qty <= 0 or len(query) < 2:
        return None
    return IntentItem(query=query, qty=qty, unit=unit)


def _split_number(token: str) -> tuple[Optional[Decimal], str]:
    match = _NUMBER.fullmatch(token)
    return (Decimal(match.group(1)), match.group(2)) if match else (None, "")


def _plain_number(token: str) -> Optional[Decimal]:
    number, suffix = _split_number(token)
    if number is not None:
        return number if suffix in ("", "x") else None   # "2" or "2x", but not "1kg"
    if token in NUMBER_WORDS and token not in ONLY_BEFORE_A_UNIT:
        return Decimal(NUMBER_WORDS[token])
    return None
