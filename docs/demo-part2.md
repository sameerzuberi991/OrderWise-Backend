# Demo part 2 (7 Dec 2026): the engine, a reorder reminder and a discount, each with its explanation

Presenter: Faizan. About 4 minutes, straight after Unaiza's part 1 (`docs/demo-part1.md`), same
shop (*Bismillah Kiryana Store*, a **gold** customer) and same login. Sameer's reconciliation
follows.

The point to land: **the engine decides, the language model only words the decision.** Prices,
offers, the price floor and reminder dates come from deterministic code with unit and property
tests. The explanation is written from the logged decision trace and checked against it.

## The day before

- [ ] `python -m app.seed` (resets orders, offers, stock, the chat and reminders). After a
      re-seed every usual item of Bismillah's is due in 7 days and reminded 2 days before.
- [ ] `pytest tests/engine` passes (pricing rules, floor property test, reminders, explainer).
- [ ] `GROQ_API_KEY` is set and `EXPLAINER=llm` (the default). Without a key the explanations
      fall back to the fixed template wording: the demo still works, only less natural.
- [ ] Log in as the distributor in a second browser window (or a private window). Open
      `http://localhost:8000/docs` → **Authorize** with the distributor's token, for step 5.
- [ ] Read the reminder date: retailer **Home** → *Reorder suggestions* → **Why?** says
      "you may run out around *X*". The reminder is due on *X minus 2 days*. Write it down.
- [ ] Clear any waiting quote in the chat: send `nahi`.

## The script

Steps 1 to 4 in the retailer's **Chat** tab (or the distributor's **Simulator**). The quote lines
and totals are fixed text; only the explanation sentence is worded by the model, so it may vary a
little.

| # | Do this | What appears | Point to make |
|---|---|---|---|
| 1 | Type `5 ketchup chahiye` | Quote at Rs 550 each, total Rs 2,750, and: *"Bas 1 aur National Tomato Ketchup 800g le lein to har piece pe Rs 27.50 kam ho jayenge."* | The engine knows the 5% offer starts at 6 and says exactly how close the shop is (a near miss in the trace). Send `nahi` |
| 2 | Type `7 ketchup bhej do` | `7 piece × ~Rs 550~ Rs 522.50 = Rs 3,657.50`, `Offer: 5% off ketchup, 6 or more (-Rs 192.50)`, and why: *"Aap ne … 6 ya zyada order kiya, isliye discount laga diya gaya."* | **The discount, with its explanation.** Offer matching and conflict resolution are rules, not the LLM |
| 3 | Type `bhai thora kam kar do` | The same per-piece rate, and that a lower rate can't be given in the chat | Haggling never goes below the price; the floor is enforced in code and never shown to the shop. Negotiation is FYP-II (Phase 3). Send `nahi` |
| 4 | Type `میرے لیے ۷ کیچپ` | The same quote in Urdu script, and the explanation in Urdu script | The explainer replies in the shop's own script. Numbers are copied, never re-computed: any new number makes it fall back to the template |
| 5 | In `/docs`, run **POST /dev/run-reminders** with `{"retailer_id": <Bismillah's id>, "as_of": "<the date you wrote down>"}` | `{"checked": 1, "sent": 1, …}`, and in the retailer's chat a message: *"Assalam o Alaikum Bismillah Kiryana Store! Lagta hai aap ka yeh stock … tak khatam ho jayega:"* with the items at their usual quantities, any per-piece discount, the total, and *"Order karna ho to bas haan likh dein"* | **The reorder reminder.** The 09:00 Celery job, run "as of" a day: the median gap between past orders predicts the run-out date, and the reminder goes 2 days before. Running it again sends nothing (one reminder per item and due date) |
| 6 | Reply `haan` in the chat | `✅ Order #… confirm ho gaya.` at the reminder's prices | The reminder's quote is waiting, so one word orders it. The order carries the quote's `trace_id` |
| 7 | In the distributor window open **Traces**, set *Decision* to *Assist order* (or *Send reminder*) and open the newest | What the shop was told, the model or *template* that worded it and the prompt version, the rules fired in order (e.g. `list_price:50`, `offer_match:1`, `offer_pick:1:best_single`, `floor_ok:50`), the outcome, and every input (prices, offers, stock, the shop's segment) | **Every decision is logged** with enough to replay it, and the explanation can be checked against it. These traces are the dataset for the FYP-II LLM-as-judge evaluation (decision correctness, explanation faithfulness) |

If there's time, in the retailer's **Home**: the *Offers* panel (the same offers the chat applies,
filtered to what this gold shop can use, e.g. Rs 30 off Danedar tea at 4 or more) and **Why?** on a
reorder suggestion.

Two more refusals, both from the engine and explained, if asked:
`12 rose syrup chahiye` (the stock has expired, so it's left out, with the reason) and
`2 carton cement chahiye` (*"cement" hamare paas stock mein nahi hai*).

## If something goes wrong

| Symptom | What to do |
|---|---|
| Explanations read like the fixed template | Groq is slow, down or rate-limited, or the model's answer failed the check; the template is the designed fallback. Say so: it is the graceful-degradation requirement |
| `run-reminders` says `"sent": 0` | The date is before the reminder day, or the reminder was already sent for that due date. Use a later `as_of`, or re-seed |
| `"checked": 0` | Wrong `retailer_id`, or the shop has not opted in (every seeded shop has) |
| The reminder isn't in the chat | Refresh the Chat page (Redis push not running); it is stored either way |
| `4 danedar chai` lists three teas | That is the agent asking rather than guessing; reply `1` |
