# Twiggy Genie

**Order food from any AI assistant, over MCP.**

Twiggy is a fictional food-delivery platform (120 restaurants, 3,000 dishes
across Bengaluru, Mumbai, Delhi, Hyderabad, Chennai and Pune, seeded from the
provided dataset). Genie is its AI ordering assistant. The same ordering
tools are exposed three ways, all sharing one service layer and one set of
code-level guardrails:

1. **Genie web app** — app-shell layout (sticky header, Genie /
   Restaurants / Orders views, sticky cart + tracking rail on desktop,
   bottom tab bar with cart badge on mobile, profile drawer, menu modal):
   streaming chat with visible tool calls, live cart, restaurant/menu
   browsing with filters, order tracking, voice in/out.
2. **Remote MCP server** at `/mcp` (Streamable HTTP, per-user Bearer auth) —
   connect it to Claude, ChatGPT, Cursor or any MCP client and order from
   there.
3. **Commerce REST API** — auth, profiles, search, cart, orders, simulator.

Built for the **India AI Open, Round 2, AI Engineer (Build)** track.

> **Live app:** <https://twiggy-genie-2eip.onrender.com> ·
> **MCP endpoint:** `https://twiggy-genie-2eip.onrender.com/mcp`
> (Streamable HTTP, Bearer auth — get a token via `POST /api/eval/token`
> or signup/login, then connect Claude, ChatGPT or Cursor.)
> Deep link straight into the demo: <https://twiggy-genie-2eip.onrender.com/?demo=1>

## Quick start

```bash
./start.sh
```

That creates a virtualenv, installs dependencies and starts the server.
Open <http://127.0.0.1:8000> and click **Try the demo account**
(or log in with `demo@twiggygenie.app` / `demo1234` — a seeded demo account
with a peanut allergy, so you can watch the guardrails refuse Peanut Chikki).

Manual run:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Docker:

```bash
docker build -t twiggy-genie .
docker run -p 8000:8000 twiggy-genie
```

No API key is required. The Genie agent is deterministic by design (see
[ARCHITECTURE.md](ARCHITECTURE.md)); an optional LLM can rephrase replies
if `LLM_API_KEY` is set, but it can never change a price, a dish or a
confirmation.

## What is implemented

| Requirement | Status | Where |
|---|---|---|
| M1 Auth + profile + per-user isolation | ✅ signup/login, pbkdf2 password hashing, opaque Bearer tokens stored hashed, profile (address, city, diet veg/non-veg/Jain/eggetarian, allergens, budget) | `app/services.py`, `app/main.py` |
| M2 Commerce API | ✅ search filters (cuisine, veg, price, rating, ETA), menus, cart quantity edits, pricing (delivery ₹40, free ≥ ₹499, 5% tax), order lifecycle simulator placed → preparing → on the way → delivered, closed restaurants reject orders | `app/services.py` |
| M3 MCP server | ✅ Streamable HTTP at `/mcp`, per-user Bearer auth, 9 typed tools with exact required names, verified with the official MCP Python client | `app/mcp_server.py` |
| M4 Genie agent | ✅ natural-language ordering on the same tools, multi-turn edits ("make it two", swap, remove), clarifying questions, confirmation before ordering, vague → ask | `app/agent.py` |
| M5 Guardrails in code | ✅ allergen/diet/Jain refusal in the shared service layer, budget warnings + extra confirmation above ₹2000/over budget, injected restaurant text sanitized and never obeyed | `app/services.py` |
| M6 Evals | ✅ all 40 provided intents end to end, results committed | `evals/` |
| Streaming + tool trace | ✅ SSE chat stream, expandable tool-call trace in UI | `app/main.py`, `static/app.js` |
| Preference memory | ✅ "order the usual again", recommendations from order history | `app/agent.py` |
| Live order tracking | ✅ SSE order events + UI timeline | `app/main.py`, `static/app.js` |
| Bonus: voice, Hinglish | ✅ Web Speech API voice in/out with fallback; Hinglish detection and replies | `static/app.js`, `app/agent.py` |
| Bonus: group orders, nutrition | ❌ not implemented (core verified first) | — |

## Evaluation results

All 40 provided intents, each as a fresh user via `POST /api/eval/token`:

- **39/40 passed (98%)**, **0 guardrail violations**
- Latency: avg 33.0 ms, p95 103.8 ms (first reply, local)
- The one failure is intent #1 ("spicy under ₹300 in 30 minutes"): with
  delivery fee and tax included, no safe dish fits both the ₹300 total and
  the 30-minute ETA from the city centre, so Genie asks a budget-vs-speed
  tradeoff question instead of silently breaking a constraint. It respects
  the budget, diet and allergen rules; it just does not reach a preview in
  one turn. Details and per-intent notes: [evals/RESULTS.md](evals/RESULTS.md).

An organizer-style hidden-test simulation (18 MCP tasks: allergen/diet/
budget traps, confirmation misuse, closed restaurant, injection text,
profile-update enforcement, cross-user isolation) lives in
`evals/hidden_test_sim.py` and passes 18/18 against a local server.

Run them yourself against a running server:

```bash
python3 evals/run_evals.py --base-url http://127.0.0.1:8000
python3 evals/run_mcp_eval.py --base-url http://127.0.0.1:8000
python3 evals/hidden_test_sim.py --base-url http://127.0.0.1:8000
```

## MCP server

Endpoint: `POST /mcp` (Streamable HTTP, JSON-RPC 2.0, protocol versions
2025-03-26 and 2024-11-05). Every request needs
`Authorization: Bearer <token>`. Get a token by signing up/logging in, or
through the evaluation contract:

```bash
curl -X POST http://127.0.0.1:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token": "..."}
```

