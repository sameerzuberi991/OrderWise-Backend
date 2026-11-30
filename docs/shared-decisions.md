# Shared decisions

The decisions the team has agreed, and where each one lives in the code. **All
were confirmed on 29 Nov 2026**, after the architecture map was checked against
the code. If one changes, change the code named beside it the same day, and
mirror any change to a shared format in `OrderWise-Frontend/src/types.ts`.

Status: **Built** = in the code and tested. **To build** = agreed; the owner
implements it in their module.

## A. Shared formats and team rules

| # | Decision | Agreed answer | Lives in | Status |
|---|----------|---------------|----------|--------|
| 1 | `Intent` format | `{ type, items: [{ product_id or query, qty, unit }], language, raw_text }`. Types: `order, reorder, price_query, negotiate, khata_query, greeting, confirm, cancel, other`. Languages: `en, ur, roman_ur, mixed`. | `app/contracts.py` | Built |
| 2 | `Decision` format and `decide()` | `decide(intent, retailer, db) -> { action, items, price, applied_offers, explanation, trace_id }`. Actions: `assist_order, suggest_discount, send_reminder, negotiate`. Money is `Decimal` in Python and a plain number in JSON. | `app/contracts.py`, `app/engine/` | Built (engine body is a stand-in) |
| 3 | Trace format | One `decision_traces` row per decision: `kind` (`engine` or `reconciliation`), `action`, `inputs`, `rules_fired`, `outcome`, `explanation`, `model`, `prompt_version`, `latency_ms`. Saved with `record_trace()`. | `app/contracts.py`, `app/traces.py` | Built |
| 4 | `send_message` | `send_message(phone, text=... or template=Template(name, language, params))`, exactly one of the two. Returns `SendResult`. | `app/whatsapp/sender.py` | Built (stand-in body) |
| 5 | Database design | One `schema.sql` for everything; `app/models.py` mirrors it. | `schema.sql`, `app/models.py` | Built |
| 6 | Retailer identity and login | `retailers.phone` (country-code digits) is the identity for WhatsApp and the web; `normalise_phone()` everywhere. Phone + PIN for FYP-I; OTP over WhatsApp may replace the PIN later. | `app/identity.py`, `app/routers/auth.py` | Built |
| 7 | Owners of unassigned tasks | FastAPI skeleton: Unaiza. Login and roles: Sameer. Deployment: Unaiza. | — | Agreed |
| 8 | Demo script (7 Dec) | 1 Unaiza: a retailer orders on WhatsApp in mixed Urdu/English. 2 Faizan: a reorder reminder and a discount, each with its explanation. 3 Sameer: the retailer reconciles an invoice. Backup: the web WhatsApp simulator and a recorded video. | — | Agreed |

## B. Architecture-map gaps and design choices (decided 29 Nov)

