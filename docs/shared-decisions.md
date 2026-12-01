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
| 4 | `send_message` | `send_message(phone, text=... or template=Template(name, language, params))`, exactly one of the two. Returns `SendResult`. | `app/whatsapp/sender.py` | Built (Meta Cloud API; logs to an outbox only while `WHATSAPP_TOKEN` is unset in development) |
| 5 | Database design | One `schema.sql` for everything; `app/models.py` mirrors it. | `schema.sql`, `app/models.py` | Built |
| 6 | Retailer identity and login | `retailers.phone` (country-code digits) is the identity for WhatsApp and the web; `normalise_phone()` everywhere. Phone + PIN for FYP-I; OTP over WhatsApp may replace the PIN later. | `app/identity.py`, `app/routers/auth.py` | Built |
| 7 | Owners of unassigned tasks | FastAPI skeleton: Unaiza. Login and roles: Sameer. Deployment: Unaiza. | — | Agreed |
| 8 | Demo script (7 Dec) | 1 Unaiza: a retailer orders on WhatsApp in mixed Urdu/English. 2 Faizan: a reorder reminder and a discount, each with its explanation. 3 Sameer: the retailer reconciles an invoice. Backup: the web WhatsApp simulator and a recorded video. | — | Agreed |

## B. Architecture-map gaps and design choices (decided 29 Nov)

