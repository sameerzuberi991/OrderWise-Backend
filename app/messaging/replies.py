"""The text of the agent's own messages (Unaiza). SERVICE layer, pure.

Every reply is written in the language the retailer used: English, Urdu script,
or Roman Urdu (also used for `mixed`). Product names stay as the distributor
stores them. All wording a retailer reads lives here, so it can be changed in one place.
"""
from decimal import Decimal
from typing import Optional

from app.contracts import Decision, IntentType, Language
from app.messaging.types import Ask, PlacedOrder, PriceFact, ReplyFacts

# To an app login that is not linked to one of this distributor's shops: always English.
NOT_REGISTERED = "Sorry, this account is not linked to a shop with this distributor."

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
NOT_STOCKED = {   # a product we don't sell at all (best match below NOT_STOCKED_BELOW; decided 4 Dec 2026)
    Language.en: "Sorry, we don't have {items} in stock.",
    Language.roman_ur: "Maaf kijiye, {items} hamare paas stock mein nahi hai.",
    Language.ur: "معذرت، {items} ہمارے پاس اسٹاک میں نہیں ہے۔",
}


def not_stocked_text(queries: list[str], language: Language) -> str:
    return NOT_STOCKED[reply_language(language)].format(items=", ".join(f'"{q}"' for q in queries))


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


# ---------------------------------------------------------------- the priced quote (render_reply)
QUOTE_HEAD = {Language.en: "Your order:", Language.roman_ur: "Aap ka order:", Language.ur: "آپ کا آرڈر:"}
PIECES = {Language.en: "pcs", Language.roman_ur: "piece", Language.ur: "پیس"}
OFFER = {Language.en: "Offer", Language.roman_ur: "Offer", Language.ur: "آفر"}
TOTAL = {Language.en: "Total", Language.roman_ur: "Total", Language.ur: "کل"}
CONFIRM_PROMPT = {
    Language.en: "Reply *yes* to confirm, or *no* to cancel.",
    Language.roman_ur: "Confirm karne ke liye *haan* likhein, cancel ke liye *nahi*.",
    Language.ur: "تصدیق کے لیے *ہاں* لکھیں، منسوخ کرنے کے لیے *نہیں*۔",
}
# The stand-in engine marks its explanations; they are not shown to retailers.
FAKE_MARK = "[fake]"

# ---------------------------------------------------------------- after "haan" / "nahi"
PLACED = {
    Language.en: "✅ Order #{order_id} confirmed. Total: *{total}*.",
    Language.roman_ur: "✅ Order #{order_id} confirm ho gaya. Total: *{total}*.",
    Language.ur: "✅ آرڈر #{order_id} کنفرم ہو گیا۔ کل: *{total}*۔",
}
CHANGES = {Language.en: "Changes from the quote:", Language.roman_ur: "Quote se tabdeeliyan:",
           Language.ur: "قیمت نامے سے تبدیلیاں:"}
FEWER = {
    Language.en: "{name}: {qty} pcs instead of {quoted} (that is all in stock)",
    Language.roman_ur: "{name}: {quoted} ki jagah {qty} piece (stock mein itna hi hai)",
    Language.ur: "{name}: {quoted} کی جگہ {qty} پیس (اسٹاک میں اتنا ہی ہے)",
}
PRICE_CHANGED = {
    Language.en: "{name}: charged {price} a piece (quoted {quoted})",
    Language.roman_ur: "{name}: rate {price} fi piece laga ({quoted} bataya tha)",
    Language.ur: "{name}: ریٹ {price} فی پیس لگا ({quoted} بتایا تھا)",
}
LEFT_OUT = {Language.en: "{name}: not added ({reason})", Language.roman_ur: "{name}: nahi lagaya ({reason})",
            Language.ur: "{name}: شامل نہیں کیا ({reason})"}
REASONS = {
    "out of stock": {Language.en: "out of stock", Language.roman_ur: "stock khatam", Language.ur: "اسٹاک ختم"},
    "no longer sold": {Language.en: "no longer sold", Language.roman_ur: "ab nahi milta",
                       Language.ur: "اب دستیاب نہیں"},
}
NOT_PLACED = {Language.en: "Sorry, the order could not be placed:",
              Language.roman_ur: "Maaf kijiye, order nahi ban saka:", Language.ur: "معذرت، آرڈر نہیں بن سکا:"}
