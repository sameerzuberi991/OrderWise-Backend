# WhatsApp agent: setup and deployment

How to take the WhatsApp agent from tests to a real phone: Meta, the message
templates, Redis and the worker, the public webhook URL, and the API keys.
Owner: Unaiza. The code is in `app/whatsapp/`; decisions are in
`docs/shared-decisions.md`.

Steps 1 and 2 take Meta days to weeks, so start them first.

## 1. Meta: business, app, number and token

The agent only talks to Meta's **WhatsApp Business Cloud API** (WaSender is not
supported in FastAPI).

1. **Business verification.** In [Meta Business Suite](https://business.facebook.com)
   create a business portfolio, then *Settings → Security Center → Start verification*.
   It asks for the legal business name, address, phone, a website and a document.
   It can take days to weeks. You don't need it for the demo: the test number below
   works without it. You do need it for your own number, a display name, and higher
   sending limits.
2. **App.** At [developers.facebook.com](https://developers.facebook.com) create an app
   (type *Business*) linked to the portfolio, and add the **WhatsApp** product.
   *WhatsApp → API Setup* shows:
   - a **test phone number** and its **Phone number ID** → `WHATSAPP_PHONE_NUMBER_ID`
   - the **WhatsApp Business Account ID** → `WHATSAPP_BUSINESS_ACCOUNT_ID`
   - **To**: add each phone that should receive messages (up to 5 on the test
     number). Add the demo phone, which must match `DEMO_PHONE` in `.env`.
3. **Permanent token.** The token on API Setup expires in 24 hours. Instead:
   *Business settings → Users → System users → Add* (Admin), *Assign assets*
   (the app, and the WhatsApp account with full control), then *Generate token*
   with `whatsapp_business_messaging` and `whatsapp_business_management`, expiry
   *Never*. Put it in `WHATSAPP_TOKEN`.
4. **App secret.** *App settings → Basic → App secret* → `WHATSAPP_APP_SECRET`.
   Without it every webhook POST gets `401`, by design.
5. **Webhook** (once you have a public URL, step 4 or 5):
   *WhatsApp → Configuration → Edit*: callback URL `https://<public host>/webhook`,
   verify token = `WHATSAPP_VERIFY_TOKEN`. *Verify and save*, then subscribe to the
   **messages** field.

Check it: send a WhatsApp message from the demo phone to the test number. The API
log shows the webhook, the worker log shows the message being handled, and the reply
arrives on the phone. If no reply arrives, the worker log shows Meta's error with a
hint, e.g. `131030` for a number not on the allowed list, or `190` for an expired token.

## 2. Message templates

More than 24 hours after a shop's last message, WhatsApp only delivers templates
Meta has approved (G9). Ours are defined once in `app/whatsapp/templates.py`, in
English and Urdu:

| Template | Category | Parameters | Used for |
|---|---|---|---|
| `reorder_reminder` | Utility | shop, the order lines, the total | Faizan's reminder job, with the engine's quote attached: "yes" / "haan" places it |
| `offer` | Marketing | shop, product, the offer | Engine offers (`suggest_discount`); the shop replies by typing an order |

Review the wording in `templates.py` before submitting. Meta reviews the exact text,
and changing it later means submitting again.

```bash
python -m scripts.meta_templates show      # what will be submitted; sends nothing
python -m scripts.meta_templates submit    # needs WHATSAPP_TOKEN and WHATSAPP_BUSINESS_ACCOUNT_ID
python -m scripts.meta_templates status    # APPROVED / PENDING / REJECTED, per language
```

Review usually takes minutes to a day. Meta may move `reorder_reminder` to Marketing
if it reads it as promotional; that changes the price per message, not the code.

**For Faizan, sending a reminder:**

```python
from app.whatsapp import outreach, templates

language = outreach.preferred_template_language(retailer.phone)          # "en" or "ur"
template = templates.reorder_reminder(retailer.name, decision, language)
result = outreach.send_proactive(retailer, template, decision=decision)  # None = not opted in
```

`send_proactive` skips shops without `whatsapp_opt_in_at`. It sends free text instead
of the template only when you pass `text=` and the shop wrote to us in the last 24
hours. If the free text is refused, it falls back to the template.

## 3. Redis and the Celery worker

Messages are handled on a Celery worker, and conversations live in Redis
(`wa:conv:{phone}`, `wa:seen:{wamid}`).

```bash
docker compose up -d redis                                # Redis on localhost:6379
# in .env: CELERY_EAGER=false
celery -A app.celery_app worker --loglevel=info           # macOS / Linux
celery -A app.celery_app worker --loglevel=info --pool=solo   # Windows: the default pool doesn't run there
```

On Windows without Docker Desktop, use a free managed Redis (e.g. Upstash) for both
development and the demo. Managed Redis uses TLS, so the URL starts `rediss://` and
needs `?ssl_cert_reqs=required` at the end for Celery:
`REDIS_URL=rediss://default:PASSWORD@HOST:6379/0?ssl_cert_reqs=required`.

`CELERY_EAGER=true` still works for quick local runs. Messages are then handled
inside the webhook request, so no Redis or worker is needed for Celery. The
conversation itself still needs Redis.

## 4. A public URL in development: a tunnel

Meta needs an HTTPS URL. Until the server in step 5 exists, tunnel to your laptop:

```bash
winget install --id Cloudflare.cloudflared            # Windows (brew install cloudflared on macOS)
uvicorn app.main:app --port 8000                       # in one terminal
cloudflared tunnel --url http://localhost:8000         # in another: prints https://<random>.trycloudflare.com
```

Use `https://<random>.trycloudflare.com/webhook` as the callback URL in step 1.5.
The address changes every time cloudflared restarts, so re-save it in Meta each time.
ngrok's free plan gives one fixed domain (`ngrok http --url=<name>.ngrok-free.app 8000`)
if re-saving gets tiresome.

## 5. Deployment: AWS EC2 with Docker

One server runs Redis, the API and the worker (`docker-compose.yml`, profile `app`)
behind Caddy, which gets a free HTTPS certificate on its own (profile `https`). The
database stays on Supabase.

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
   Fill in `DATABASE_URL`, `JWT_SECRET`, `GROQ_API_KEY`, the `WHATSAPP_*` values,
   `DEMO_LOGIN=false`, and `DOMAIN=13-232-10-5.sslip.io`. Docker Compose reads
   `DOMAIN` from the same file. Keep `ENV=development` until after the 7 Dec demo,
   because production hides `/dev/simulate`, which is the demo backup.
4. **Start.**
   ```bash
   docker compose --profile app --profile https up -d --build
   curl https://$DOMAIN/health          # {"ok":true,"database":"up"}
   ```
   Then set the Meta callback URL to `https://<DOMAIN>/webhook` (step 1.5).
5. **Day to day.** `docker compose logs -f worker` shows each message as it is handled.
   To update: `git pull && docker compose --profile app --profile https up -d --build`.
   Stop the instance when it isn't needed. The Elastic IP keeps the address.

Redis, Postgres and the API listen only on 127.0.0.1, so Caddy is the only way in from
outside.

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
