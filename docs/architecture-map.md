Contents

1. [System](#system)
2. [Hand-offs](#contracts)
3. [Data model](#data)
4. [Flows](#flows)
5. [Endpoints](#api)
6. [Jobs & Redis](#jobs)
7. [Node → FastAPI](#migration)
8. [Gaps to settle](#gaps)

OrderWise · FYP-I build reference

# OrderWise Architecture Map

How a retailer's chat message becomes a priced, explained order, and how reminders, the retailer dashboard and invoice reconciliation sit around it. Every hop names the function, its parameters, what it returns and which tables it touches.

Evaluation **Mon 7 Dec 2026** Mapped **29 Nov 2026** · Updated **29 Nov 2026** after the team accepted every proposed decision (see `docs/shared-decisions.md`) · Ordering flow (F1) updated **30 Nov 2026** as built; channel switched from WhatsApp to the app's own chat **1 Dec 2026** Sources: FYP-I plan (13 Nov), six team plans, `shared-decisions.md`, `schema.sql`, `contracts.py`

#### Who owns it

- UnaizaChat agent and language
- FaizanCore engine
- SameerApps, khata, reconciliation

#### Status

- BuiltIn the repo and tested
- FakeRight shape, canned data
- PlannedIn the plans; signature proposed here
- NewMissing from the plans; see [Gaps](#gaps)

#### Table access

- tablereads
- tablewrites
- keyRedis key

01

## The system on one page

One FastAPI app holds all three modules. Anything slow (LLM calls, OCR, the daily reminder run) goes to a Celery worker that imports the same code, so the chat request can answer straight away.

The app's chat (`/messages`, a WebSocket) is the only way in, and `send_message()` is the only way out. The worker runs the same module code as the API, so it calls Claude too (reminders, OCR clean-up); replies it writes reach the open chat through Redis pub/sub. The WhatsApp channel was dropped on 1 Dec 2026; the Node prototype is no longer used by the web app.

02

## What each module hands to the others

Every arrow between owners goes through a typed format in `app/contracts.py` or a named function. If one of these changes, change it the same day in `contracts.py` and in the frontend's `src/types.ts`.

The engine is the only place a price is decided. The agent shows the engine's decision and never makes up a number, and the dashboard shows the engine's offers and suggestions as they come. Both the engine and reconciliation write their reasons to the same `decision_traces` table, which the FYP-II evaluation will score.

#### Intent

UnaizaFaizanBuilt

What the language layer hands the engine. One per incoming message.

| Field | Type | Meaning |
| --- | --- | --- |
| type | IntentType | `order · reorder · price_query · negotiate · khata_query · greeting · confirm · cancel · other` (confirm/cancel added, G2) |
| items | IntentItem\[\] | Empty for greetings and khata questions |
| language | Language | `en · ur · roman_ur · mixed`. The reply uses the same one. |
| raw_text | str | Exactly what the retailer typed |
| IntentItem |  |  |
| product_id | int \| null | Set once the item is matched to a product |
| query | str \| null | The retailer's own words when it is not matched yet. Needs one of the two. |
| qty | Decimal \| null | In `unit`s, before conversion to pieces |
| unit | str \| null | `piece · dozen · peti · carton` |

Example: "Bhai 2 carton surf excel 1kg chahiye, rate kya hai?"

```
{
  "type": "order",
  "items": [
    { "product_id": 14, "query": "surf excel 1kg",
      "qty": 2, "unit": "carton" }
  ],
  "language": "roman_ur",
  "raw_text": "Bhai 2 carton surf excel 1kg chahiye, rate kya hai?"
}
```

#### RetailerContext

Built

| retailer_id | int | From `retailer_for_phone()` or the login |
| --- | --- | --- |
| phone · name · area | str | Phone is the identity: `923001234567` |
| segment | str \| null | `gold · regular`. Offers filter on it. |
| khata_balance | Money \| null | Positive means the retailer owes. Filled by `retailer_context(retailer, db)` (G6) |

#### Decision

FaizanBuilt

What `decide()` returns. It is the source for the chat reply, the dashboard offers and the reminders.

| Field | Type | Meaning |
| --- | --- | --- |
| action | DecisionAction | `assist_order · suggest_discount · send_reminder · negotiate` |
| items | DecisionItem\[\] | One per product, priced |
| price | Money | Final basket total, after offers |
| applied_offers | AppliedOffer\[\] | Which offers won and how much each took off |
| explanation | str | One or two lines in the retailer's language |
| trace_id | str (uuid) | The `decision_traces` row behind it |
| DecisionItem · AppliedOffer |  |  |
| product_id · name | int · str |  |
| qty | Decimal | In pieces |
| unit_price | Money | List price per piece, before offers (G7) |
| net_unit_price · line_total | Money | After offers, never below the floor; line_total = qty × net (G7) |
| offer_id · name · discount_amount | int · str · Money | Rupees taken off by this offer |

Example: the same message, after the engine

```
{
  "action": "suggest_discount",
  "items": [
    { "product_id": 14, "name": "Surf Excel 1kg", "qty": 24,
      "unit_price": 640.0, "line_total": 15360.0 }
  ],
  "price": 14745.6,
  "applied_offers": [
    { "offer_id": 7, "name": "4% off Surf Excel, 2+ cartons",
      "discount_amount": 614.4 }
  ],
  "explanation": "Aap ne 2 carton liye, is liye 4% discount laga: Rs 614 ki bachat.",
  "trace_id": "9b2e41c7-5d0a-4f3e-9a61-2f8c0d7e1b55"
}
```

2 cartons × 12 packs = 24 pieces. The discounted unit price is Rs 614.40, above the floor of Rs 544 (85% of list).

#### DecisionTrace

FaizanSameerBuilt

One row per decision, from the engine and from reconciliation. `record_trace(db, trace) → UUID`.

| Field | Type | Meaning |
| --- | --- | --- |
| kind | engine \| reconciliation | Which module decided |
| action | str | A DecisionAction, or a reconciliation result name |
| retailer_id | int \| null |  |
| inputs | jsonb | Everything the decision was based on, as a snapshot |
| rules_fired | jsonb list | Rule ids in the order they ran |
| outcome | jsonb | Action, price, the offers chosen |
| explanation | str | The text the retailer saw |
| model · prompt_version | str \| null | A null model means the fixed template wrote it |
| latency_ms | int \| null | The whole `decide()` call |

Example: the trace behind that decision

```
{
  "kind": "engine",
  "action": "suggest_discount",
  "retailer_id": 3,
  "inputs": {
    "intent": { "type": "order", "items": [{ "product_id": 14, "qty": 24 }] },
    "segment": "regular", "khata_balance": 18200.0,
    "prices": { "14": { "list": 640.0, "floor": 544.0 } },
    "offers_considered": [7, 9]
  },
  "rules_fired": ["list_price:14", "offer_match:7", "offer_skip:9:min_qty",
                  "offer_pick:7:best_single", "floor_ok:14"],
  "outcome": { "action": "suggest_discount", "price": 14745.6, "offers": [7] },
  "model": "claude-haiku-5-5",
  "prompt_version": "explain-v1",
  "latency_ms": 840
}
```

#### send_message

UnaizaBuilt

`send_message(user_id: int, text: str, db: Session | None = None) → SendResult`. The message goes into that login's in-app chat: a `messages` row, published on `chat:{user_id}` so any open app shows it at once. For messages we start, use `outreach.send_proactive(db, retailer, text, decision=None) → SendResult | None` (None when the shop has no app login). Changed 1 Dec from `send_message(phone, text | template)`: in-app there is no 24-hour window and no template.

| SendResult | ok · provider · message_id · error | `provider` is `app`; `message_id` is the `messages.id`. A failed store returns `ok=false`; it never raises |
| --- | --- | --- |

#### New internal types

Planned

Types the flows below use. They live inside one module, so the owner can change them freely.

| InboundMessage | message_id · user_id · text · ts | One chat message from the app; message_id is the app's own id, so a retry is processed once |
| --- | --- | --- |
| ConversationState | stage · language · pending_decision · last_inbound_at | Kept in Redis |
| ProductMatch | product_id · name · score | pgvector result, score from 0 to 1 |
| EngineFacts | products · offers · history | Everything `decide()` reads, loaded once. F |
| ReorderPrediction | product_id · usual_qty · median_gap_days · last_ordered_on · next_due_on · remind_on | One per product the retailer buys regularly |
| InvoiceDraft | invoice_number · invoice_date · total · lines\[\] | The same shape from OCR or manual entry. S |

03

## Data model

Thirteen tables and one view, all live on Supabase, including the `reminders` table and the new columns the decisions added. Row level security is on with no policies, so only the server can reach the data.

Arrows point from a foreign key to the table it references. Every line into the top bar is a `retailer_id` and every line into the bottom bar is a `product_id`. Box outlines show the owner; dashed boxes are a view or a new table. Short links: reminders → decision_traces, khata_entries → orders, and reconciliation_results → invoices, invoice_lines and orders.

#### retailers

Shared

**Writes:** seed, Sameer's admin · **Reads:** everyone

| id | bigint PK |  |
| --- | --- | --- |
| name · area | text |  |
| phone | text unique | Digits with the country code. The login; in the chat the identity is the login (`users.id`). |
| segment | text | `gold · regular`. Offers target it. |
| whatsapp_opt_in_at | timestamptz | Was the WhatsApp opt-in (G9). Proposed 1 Dec: rename to `push_opt_in_at` to gate push notifications; not wired until the team confirms |

#### products

Shared

**Writes:** Sameer (inventory) · **Reads:** engine, NLU matching, reconciliation

| id · name · sku | bigint · text · text unique |  |
| --- | --- | --- |
| unit_price | numeric(10,2) | List price per piece, PKR |
| price_floor | numeric(10,2) | Never sell below this. Check: ≤ unit_price. Seeded at 85%. |
| category | text | Offers can target a whole category |
| stock_level · active | int · bool | The engine skips inactive or empty products |
| expiry_date · expiry_flag | date · bool | Inventory badges |
| pack_size | int | Pieces per carton or peti; null = not sold by the carton. Built (G3) |

#### orders

Sameer

**Writes:** `place_order()`, `fulfil_order()` · **Reads:** engine history, dashboard, reconciliation

| id · retailer_id | bigint · FK |  |
| --- | --- | --- |
| status | text | `pending · fulfilled`. The full flow is FYP-II. |
| created_at | timestamptz | The gaps between these drive reorder prediction |
| source | text | `whatsapp · web`. Built (G8). Chat orders are still stored as `whatsapp` (open, 1 Dec) |
| trace_id | uuid FK | The decision that priced it. Built (G8) |

#### order_items

Sameer

**Writes:** `place_order()` · **Reads:** engine history, reconciliation

| id · order_id · product_id | bigint · FK · FK | Deleted with the order |
| --- | --- | --- |
| quantity | integer > 0 | Pieces, always. Units are converted before this (G3). |
| unit_price | numeric(10,2) | Price actually charged, after offers |

#### offers

Faizan

**Writes:** seed now, distributor UI in FYP-II · **Reads:** `match_offers()`

| id · name | bigint · text | The name is shown to retailers |
| --- | --- | --- |
| product_id · category | FK · text | Product, else category, else every product |
| discount_type · discount_value | percent\|flat · numeric | Flat is rupees off per piece |
| min_qty | int ≥ 1 | In pieces, per line |
| retailer_segment | text | Null means every retailer |
| starts_at · ends_at | timestamptz | A null end means no end date |
| stackable · active | bool | Only stackable offers can combine |
| min_order_value | numeric | Not for FYP-I: offers are per line only (G5) |

#### decision_traces

FaizanSameer

**Writes:** `record_trace()` · **Reads:** Trace Explorer, simulator debug panel, FYP-II evaluation

| id | uuid PK | Becomes `Decision.trace_id` |
| --- | --- | --- |
| kind · action | text | `engine · reconciliation` |
| retailer_id | FK, set null |  |
| inputs · rules_fired · outcome | jsonb | See the example in section 2 |
| explanation · model · prompt_version · latency_ms | text · int |  |

#### reminders

FaizanBuilt (table)

**Writes:** `daily_reminders()` · **Reads:** the same job (no double sends), dashboard

| id · retailer_id · product_id | bigint · FK · FK |  |
| --- | --- | --- |
| due_on · remind_on | date | Predicted stock-out date, and the day the message goes |
| status | text | `scheduled · sent · failed · ordered` |
| message_id · sent_at | text · timestamptz | From `SendResult` |
| trace_id | uuid FK |  |
| `unique (retailer_id, product_id, due_on)` |  |  |

#### product_aliases

Unaiza

**Writes:** seed, NLU work · **Reads:** `match_product()`, invoice matching

| id · product_id | bigint · FK |  |
| --- | --- | --- |
| alias | text | "sarf", "surf 1 kilo", "سرف" |
| embedding | vector(384) | intfloat/multilingual-e5-small (G10). Filled by `refresh_aliases`, and again before matching whenever any are missing |

#### users

Sameer

**Writes:** seed, admin · **Reads:** `/auth/login`, `get_current_user`

| id · phone · name | bigint · text unique · text |  |
| --- | --- | --- |
| role | text | `retailer · distributor` |
| retailer_id | FK | Required when the role is retailer |
| pin_hash · active · created_at | text · bool · timestamptz | Phone + PIN for FYP-I. OTP can replace it later. |

#### khata_entries + khata_balances

Sameer

**Writes:** `fulfil_order()`, payments · **Reads:** dashboard, `retailer_context()`

| id · retailer_id | bigint · FK |  |
| --- | --- | --- |
| entry_type | text | `debit` when an order is fulfilled, `credit` for a payment, `adjustment` |
| amount | numeric(12,2) | Positive; signed only for adjustments |
| order_id · note · created_at | FK · text · timestamptz |  |
| khata_balances | view | Debits + adjustments − credits. Never stored. |

#### invoices · invoice_lines

Sameer

**Writes:** upload, `process_invoice()`, manual entry · **Reads:** `reconcile()`

| source | text | `ocr · manual` |
| --- | --- | --- |
| status | text | `uploaded → processing → extracted → reconciled`, or `failed` |
| file_path · raw_text | text | The image, and the OCR output |
| invoice_number · invoice_date · total | text · date · numeric | As printed on the bill |
| lines: line_no · description | int · text |  |
| lines: product_id · quantity · unit_price · line_total | FK · numeric | The product is matched with pgvector |

#### reconciliation_results

Sameer

**Writes:** `reconcile()` · **Reads:** reconciliation screen

| invoice_id · invoice_line_id · order_id | FK |  |
| --- | --- | --- |
| result | text | `matched · qty_mismatch · price_mismatch · missing_in_order · missing_in_invoice · total_mismatch` |
| expected · actual | jsonb | From the order, and from the bill |
| explanation · trace_id | text · uuid FK | Saved in the engine's trace format |

04

## Flows, step by step

Six flows cover the whole FYP-I demo. Each step is one function call, with its inputs, output, the tables it touches and where it runs.

F1

### A retailer orders in the app's chat

Demo part 1

From a chat message to a priced reply, then an order once the retailer confirms. Steps 1–2 run inside the request; everything after runs on the worker. (WhatsApp until 1 Dec 2026; only steps 1–3 and 9 changed.)

Retailer types: "Bhai 2 carton surf excel 1kg chahiye, rate kya hai?"

App*→*WS /messages/ws*→*Redis queue*→*process_inbound*→*understand*→*resolve_products*→*decide*→*send_message*→*place_order

1. Unaiza`WS /messages/ws` or `POST /messages → send(body)`syncBuilt

   The socket's first frame carries the login token (never the URL, so it stays out of logs); only a retailer login gets in. `POST /messages` takes the same message with the bearer token when the socket is down.

   in

   `{"type": "send", "id": "<the app's uuid>", "text": "..."}`

   out

   `{"type": "ack", "id": ..., "message": ChatMessage}` at once; the work is queued
2. Unaiza`accept_message(db, user_id, payload) → ChatMessage`syncBuilt

   `parse_inbound(payload, user_id) → InboundMessage` checks it (an id, 1–1000 characters). A retried send is stored once and not queued again. The message is stored, echoed to the shop's other open tabs, then queued.

   redis

   SET NX seen:{user_id}:{id} · 48h, PUBLISH chat:{user_id}

   then

   `process_inbound.delay(msg.model_dump())`
3. Unaiza`process_inbound(msg: dict) → None`CeleryBuilt

   Work out whose shop it is and load the conversation so far. A login that is not linked to a shop gets a short "not linked to a shop with this distributor" reply, in English, and the flow stops. The task only hands over to `handle_inbound(db, msg)` in the service.

   calls

   `retailer_for_user(db, user_id) → Retailer | None` Built\
   `load_session(user_id) → ConversationState`

   tables

   usersretailersconv:{user_id}
4. Unaiza`understand(text: str, state: ConversationState) → Intent`LLMBuilt

   Groq (`openai/gpt-oss-20b`) with strict structured output detects the language and pulls out the items, writing each product in English letters (prompt `intent-v3`). On an error, an unusable answer or after 5 seconds it falls back to `menu_parse(text, state)`, the rules port of the old bot. Claude can be put back in front of Groq later without changing the flow.

   out

   `Intent(type=order, items=[{query:"surf excel 1kg", qty:2, unit:"carton"}], language=roman_ur)`

   note

   "haan", "theek hai" and "nahi" come back as `confirm` or `cancel` (G2), only while a quote waits. Latin-letter text with any Urdu is `roman_ur`; `mixed` is only Urdu script with Roman Urdu, and is answered in Roman Urdu.
5. Unaiza`resolve_products(db, items: list[IntentItem]) → list[IntentItem]`pgvectorBuilt

   For each item still without a product, call `match_product(db, query, k=3) → list[ProductMatch]` (intfloat/multilingual-e5-small, `vector(384)`). The best match is taken when it scores at least 0.90 and is 0.03 ahead of the next product; otherwise the agent asks back with numbered options ("Surf Excel 1kg ya 500g?") and stops. Then `normalise_units()` converts dozen, peti and carton into pieces using `products.pack_size`; an unknown carton size, or an order with no amount, is asked about in cartons. Missing alias vectors (after a re-seed or an `/inventory` change) are filled in first.

   tables

   product_aliasesproducts

   out

   `[{product_id:14, qty:24, unit:"piece"}]`
6. Sameer`retailer_context(retailer, db) → RetailerContext`syncBuilt

   Already exists without `db`. It needs the khata balance added from the view (G6).

   tables

   khata_balances
7. Faizan`decide(intent, retailer, db) → Decision`pure + LLMFake

   Prices the basket, picks offers, holds the floor, explains it and saves the trace. The steps inside are in [F2](#f2).
8. Unaiza`render_reply(decision: Decision, language: Language) → str`syncBuilt

   A fixed layout: the items, list price, discount, total, then the engine's explanation, ending with "Confirm karne ke liye *haan* likhein". The text is built from the Decision, so it never shows a price the engine didn't set. The pending decision is saved to the session. "Wohi pichla order" repeats the last order's lines through `decide()`.

   note

   Messages that are not orders (greetings, khata and price questions, haggling, anything not understood) get a short Groq reply written only from our own facts: the khata balance, or the engine's prices for the items asked about (priced by `decide()` as an order that is never kept). A guard rejects any number not in the facts, links and the wrong script, and a fixed reply goes out instead.

   redis

   conv:{user_id} · stage=awaiting_confirm · 24h
9. Unaiza`send_message(user_id, reply, db) → SendResult`Built

   Stored in `messages` and published on `chat:{user_id}`; the API process holding the shop's socket pushes it down. If the push is lost, the app re-reads the history while a reply is missing.
10. Sameer`place_order(db, retailer_id, items: list[DecisionItem], source, trace_id) → Order`syncPlanned

    The retailer replies "haan". Steps 1–4 run again, the Intent comes back as `confirm`, and the pending Decision is turned into an order exactly as priced. The reply gives the order number, and the session is cleared.

    note

    Built on the chat side (30 Nov) with today's `place_order(db, retailer_id, [(product_id, qty)], source="whatsapp", trace_id)`, once per quote (`placed:{trace_id}`). It still stores the list price and caps lines at stock, so the reply names every way the order differs from the quote until it takes `DecisionItem`s and stores `net_unit_price` (G7).

    tables

    ordersorder_itemsconv:{user_id}

F2

### Inside `decide()`

Demo part 2

Load the data once, then run pure functions that use no database and no network. That is what lets every rule be tested offline and keeps the LLM out of the decision itself.

load_facts*→*price_lines*→*match_offers*→*resolve_offers*→*apply_floor*→*choose_action*→*explain*→*record_trace

1. Faizan`load_facts(db, retailer_id, product_ids) → EngineFacts`SQLPlanned

   The only step that reads the database. It loads prices, floors, active offers and the last 120 days of orders in one go.

   tables

   productsoffersordersorder_items
2. Faizan`price_lines(items, facts) → list[PricedLine]`purePlanned

   List price × pieces. An inactive or out-of-stock product is flagged on its line, not silently dropped. Rule: `list_price:{id}`.
3. Faizan`match_offers(lines, offers, segment, now) → list[Candidate]`purePlanned

   An offer applies when it is active, `starts_at ≤ now < ends_at`, the segment is null or matches, it targets this product, its category or everything, and the line has at least `min_qty` pieces. Every offer that doesn't apply is logged with the reason: `offer_skip:{id}:{reason}`.
4. Faizan`resolve_offers(candidates) → list[AppliedOffer]`purePlanned

   Proposed rule for clashes: for each line, keep the single non-stackable offer that saves the most rupees (on a tie, the lowest offer id), then add any stackable offers on top. It is deterministic, so a test can assert the exact result.
5. Faizan`apply_floor(line, discount) → PricedLine`purePlanned

   The unit price after the discount is `max(discounted, price_floor)`. If it was clamped, the discount shrinks to match and the rule `floor_clamped:{id}` fires. The invariant to test: **no line ever ends below its floor**.
6. Faizan`choose_action(intent, lines, applied) → DecisionAction`purePlanned

   An order or reorder with an offer gives `suggest_discount`; without one, `assist_order`; a scheduled run gives `send_reminder`. `negotiate` returns the list price with a "not yet" note until FYP-II.
7. Faizan`explain(trace: DecisionTrace, language) → Explanation`LLMPlanned

   Claude gets only the trace JSON and a prompt to word it in the retailer's language. It must not add any reason that isn't in `rules_fired`. After a 3 s timeout, `template_explanation(trace, language)` writes it instead and `model` is left null.

   out

   `Explanation(text, model="claude-haiku-5-5", prompt_version="explain-v1")`
8. Faizan`record_trace(db, trace) → UUID`SQLBuilt

   The id goes into `Decision.trace_id`. This runs for every decision, the reminder runs included.

   tables

   decision_traces

Signature change needed: `decide(intent, retailer)` today has no database handle (G1). The proposal is `decide(intent, retailer, db)`, keeping the two arguments that exist so the fake's callers still work.

F3

### Daily reorder reminders

Demo part 2

Every morning the engine looks at each retailer's buying rhythm and sends a chat message a couple of days before a product is due to run out, with an offer attached when one applies.

Celery beat · every day at 04:00 UTC (09:00 PKT) · and a `POST /dev/run-reminders` button for the demo

beat*→*daily_reminders*→*predict_reorder*→*decide*→*send_proactive*→*reminders row

1. Faizan`daily_reminders() → ReminderRunSummary`CeleryPlanned

   Loops over retailers who have opted in. Each retailer is handled on its own, so one failure doesn't stop the run. Returns `{checked, sent, skipped, failed}`.

   tables

   retailers
2. Faizan`predict_reorder(history: list[OrderLine], today: date) → list[ReorderPrediction]`purePlanned

   For each product ordered at least 3 times: `median_gap` = the median number of days between orders, `next_due_on` = last order + median gap, and `remind_on` = next_due_on − 2 days. `usual_qty` = the median quantity.

   tables

   ordersorder_items

   example

   Orders on 2, 11, 20 Nov → gap 9 days → due 29 Nov → remind 27 Nov
3. Faizan`due_today(predictions, sent) → list[ReorderPrediction]`purePlanned

   Keep predictions where `remind_on ≤ today` and no reminder row exists for that due date yet.

   tables

   reminders
4. Faizan`decide(Intent(type=reorder, items=[…], raw_text="[scheduled]"), ctx, db) → Decision`pure + LLMFake

   The same engine prices the usual basket and attaches any offer, so the reminder and the discount arrive together. The action is `send_reminder`.

   example

   "Aap aam tor par har 9 din baad Surf Excel mangwate hain. Aakhri order 8 din pehle tha."
5. Unaiza`send_proactive(db, retailer, text, decision=decision) → SendResult | None`Built

   The reminder goes into the shop's chat; `None` means the shop has no app login. With `decision`, the conversation waits for "haan" on that quote. (Until 1 Dec this was an approved WhatsApp template, because of Meta's 24-hour window; in-app there is neither.) Push notifications to a closed app, gated on an opt-in, are G9's open question.

   tables

   messagesconv:{user_id}
6. Faizan`save_reminder(db, prediction, result, trace_id) → None`SQLNew

   Saves the reminder with status `sent` or `failed`. If the retailer replies "haan", the conversation picks up at F1 step 10 with the reminder's Decision as the pending one.

   tables

   reminders

F4

### Retailer dashboard on the web

Login, then four panels. Every retailer route takes the retailer id from the login token, never from the request, so a retailer can only see their own data.

/auth/login*→*current_retailer_id*→*orderskhataofferssuggestions

1. Sameer`POST /auth/login {phone, pin} → LoginResponse`syncBuilt

   The phone number is normalised, the PIN is checked against its salted PBKDF2-SHA256 hash, and a JWT is returned carrying `sub` (the user id) and `role`. A wrong phone and a wrong PIN take the same time to fail.

   tables

   users

   out

   `{access_token, token_type:"bearer", user:{id, phone, role, retailer_id, name}}`
2. Sameer`GET /me/orders?limit=20 → OrderOut[]`syncPlanned

   `OrderOut{id, status, created_at, source, total, items[{product_id, name, quantity, unit_price}]}`. The orders panel and its one-tap reorder button read this.

   tables

   ordersorder_itemsproducts
3. SameerFaizan`POST /me/orders/{id}/reorder → Decision`syncPlanned

   A one-tap reorder goes through `decide(Intent(type=reorder, items from that order))` so it gets today's prices and offers, not the old ones. The UI shows the Decision, and confirming it calls `POST /me/orders {items, trace_id}`, which runs `place_order(source="web")`.
4. Sameer`GET /me/khata?since= → KhataOut`syncPlanned

   `KhataOut{balance, entries[{entry_type, amount, order_id, note, created_at, running_balance}]}`. The running balance is worked out in the query.

   tables

   khata_entrieskhata_balances
5. Faizan`GET /me/offers → OfferView[]`syncPlanned

   Calls `offers_for_retailer(db, retailer_id) → list[OfferView{offer_id, name, product_name, discount_label, min_qty, ends_at, explanation}]`, using the same `match_offers()` filter as the engine, with no basket.

   tables

   offersproducts
6. Faizan`GET /me/reorder-suggestions → Suggestion[]`sync + LLMPlanned

   Calls `reorder_suggestions(db, retailer_id) → list[Suggestion{product_id, name, qty, next_due_on, explanation, trace_id, facts{median_gap_days, last_ordered_on}}]`. Explanations are cached per trace so a page refresh doesn't call Claude again. The frontend shows them with `<Explanation text facts traceId />`.

   tables

   ordersorder_itemsdecision_traces

F5

### Fulfilment and the khata

The balance is never stored. A fulfilled order adds a debit and a payment adds a credit; the view adds them up.

GET /orders*→*fulfil_order*→*debit entry*→*payment credit*→*khata_balances

1. Sameer`GET /orders?status=pending → OrderOut[]`syncPlanned

   Distributor only. Moved over from `routes/orders.js`.
2. Sameer`POST /orders/{id}/fulfill → fulfil_order(db, order_id) → Order`SQL, 1 transactionPlanned

   Sets the status to `fulfilled` and calls `add_khata_entry(db, retailer_id, "debit", amount=Σ qty × unit_price, order_id)` in the same transaction, so the two can't disagree.

   tables

   orderskhata_entries
3. Sameer`POST /retailers/{id}/payments {amount, note} → KhataEntryOut`syncPlanned

   Distributor only. Records a `credit`. OrderWise doesn't handle money; this only records a payment the distributor received.

   tables

   khata_entries

F6

### Invoice reconciliation

Demo part 3

The retailer photographs a bill. OCR reads it, the lines are matched against what they ordered, and every difference gets a plain-language reason, saved in the engine's trace format.

POST /me/invoices*→*process_invoice*→*extract_lines*→*match + reconcile*→*explain*→*GET /me/invoices/{id}

1. Sameer`POST /me/invoices (multipart: file) → 202 {invoice_id, status}`syncPlanned

   Saves the file, creates the invoice row with `source=ocr` and `status=uploaded`, and queues `process_invoice.delay(invoice_id)`. Manual entry is `POST /me/invoices/manual InvoiceDraft`, which skips to step 4.

   tables

   invoices
2. Sameer`process_invoice(invoice_id: int) → None`CeleryPlanned

   Sets the status to `processing`, then `preprocess(image: bytes) → Image` (grayscale, deskew, threshold) and `run_ocr(image, lang="eng+urd") → str`.

   tables

   invoices.raw_text
3. Sameer`extract_lines(raw_text: str) → InvoiceDraft`LLM or rulesPlanned

   Claude structured output into `{invoice_number, invoice_date, total, lines[{line_no, description, quantity, unit_price, line_total}]}`. Sets the status to `extracted`.

   tables

   invoice_linesinvoices
4. SameerUnaiza`match_product(db, description, k=1) → list[ProductMatch]`pgvectorPlanned

   The same matcher as the chat side, so "SURF EXL 1KG" on a bill finds product 14. It returns a list, best first (empty when nothing is embedded), as in F1 step 5. Built on the chat side (`app/messaging/repository.py`, intfloat/multilingual-e5-small, 384 dimensions); using it for invoice lines is Sameer's step.

   tables

   product_aliasesinvoice_lines.product_id
5. Sameer`reconcile(draft, orders: list[Order]) → list[LineResult]`purePlanned

   The orders compared are this retailer's within 7 days of the invoice date (`find_orders()`). Each line becomes one of: `matched · qty_mismatch · price_mismatch · missing_in_order · missing_in_invoice · total_mismatch`, with `expected` and `actual`.

   tables

   ordersorder_items
6. Sameer`explain_discrepancy(result, language) → str`LLM + templatePlanned

   The same pattern as the engine: Claude words it, a template steps in if Claude fails, and `record_trace(kind=reconciliation)` runs for each flagged line. Sets the status to `reconciled`.

   tables

   reconciliation_resultsdecision_traces
7. Sameer`GET /me/invoices/{id} → InvoiceOut`sync, polledPlanned

   The UI polls every 2 s while the status is `uploaded` or `processing`, then shows the matched lines next to the flagged ones, each with its explanation.

05

## Endpoints

Every HTTP route the FYP-I demo needs. Retailer routes live under `/me` (decided 29 Nov: keep the built names).

| Method | Path | Who can call | Request → response | Owner | Status |
| --- | --- | --- | --- | --- | --- |
| Login and identity |  |  |  |  |  |
| POST | `/auth/login` | anyone | `{phone, pin}` → `{access_token, user}` | Sameer | Built |
| GET | `/auth/me` | logged in | → `UserOut` | Sameer | Built |
| GET | `/retailers/me` | retailer | → `RetailerOut` | Sameer | Built |
| GET | `/retailers` | distributor | → `RetailerOut[]` | Sameer | Built |
| Chat |  |  |  |  |  |
| GET | `/messages?before=&limit=` | retailer | → `ChatMessage[]`, oldest first | Unaiza | Built |
| POST | `/messages` | retailer | `{id, text}` → `202 ChatMessage`; the work is queued | Unaiza | Built |
| WS | `/messages/ws` | retailer (token in the first frame) | send / ack / message / error frames | Unaiza | Built |
| POST | `/dev/simulate` | distributor, dev | `{phone, text}` → `{replies[], debug{language, stage, intent, ask, matches, decision}}` | Unaiza | Built |
| Retailer dashboard |  |  |  |  |  |
| GET | `/me/orders` | retailer | `?limit` → `OrderOut[]` | Sameer | Built |
| POST | `/me/orders/{id}/reorder` | retailer | → places the order at today’s list price now; → `Decision` to confirm once the engine exists | Sameer | Built (first half) |
| POST | `/me/orders` | retailer | `{items}` → `{order, added, skipped}`; `trace_id` once the engine prices it | Sameer | Built |
| GET | `/me/khata` | retailer | `?since` → `{balance, entries[]}` | Sameer | Built |
| GET | `/me/offers` | retailer | → `OfferView[]` | Faizan | Stand-in |
| GET | `/me/reorder-suggestions` | retailer | → `Suggestion[]` | Faizan | Stand-in |
| Reconciliation |  |  |  |  |  |
| POST | `/me/invoices` | retailer | multipart `file` → `202 {invoice_id, status}` | Sameer | Built |
| POST | `/me/invoices/manual` | retailer | `InvoiceDraft` → `{invoice_id}` | Sameer | Built |
| GET | `/me/invoices/{id}` | its retailer | → `InvoiceOut{status, lines[], results[]}` | Sameer | Built |
| Distributor and internal |  |  |  |  |  |
| GET | `/orders` | distributor | `?status` → `OrderOut[]` | Sameer | Built |
| POST | `/orders/{id}/fulfill` | distributor | → `OrderOut`, plus a khata debit | Sameer | Planned |
| GET POST PATCH DELETE | `/inventory` | distributor | Inventory, moved from `inventory.js`; includes `pack_size` | Sameer | Built |
| POST | `/retailers/{id}/payments` | distributor | `{amount, note}` → `KhataEntryOut` | Sameer | Built |
| GET | `/traces` | distributor | `?kind&action&retailer_id&from&to` → `TraceRow[]` | Faizan | Planned |
| GET | `/traces/{id}` | distributor | → `DecisionTrace` | Faizan | Planned |
| POST | `/dev/decide` | distributor, dev | `{retailer_id, intent}` → `Decision` | Faizan | Built |
| POST | `/dev/run-reminders` | distributor, dev | → `ReminderRunSummary`. Runs F3 on demand for the demo. | Faizan | New |

06

## Background jobs and Redis

`CELERY_EAGER=true` runs every job inline, so nothing needs a worker (tests keep it that way). With `CELERY_EAGER=false`, start a worker (`--pool=solo` on Windows); on the server, `docker compose --profile app` runs one (`docs/messaging-setup.md` §3, §5). The WhatsApp conversation always needs Redis.

| Celery task | Runs when | Owner |
| --- | --- | --- |
| `process_inbound(msg)` Built | Each chat message, queued by `accept_message` | Unaiza |
| `refresh_aliases()` Built | By hand; matching also does it whenever vectors are missing | Unaiza |
| `daily_reminders()` | Beat, 04:00 UTC = 09:00 PKT | Faizan |
| `process_invoice(invoice_id)` | Each invoice upload | Sameer |
| `ping()` Built | By hand, to check the worker is alive | Shared |

| Redis key | Holds | TTL |
| --- | --- | --- |
| `conv:{user_id}` | `ConversationState`: stage (`idle · awaiting_confirm · awaiting_clarify · menu`), language, pending_decision, last_inbound_at, and while a question is open pending_intent and pending_ask | 24 h, reset on each message |
| `seen:{user_id}:{id}` | "1", so a retried send is processed once | 48 h |
| `placed:{trace_id}` | "1", so two "haan" for one quote place one order | 24 h |
| `chat:{user_id}` (pub/sub) | Each new chat message, to the API process holding that login's socket | — |
| `expl:{trace_id}` | Cached explanation text for dashboard suggestions | 24 h |
| Celery broker | Job queue and results | Celery default |

07

## Node prototype → FastAPI

Both backends run on the same database while this happens. Retire each Node file once its FastAPI version passes its tests.

| Node today | Becomes | What changes | Owner |
| --- | --- | --- | --- |
| `routes/webhook.js` | `app/routers/messages.py`, `app/messaging/ingest.py` | The app's own chat (Meta and its webhook are gone, 1 Dec), login check instead of a signature, answer at once and queue the work | Unaiza · **Done 1 Dec** |
| `services/conversation.js` | `app/messaging/menu.py` | Becomes the fallback when Groq is down; tests move to pytest | Unaiza · **Done 30 Nov** |
| `services/whatsapp.js` | `app/messaging/sender.py` | Stores the message in the app's chat and pushes it live, instead of calling Meta | Unaiza · **Done 1 Dec** |
| `services/reorder.js` | `app/engine/reorder.py` | "Most ordered" becomes a gap-based prediction with an explanation | Faizan |
| `routes/orders.js` | `app/routers/orders.py` | Records the price at order time, the source and trace_id, and the khata debit on fulfil | Sameer · **Done 29 Nov** |
| `routes/inventory.js` | `app/routers/inventory.py` | Adds price_floor, category and pack_size, with the floor ≤ price check | Sameer · **Done 29 Nov** |
| `routes/analytics.js` | `app/routers/analytics.py` | FYP-II. Keep orders per day and top products; drop by-area | Sameer · **Done 29 Nov** |
| `db.js · seed.js` | `app/db.py · app/seed.py` | Done Built | Shared |

08

## Gaps: all settled on 29 Nov 2026

Every fix below was accepted as proposed. Built today: G1 (signature), G2 (intent types), G3 (`pack_size`), G4 (`reminders` table), G5 (basket rule removed), G6, G7 (`net_unit_price`), G8 and G9 (column). Still to build inside a module: the `awaiting_confirm` stage and unit conversion (Unaiza), the reminder job and engine rules (Faizan), and G10 once the embedding model is chosen. The original write-up follows for reference.


Mapping the flows end to end turned up things the plans and the schema don't cover yet. G1–G4 block the demo flows and should be settled at the decisions meeting; the rest can be done inside one module.

1. #### `decide()` can't read the database

   FaizanAllBlocks F2

   The agreed signature is `decide(intent, retailer)`, but the engine needs prices, offers and order history.

   **Fix:** `decide(intent, retailer, db)`. One extra argument; the callers in `/dev/decide` already have a `db`.
2. #### No intent for "haan" or "nahi"

   UnaizaFaizanBlocks F1

   The proposal says every order is confirmed by the shopkeeper before it is placed, but `IntentType` has no way to say yes or no.

   **Fix:** add `confirm` and `cancel` to `IntentType`, plus the `awaiting_confirm` session stage.
3. #### Cartons, petis and "adha" have nowhere to go

   UnaizaSameerBlocks F1, F2

   `order_items.quantity` is a whole number, `Intent.qty` can be 0.5, and nothing records how many pieces a carton holds. `DecisionItem` has no unit either.

   **Fix:** add `products.pack_size`. Convert to pieces in `normalise_units()` before the engine; the engine and orders only ever see pieces.
4. #### Reminders aren't stored anywhere

   FaizanBlocks F3

   Without a record, the daily job would message the same shop every morning until it reorders, and the dashboard can't show what was sent.

   **Fix:** the `reminders` table in section 3, unique on retailer, product and due date.
5. #### Offers can't target a basket total

   FaizanEngine review

   The fake engine's "5% off orders over Rs 1,000" can't be written as an `offers` row: `min_qty` is per line.

   **Fix:** add `min_order_value`, or agree that FYP-I only has per-line offers.
6. #### The khata balance never reaches the engine

   Sameer

   `retailer_context()` leaves `khata_balance` empty. FYP-I can live with it, but negotiation in FYP-II needs it.

   **Fix:** read `khata_balances` inside `retailer_context(retailer, db)`.
7. #### `DecisionItem.unit_price` could mean two prices

   FaizanSameer

   Nothing says whether it is the list price or the price after offers. `place_order()` has to store the price actually charged.

   **Fix:** make it the list price and add `net_unit_price`; `order_items.unit_price` takes the net price.
8. #### Orders don't say where they came from

   Sameer

   Without `source` and `trace_id` there is no line from an order back to the WhatsApp decision that priced it, which the Trace Explorer and the FYP-II evaluation both need.

   **Fix:** add `orders.source` and `orders.trace_id`.
9. #### Opt-in and the 24-hour window aren't tracked

   Unaiza

   Meta requires opt-in before any proactive message, and free text only works within 24 hours of the shop's last message.

   **Fix:** `retailers.whatsapp_opt_in_at` (set in the seed for the demo shops), and `last_inbound_at` in the session to pick text or template.
10. #### No column for embeddings

    Unaiza

    pgvector is switched on, but `product_aliases` has nowhere to store vectors until the embedding model is chosen.

    **Fix:** pick the model, add `embedding vector(N)`, and add an alias row for every product's own name so one search covers both.

    **Done 30 Nov:** intfloat/multilingual-e5-small, `vector(384)`, name aliases added; in Supabase too.

FYP-II items are left out on purpose: negotiation rounds, the distributor dashboard, mobile offline sync and the LLM-as-judge evaluation. The trace format above is what that evaluation will read, so it is worth getting right now.