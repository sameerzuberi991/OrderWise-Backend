"""The text of the agent's own messages (Unaiza). SERVICE layer, pure.

Every reply is written in the language the retailer used: English, Urdu script,
or Roman Urdu (also used for `mixed`). Product names stay as the distributor
stores them. All wording a retailer reads lives here, so it can be changed in one place.
"""
from typing import Optional

from app.contracts import Language
from app.whatsapp.types import Ask

# To a number that is not one of this distributor's retailers: always English (decided 30 Nov 2026).
NOT_REGISTERED = "Sorry, this number is not registered with this distributor."

# To a message we can't read: ask them to type it (decided 30 Nov 2026).
FOLLOW_UP_VOICE = {
    Language.en: "Sorry, we can't listen to voice notes yet. What would you like to order? "
                 "Please type it, for example: 2 carton surf excel",
    Language.roman_ur: "Maaf kijiye, hum abhi voice note nahi sun sakte. Aap ko kya chahiye? "
                       "Likh kar bhej dein, jaise: 2 carton surf excel",
    Language.ur: "معذرت، ہم ابھی وائس نوٹ نہیں سن سکتے۔ آپ کو کیا چاہیے؟ لکھ کر بھیج دیں، جیسے: 2 carton surf excel",
}
FOLLOW_UP_OTHER = {
    Language.en: "Thanks! We can only read typed messages for now. What would you like to order? "
                 "Please type it, for example: 2 carton surf excel",
    Language.roman_ur: "Shukriya! Hum abhi sirf likha hua message parh sakte hain. Aap ko kya chahiye? "
                       "Likh kar bhej dein, jaise: 2 carton surf excel",
    Language.ur: "شکریہ! ہم ابھی صرف لکھا ہوا پیغام پڑھ سکتے ہیں۔ آپ کو کیا چاہیے؟ "
                 "لکھ کر بھیج دیں، جیسے: 2 carton surf excel",
}

UNIT_NAMES = {
    Language.en: {"carton": "carton", "peti": "peti"},
    Language.roman_ur: {"carton": "carton", "peti": "peti"},
    Language.ur: {"carton": "کارٹن", "peti": "پیٹی"},
}

ASK_WHICH = {
    Language.en: '"{query}": which one do you mean?\n{options}\nReply with the number, or type the name again.',
    Language.roman_ur: '"{query}": kaun sa chahiye?\n{options}\nNumber likh dein, ya naam dobara likhein.',
    Language.ur: '"{query}": کون سا چاہیے؟\n{options}\nنمبر لکھ دیں، یا نام دوبارہ لکھیں۔',
}
ASK_NOT_FOUND = {
    Language.en: 'Sorry, we couldn\'t find "{query}". Please type the product name again.',
    Language.roman_ur: 'Maaf kijiye, "{query}" nahi mila. Product ka naam dobara likhein.',
    Language.ur: 'معذرت، "{query}" نہیں ملا۔ پروڈکٹ کا نام دوبارہ لکھیں۔',
}
ASK_PACK_SIZE = {
    Language.en: "How many pieces are in one {unit} of {product}? Reply with the number.",
    Language.roman_ur: "{product} ke ek {unit} mein kitne piece hain? Sirf number likh dein.",
    Language.ur: "{product} کے ایک {unit} میں کتنے پیس ہیں؟ صرف نمبر لکھ دیں۔",
}
ASK_CARTONS_KNOWN_SIZE = {
    Language.en: "{product}: one {unit} has {pack_size} pieces. How many {unit}s do you want? Reply with the number.",
    Language.roman_ur: "{product}: ek {unit} mein {pack_size} piece hain. Kitne {unit} chahiye? Sirf number likh dein.",
    Language.ur: "{product}: ایک {unit} میں {pack_size} پیس ہیں۔ کتنے {unit} چاہئیں؟ صرف نمبر لکھ دیں۔",
}
ASK_CARTONS = {   # carton size unknown: it is asked next
    Language.en: "How many {unit}s of {product} do you want? Reply with the number.",
    Language.roman_ur: "{product} ke kitne {unit} chahiye? Sirf number likh dein.",
    Language.ur: "{product} کے کتنے {unit} چاہئیں؟ صرف نمبر لکھ دیں۔",
}
ASK_PIECES = {
    Language.en: "How many pieces of {product} do you want? Reply with the number.",
    Language.roman_ur: "{product} ke kitne piece chahiye? Sirf number likh dein.",
    Language.ur: "{product} کے کتنے پیس چاہئیں؟ صرف نمبر لکھ دیں۔",
}


def reply_language(language: Language) -> Language:
    """The language to answer in: the retailer's own, with `mixed` answered in Roman Urdu."""
    return Language.roman_ur if language is Language.mixed else language


def ask_text(ask: Ask, language: Language) -> str:
    lang = reply_language(language)
    if ask.kind == "which_product":
        if not ask.options:
            return ASK_NOT_FOUND[lang].format(query=ask.query)
        options = "\n".join(f"{n}. {option.name}" for n, option in enumerate(ask.options, start=1))
        return ASK_WHICH[lang].format(query=ask.query, options=options)
    unit = UNIT_NAMES[lang].get(ask.unit, ask.unit)
    if ask.kind == "pack_size":
        return ASK_PACK_SIZE[lang].format(product=ask.product_name, unit=unit)
    if ask.kind == "cartons":
        template = ASK_CARTONS_KNOWN_SIZE if ask.pack_size else ASK_CARTONS
        return template[lang].format(product=ask.product_name, unit=unit, pack_size=ask.pack_size)
    return ASK_PIECES[lang].format(product=ask.product_name)


def follow_up_text(kind: str, language: Optional[Language]) -> str:
    """The reply to a voice note, photo, sticker or other message we can't read: ask
    them to type it, in the conversation's language (English until one is known)."""
    lang = reply_language(language) if language else Language.en
    return (FOLLOW_UP_VOICE if kind == "audio" else FOLLOW_UP_OTHER)[lang]
