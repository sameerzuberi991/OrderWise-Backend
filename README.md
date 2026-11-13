# OrderWise — backend

API and WhatsApp agent for OrderWise (FYP, FAST-NUCES Karachi, 2026–27). The
web dashboards live in [`OrderWise-Frontend`](https://github.com/sameerzuberi991/OrderWise-Frontend).

> **Status:** moving from the Node + Express prototype to **FastAPI (Python)**.
> The FastAPI app lives in `app/` and holds the shared foundation (settings,
> database, login and roles, the shared formats). The prototype in the repo root
> still serves the WhatsApp bot, orders, inventory and analytics until each is ported.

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

Load the demo data. This wipes and re-seeds every table (it replaces `npm run seed`):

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
| `app/contracts.py` | The shared formats: `Intent`, `Decision`, `DecisionTrace`, `Template`. Mirrored in the frontend's `src/types.ts`. |
| `app/engine/` | `decide(intent, retailer)`. **Fake for now** (Faizan replaces it). |
| `app/whatsapp/` | `send_message(phone, text or template)`. **Fake for now** (Unaiza replaces it). |
| `app/identity.py` | Phone number to retailer, one rule for WhatsApp and the web app. |
| `app/deps.py` | Login and role checks: `get_current_user`, `require_role`, `current_retailer_id`. |
| `app/traces.py` | `record_trace` / `get_trace` for the `decision_traces` table. |
| `app/models.py` | ORM models for every table in `schema.sql`. |
| `app/celery_app.py`, `app/tasks.py` | Background jobs. `CELERY_EAGER=true` runs them inline without Redis. |
| `docs/shared-decisions.md` | The team decisions these files encode, each still to be confirmed. |

Endpoints so far: `POST /auth/login` (phone + PIN), `GET /auth/me`,
`GET /retailers/me` (retailer), `GET /retailers` (distributor), `POST /dev/decide`
(distributor, not in production), `GET /health`.

**Demo logins** are created by the seed: the distributor is `923000000000`, the
demo retailer is your `DEMO_PHONE`, and the PIN for all of them is the `SEED_PIN`
you set in `.env`.

**Redis and Celery:** `docker compose up -d redis`, set `CELERY_EAGER=false`, then
`celery -A app.celery_app worker --loglevel=info`.

## Setup (Node prototype)

```bash
npm install
cp .env.example .env      # Supabase + WhatsApp credentials, PORT, DEMO_PHONE
npm run seed              # wipes and re-seeds demo data (idempotent)
npm run dev               # http://localhost:3001
```

Apply `schema.sql` once in the Supabase SQL editor (or `psql`) before seeding.
The server uses the service key — no RLS and no auth yet.

## API

| Route | What |
|---|---|
| `GET/POST /webhook` | WhatsApp webhook — Meta verify handshake + inbound messages (Meta and WaSender payloads) |
| `/orders` | Orders for the distributor dashboard, fulfil action, stock sidebar |
| `/inventory` | Products: list, add, restock, edit price/stock/due date, soft-delete, remove expired |
| `/analytics` | Summary, orders per day, top products, sales by area |

The web app talks to this server only through its base URL (`VITE_API_URL`),
so allow its origin via CORS when deploying.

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
