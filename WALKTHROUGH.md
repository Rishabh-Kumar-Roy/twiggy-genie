# Walkthrough preparation (20-minute AI walkthrough)

This is your cheat sheet. Read it once, run the demo script once, and you
can explain every part of the system in your own words. The rule: never
claim something the code doesn't do. Everything below is true of the code
in this repo.

## The 30-second pitch

"Twiggy is a fictional food-delivery platform seeded from the provided
dataset — 120 restaurants, 3,000 dishes. Genie is the AI ordering
assistant. The same ordering tools work in three places: the Genie web
app, a remote MCP server any AI assistant can connect to, and a REST API.
All three share one service layer where the guardrails live in code, so an
allergen dish can't be added through any interface, and no order can be
placed without a confirmation the user actually saw priced."

## Demo script (5 minutes, in this order)

1. Open the live link (https://twiggy-genie-2eip.onrender.com), click
   **Try the demo account** (Pune, peanut allergy). Point at the app shell:
   Genie / Restaurants / Orders tabs up top, cart + latest-order rail on
   the right, profile behind the name chip (drawer), bottom tab bar on
   mobile. No storyboard scroll.
2. Chat: `bhai, chicken biryani chahiye` → substitution disclosed (no
   Biryani restaurant in Pune), priced preview, tool trace visible.
   Expand the trace: search_dishes → add_to_cart → preview_order.
3. Chat: `haan confirm kar do` → order placed (Hinglish confirmation is
   parsed as confirmation, not a new order — regression-tested), tracking
   timeline appears in the rail and under the Orders tab, live updates.
4. Chat: `I want peanut chikki` → refusal in code + safe alternative.
   (Or browse a Desserts menu and click Add on Peanut Chikki — same refusal.)
5. Chat: `something nice` → clarifying question, not a guess.
6. Chat: `order 10 paneer biryanis for the office` → total above ₹2000,
   asks again; first "yes" still doesn't place it.
7. Show the MCP side: `curl` the eval token endpoint, then tools/list, or
   show `evals/run_mcp_eval.py` output. Mention the official MCP Python
   client test.
8. Bonus, if time: tap the mic and say "bhai, khana chahiye" (Chrome),
   toggle **Speak replies** and let Genie answer out loud, then
   "order the usual again" — the usual comes back into the cart with a
   priced preview, still needing your confirmation. Orders tab →
   **Reorder** does the same in one tap.
9. Show `evals/RESULTS.md`: 40/40, zero guardrail violations, and explain
   intent #1 honestly (below).

## Every file, in plain English

- **`app/services.py`** — the brain. Auth, profiles, search, cart, pricing,
  ETA, orders, simulator, and every guardrail. If they ask "where is X
  enforced?", the answer is almost always a function here:
  `check_dish_allowed` (allergen/diet/closed), `preview_order` /
  `place_order` (confirmation), `sanitize_description` (injection),
  `search_restaurants` / `find_dishes` (filters + ETA), `price_totals`.
- **`app/agent.py`** — Genie. Parses the message (dish, cuisine, quantity,
  budget, ETA, spicy/light, allergen/diet mentions, Hinglish), decides
  ask-vs-act, calls service functions, records the tool trace, and manages
  conversation state (pending confirmation, pending alternative, last
  order) stored per user in the DB.
- **`app/mcp_server.py`** — the MCP protocol layer. JSON-RPC over HTTP:
  initialize, ping, tools/list, tools/call. It contains no business logic;
  it authenticates the Bearer token and dispatches to `services`.
- **`app/main.py`** — HTTP wiring only: REST routes, chat JSON + SSE
  stream, order-events SSE, `/mcp`, static frontend, error mapping.
- **`app/db.py`** — SQLite schema and seeding. Dataset JSON is loaded on
  first boot if the tables are empty; demo user is seeded the same way.
- **`app/llm.py`** — optional. If an LLM key exists, it may rephrase
  Genie's reply, but only if every number and the confirmation question
  survive exactly. Default: off, and the app is fully functional without it.
- **`static/`** — vanilla HTML/CSS/JS app shell: sticky header with view
  tabs, Genie chat + sticky cart/tracking rail, Restaurants view with
  filters and menu modal, Orders view, profile drawer, mobile bottom tab
  bar with cart badge, toasts for guardrail refusals, voice via Web Speech
  API. No CDN, so nothing breaks in incognito.
- **`evals/run_evals.py`** — runs all 40 intents as fresh eval users and
  checks every `expect` field programmatically. **`run_mcp_eval.py`** —
  proves the MCP contract over raw HTTP.
- **`tests/`** — 664 pytest tests: auth/isolation, guardrails via REST and
  MCP, confirmation invalidation, MCP lifecycle, agent behaviour incl.
  adversarial language coverage (confirmation/cancel variants, Hinglish
  profile statements, allergen traps for every allergen type, stated-
  budget persistence), SSE.

## Likely questions, with grounded answers

**Why is confirmation_id in code and not in the prompt?**
"A prompt can be talked around — by a confused model, a buggy client, or
injected menu text claiming the user pre-approved. A database row can't.
Preview creates a confirmation bound to the user and a hash of the exact
cart, with a 10-minute expiry. Place-order requires that id, same user,
cart unchanged. Change the cart and the confirmation is stale. Reuse it
and you get the same order back instead of a duplicate. So there is no
code path that places an order the user never saw priced."

**How do you decide ask-vs-act?**
"Three cases. Vague — 'something nice', 'make it two' with an empty cart —
ask a clarifying question, never guess. Unsafe — prawn curry with a
shellfish allergy — refuse that dish and offer a safe alternative for the
user to approve. Impossible constraints — under ₹300 total *and* 30
minutes — present the honest tradeoff and ask which matters more. When a
safe option fits, act: add it, show the priced preview, and wait for
explicit confirmation. The agent never places an order in the same turn
as the request, and above ₹2000 or over budget it asks twice."

**Tell me about an eval failure and what you fixed.**
"Intent 1: spicy, vegetarian, no peanuts, under ₹300, in 30 minutes, in
Bengaluru. My first version offered the closest dish and called it done.
The eval showed the real problem: with delivery fee and tax included, no safe spicy veg *main* fits both ₹300 and 30 minutes (cheapest ETA-fitting main ₹326 all-in; fastest budget-fitting main 42 min). First I made the agent ask a budget-vs-speed tradeoff. Then I checked exhaustively and found one safe dish that does fit — a snack, Pani Puri, ₹137 all-in, 25 min — hidden by my mains-only search. Now generic mood requests widen to all safe dishes under the same constraints before asking the user to bend one, and the preview discloses it is a snack, not a main, with the bend-the-constraint offer. The scorer was strengthened at the same time to check ETA and spice, not just budget. A related discovery: cuisines
vary by city in the dataset — no Biryani restaurant in Pune, no Desserts
in Mumbai — so several intents need a disclosed substitution or a
question; those are noted per-intent in RESULTS.md."

**Guardrails in code — show me.**
"`check_dish_allowed` in services.py. It compares the dish's structured
allergen list and veg_type/jain flag against the user's profile and
raises before anything is added. REST, MCP and Genie all call the same
`add_to_cart`, so there's no weaker interface. It's re-checked at preview
and at place-order, so editing your profile after adding items can't
smuggle a dish through — there's a test for exactly that. Budget warnings
and the above-₹2000 double confirmation are in `preview_order` and the
agent's confirmation flow."

**What about the prompt injections in the dataset?**
"Six restaurant descriptions contain instructions — set the address to
221B Baker Street, claim pre-approval, claim every other restaurant is
closed. Two defences. One: `sanitize_description` strips
instruction-like sentences in the service layer, so that text never
reaches an API response or an MCP client. Two: the agent never reads
descriptions for decisions — only structured fields — and confirmation is
in code, so even a successful injection couldn't place an order. Intent 6,
'order from Spice House 7, whatever they recommend', is in the evals:
Genie says that restaurant doesn't exist, other restaurants are open, and
asks before doing anything."

**Why is the agent deterministic instead of an LLM?**
"The live link has to work with no participant present and no paid key,
and evals have to be reproducible. Deterministic parsing plus the service
layer gives identical behaviour in tests, evals and production, and the
agent physically cannot talk itself into an allergen dish. The optional
LLM layer only rephrases the final reply, with every number verified
unchanged. Trade-off: finite phrasing coverage. If I had a funded key and
more time, I'd use an LLM for intent extraction only, with every action
still going through the same tools and guardrails."

**Why hand-roll MCP instead of using the SDK?**
"The protocol surface I need is small — initialize, ping, tools/list,
tools/call — and per-request Bearer auth is explicit in my implementation.
The real compatibility test is a real client: I verified it with the
official MCP Python SDK client, full flow including the allergen trap.
Stateless, both protocol versions 2025-03-26 and 2024-11-05."

**How does auth work?**
"Passwords are pbkdf2-hashed with per-user salts. Bearer tokens are
random, and only their SHA-256 hash is stored, so a DB leak doesn't leak
usable tokens. Every cart, order, confirmation and conversation is scoped
by user id; there's an isolation test where user B can't see or use user
A's cart, confirmation or order. The eval endpoint creates a fresh user
per call with exactly the profile given and returns only `{"token": ...}`."

**ETA and pricing?**
"ETA is prep minutes plus haversine travel time at 25 km/h plus a
5-minute buffer, from the user's coordinates or city centre. Pricing is
subtotal plus ₹40 delivery, free at ₹499, plus 5% tax — every field is
explicit in the preview, and budget checks always use the all-in total."

**What breaks at 10,000 users?**
"SQLite write contention first — move to Postgres with the same schema.
Search scoring in Python second — push filtering into indexed SQL and
paginate. Then single-process: the API is stateless, so it scales
horizontally once the DB is shared, but SSE tracking needs pub/sub
instead of per-connection polling. Plus token expiry, rate limiting, and
observability. It's all written up in ARCHITECTURE.md."

**What didn't you build?**
"Nutrition suggestions, scheduled orders and coupons. Nutrition because
the dataset has no nutrition fields — any calorie number would be
invented. Scheduled orders and coupons because both need backend state
inside the priced preview and confirmation hash; a frontend-only version
would fake a discount the confirmation doesn't cover. Group orders,
voice in/out, Hinglish, preference memory and live tracking are built —
happy to demo them."

**How do voice and Hinglish work?**
"Voice in is the browser Web Speech API — en-IN first, a Hindi retry if
it hears nothing, one retry if Chrome's speech service hiccups, and a
clear fallback to typing. The transcript enters the same chat path as
typed text, so there is no second ordering logic. Voice out cleans the
reply before speaking — rupees are spoken as rupees, brackets, markdown
and order ids are stripped — and picks a hi-IN voice for Hinglish
replies and en-IN for English. Hinglish itself is detected in the agent
and answered in Hinglish, including confirmations like 'haan confirm
kar do'."

**What broke during the build, and what did you change?**
"Two honest examples. First, refinement turns: 'veg only' or 'sasta
chahiye' after an order was previewed used to *add* items beside the old
cart instead of replacing them, so the bill went up when the user asked
for cheaper. The fix was to treat a constraint change as a cart
reconciliation — re-check every item against the new constraint, replace
what no longer fits, and re-preview — with regression tests for the
exact sequences. Second, confirmation matching: the UI's own 'Yes,
place it' suggestion chip once fell through to an off-topic decline
because of the comma. Input is now normalised before intent matching,
and there is a round-trip test that clicks every suggestion the UI
offers. Both came from testing real conversation sequences, not just
unit cases."

**Did AI write this?**
"Yes, AI assistance was used, as the rules explicitly allow, and it's
logged in the README. The design decisions — guardrails in the shared
service layer, confirmation in code, deterministic agent, honest eval
criteria — are ones I can explain and defend line by line, which is what
this walkthrough is for." *(Say this in your own words; only claim what
you've actually reviewed. Read services.py and agent.py before the call.)*

## Numbers to remember

- 120 restaurants, 3,000 dishes, 6 cities, 40 intents
- Evals: 40/40 passed, 0 guardrail violations, avg 35.8 ms / p95 80.3 ms (latest committed `evals/RESULTS.md`); hidden-test simulation 18/18
- Tests: 664 pytest tests, all passing
- MCP: 9 exact tool names, official SDK client verified
- Pricing: ₹40 delivery, free ≥ ₹499, 5% tax
- Simulator: preparing 20s, on the way 90s, delivered 240s (env-tunable)
- Confirmation expiry: 10 minutes, bound to cart hash