CANCELLED = {Language.en: "OK, the order is cancelled.", Language.roman_ur: "Theek hai, order cancel kar diya.",
             Language.ur: "ٹھیک ہے، آرڈر منسوخ کر دیا۔"}
HOW_TO_ORDER = {
    Language.en: "To order, type the items, for example: *2 carton surf excel*.",
    Language.roman_ur: "Order ke liye items likhein, jaise: *2 carton surf excel*.",
    Language.ur: "آرڈر کے لیے آئٹم لکھیں، جیسے: *2 carton surf excel*۔",
}
NOTHING_TO_CONFIRM = {Language.en: "There is no order waiting to be confirmed.",
                      Language.roman_ur: "Abhi koi order confirm ke liye nahi hai.",
                      Language.ur: "ابھی کوئی آرڈر تصدیق کے لیے نہیں ہے۔"}
NOTHING_PRICED = {Language.en: "Sorry, none of these items can be ordered right now.",
                  Language.roman_ur: "Maaf kijiye, in mein se koi item abhi order nahi ho sakta.",
                  Language.ur: "معذرت، ان میں سے کوئی آئٹم ابھی آرڈر نہیں ہو سکتا۔"}
NO_LAST_ORDER = {Language.en: "You have no previous order yet.", Language.roman_ur: "Aap ka koi pichla order nahi hai.",
                 Language.ur: "آپ کا کوئی پچھلا آرڈر نہیں ہے۔"}
# Under a price answer: "haan" next orders what was priced (asking how many when no amount was given).
ORDER_NUDGE = {Language.en: "Reply *haan* to order it.", Language.roman_ur: "Order karna ho to *haan* likhein.",
               Language.ur: "آرڈر کرنا ہو تو *ہاں* لکھیں۔"}
# "nahi" with nothing waiting (often an answer to the distributor writing in the chat).
NOTED = {Language.en: "OK. Message me whenever you need something.",
         Language.roman_ur: "Theek hai. Kuch aur chahiye ho to bata dein.",
         Language.ur: "ٹھیک ہے۔ کچھ اور چاہیے ہو تو بتا دیں۔"}

# ---- the assistant chat (each login's own notes and reminders)
REMINDER_SET = {Language.en: "OK, I'll remind you {when}: {what}",
                Language.roman_ur: "Theek hai, aapko {when} yaad dila diya jayega: {what}",
                Language.ur: "ٹھیک ہے، آپ کو {when} یاد دلا دیا جائے گا: {what}"}
REMINDER_NO_TIME = {
    Language.en: "When should I remind you? Write the time too, for example: *remind me tomorrow at 10 to call Al-Noor*.",
    Language.roman_ur: "Kab yaad dilana hai? Waqt bhi likhein, jaise: *kal 10 baje yaad dilana Al-Noor ko call karna*.",
    Language.ur: "کب یاد دلانا ہے؟ وقت بھی لکھیں، جیسے: *کل 10 بجے یاد دلانا النور کو کال کرنی ہے*۔"}
REMINDER_DUE = {Language.en: "⏰ *Reminder:* {what}", Language.roman_ur: "⏰ *Yaad dihani:* {what}",
                Language.ur: "⏰ *یاد دہانی:* {what}"}
REMINDERS_HEAD = {Language.en: "Your reminders:", Language.roman_ur: "Aapke reminders:",
                  Language.ur: "آپ کی یاد دہانیاں:"}
NO_REMINDERS = {Language.en: "You have no reminders coming up. To set one, write for example: "
                             "*remind me at 5pm to collect payment*.",
                Language.roman_ur: "Abhi koi reminder nahi hai. Naya lagane ke liye likhein, jaise: "
                                   "*shaam 5 baje yaad dilana payment leni hai*.",
                Language.ur: "ابھی کوئی یاد دہانی نہیں ہے۔ نئی کے لیے لکھیں، جیسے: *شام 5 بجے یاد دلانا پیمنٹ لینی ہے*۔"}
FROM_NOTES = {Language.en: "From your notes:", Language.roman_ur: "Aapke notes mein yeh mila:",
              Language.ur: "آپ کے نوٹس میں یہ ملا:"}
NOT_IN_NOTES = {Language.en: "I couldn't find that in your notes.",
                Language.roman_ur: "Yeh aapke notes mein nahi mila.",
                Language.ur: "یہ آپ کے نوٹس میں نہیں ملا۔"}