| Ref | Question | Agreed answer | Owner | Status |
|-----|----------|---------------|-------|--------|
| G1 | Can `decide()` read the database? | Yes: `decide(intent, retailer, db)`. | Faizan | Built (signature; stand-in prices from the database) |
| G2 | How are “haan / nahi” represented? | `confirm` and `cancel` intent types; an `awaiting_confirm` conversation stage. Orders are placed only after `confirm`. | Unaiza, Faizan | Built (intent types, stage; “haan” places the order once per quote) |
| G3 | Where are cartons, petis, dozens and “adha” converted? | `products.pack_size` = pieces per carton/peti (NULL = not sold by the carton). The NLU converts to pieces before the engine; the engine and orders only ever see whole pieces. | Unaiza, Faizan, Sameer | Built (column, seed, inventory API, conversion in `normalise_units`) |
| G4 | Where are sent reminders recorded? | `reminders` table, unique on retailer + product + due_on. | Faizan | Built (table); job: To build |
| G5 | Basket-total offers? | Per-line offers only for FYP-I. The basket rule was removed from the stand-in engine. `min_order_value` only if FYP-II needs it. | Faizan | Built |
| G6 | Khata balance in the engine’s context | `retailer_context(retailer, db)` fills `khata_balance`. | Sameer | Built |
| G7 | List price or price after offers? | `DecisionItem.unit_price` = list price; `net_unit_price` = after offers, never below the floor; `line_total` = qty × net. `order_items.unit_price` stores the net price. | Faizan, Sameer | Built (format); `place_order` still stores the list price: To build (Sameer) |
| G8 | Where did an order come from? | `orders.source` (`whatsapp` / `web`) and `orders.trace_id`. | Sameer | Built |
| G9 | Opt-in and the 24-hour window | `retailers.whatsapp_opt_in_at` (set for the demo shops); `last_inbound_at` in the conversation state picks free text or a template. | Unaiza | Built: `outreach.send_proactive()` skips shops without opt-in and sends free text only inside the window (15 minutes' margin), else the template |
| G10 | Embeddings for product matching | `intfloat/multilingual-e5-small` (sentence-transformers), so `product_aliases.embedding vector(384)`; every product’s own name added as an alias. A match is taken at ≥ 0.90 and at least 0.03 ahead of the next product, otherwise ask back with numbered options (changed 30 Nov from ≥ 0.82 after calibration: 0.82 accepted 7 of 8 products we don’t stock). Missing vectors are filled in before matching. | Unaiza | Built (also in Supabase) |
| — | Web one-tap reorder | Places the order at today’s list price until the engine exists; then it goes through `decide()`, shows the priced Decision and is confirmed with its `trace_id`. | Faizan, Sameer | Built (first half) |
| — | Route names | Keep the built names: `/me/...`, `/me/invoices`, `/inventory`, `/orders/{id}/fulfill`. The architecture map was updated to match (`docs/architecture-map.md`). | All | Agreed |
| — | Which offer wins? | Per line: the single non-stackable offer that saves the most (tie: lowest id), then stackable offers on top; never below the floor. | Faizan | To build |
| — | Reorder prediction | Median gap between orders (needs ≥ 3 orders); usual quantity = median; remind 2 days before the predicted date at 09:00 PKT. Croston as a later comparison. | Faizan | To build |
| — | Explanation wording | A small, fast Claude model with a 3-second timeout, then the template; model and prompt version recorded in every trace. | Faizan | To build |
| — | Meta setup | Submit `reorder_reminder` and `offer` templates in English and Urdu now; demo through the simulator until approved. | Unaiza | Templates written (`app/whatsapp/templates.py`), submission script ready (`scripts/meta_templates.py`), simulator Built. Business verification and submitting: To do (needs Unaiza's Meta account; steps in `docs/whatsapp-setup.md`) |
| — | Template parameters (1 Dec) | `reorder_reminder` (Utility): shop, the order lines in pieces, the total, built from the engine's Decision by `templates.reorder_reminder()`. `offer` (Marketing): shop, product, the offer text. Replaces the earlier `[name, product, qty, offer]`: Meta rejects an empty parameter, so a reminder with no offer had no valid fourth value. | Unaiza, Faizan | Built; Faizan to confirm |
| — | Intent model | For now: Groq with structured output; the numbered menu when Groq fails or takes longer than 5 seconds. Changed 30 Nov 2026 from “Claude first, Groq fallback”: Claude can be put back in front of Groq later without changing the flow. Monthly spend limit agreed by the team. | Unaiza | Built (`openai/gpt-oss-20b`, prompt `intent-v3`). Claude in front is built too, off by default: `LLM_PROVIDERS=claude,groq` (`claude-haiku-5-5`, structured output, 5 s) |
| — | NLU test set | About 150 labelled messages (Urdu script, Roman Urdu, English, mixed); the accuracy target agreed with the supervisor. | Unaiza | Built: 164 messages (`scripts/nlu_testset.jsonl`), evaluator `scripts/nlu_eval.py`, results in `docs/nlu-evaluation.md` (Groq: intent 97.6%, items 94.4%, language 93.2%; rules alone: 80.5%, 78.7%, 96.9%). Proposed target ≥ 90% intent, ≥ 85% items, ≥ 95% language: to agree with the supervisor. Next fix: decide `mixed` by rule (Groq gets 6 of 15 wrong) |
| — | WaSender | Not supported in FastAPI: Meta Cloud API only. It stays in the old Node bot until that is deleted. | Unaiza | Agreed |

## C. WhatsApp agent behaviour (decided by Unaiza, 30 Nov 2026)

Inside the WhatsApp module, so no other module changes. Listed so the team knows
what the agent does in the demo.

| Question | Agreed answer | Status |
|----------|---------------|--------|
| A reminder's quote (1 Dec) | `send_proactive(..., decision=...)` keeps the engine's quote waiting for an answer, as for a quote the agent sent, so “haan” to a `reorder_reminder` places exactly that order. It is not kept when the shop is in the middle of another question or quote. | Built; Faizan to confirm |
| What does “mixed” mean? | Latin-letter text with any Urdu in it is `roman_ur`, however much English it has. `mixed` is only Urdu script together with Roman Urdu, and is answered in Roman Urdu. | Built |
| Product names | Always English, as the distributor stores them. Groq writes a product typed in Urdu script in English letters before matching (سرف ایکسل → “surf excel”). | Built |
| An order with no amount | Ask how many cartons, stating the carton size when it is known; an unknown carton size is asked next. Questions go in the retailer’s language. A reorder that names a product without an amount is asked the same way. | Built |
| A number that is not a retailer | One English reply: “not registered with this distributor”. | Built |
| Voice notes, photos, stickers | A reply asking them to type the order, in the conversation’s language (English until one is known). Emoji reactions and system notices get no reply. An open question stays open. | Built |
| Messages that are not orders | Greetings, khata and price questions, haggling and anything not understood get a short Groq reply written only from our own facts (khata balance, the engine’s prices). A guard rejects any number not in those facts, links and the wrong script; a fixed reply goes out instead. Greetings and “not understood” offer *1* to repeat the last order. | Built (prompt `reply-v1`) |
| Where a quoted price comes from | Price questions and haggling are priced by `decide()` as an order that is never kept, so offers count once the real engine lands. | Built |
| “Wohi pichla order” | The WhatsApp side loads the last order’s lines and passes them to `decide()`, as the web reorder does. | Built; Faizan to confirm |
| Order placed differently from the quote | After “haan” the reply names every difference: fewer pieces in stock, a line left out, a different price (while `place_order` stores the list price, G7). | Built |
| Re-seeding and new products | No manual step: matching fills in missing alias vectors first. | Built |

## D. Setup

| Question | Agreed answer | Owner |
|----------|---------------|-------|
| Where does Redis run? | Locally `docker compose up -d redis`; a free managed Redis for the demo. Then `CELERY_EAGER=false` and start a worker. | Unaiza |
| API keys and budget | One Claude key and one Groq key for the team, shared privately (never in the repo), with a spend limit. | Unaiza, Faizan |
| Public URL for the webhook in development | A tunnel (e.g. cloudflared or ngrok) to the local API until the AWS deployment exists. | Unaiza |
| Deployment (1 Dec) | One EC2 server: `docker compose --profile app --profile https up -d --build` runs Redis, the API and the Celery worker from one image, behind Caddy (automatic HTTPS; a free `<ip>.sslip.io` name works). Supabase stays the database. `ENV=development` until after 7 Dec, so `/dev/simulate` stays up. Steps: `docs/whatsapp-setup.md`. | Unaiza (files Built; the server itself: To do) |

## What is still a stand-in

| Stand-in | Replace with | Owner |
|----------|--------------|-------|
| `app/engine/__init__.py` `decide()`: list prices from the database, no offers | The real engine (offers, floor, explanations, traces) | Faizan |
| `app/engine/insights.py`: offers listed from the table, suggestions = most-ordered | Engine offer matching and reorder prediction | Faizan |

Keep the function signatures when you replace the bodies; everything else is built against them.
