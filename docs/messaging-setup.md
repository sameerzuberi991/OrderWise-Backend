# In-app messaging agent: setup and deployment

How to run the ordering agent behind the app's own chat: Redis and the worker, a
URL the app can reach, the server, and the API keys. Owner: Unaiza. The code is in
`app/messaging/` and `app/routers/messages.py`; decisions are in
`docs/shared-decisions.md`.

Since 1 Dec 2026 the retailer orders in the OrderWise app's chat, not WhatsApp. There
is no Meta account, webhook, business verification or template approval any more.

## 1. How a message travels

```
app  --WS /messages/ws (or POST /messages)-->  API: check login, store, queue  -->  Redis queue
                                                                                      |
app  <--WS push--  API (subscribed to chat:{user_id})  <--Redis pub/sub--  worker: understand, match,
                                                                           price, reply (send_message)
```

- The app opens one WebSocket, `/messages/ws`, sends `{"type":"auth","token":...}`,
  and gets `{"type":"ready"}`. The token goes in this first frame, not in the URL,
  so it never appears in server logs.
- Each message is stored in the `messages` table, deduplicated by the app's id for it
  (`seen:{user_id}:{id}` in Redis, and unique per login in the table), and queued.
- `send_message(user_id, text)` stores the reply and publishes it on `chat:{user_id}`.
  The API process holding that login's socket pushes it down. If the push is lost,
  the app reads the history again while a reply is missing.
- `GET /messages` returns the history; `POST /messages` sends without a socket.

## 2. Redis and the Celery worker

Redis holds the conversation (`conv:{user_id}`), the dedupe keys, and the pub/sub
channel that carries replies to the sockets.

```bash
docker compose up -d redis                                     # Redis on localhost:6379
# in .env: CELERY_EAGER=false
celery -A app.celery_app worker --loglevel=info                # macOS / Linux
celery -A app.celery_app worker --loglevel=info --pool=solo    # Windows: the default pool doesn't run there
```

On Windows without Docker Desktop, use a free managed Redis (e.g. Upstash) for
development and the demo. It uses TLS, so the URL starts `rediss://` and needs
`?ssl_cert_reqs=required` at the end for Celery:
`REDIS_URL=rediss://default:PASSWORD@HOST:6379/0?ssl_cert_reqs=required`.

`fakeredis`'s TCP server is **not** a substitute when running the app: it keeps
sessions, but it does not deliver pub/sub messages between connections, so replies
reach the chat only through the history re-reads. The tests use fakeredis in-process,
where pub/sub works.

`CELERY_EAGER=true` still works for quick local runs: messages are handled inside the
request, so no worker is needed. Redis is still needed for the conversation and the
push.

## 3. A URL the app can reach

Locally the web app talks to `http://localhost:8000` (`VITE_API_URL`), and the
WebSocket to `ws://localhost:8000/messages/ws`. To try it from a phone on another
network, tunnel the API:

```bash
winget install --id Cloudflare.cloudflared            # Windows (brew install cloudflared on macOS)
cloudflared tunnel --url http://localhost:8000         # prints https://<random>.trycloudflare.com
```

Set `VITE_API_URL` to that address. The app derives `wss://…/messages/ws` from it,
and cloudflared carries WebSockets. Add the web app's address to `CORS_ORIGINS`.

## 4. Deployment: AWS EC2 with Docker

One server runs Redis, the API and the worker (`docker-compose.yml`, profile `app`)
behind Caddy, which gets a free HTTPS certificate on its own (profile `https`) and
proxies WebSockets without extra setup. The database stays on Supabase.

1. **Server.** EC2, Ubuntu 24.04, **t3.medium** (4 GB). The API and the worker each
   load the embedding model, so a 2 GB t3.small needs swap and is tight. The Mumbai
   region (ap-south-1) is closest to Pakistan. Security group: SSH (22) from your IP
   only; HTTP (80) and HTTPS (443) from anywhere.
2. **Fixed address.** Allocate an **Elastic IP** and attach it. Without a domain, use
   [sslip.io](https://sslip.io): for IP `13.232.10.5` the domain is `13-232-10-5.sslip.io`.
3. **Docker.**
   ```bash
   curl -fsSL https://get.docker.com | sudo sh && sudo usermod -aG docker $USER   # log out and in
   git clone https://github.com/sameerzuberi991/OrderWise-Backend && cd OrderWise-Backend
   cp .env.example .env && nano .env
   ```
   Fill in `DATABASE_URL`, `JWT_SECRET`, `GROQ_API_KEY`, `DEMO_LOGIN=false`,
   `CORS_ORIGINS` (the web app's address) and `DOMAIN=13-232-10-5.sslip.io`. Docker
   Compose reads `DOMAIN` from the same file. Keep `ENV=development` until after the
   7 Dec demo, because production hides `/dev/simulate`, which is the demo backup.
4. **Start.**
   ```bash
   docker compose --profile app --profile https up -d --build
   curl https://$DOMAIN/health          # {"ok":true,"database":"up"}
   ```
   Build the web app with `VITE_API_URL=https://<DOMAIN>`.
5. **Day to day.** `docker compose logs -f worker` shows each message as it is handled.
   To update: `git pull && docker compose --profile app --profile https up -d --build`.
   Stop the instance when it isn't needed. The Elastic IP keeps the address.

Redis, Postgres and the API listen only on 127.0.0.1, so Caddy is the only way in from
outside.

## 5. The `messages` table

Added to `schema.sql` on 1 Dec 2026 and applied to the Supabase project the same
day. It's additive: re-running `schema.sql` is safe. It has row-level security on
with no policies, like every other table, so only the server reads it.

## 6. API keys and spend limits (with Faizan)

One Groq key and one Claude key for the team. Share them privately (a password
manager or a direct message), never in the repo: `.env` is gitignored, and
`.dockerignore` keeps it out of the image.

- **Groq** (intents and short replies today): console.groq.com → API Keys. Check the
  rate limits under *Settings → Limits*. **Measured on 1 Dec with the current key:**
  the per-minute token limit was hit after two intent calls in a row. A greeting or
  khata question uses two calls (the intent, then the reply). When the limit is hit,
  the agent answers from the rules within the same second: orders still work, but
  replies are the fixed text. Before the demo, either move the key to Groq's paid
  tier with a spend limit, or keep demo messages about 15 seconds apart.
- **Claude** (Faizan's explanations; optional for intents): console.anthropic.com →
  API Keys, and set a **monthly spend limit** under *Settings → Limits*.

## 7. Putting Claude in front of Groq

Decided 30 Nov: Groq for now. Claude can be put in front without code changes:

```bash
LLM_PROVIDERS=claude,groq          # Claude first, Groq as the retry, then the numbered menu
ANTHROPIC_API_KEY=...
# CLAUDE_NLU_MODEL=claude-haiku-5-5  (default; small and fast)
```

Run `python -m scripts.nlu_eval` before and after to compare
(see `docs/nlu-evaluation.md`).

## 8. For Faizan: sending a reminder

```python
from app.messaging.outreach import send_proactive

result = send_proactive(db, retailer, "Aap ka Surf Excel khatam hone wala hai. 24 piece bhej dein?",
                        decision=decision)   # None = the shop has no app login
```

The message goes into the shop's chat. With `decision`, the shop's "haan" places
exactly that quote. Push notifications to a closed app, gated on an opt-in
(`push_opt_in_at`), are G9's open question.
