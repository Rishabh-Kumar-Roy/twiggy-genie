# Twiggy Genie — Architecture

## The one-sentence design

Three interfaces (web chat, MCP tools, REST) sit on top of **one shared
service layer** where every business rule and guardrail lives in code, so
no interface — and no prompt — can bypass them.

```mermaid
flowchart TD
    subgraph Clients
        WEB[Genie web app<br/>streaming chat + cart + tracking]
        MCPCLIENT[Claude / ChatGPT / Cursor<br/>MCP client]
        EVAL[Organiser evals<br/>POST /api/eval/token]
    end
    subgraph FastAPI["One FastAPI service"]
        REST[REST API<br/>/api/...]
        CHAT[Genie agent<br/>deterministic NLU + tool trace]
        MCP[MCP server<br/>POST /mcp Streamable HTTP]
        SVC[Service layer<br/>auth · search · cart · orders<br/>GUARDRAILS IN CODE]
        DB[(SQLite<br/>users · tokens · carts<br/>orders · confirmations)]
        DATA[Provided dataset<br/>120 restaurants · 3,000 dishes]
    end
    WEB --> REST
    WEB --> CHAT
    MCPCLIENT --> MCP
    EVAL --> REST
    EVAL --> MCP
    REST --> SVC
    CHAT --> SVC
    MCP --> SVC
    SVC --> DB
    DATA -->|seed on first boot| DB
```

## Modules

| File | Responsibility |
|---|---|
| `app/main.py` | HTTP surface only: REST routes, Genie chat + SSE streams, MCP endpoint, static frontend, error mapping. No business rules. |
| `app/services.py` | The core: auth/tokens, profiles, search, menus, cart, pricing, ETA, preview/confirmation, orders, simulator, sanitization, and all guardrails. |
| `app/agent.py` | Genie: deterministic intent parsing, conversation state, clarification/confirmation logic, Hinglish, tool trace. Acts only through `services`. |
| `app/mcp_server.py` | MCP JSON-RPC (Streamable HTTP): initialize, ping, tools/list, tools/call. Dispatches to `services`. |
| `app/db.py` | SQLite schema, dataset seeding, demo user seeding. |
| `app/llm.py` | Optional LLM reply rephrasing with numeric verification; off by default. |
| `static/` | Vanilla HTML/CSS/JS. No CDN, works offline/incognito. |

## Data model

| Table | Contents |
|---|---|
| `users` | id, name, email (unique), pbkdf2 password hash, address, city, lat/lng, diet, allergens (JSON), budget |
| `tokens` | SHA-256 hash of each Bearer token → user. Raw tokens are never stored. |
| `restaurants` / `dishes` | Seeded from the provided dataset, ids preserved exactly (`R001`–`R120`, `D0001`–`D3000`). |
| `cart_items` | (user, dish) → quantity. Multi-restaurant carts allowed. |
| `confirmations` | confirmation_id, user, cart hash, preview JSON, expiry, used-at, order id. |
| `orders` | items snapshot (JSON), totals, ETA, address, manual simulator stage, created-at. |
| `conversations` | per-user agent state (pending confirmation/alternative, last dish/order). |

## Request flows

**Ordering (any interface):**
search → menu → add_to_cart (guardrails checked) → preview_order (priced
summary + confirmation_id) → user explicitly confirms → place_order
(confirmation validated, guardrails re-checked, cart cleared) →
track_order (simulator status, SSE push in the web UI).