TODAY = {Language.en: "today at {time}", Language.roman_ur: "aaj {time}", Language.ur: "آج {time}"}
TOMORROW = {Language.en: "tomorrow at {time}", Language.roman_ur: "kal {time}", Language.ur: "کل {time}"}
ON_DAY = {Language.en: "on {day} at {time}", Language.roman_ur: "{day} ko {time}", Language.ur: "{day} کو {time}"}

# ---------------------------------------------------------------- fixed replies when Groq can't write one
MENU = {   # *1* is read as "repeat my last order" on the next message (Stage.menu)
    Language.en: "To order, type the items, for example: *2 carton surf excel*. "
                 "Reply *1* to repeat your last order, or *khata* for your balance.",
    Language.roman_ur: "Order ke liye items likhein, jaise: *2 carton surf excel*. "
                       "Pichla order dobara chahiye to *1* likhein, khata dekhne ke liye *khata*.",
    Language.ur: "آرڈر کے لیے آئٹم لکھیں، جیسے: *2 carton surf excel*۔ "
                 "پچھلا آرڈر دوبارہ چاہیے تو *1* لکھیں، کھاتہ دیکھنے کے لیے *khata*۔",
}
GREETING = {Language.en: "Hello {shop}!", Language.roman_ur: "Assalam o alaikum {shop}!",
            Language.ur: "السلام علیکم {shop}!"}
DIDNT_UNDERSTAND = {Language.en: "Sorry, I didn't understand.", Language.roman_ur: "Maaf kijiye, samajh nahi aaya.",
                    Language.ur: "معذرت، سمجھ نہیں آیا۔"}
KHATA_DUE = {Language.en: "{shop}, your khata balance is *{amount}* (amount due).",
             Language.roman_ur: "{shop}, aap ka khata baqaya *{amount}* hai.",
             Language.ur: "{shop}، آپ کا کھاتہ بقایا *{amount}* ہے۔"}
KHATA_CLEAR = {Language.en: "{shop}, your khata is clear: nothing is due.",
               Language.roman_ur: "{shop}, aap ka khata clear hai, koi baqaya nahi.",
               Language.ur: "{shop}، آپ کا کھاتہ صاف ہے، کوئی بقایا نہیں۔"}
KHATA_ADVANCE = {Language.en: "{shop}, nothing is due: you have *{amount}* in advance.",
                 Language.roman_ur: "{shop}, koi baqaya nahi, aap ka *{amount}* advance jama hai.",
                 Language.ur: "{shop}، کوئی بقایا نہیں، آپ کا *{amount}* ایڈوانس جمع ہے۔"}
KHATA_UNKNOWN = {Language.en: "Sorry, your khata can't be shown right now.",
                 Language.roman_ur: "Maaf kijiye, khata abhi nahi dikh raha.",
                 Language.ur: "معذرت، کھاتہ ابھی نہیں دکھ رہا۔"}
PRICES_HEAD = {Language.en: "Today's rates:", Language.roman_ur: "Aaj ke rate:", Language.ur: "آج کے ریٹ:"}
PRICE_LINE = {Language.en: "{product}: {piece} a piece", Language.roman_ur: "{product}: {piece} fi piece",
              Language.ur: "{product}: {piece} فی پیس"}
CARTON_PART = {Language.en: ", {carton} for a carton of {size}", Language.roman_ur: ", {size} piece ka carton {carton}",
               Language.ur: "، {size} پیس کا کارٹن {carton}"}
AMOUNT_PART = {Language.en: " ({pieces} pcs: {total})", Language.roman_ur: " ({pieces} piece: {total})",
               Language.ur: " ({pieces} پیس: {total})"}
WHICH_PRICE = {Language.en: "Which product's rate do you need? Type its name, for example: *surf excel rate*",
               Language.roman_ur: "Kis cheez ka rate chahiye? Naam likhein, jaise: *surf excel ka rate*",
               Language.ur: "کس چیز کا ریٹ چاہیے؟ نام لکھیں، جیسے: *surf excel ka rate*"}
NO_HAGGLING = {Language.en: "Sorry, rates can't be lowered over chat yet.",
               Language.roman_ur: "Maaf kijiye, abhi chat par rate kam nahi ho sakta.",
               Language.ur: "معذرت، ابھی چیٹ پر ریٹ کم نہیں ہو سکتا۔"}


def reply_language(language: Optional[Language]) -> Language:
    """The language to answer in: the retailer's own, with `mixed` answered in
    Roman Urdu and English until a language is known."""
    if language is None:
        return Language.en
    return Language.roman_ur if language is Language.mixed else language


