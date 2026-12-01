# Demo part 1 (7 Dec 2026): ordering on WhatsApp in mixed Urdu and English

Presenter: Unaiza. About 3 minutes. A kiryana shop (*Bismillah Kiryana Store*, the
seeded demo retailer) orders over WhatsApp the way shopkeepers actually type. Then
Faizan's part (reminders, a discount) and Sameer's (invoice reconciliation) follow.

The same script runs in CI with the rules fallback (`tests/whatsapp/test_demo_part1.py`),
so if it passes, the backup works even with Groq down.

## The day before

- [ ] `python -m app.seed` on the database the demo uses, with `DEMO_PHONE` set to the
      demo phone's number. Re-seeding resets stock, orders and the khata.
- [ ] `pytest tests/whatsapp/test_demo_part1.py` passes.
- [ ] Live path: the server (or tunnel) is up, Meta's callback URL points at it, the
      demo phone is on the test number's allowed list, and a "salam" gets a reply.
- [ ] Backup path: the web app's **Simulator** tab (distributor login) answers
      "AOA bhai". It runs the same agent through `POST /dev/simulate`, so nothing is
      sent to WhatsApp, but orders are real and show up on the dashboard.
- [ ] Clear the demo phone's conversation: send "nahi" if a quote is waiting, or wait
      24 hours. Or delete the Redis key `wa:conv:923…`.
- [ ] Record a screen video of the full run as the last resort.

## The script

Type these on the demo phone, or in the simulator. Wording from Groq varies a little;
quotes, totals and receipts are fixed text and always look like this.

| # | Shopkeeper types | Agent answers | Point to make |
|---|---|---|---|
| 1 | `AOA bhai` | Greets *Bismillah Kiryana Store* by name, offers *1* to repeat the last order or *khata* for the balance | The number is the identity: no app, no login |
| 2 | `Bhai 2 carton surf aur ek carton dalda chahiye, jaldi bhej dena` | `Aap ka order:`<br>`1. Surf Excel 1kg: 24 piece × Rs 780 = Rs 18,720`<br>`2. Dalda Cooking Oil 1L: 12 piece × Rs 620 = Rs 7,440`<br>`Total: *Rs 26,160*`, then the confirm prompt | Code-switched text → structured intent; "surf" and "dalda" matched to SKUs; cartons turned into pieces with each product's carton size (G3); prices come from the engine, never from the LLM |
| 3 | `haan` | `✅ Order #… confirm ho gaya. Total: *Rs 26,160*.` | Nothing is ordered before "haan" (G2). The order appears on the distributor dashboard |
| 4 | `میرا کھاتہ کتنا ہے؟` | The khata balance, in Urdu script | Urdu script in, Urdu script out |
| 5 | `wohi pichla order bhej do` | The same quote again, waiting for an answer | "Same as last time" without retyping |
| 6 | `nahi` | `Theek hai, order cancel kar diya.` | Cancelling is just as easy |

If there's time, show an unclear product: `2 carton masala chahiye` → three numbered
masala options → reply `1` → quote. The agent asks rather than guesses
(G10: a match is only taken at ≥ 0.90 similarity).

In the simulator, the grey line under each reply shows what the agent understood,
for example `Roman Urdu · order · waiting for haan / nahi`.

## If something goes wrong

| Symptom | What to do |
|---|---|
| No reply on the phone | Switch to the simulator. Afterwards, check `docker compose logs worker` for Meta's error |
| Replies are the fixed menu text instead of natural text | Groq is down, slow or rate-limited (the free tier allows only a few calls a minute: leave about 15 s between messages). The order flow still works on the rules (steps 2, 3, 5, 6 are unchanged) |
| "not registered with this distributor" | `DEMO_PHONE` doesn't match the phone; re-seed with the right number |
| A quote from earlier is still waiting | Send `nahi` first |