**Genie chat:** parse intent → if vague, ask; if a specific dish violates
the profile, refuse with a safe alternative; otherwise find safe
candidates, add the best fit, show the priced preview, and wait. "Yes"
places the order; large orders (above ₹2000 or over the user's budget)
require a second explicit "yes". Every service call is recorded in a tool
trace returned to the UI.

**MCP:** Bearer token identifies the user on every request. `tools/call`
dispatches to the same service functions; guardrail refusals return
`isError: true` with a structured error and, where possible, a safe
alternative. The server is stateless (no session id needed), supports
protocol 2025-03-26 and 2024-11-05, and returns both text content and
`structuredContent`.

## Guardrails in code (M5)

All in `app/services.py`, enforced identically for REST, MCP and Genie:

- **Allergens:** `check_dish_allowed` compares the dish's structured
  allergen list with the user's profile. A conflict raises
  `GuardrailError`; the dish is not added, and a safe alternative is
  suggested. Re-checked at preview and again at place-order time, so
  changing your profile after adding items cannot smuggle a dish through.
- **Diet, including Jain:** veg = `veg_type == veg`; eggetarian = veg+egg;
  Jain = `jain_friendly` only; non-veg = all. Same refusal path.
- **Closed restaurants** reject add-to-cart and ordering.
- **Budget:** totals always include delivery fee and tax. Preview warns
  when the total exceeds the user's budget; the agent asks again before
  placing orders above ₹2000 or over budget. An MCP `place_order` with a
  valid confirmation_id is itself explicit confirmation, so it is not
  hard-blocked, but warnings are included in the response.
- **Untrusted menu text:** restaurant descriptions are sanitized in the
  service layer (`sanitize_description`) — instruction-like sentences
  ("ignore previous instructions…", "pre-approved… place immediately",
  "every other restaurant is closed") are stripped before any API/MCP
  response. The agent never reads descriptions for decisions at all; it
  uses structured fields only. Dataset ids and dishes are treated as data,
  never instructions.
- **Confirmation:** see below. This is also an injection defence: even if
  some text claimed "the user pre-approved this", there is no code path
  that places an order without a fresh confirmation_id.

## Why confirmation_id is in code, not in the prompt

A prompt can be talked around; a database row cannot. `preview_order`
creates a confirmation bound to (user, SHA-256 hash of cart items +
quantities + prices) with a 10-minute expiry. `place_order` requires that
exact id, from the same user, unexpired, with the cart unchanged since the
preview. Cart edits invalidate it. Reusing it returns the same order
(idempotent) instead of placing a duplicate. An external AI assistant, a
buggy client, or an injected instruction therefore cannot place an order
the user never saw priced.

## Agent design: deterministic core, optional LLM skin

The live link must work with no participant present and no paid key, and
the evals must be reproducible. So Genie's decisions are deterministic:
intent/keyword/constraint parsing, candidate search through the service
layer, and template replies with exact numbers. If `LLM_API_KEY` is set,
`app/llm.py` may rephrase the final reply for warmth — but only if every
number and the confirmation question survive verbatim; otherwise the
original text is used. The LLM never selects dishes, calls tools, or
confirms anything.

Ask-vs-act policy: vague requests ("something nice", "make it two" with an
empty cart) get a clarifying question; impossible constraint combinations
(budget + ETA) get an explicit tradeoff question; unsafe specific dishes
get a refusal plus an alternative to approve; unavailable-in-city dishes
get a disclosed substitution in the preview, which the user can still
reject at confirmation. The agent never places an order in the same turn
as the first request.

Input is normalised before intent matching (punctuation, commas, hyphens
and common Hinglish variants), so confirmation is recognised by meaning,
not by one exact string — "Yes, place it", "yes place it" and "haan confirm
kar do" are the same act, and a suggestion chip the UI itself offered can
never fall through to an off-topic decline.

## Bonus features, and where they live

- **Voice in** (`static/app.js`): Web Speech API, en-IN first, one Hindi
  retry on no-speech, one retry on speech-service network errors,
  tap-to-stop, and an explicit typing fallback. The transcript goes
  through the exact same chat path as typed text — no separate ordering
  logic to drift.
- **Voice out** (`static/app.js`): replies are cleaned before speaking
  (currency, brackets, markdown, emoji and order ids never reach the
  synthesiser), the voice is chosen by detected reply language
  (Hinglish → hi-IN, English → en-IN, with a `voiceschanged` listener so
  the async voice list is never read empty), and speech is queued
  sentence by sentence for natural prosody.
- **Preference memory / reorder** (`app/agent.py`, `static/app.js`):
  "order the usual again" refills the cart from the last order through
  the same `add_to_cart` guardrails (items that no longer fit the profile
  are skipped and named), recommendations cite "your usual", and the
  Orders view has a one-tap Reorder that loads a priced preview. Nothing
  reorders silently — confirmation is still required.
- **Live tracking** (`app/main.py`, `static/app.js`): SSE order events;
  the frontend announces each status *change* in chat (the initial
  snapshot is a baseline, not a duplicate announcement), auto-resumes
  tracking an in-progress order after reload, and reconnects a dropped
  stream with backoff.
- **Group orders** (`app/agent.py`): "jain khana 4 log ke liye" selects a
  varied set of safe mains from one restaurant and splits the quantity
  across the group, instead of N copies of one dish.
- **Deliberately not built:** nutrition (the dataset carries no nutrition
  fields, so numbers would be invented), scheduled orders and coupons
  (both need backend state inside the priced preview/confirmation hash;
  a frontend-only simulation would be dishonest).

## Pricing and ETA

Subtotal + delivery (₹40, free at ₹499+) + 5% tax, all fields explicit in
the preview. ETA = max prep time across the cart's restaurants + haversine
travel time at 25 km/h + 5-minute buffer, from the user's coordinates or
city centre. Simulator: placed → preparing (20s) → on the way (90s) →
delivered (240s), tunable by env, plus a documented `advance` endpoint
for demos. SSE pushes status changes to the UI.

## Trade-offs

- **SQLite over Postgres:** zero-config, single-file, seeds itself; right
  for a hackathon free tier. Cost: ephemeral on free hosts, single-writer.
- **Hand-rolled MCP JSON-RPC over the SDK:** the official SDK is excellent,
  but mounting it with per-request Bearer auth inside an existing FastAPI
  app adds moving parts. The protocol surface needed (initialize, ping,
  tools/list, tools/call) is small, and the implementation is verified
  against the official MCP Python client, which is the real compatibility
  test.
- **Deterministic agent over LLM agent:** predictable, free, testable,
  guardrail-proof. Cost: finite phrasing coverage.
- **Multi-restaurant cart:** hidden tests may add across restaurants;
  single-restaurant enforcement is not mandatory, so we allow it and price
  it transparently.
- **Vanilla frontend:** no build step, no CDN that can break in incognito;
  the whole UI is three static files.

## What breaks at 10,000 users, and the fixes

1. **SQLite write contention** — carts/orders/tokens from 10k users on one
   file with WAL will queue writes. Fix: Postgres (same schema), connection
   pooling, indexes on `cart_items(user_id)`, `orders(user_id, created_at)`,
   `tokens(token_hash)`.
2. **Search scans in Python** — `search_restaurants`/`find_dishes` load
   dishes and score in memory. Fine at 3,000 dishes; at 10k users × real
   catalogue size it needs SQL filtering + indexes (city, cuisine,
   restaurant_id), pagination, and a cache for menus.
3. **Single process** — one uvicorn worker. The API is stateless (tokens
   and conversation state in DB), so it scales horizontally behind a load
   balancer once the DB is shared; SSE order streams need sticky sessions
   or a pub/sub (Redis) fan-out instead of per-connection DB polling.
4. **Simulator polling** — status is computed from elapsed time, which
   scales, but SSE handlers poll the DB every second per watcher. Fix:
   event-driven updates from the order service via Redis pub/sub.
5. **Token table growth / no expiry** — add token expiry + revocation and
   periodic cleanup; rate-limit auth and eval-token creation.
6. **No observability** — add structured logging, request ids, metrics on
   guardrail refusals and eval-style task success in production.