def money(value: Decimal) -> str:
    value = Decimal(value)
    return f"Rs {value:,.0f}" if value == value.to_integral_value() else f"Rs {value:,.2f}"


def _count(value: Decimal) -> str:
    value = Decimal(value)
    return f"{value:,.0f}" if value == value.to_integral_value() else f"{value.normalize():f}"


def render_reply(decision: Decision, language: Language) -> str:
    """The priced quote: each line with its list price (struck through when an offer
    lowers it), the offers, the total, the engine's explanation and the confirm prompt.
    Every number comes from the Decision, so it never shows a price the engine didn't set."""
    lang = reply_language(language)
    lines = [QUOTE_HEAD[lang]]
    for n, item in enumerate(decision.items, start=1):
        price = money(item.net_unit_price)
        if item.net_unit_price < item.unit_price:
            price = f"~{money(item.unit_price)}~ {price}"
        lines.append(f"{n}. {item.name}: {_count(item.qty)} {PIECES[lang]} × {price} = {money(item.line_total)}")
    lines += [f"{OFFER[lang]}: {offer.name} (-{money(offer.discount_amount)})" for offer in decision.applied_offers]
    lines.append(f"{TOTAL[lang]}: *{money(decision.price)}*")
    text = "\n".join(lines)
    explanation = (decision.explanation or "").strip()
    if explanation and not explanation.startswith(FAKE_MARK):
        text += "\n\n" + explanation
    return f"{text}\n\n{CONFIRM_PROMPT[lang]}"


def receipt_text(placed: PlacedOrder, language: Language) -> str:
    """After "haan": the order number and total, and every way the order differs from
    the quote (fewer pieces in stock, a line left out, a different price)."""
    lang = reply_language(language)
    changes = []
    for line in placed.lines:
        if line.qty == 0:
            reason = REASONS.get(line.reason or "", {}).get(lang, line.reason or "")
            changes.append(LEFT_OUT[lang].format(name=line.name, reason=reason))
            continue
        if line.qty < line.quoted_qty:
            changes.append(FEWER[lang].format(name=line.name, qty=line.qty, quoted=line.quoted_qty))
        if line.price is not None and line.price != line.quoted_price:
            changes.append(PRICE_CHANGED[lang].format(name=line.name, price=money(line.price),
                                                      quoted=money(line.quoted_price)))
    if placed.order_id is None:
        return "\n".join([NOT_PLACED[lang], *(f"• {c}" for c in changes)])
    head = PLACED[lang].format(order_id=placed.order_id, total=money(placed.total))
    return "\n".join([head, CHANGES[lang], *(f"• {c}" for c in changes)]) if changes else head


def fallback_reply(kind: IntentType, facts: ReplyFacts, language: Language) -> str:
    """The fixed reply to a greeting, khata or price question, haggling or a message
    not understood, built only from `facts`. Used whenever Groq's reply can't be used."""
    lang = reply_language(language)
    if kind is IntentType.khata_query:
        balance = facts.khata_balance
        if balance is None:
            return KHATA_UNKNOWN[lang]
        if balance > 0:
            return KHATA_DUE[lang].format(shop=facts.shop, amount=money(balance))
        if balance < 0:
            return KHATA_ADVANCE[lang].format(shop=facts.shop, amount=money(-balance))
        return KHATA_CLEAR[lang].format(shop=facts.shop)
    if kind in (IntentType.price_query, IntentType.negotiate):
        lines = [price_line(price, lang) for price in facts.prices]
        if kind is IntentType.negotiate:
            return "\n".join([NO_HAGGLING[lang], *lines])
        return "\n".join([PRICES_HEAD[lang], *lines]) if lines else WHICH_PRICE[lang]
    opening = GREETING[lang].format(shop=facts.shop) if kind is IntentType.greeting else DIDNT_UNDERSTAND[lang]
    return f"{opening} {MENU[lang]}"


def price_line(price: PriceFact, language: Language) -> str:
    lang = reply_language(language)
    text = PRICE_LINE[lang].format(product=price.product, piece=money(price.per_piece))
    if price.per_carton is not None and price.pack_size:
        text += CARTON_PART[lang].format(carton=money(price.per_carton), size=price.pack_size)
    if price.pieces and price.total is not None:
        text += AMOUNT_PART[lang].format(pieces=price.pieces, total=money(price.total))
    return text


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