| Ref | Question | Agreed answer | Owner | Status |
|-----|----------|---------------|-------|--------|
| G1 | Can `decide()` read the database? | Yes: `decide(intent, retailer, db)`. | Faizan | Built (signature; stand-in prices from the database) |
| G2 | How are “haan / nahi” represented? | `confirm` and `cancel` intent types; an `awaiting_confirm` conversation stage. Orders are placed only after `confirm`. | Unaiza, Faizan | Built (intent types); stage: To build |
| G3 | Where are cartons, petis, dozens and “adha” converted? | `products.pack_size` = pieces per carton/peti (NULL = not sold by the carton). The NLU converts to pieces before the engine; the engine and orders only ever see whole pieces. | Unaiza, Faizan, Sameer | Built (column, seed, inventory API); conversion: To build |
| G4 | Where are sent reminders recorded? | `reminders` table, unique on retailer + product + due_on. | Faizan | Built (table); job: To build |
| G5 | Basket-total offers? | Per-line offers only for FYP-I. The basket rule was removed from the stand-in engine. `min_order_value` only if FYP-II needs it. | Faizan | Built |
| G6 | Khata balance in the engine’s context | `retailer_context(retailer, db)` fills `khata_balance`. | Sameer | Built |
| G7 | List price or price after offers? | `DecisionItem.unit_price` = list price; `net_unit_price` = after offers, never below the floor; `line_total` = qty × net. `order_items.unit_price` stores the net price. | Faizan, Sameer | Built (format) |
| G8 | Where did an order come from? | `orders.source` (`whatsapp` / `web`) and `orders.trace_id`. | Sameer | Built |
| G9 | Opt-in and the 24-hour window | `retailers.whatsapp_opt_in_at` (set for the demo shops); `last_inbound_at` in the conversation state picks free text or a template. | Unaiza | Built (column, seed; `last_inbound_at` recorded on every message); choosing text or template: To build |
| G10 | Embeddings for product matching | Unaiza picks the embedding model (that fixes the vector size); then `product_aliases.embedding vector(N)`, every product’s own name added as an alias, matches accepted at ≥ 0.82, otherwise ask back. | Unaiza | To build (waits for the model choice) |
| — | Web one-tap reorder | Places the order at today’s list price until the engine exists; then it goes through `decide()`, shows the priced Decision and is confirmed with its `trace_id`. | Faizan, Sameer | Built (first half) |
| — | Route names | Keep the built names: `/me/...`, `/me/invoices`, `/inventory`, `/orders/{id}/fulfill`. The architecture map was updated to match (`docs/architecture-map.md`). | All | Agreed |
| — | Which offer wins? | Per line: the single non-stackable offer that saves the most (tie: lowest id), then stackable offers on top; never below the floor. | Faizan | To build |
| — | Reorder prediction | Median gap between orders (needs ≥ 3 orders); usual quantity = median; remind 2 days before the predicted date at 09:00 PKT. Croston as a later comparison. | Faizan | To build |
| — | Explanation wording | A small, fast Claude model with a 3-second timeout, then the template; model and prompt version recorded in every trace. | Faizan | To build |
| — | Meta setup | Submit `reorder_reminder` and `offer` templates in English and Urdu now; demo through the simulator until approved. | Unaiza | To do |
| — | Intent model | For now: Groq with structured output; the numbered menu when Groq fails or takes longer than 5 seconds. Changed 30 Nov 2026 from “Claude first, Groq fallback”: Claude can be put back in front of Groq later without changing the flow. Monthly spend limit agreed by the team. | Unaiza | To build |
| — | NLU test set | About 150 labelled messages (Urdu script, Roman Urdu, English, mixed); the accuracy target agreed with the supervisor. | Unaiza | To build |
| — | WaSender | Not supported in FastAPI: Meta Cloud API only. It stays in the old Node bot until that is deleted. | Unaiza | Agreed |

## C. Setup

| Question | Agreed answer | Owner |
|----------|---------------|-------|
| Where does Redis run? | Locally `docker compose up -d redis`; a free managed Redis for the demo. Then `CELERY_EAGER=false` and start a worker. | Unaiza |
| API keys and budget | One Claude key and one Groq key for the team, shared privately (never in the repo), with a spend limit. | Unaiza, Faizan |
| Public URL for the webhook in development | A tunnel (e.g. cloudflared) to the local API until the AWS deployment exists. | Unaiza |

## What is still a stand-in

| Stand-in | Replace with | Owner |
|----------|--------------|-------|
| `app/engine/__init__.py` `decide()`: list prices from the database, no offers | The real engine (offers, floor, explanations, traces) | Faizan |
| `app/engine/insights.py`: offers listed from the table, suggestions = most-ordered | Engine offer matching and reorder prediction | Faizan |
| `app/whatsapp/sender.py` `send_message()`: logs and stores in `outbox` | The Meta Cloud API call | Unaiza |

Keep the function signatures when you replace the bodies; everything else is built against them.
