# NLU evaluation: how well the chat agent understands shopkeepers

Measured on 1 Dec 2026, before the channel moved from WhatsApp to the app's chat. Understanding doesn't depend on the channel, and the prompts are unchanged (`intent-v3`), so the results still hold.

For the supervisor and the team. It covers what the test set contains, how it is
scored, the results so far, and a proposed accuracy target to agree on.

## The test set

`scripts/nlu_testset.jsonl`: **164 labelled messages**, written to match how
kiryana shopkeepers type, using the 24 seeded products.

| Language | Messages | What it looks like |
|---|---|---|
| English | 37 | `Send 3 cartons of Dalda oil and 2 cartons of Olpers milk` |
| Roman Urdu (incl. English mixed in) | 66 | `teen carton dalda aur do carton milkpak bhejna` |
| Urdu script | 44 | `آدھا کارٹن لپٹن چائے بھیج دیں` |
| Mixed: Urdu script with Roman Urdu | 15 | `olpers 3 peti اور lipton ایک کارٹن bhejna` |
| A bare number after the menu | 2 | `1`, `۱` |

Every intent type is covered: order (74), reorder (14), price question (12), haggling
(11), khata (11), greeting (11), confirm (11), cancel (8), other (12). Units covered:
carton, peti, dozen, piece, half (*adha*), one and a half (*dedh*), number words, and Urdu
digits. There are also cases where the right answer is "not a confirm" (`haan` with
nothing waiting), and an order with no amount (the agent then asks how many).

Each message is labelled with its intent type, its language (by the rule agreed on
30 Nov: Latin letters with any Urdu are Roman Urdu; *mixed* is Urdu script together
with Roman Urdu), and for each product named, its SKU, quantity and unit as written.
`tests/whatsapp/test_nlu_testset.py` checks every label on every test run.

## How it is scored

```bash
python -m scripts.nlu_eval            # as in production: the model, then the rules if it fails
python -m scripts.nlu_eval --rules    # the rules fallback alone (no API calls)
python -m scripts.nlu_eval --out results.json --pace 12   # pace: stay under the free Groq rate limit
```

Each message goes through the agent's own `understand()`, and each product it names is
matched with the real embedding model against a copy of the seed data. Three scores per
message:

- **Intent**: the type is right.
- **Language**: en / roman_ur / ur / mixed is right.
- **Items**: for messages that name products, every line has the right product,
  quantity and unit, nothing is missing and nothing is extra. This is strict: one wrong
  unit fails the whole message.

## Results

| | Rules fallback only | Groq `openai/gpt-oss-20b`, prompt `intent-v3` (production) |
|---|---|---|
| Intent, all | **80.5%** (132/164) | **97.6%** (160/164) |
| Intent: English / Roman Urdu / Urdu / mixed | 70.3% / 87.9% / 75.0% / 86.7% | 97.3% / 97.0% / 97.7% / 100% |
| Language | **96.9%** (157/162) | **93.2%** (151/162) |
| Language: English / Roman Urdu / Urdu / mixed | 100% / 93.9% / 100% / 93.3% | 86.5% / 100% / 100% / 60.0% |
| Items (whole message right) | **78.7%** (70/89) | **94.4%** (84/89) |
| Items: English / Roman Urdu / Urdu / mixed | 73.7% / 88.9% / 61.5% / 100% | 84.2% / 100% / 92.3% / 100% |
| Order lines right | 91 of 110 (9 extra) | 105 of 110 (6 extra) |
| Products matched without asking back | 72 of 98 | 106 of 110 |

Run on 1 Dec 2026, products matched with the real embedding model. In the Groq run,
one message (`itna mehnga? kuch kam kar do`) was answered by the rules after Groq kept
rate-limiting, and the rules got it right. Timings from this run are not a latency
measure, because they include waiting out the free tier's rate limit.

### Where Groq misses (20 of 164 messages)

- **Mixed script (6 of 15).** Urdu script written together with Roman Urdu is labelled
  `ur` or `roman_ur` instead of `mixed`, so the reply comes back in Urdu script instead
  of Roman Urdu. The rules get 14 of these 15 right, so the likely fix is to decide
  `mixed` by rule and keep the model's label otherwise. This is the only measure below
  the proposed target.
- **Short English messages as Roman Urdu (5 of 37):** `1 carton ketchup please`,
  `cancel`, `yes`. The reply then comes in Roman Urdu.
- **A size read as an amount (3):** in `Sufi oil 5 litre` and
  `What is the price of Surf Excel 1kg?`, the 5 and the 1 became quantities. The
  prompt already says sizes stay in the product name; it needs a clearer example.
- **Haggling read as a price question (2):** `last price batao`, `آخری قیمت بتائیں`.
- **Others (4):** `har hafte wala saman bhej do` (the usual order) read as a new order;
  `Is Rafhan corn flour available?` read as a price question; one product match
  (سوپر بسکٹ, Sooper biscuits) taken as the wrong biscuit.

None of these places a wrong order on its own: every order is shown as a priced quote
and needs "haan" first.

### Where the rules miss

The rules are what answers when the model is down, slow or rate-limited. They are
the floor, not the target. Where they miss:

- Urdu-script product names that have no Urdu alias, e.g. چاٹ مصالحہ matched to
  Biryani Masala. The model writes these in English letters before matching, which
  is why it was given that job (prompt v3).
- Phrasings outside the word lists (`Send me what I ordered last week again`,
  `How much do I owe you?`).
- `no, cancel it` while a quote waits: "it" isn't on the list of words to ignore.

## Proposed target (to agree with the supervisor)

| Measure | Proposed target | Why |
|---|---|---|
| Intent | ≥ 90% overall, ≥ 85% in each language | A wrong intent costs one extra message; a wrong order is caught at "haan" |
| Items | ≥ 85% of messages fully right | Every quote is shown before "haan", and unclear products are asked back, not guessed |
| Language | ≥ 95% | A reply in the wrong script is jarring but harmless |

Against these targets, Groq meets intent (97.6%, every language ≥ 97%) and items
(94.4%) but not language (93.2%), only because of the mixed-script label above. The
rules alone get 80.5% of intents and 78.7% of orders right (weakest: Urdu-script orders,
61.5%), so a model outage degrades the agent rather than breaking it.

## Cost of a run

The team's Groq key is on the free tier, which allows only a few calls a minute. A
full run of 164 messages took about 18 minutes, and a second run the same evening
was told to wait up to eight minutes per message. Use
`--pace 12`, run it once per prompt change, and use `--only ru-` (or other id
prefixes) to test a single language while iterating.
