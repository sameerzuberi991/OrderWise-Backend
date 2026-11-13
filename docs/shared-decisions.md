# Shared decisions

The eight things the team has to agree before individual work starts. Each has a
**proposed** answer, already built into the skeleton so nobody is blocked. Nothing
here is final until all three of you have confirmed it; if you change one, change
the code named beside it.

| # | Decision | Proposed answer | Lives in | Confirmed |
|---|----------|-----------------|----------|-----------|
| 1 | `Intent` format | `{ type, items: [{ product_id or query, qty, unit }], language, raw_text }`. Types: `order, reorder, price_query, negotiate, khata_query, greeting, other`. Languages: `en, ur, roman_ur, mixed`. | `app/contracts.py` | [ ] |
| 2 | `Decision` format and `decide()` | `decide(intent, retailer) -> { action, items, price, applied_offers, explanation, trace_id }`. Actions: `assist_order, suggest_discount, send_reminder, negotiate`. Money is `Decimal` in Python and a plain number in JSON. | `app/contracts.py`, `app/engine/` | [ ] |
| 3 | Trace format | One `decision_traces` row per decision: `kind` (`engine` or `reconciliation`), `action`, `inputs`, `rules_fired`, `outcome`, `explanation`, `model`, `prompt_version`, `latency_ms`. Saved with `record_trace()`. | `app/contracts.py`, `app/traces.py` | [ ] |
| 4 | `send_message` | `send_message(phone, text=... or template=Template(name, language, params))`, exactly one of the two. Returns `SendResult`. | `app/whatsapp/sender.py` | [ ] |
| 5 | Database design | One `schema.sql` for everything: the prototype's tables plus `users`, `offers`, `product_aliases`, `decision_traces`, `khata_entries` (+ `khata_balances` view), `invoices`, `invoice_lines`, `reconciliation_results`. New columns: `products.price_floor`, `products.category`, `retailers.segment`, `order_items.unit_price`. | `schema.sql`, `app/models.py` | [ ] |
| 6 | Retailer identity and login | `retailers.phone` is the identity, stored as digits with country code (`923001234567`). WhatsApp and the web app both resolve through `normalise_phone()`. Login is phone + PIN for FYP-I; OTP over WhatsApp can replace the PIN later without changing anything else. | `app/identity.py`, `app/routers/auth.py` | [ ] |
| 7 | Owners of the unassigned tasks | FastAPI skeleton: Unaiza. Login and roles: Sameer. Deployment: Unaiza. (The plans' suggestions; the skeleton and login now exist, so this is about who maintains them.) | this file | [ ] |
| 8 | Demo script | 1. Retailer orders over WhatsApp in mixed Urdu/English. 2. Retailer gets a reorder reminder and a discount, each with an explanation. 3. Retailer reconciles an invoice in the web app. | this file | [ ] |

## Open points inside these decisions

- **Offers table (5):** one `offers` table covers both "offers" and "discount rules".
  Faizan should confirm it can express every rule the engine needs.
- **Product embeddings (5):** pgvector is switched on, but `product_aliases` has no
  embedding column yet, because its size depends on the embedding model Unaiza picks.
- **Order status (5):** still `pending | fulfilled`. The richer flow is FYP-II.
- **Price floor (5):** seeded at 85% of list price. The real values come from the distributor.

## What is fake right now

| Fake | Replace with | Owner |
|------|--------------|-------|
| `app/engine/__init__.py` `decide()` returns canned prices and a flat 5% discount | the real engine | Faizan |
| `app/whatsapp/sender.py` `send_message()` logs and stores in `outbox` | the Meta Cloud API call | Unaiza |

Keep the function signatures when you replace the bodies; everything else is built against them.
