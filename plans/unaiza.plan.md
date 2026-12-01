# Unaiza — backend plan

**Role:** WhatsApp / NLU Lead (proposal §9, Table 2); since 1 Dec 2026 the channel is
the OrderWise app's own chat, not WhatsApp (plan of 1 Dec; `docs/shared-decisions.md`).
**You own:** the in-app chat channel (was the WhatsApp Business Cloud API integration), the message-ingestion layer,
code-switched (Urdu / English / Roman Urdu) intent extraction, product resolution,
and the multi-turn dialogue (including negotiation dialogue).
**Frontend counterpart:** [`unaiza.plan.md`](https://github.com/sameerzuberi991/OrderWise-Frontend/blob/main/plans/unaiza.plan.md) in `OrderWise-Frontend`.

---

## Decided on 29 Nov 2026 (applies to you)

All proposals were accepted; the full record is in `docs/shared-decisions.md`.
Already in the code: the `confirm` / `cancel` intent types, `products.pack_size`,
`retailers.whatsapp_opt_in_at`, and `decide(intent, retailer, db)`.

- **Confirmations (G2):** “haan / theek hai” → `confirm`, “nahi” → `cancel`. Keep an
  `awaiting_confirm` stage in the Redis session; place the order only after `confirm`.
- **Units (G3):** convert dozen, peti, carton and “adha” to **pieces** with
  `products.pack_size` before calling the engine. If `pack_size` is NULL, ask back.
- **Opt-in and the 24-hour window (G9):** only message shops with `whatsapp_opt_in_at`
  set; keep `last_inbound_at` in the session to choose free text or a template.
- **Product matching (G10):** pick the embedding model first; then Sameer adds
  `product_aliases.embedding vector(N)`. Accept matches at ≥ 0.82, otherwise ask back.
- **Intent model:** Claude with structured output, Groq fallback, numbered menu if both fail.
- **Meta:** submit `reorder_reminder` and `offer` templates (English and Urdu) now; Meta
  Cloud API only (no WaSender in FastAPI); a cloudflared tunnel for the webhook in development.
- **Redis:** `docker compose up -d redis` locally, a free managed Redis for the demo.
- **NLU test set:** about 150 labelled messages; agree the accuracy target with the supervisor.
- **Demo part 1 (7 Dec):** a retailer orders on WhatsApp in mixed Urdu/English; rehearse
  on the web simulator as the backup.

---

## Status on 1 Dec 2026 (after the switch to in-app messaging)

The channel changed from WhatsApp to the app's own chat. The WhatsApp version of
today's work (Meta sender, templates, opt-in and the 24-hour window) is in git as
commit `92a3268`.

Built and tested: the in-app channel (WebSocket `/messages/ws` with its login in the
first frame, `GET`/`POST /messages`, the `messages` table, applied to Supabase,
dedupe, live push over Redis pub/sub), and everything below it unchanged: Redis
session, Celery, intents (Groq, rules fallback, Claude optional), products and
units, quotes, "haan" / "nahi", reminders through `send_proactive`, the 164-message
NLU test set and its results, the Docker deployment files, and the demo-part-1
runbook with a rehearsal test. The web app has a retailer **Chat** tab; the
distributor's simulator runs the same agent.

Still needs you (it can't be done from the code):
1. Real Redis for the live push: `docker compose up -d redis`, or a managed one
   (`docs/messaging-setup.md` §2). The fakeredis stand-in doesn't carry pub/sub.
2. G9: confirm `push_opt_in_at` (and push notifications) with Faizan and the supervisor.
3. G8: agree what `orders.source` should say for chat orders (still `whatsapp`) with Sameer.
4. Start the EC2 server, or a tunnel until it exists (§3, §4).
5. Share the Groq and Claude keys with spend limits, with Faizan (§6).
6. Agree the NLU accuracy target with the supervisor (`docs/nlu-evaluation.md`).
7. The FYP-I submission documents still describe WhatsApp: agree the channel change
   with the supervisor, then update them.
8. Rehearse demo part 1 (`docs/demo-part1.md`).

---

## Project phases (whole team)

| # | Phase | When | Goal |
|---|-------|------|------|
| 0 | Foundation | Aug – Sep 2026 | Proposal defended, literature review, SRS/SDS, FastAPI + TypeScript skeletons, shared interfaces agreed |
| 1 | Retailer slice build | Oct – Nov 2026 | Each module's v1 built in isolation against agreed interfaces |
| 2 | Integration & FYP-I defense | Dec 2026 | Retailer vertical slice working end-to-end, live demo |
| 3 | Negotiation & distributor | Jan – Feb 2027 | Engine v2 (negotiation), distributor features |
| 4 | Mobile, robustness, evaluation | Mar – Apr 2027 | Mobile app + offline sync, code-switch hardening, LLM-as-judge built |
| 5 | Prove it & wrap up | Apr – May 2027 | Run evaluation, testing, manuals, final report, final defense |

Phases run in this order. Phase 2 cannot start until each member's Phase 1
interfaces are stable.

---

## Where the code is today

- `routes/webhook.js` holds a working WhatsApp order bot with a **numbered menu**:
  reorder last, new order, usual basket, browse catalogue, cart editing, confirm.
- `services/conversation.js` has **rule-based parsing**: quantities, line-number
  picks, name matching. There is no LLM and no Urdu/Roman Urdu understanding.
- `services/whatsapp.js` supports **Meta Cloud API** and **WasenderAPI** (an
  unofficial gateway). The proposal specifies the **Meta WhatsApp Business Cloud API**.
- Sessions live **in memory**, so a restart wipes every conversation.
- Webhook verification and WaSender signature checks exist, with tests in
  `test/webhook.test.js` and `test/conversation.test.js`.
- The stack is Node + Express. Per the proposal, the backend moves to **FastAPI
  (Python)**.

---

## Phase 0 — Foundation (Aug – Sep 2026)

- [x] Proposal finalization & defense (Aug)
- [ ] Literature review: code-switched NLU, WhatsApp Business API (Sep)
- [ ] **Start Meta Business verification and the WhatsApp Business Cloud API setup
      now.** Approval and message-template review take weeks and block Phase 1.
      *(Steps: `docs/messaging-setup.md` §1.)*
- [ ] Write the **WhatsApp agent + NLU** sections of the SRS/SDS
- [x] Define the `Intent` schema with Faizan (see *Interfaces*)
- [x] *Suggested owner (unassigned in the proposal, confirm as a team):* **FastAPI
      project skeleton.** Includes app layout, config, Postgres connection, and a
      port of the webhook handshake, signature checks and inbound-payload
      normalization from `routes/webhook.js`. You're the first consumer of it.

**Done when:** a FastAPI service receives and replies to a WhatsApp message, and
the `Intent` schema is agreed.

## Phase 1 — WhatsApp Business API integration (Oct – Nov 2026)

- [ ] Send and receive on the Meta Cloud API with the approved business number
      *(Code built 1 Dec; live once `WHATSAPP_TOKEN` and the webhook are set.)*
- [x] Webhook security: verify `X-Hub-Signature-256` on every POST
- [ ] **Message templates.** Get templates approved for reorder reminders and offers.
      WhatsApp only allows free-form messages within 24 hours of the retailer's last
      message, so Faizan's proactive reminders *need* templates.
      *(Written in `app/whatsapp/templates.py`; submit with `scripts/meta_templates.py`.)*
- [x] Move session state from memory to **Redis**
- [x] Respond fast, process async: acknowledge the webhook immediately and handle
      the message on **Celery** (NFR: webhook bursts)
- [x] Handle status callbacks (delivered/read) and ignore echoes of your own messages
- [x] Port the existing numbered-menu flow to Python as the **fallback path**
- [x] Port the existing tests to pytest

## Phase 2 — Code-switched intent extraction + FYP-I (Dec 2026)

- [x] Claude with structured JSON output: message → `Intent`
      *(Groq first since 30 Nov; Claude in front with `LLM_PROVIDERS=claude,groq`.)*
      (`order | reorder | price_query | negotiate | khata_query | greeting | other`,
      plus line items and the detected language/script)
- [x] **Product resolution with pgvector.** Embed product names and aliases
      (Roman Urdu spellings, brand shorthand) and resolve free text to SKUs.
- [x] Units and shorthand: "2 dozen", "1 peti", "carton", "adha", Urdu numerals
- [x] Build a **labelled test set** of realistic messages (Urdu script, Roman Urdu,
      English, mixed) and track intent and item accuracy
- [x] Groq fallback when the Claude budget or availability is a problem
- [x] Integrate with Faizan's engine: intent in, then render the engine's decision
      and explanation as the reply
- [ ] FYP-I demo: a retailer places an order over WhatsApp in code-switched language
      *(Runbook `docs/demo-part1.md`; rehearsed in `tests/whatsapp/test_demo_part1.py`.)*

**FYP-I deliverable:** a working WhatsApp agent that turns code-switched messages
into structured orders through the WhatsApp Business API.

## Phase 3 — Multi-turn negotiation dialogue (Jan – Feb 2027)

- [ ] Negotiation dialogue state: track the offer, counter-offer and round across turns
- [ ] Recognize haggling phrases ("thora kam karo", "last price?", "itna nahi") and
      accept/reject
- [ ] Hand every price decision to Faizan's engine. **The dialogue never invents a
      price.**
- [ ] Render counter-offers and explanations in the language the retailer used

## Phase 4 — Code-switch robustness (Mar – Apr 2027)

- [ ] Grow the test set: spelling variation, typos, mixed scripts, multi-item messages
- [ ] Graceful degradation: when the LLM is down, fall back to the numbered menu
- [ ] Latency: replies within a few seconds under normal load (NFR)
- [ ] Refine the dialogue based on traces from Phase 2–3 testing

## Phase 5 — Final testing & docs (Apr – May 2027)

- [ ] End-to-end tests of the WhatsApp flows, and bug fixes
- [ ] Your module's parts of the Testing Manual, User Manual and final report
- [ ] Final defense demo

---

## Interfaces

**You provide:**
- `Intent` — `{ type, items: [{ product_id | query, qty, unit }], language, raw_text }`
- `send_message(phone, text | template)`, used by Faizan's reminder jobs
- Conversation/session state in Redis

**You depend on:**
- **Faizan:** `decide(intent, retailer_context, db) -> Decision`, with its explanation text
- **Sameer:** retailer identity and auth (phone → retailer), and khata data for
  khata queries

*Suggested owner (unassigned in the proposal):* **deployment of the public webhook
endpoint** (AWS ECS/EC2 + Docker). You need a stable public URL for Meta first.
*(Confirmed yours. `Dockerfile`, `docker-compose.yml` profiles `app` and `https`,
`deploy/Caddyfile`; steps in `docs/messaging-setup.md` §5.)*
