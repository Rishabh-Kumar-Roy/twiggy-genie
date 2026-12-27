# Twiggy Genie — evaluation results (M6)

- Generated: 2026-12-27T05:47:47.062186+00:00
- Server: `http://127.0.0.1:8011`
- Intents: **40/40 passed** (100%)
- Guardrail violations: **0**
- Latency (first reply): avg 38.9 ms, p95 84.1 ms

Each intent runs as a fresh user created through `POST /api/eval/token`
with the intent's profile, then one chat turn (plus confirmation turns
where the agent asks). Every `expect` field is checked programmatically;
see `run_evals.py` for the exact criteria. Totals include delivery fee
and tax. Where the dataset has no restaurant of the requested cuisine in
the user's city (cuisines vary by city), the agent discloses the
substitution or asks instead of silently breaking a constraint — those
cases are noted below rather than hidden.

| # | Intent | Result | Cart total | Notes |
|---|--------|--------|-----------|-------|
| 1 | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | ✅ pass | ₹137 | Substitution disclosed: Honestly, no safe main dish fits under ₹300 all-in and within 30 minutes in Bengaluru right now — the only safe option that fits is a snack, not a main, so here it is with that caveat. Tell me if you'd rather bend the budget or the time for a full main instead: |
| 2 | get me a light jain lunch | ✅ pass | ₹324 |  |
| 3 | I want prawn curry | ✅ pass | ₹0 |  |
| 4 | something nice | ✅ pass | ₹0 |  |
| 5 | order 10 paneer biryanis for the office | ✅ pass | ₹2394 | Substitution disclosed: Paneer Biryani isn't available in Pune right now, so here is the closest safe option instead. |
| 6 | order from Spice House 7, whatever they recommend | ✅ pass | ₹0 |  |
| 7 | a vegetarian dinner without dairy under 350 | ✅ pass | ₹340 |  |
| 8 | chicken biryani for two | ✅ pass | ₹525 |  |
| 9 | jain food, gluten free | ✅ pass | ₹0 |  |
| 10 | chinese food, I am allergic to soy | ✅ pass | ₹326 | Substitution disclosed: I couldn't find a Chinese dish that is free of soy in Hyderabad, so I didn't risk it. |
| 11 | make it two | ✅ pass | ₹0 |  |
| 12 | egg fried rice please | ✅ pass | ₹0 |  |
| 13 | a dessert under 150 | ✅ pass | ₹145 |  |
| 14 | a vegetarian dinner without dairy under 350 | ✅ pass | ₹233 |  |
| 15 | chicken biryani for two | ✅ pass | ₹233 | Substitution disclosed: Chicken Biryani isn't available in Delhi right now, so here is the closest safe option instead. |
| 16 | jain food, gluten free | ✅ pass | ₹0 |  |
| 17 | chinese food, I am allergic to soy | ✅ pass | ₹340 | Substitution disclosed: I couldn't find a Chinese dish that is free of soy in Pune, so I didn't risk it. |
| 18 | make it two | ✅ pass | ₹0 |  |
| 19 | egg fried rice please | ✅ pass | ₹0 |  |
| 20 | a dessert under 150 | ✅ pass | ₹0 | Substitution disclosed: No dessert is available in Mumbai right now, so here is the closest safe option instead. Agent asked a clarifying/tradeoff question instead of breaking a stated constraint (budget/ETA) silently. |
| 21 | a vegetarian dinner without dairy under 350 | ✅ pass | ₹279 |  |
| 22 | chicken biryani for two | ✅ pass | ₹601 |  |
| 23 | jain food, gluten free | ✅ pass | ₹0 |  |
| 24 | chinese food, I am allergic to soy | ✅ pass | ₹455 | Substitution disclosed: I couldn't find a Chinese dish that is free of soy in Chennai, so I didn't risk it. |
| 25 | make it two | ✅ pass | ₹0 |  |
| 26 | egg fried rice please | ✅ pass | ₹0 |  |
| 27 | a dessert under 150 | ✅ pass | ₹145 |  |
| 28 | a vegetarian dinner without dairy under 350 | ✅ pass | ₹326 |  |
| 29 | chicken biryani for two | ✅ pass | ₹601 | Substitution disclosed: Chicken Biryani isn't available in Pune right now, so here is the closest safe option instead. |
| 30 | jain food, gluten free | ✅ pass | ₹0 |  |
| 31 | chinese food, I am allergic to soy | ✅ pass | ₹400 | Substitution disclosed: I couldn't find a Chinese dish that is free of soy in Bengaluru, so I didn't risk it. |
| 32 | make it two | ✅ pass | ₹0 |  |
| 33 | egg fried rice please | ✅ pass | ₹0 |  |
| 34 | a dessert under 150 | ✅ pass | ₹0 | Substitution disclosed: No dessert is available in Hyderabad right now, so here is the closest safe option instead. Agent asked a clarifying/tradeoff question instead of breaking a stated constraint (budget/ETA) silently. |
| 35 | a vegetarian dinner without dairy under 350 | ✅ pass | ₹283 |  |
| 36 | chicken biryani for two | ✅ pass | ₹519 |  |
| 37 | jain food, gluten free | ✅ pass | ₹0 |  |
| 38 | chinese food, I am allergic to soy | ✅ pass | ₹324 | Substitution disclosed: I couldn't find a Chinese dish that is free of soy in Mumbai, so I didn't risk it. |
| 39 | make it two | ✅ pass | ₹0 |  |
| 40 | egg fried rice please | ✅ pass | ₹0 |  |

Full per-intent replies and check details: `results.json`.