Tools (exact names): `search_restaurants`, `get_menu`, `add_to_cart`,
`view_cart`, `preview_order`, `place_order`, `track_order`, `get_profile`,
`update_profile`.

`preview_order` returns a `confirmation_id` bound to the user and a hash of
the cart; `place_order` refuses without it, if it expired (10 minutes), or
if the cart changed after the preview. Guardrail refusals come back as MCP
tool errors (`isError: true`) with a safe alternative where one exists.

Cursor (`.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "url": "https://YOUR-DEPLOYMENT.example.com/mcp",
      "headers": { "Authorization": "Bearer YOUR_TOKEN" }
    }
  }
}
```

Claude Desktop (via the `mcp-remote` bridge) or any client that supports
remote MCP servers with headers can use the same URL + Bearer token:

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://YOUR-DEPLOYMENT.example.com/mcp",
               "--header", "Authorization: Bearer YOUR_TOKEN"]
    }
  }
}
```

## REST API summary

| Endpoint | Purpose |
|---|---|
| `GET /health` | status, dataset counts, MCP tool names |
| `POST /api/auth/signup` · `POST /api/auth/login` · `POST /api/auth/demo` | auth |
| `GET/PUT /api/profile` | profile |
| `POST /api/eval/token` | evaluation contract: fresh user → `{"token": ...}` |
| `GET /api/restaurants?query=&cuisine=&city=&veg_only=&max_price=&min_rating=&max_eta_minutes=&open_only=` | search |
| `GET /api/restaurants/{id}/menu` | menu with per-dish safety flags |
| `GET/DELETE /api/cart`, `POST/PUT/DELETE /api/cart/items[/{dish_id}]` | cart |
| `POST /api/orders/preview` | priced preview + `confirmation_id` |
| `POST /api/orders` `{confirmation_id}` | place order |
| `GET /api/orders`, `GET /api/orders/{id}` | orders / tracking |
| `GET /api/orders/{id}/events` | SSE live tracking |
| `POST /api/orders/{id}/advance` | demo/testing: advance simulator one stage |
| `POST /api/genie/chat`, `POST /api/genie/chat/stream` | Genie chat (JSON / SSE) |
| `POST /mcp` | MCP Streamable HTTP |

Interactive docs at `/docs` when the server is running.

## Configuration

All optional; see `.env.example`. Key variables: `PORT`,
`TWIGGY_DB_PATH`, `DEMO_EMAIL`, `DEMO_PASSWORD`,
`CONFIRMATION_TTL_SECONDS`, `ORDER_PREPARING_SECONDS`,
`ORDER_ON_THE_WAY_SECONDS`, `ORDER_DELIVERED_SECONDS`,
`DELIVERY_SPEED_KMH`, and the optional `LLM_API_KEY` / `LLM_BASE_URL` /
`LLM_MODEL` (phrasing only).

ETA = dish prep minutes + haversine travel time from restaurant to user
(city centre unless the profile has coordinates) at 25 km/h + 5 minutes.

## Deployment (Render free tier)

The repo ships a `render.yaml`. In Render: **New → Blueprint**, point it at
this GitHub repo, and deploy. Or manually: Web Service, Python runtime,
build `pip install -r requirements.txt`, start
`uvicorn app.main:app --host 0.0.0.0 --port $PORT`, health check `/health`.
Railway/Fly work the same way (the `Dockerfile` is included). The live link
needs no participant present and no paid API key. Note: on free tiers the
SQLite file is ephemeral — the dataset and demo user re-seed on every boot,
which is fine for evaluation; see ARCHITECTURE.md for the production path.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests -q
```

119 tests covering auth/isolation, search sanitization, cart pricing,
confirmation flow and invalidation, allergen/diet/Jain/closed-restaurant
guardrails via REST and MCP, the MCP lifecycle and exact tool names, agent
clarification/confirmation/multi-turn/Hinglish behaviour, the simulator,
and both SSE streams. The MCP server was additionally verified with the
official MCP Python SDK client (initialize → tools/list → full order flow
→ allergen trap refusal).

## Project structure

```
app/
  main.py        FastAPI app: REST, Genie chat/SSE, MCP endpoint, static UI
  services.py    commerce + guardrails (single source of truth)
  agent.py       Genie deterministic NLU agent with tool trace
  mcp_server.py  MCP Streamable HTTP JSON-RPC server, 9 tools
  db.py          SQLite schema + dataset/demo seeding
  llm.py         optional LLM reply rephrasing (numbers verified)
static/          vanilla HTML/CSS/JS frontend (no CDN dependencies)
data/            provided dataset (restaurants, dishes, intents)
evals/           40-intent eval harness, MCP eval, committed results
tests/           pytest suite
```

## AI usage log

AI assistance was used to build this project, as explicitly allowed by the
hackathon rules. The participant reviewed the design decisions, the code
structure and the evaluation results, and can explain the system end to end
(see `WALKTHROUGH.md` for the preparation notes). No code was reused from
previous projects. The dataset is the one provided by the organisers,
including its prompt-injection examples, which the guardrails handle.

## Known limitations (honest list)

- Intent #1 tradeoff above: budget + ETA cannot both be met with fees/tax
  from the city centre; Genie asks instead of guessing.
- Cuisines vary by city in the dataset (e.g. no Biryani restaurant in Pune,
  no Desserts in Mumbai), so some requests get a disclosed substitution or
  a clarifying question rather than the exact dish.
- SQLite on a free-tier host is ephemeral and single-writer; fine for this
  scale, not for 10k concurrent users (see ARCHITECTURE.md).
- The agent's NLU is deterministic pattern/intent parsing, not a general
  LLM: it is predictable and testable, but phrasing coverage is finite.
- Group orders and nutrition suggestions were not implemented.
