# OrderWise — backend

API and chat ordering agent for OrderWise (FYP, FAST-NUCES Karachi, 2026–27). The
web dashboards live in [`OrderWise-Frontend`](https://github.com/sameerzuberi991/OrderWise-Frontend).

> **Status:** the backend is **FastAPI (Python)** in `app/`, including the ordering
> agent. Since 1 Dec 2026 retailers order in the OrderWise app's own chat (a WebSocket),
> not WhatsApp. The Node prototype in the repo root is only the old WhatsApp menu bot,
> kept until the team deletes it; nothing in the web app uses it any more.

## Team plans

Per-member plans for this repo (phases, order, and who does what, from the
approved proposal):

- [Unaiza](plans/unaiza.plan.md): WhatsApp / NLU Lead
- [Sameer](plans/sameer.plan.md): Apps & Reconciliation Lead
- [Faizan](plans/faizan.plan.md): Core Engine Lead

## FastAPI backend (`app/`)

Needs Python 3.11 or newer. macOS ships 3.9 and has no plain `python` command, so
install a newer one first (`brew install python@3.12`), or use [uv](https://docs.astral.sh/uv/),
which downloads it for you.

Run these one line at a time, from the `OrderWise-Backend` folder.

Create the environment and install (first time only):

```bash
python3.12 -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -e ".[dev]"
```

With uv instead, the first and third lines become `uv venv --python 3.12 .venv`
and `uv pip install -e ".[dev]"`.

Create your settings file, then open `.env` and fill in `DATABASE_URL`,
`JWT_SECRET` and `SEED_PIN`:

```bash
cp .env.example .env
```

Load the demo data. This wipes and re-seeds every table :

```bash
python -m app.seed
```

Start the API. Docs are at http://localhost:8000/docs:

```bash
uvicorn app.main:app --reload --port 8000
```

Run the tests. They use an in-memory database, so they need no `.env` and no network:

```bash
pytest
```

In every new terminal, run `source .venv/bin/activate` again first; without it
`python`, `pip`, `uvicorn` and `pytest` are not found.

Apply `schema.sql` once in the Supabase SQL editor before seeding. It is additive
and safe to re-run, and it also switches on pgvector.

| Where | What |
|---|---|
| `app/contracts.py` | The shared formats: `Intent`, `Decision`, `DecisionTrace`, `SendResult`. Mirrored in the frontend's `src/types.ts`. |
| `app/engine/` | The pricing engine (Faizan): `build_engine(db).decide(intent, retailer)` (or `Depends(get_engine)`; `decide(intent, retailer, db)` is kept for older callers). Prices a basket with offers, never below a product's floor, skips what is out of stock, inactive or past its due date, writes an explanation and saves a decision trace; the caller commits. Explanations for chat quotes are reworded by the LLM chain (Groq) and checked against the template wording, which is used whenever the model fails or adds a number (`app/engine/explain_llm.py`; `EXPLAINER=template` turns it off). Also the dashboard offers, reorder suggestions and the 09:00 reorder reminders (`app/engine/tasks.py`). |
| `app/services/orders.py` | `place_order` (stores each line at the engine's net price, so an order costs what was quoted; G7), `fulfil` (takes stock, charges the khata), order loading. Every order, from the chat or the web, is priced by the engine first. |
| `app/messaging/`, `app/routers/messages.py` | The chat agent (Unaiza): `GET`/`POST /messages` and the `/messages/ws` WebSocket, intents, products, quotes, `send_message(user_id, text)` into the retailer's chat, and `outreach.send_proactive` for reminders and offers. Setup: `docs/messaging-setup.md`. |
| `app/identity.py` | Phone number to retailer, one rule for every login. |
| `app/deps.py` | Login and role checks: `get_current_user`, `require_role`, `current_retailer_id`. |
| `app/traces.py`, `app/routers/traces.py` | `record_trace` / `get_trace` for the `decision_traces` table; `GET /traces` (filters: `kind`, `action`, `retailer_id`, `on`) and `GET /traces/{id}` for the distributor's Trace explorer. |
| `app/models.py` | ORM models for every table in `schema.sql`. |
| `app/celery_app.py`, `app/tasks/` | Background jobs. `CELERY_EAGER=true` runs them inline without Redis. |
| `docs/shared-decisions.md` | Every decision the team agreed (all confirmed 29 Nov 2026), with its status and owner. |
| `docs/architecture-map.md` | How the modules fit together: hand-offs, data model, flows, endpoints, jobs. |
| `docs/messaging-setup.md` | How a chat message travels, Redis and the worker, a tunnel, the EC2 deployment, API keys. |
| `docs/demo-part1.md`, `docs/demo-part2.md`, `docs/nlu-evaluation.md` | The 7 Dec demo scripts (chat ordering; the engine's discount and reminder with explanations); the NLU test set and its results. |
| `scripts/` | `nlu_eval.py` (accuracy on `nlu_testset.jsonl`). |
| `Dockerfile`, `docker-compose.yml`, `deploy/` | One image for the API and the worker; `--profile app` runs them, `--profile https` adds Caddy. |

Endpoints (full list and shapes at `/docs`):

| Who | Endpoints |
|---|---|
| Anyone | `POST /auth/login` (phone + password, or the PIN of a seeded login), `GET /auth/me`, `GET /health` |
| Sign-up | `POST /auth/signup` (role, name, email, phone, password; distributors also `signup_code`) emails a 6-digit code, `POST /auth/signup/verify` creates the account and logs it in, `POST /auth/signup/resend` (once a minute). Setup: `DISTRIBUTOR_SIGNUP_CODE` and `SMTP_*` in `.env.example`. |
| Retailer | `GET /me/orders`, `POST /me/orders` (new order), `POST /me/orders/{id}/reorder` (one tap), `GET /me/khata?since=` (balance + statement), `GET /me/offers`, `GET /me/reorder-suggestions`, `GET /retailers/me` |
| Retailer: chat | `GET /messages/distributors?q=` (find a distributor by name or number), `GET /messages/distributors/{id}`, `GET /messages/conversations` (one chat per distributor, latest first), `GET /messages?distributor_id=` (history), `POST /messages` (`id`, `text`, `distributor_id`), `WS /messages/ws`. The agent answers each chat for that distributor; no `distributor_id` = the first (house) distributor. |
| Distributor: chats | With shops: `GET /messages/inbox` (your chats, latest first), `GET /messages/inbox/{retailer_id}`, `POST /messages/inbox/{retailer_id}` (`id`, `text`: write in the chat yourself; the agent keeps answering the shop), `GET /messages/retailers?q=` and `/messages/retailers/{id}` (find a shop with an app login). With other distributors: `GET /messages/distributors?q=`, `GET /messages/peers`, `GET`/`POST /messages/peers/{id}`, `POST /messages/peers/{id}/read` (read receipts). `WS /messages/ws` pushes all of it live (`message`, `direct`, `read` frames). |
| Retailer: invoices | `POST /me/invoices` (photo, read by OCR in the background), `POST /me/invoices/manual`, `GET /me/invoices`, `GET /me/invoices/{id}`, `POST /me/invoices/{id}/reconcile` (match another order), `POST /me/invoices/{id}/retry` |
| Distributor | `GET /orders?status=`, `GET /retailers` (every shop with its khata balance), `POST /retailers/{id}/payments` (khata credit), `GET /orders/products`, `POST /orders/{id}/fulfill` (takes stock, charges the khata), `/inventory` (list, add, edit, restock, remove, remove expired), `GET /analytics/summary`, `/analytics/orders-per-day`, `/analytics/top-products`, `GET /traces`, `GET /traces/{id}`, `POST /dev/decide`, `POST /dev/run-reminders`, `POST /dev/simulate` (not in production) |

**Invoice reading (OCR)** needs Tesseract on the machine running the API:
`brew install tesseract`, plus `brew install tesseract-lang` for Urdu. Without
Tesseract, photo uploads fail with a clear message and manual entry still works.
Photos are stored under `UPLOAD_DIR` (default `uploads/`, not committed).

**Demo logins** are created by the seed: the distributor is `923000000000`, the
demo retailer is your `DEMO_PHONE`, and the PIN for all of them is the `SEED_PIN`
you set in `.env`.

**Redis and Celery:** `docker compose up -d redis`, set `CELERY_EAGER=false`, then
`celery -A app.celery_app worker --loglevel=info` (add `--pool=solo` on Windows).

## Node prototype: the WhatsApp order bot only

Everything has moved to FastAPI, the WhatsApp agent included. What remains here
(`index.js`, `app.js`, `db.js`, `routes/webhook.js`, `services/`, `test/`) is the
old menu bot. The web simulator no longer calls it, and its Meta sender pins Graph
API v20.0, which Meta removed on 24 Sep 2026. Delete this section and those files
once the team agrees.
Demo data comes from `python -m app.seed`.

```bash
npm install
npm run dev               # http://localhost:3001 (needs SUPABASE_URL and SUPABASE_SERVICE_KEY in .env)
```

| Route | What |
|---|---|
| `GET/POST /webhook` | WhatsApp webhook: Meta verify handshake and inbound messages (Meta and WaSender payloads). The web app's WhatsApp simulator posts here. |

## The order bot

A state machine over WhatsApp: `menu → browsing → awaiting_qty → cart → confirming`.

| Reply | Does |
|---|---|
| `1` / `2` / `3` / `4` | reorder last order · browse & build · usual basket · catalogue |
| `3` or `3 x 5` | pick catalogue item 3 (asks quantity) or add 5 of it |
| `ketchup` | match by name, disambiguating if several match |
| `cart` · `remove 2` · `clear` · `done` | review, drop a line, empty, finish |
| `help` · `menu` · `cancel` | available at any step |

Stock is enforced (out-of-stock refused, over-orders capped at what's available).
Pure, unit-tested helpers are in `services/conversation.js`; routing is in
`routes/webhook.js`. Session state is an in-memory `Map` — a restart resets
conversations.

## WhatsApp provider

`WHATSAPP_PROVIDER` selects `meta` or `wasender` (blank auto-detects: WaSender if
`WASENDER_API_KEY` is set, else Meta).

- **WaSender:** set `WASENDER_API_KEY`; point the session's Webhook URL at
  `https://<host>/webhook` and set `WASENDER_WEBHOOK_SECRET` to the same secret.
- **Meta Cloud API:** set `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`,
  `WHATSAPP_VERIFY_TOKEN`, and register the webhook in the Meta console.

## Tests

```bash
npm test
```
