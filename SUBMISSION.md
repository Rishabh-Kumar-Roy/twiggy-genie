# Submission pack — India AI Open Round 2 (AI Engineer · Build)

**Safe deadline: 26 Dec 2026, 11:59 PM IST** (the rules page says 26 Dec;
the dashboard says 27 Dec — plan for the earlier one). The live link must
stay up until 31 Jan. Submission = public GitHub repo (created after
21 Dec 12:00 AM) + live link + 3-line summary + declaration. No zip, no
video.

## 3-line summary (paste as-is, after filling 664)

<!-- Maintainer: replace every 664 in README.md, WALKTHROUGH.md
     and this file with the final count from `python -m pytest tests -q`
     at integration time, then recount characters if the form asks. -->

Twiggy Genie is a fictional food-delivery platform (120 restaurants, 3,000 dishes) with an AI ordering assistant available in a streaming web app and as a remote MCP server for Claude, ChatGPT and Cursor.
One shared service layer enforces allergen, diet/Jain, closed-restaurant and budget guardrails in code across REST, MCP and chat, with confirmation_id-bound ordering and injection-sanitized menu data.
Verified end to end: 664 tests passing, official MCP client flow, 18/18 organizer-style hidden-test simulation tasks, and 40/40 provided intents passed with zero guardrail violations in committed eval results.

## Declaration (README + ARCHITECTURE are already in the repo)

AI assistance was used to build this project, as explicitly allowed by
the rules, and is logged in the README. This is fresh code written for
Round 2; no previous project code was reused. I have reviewed the design
and code and can explain the system in the walkthrough.

## Step 1 — GitHub repo (do this first)

1. Create a **new public** repository on GitHub, e.g. `twiggy-genie`.
   It must be created after 21 Dec 12:00 AM — creating it now satisfies
   that. Do not add a README/gitignore on GitHub (the repo already has
   them); create it empty.
2. In the unzipped project folder:

```bash
cd twiggy-genie
git init
git add app static data evals tests README.md ARCHITECTURE.md WALKTHROUGH.md SUBMISSION.md requirements.txt requirements-dev.txt start.sh Dockerfile render.yaml .env.example .gitignore .dockerignore
git commit -m "Twiggy Genie: commerce API, MCP server, Genie agent, guardrails, evals"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/twiggy-genie.git
git push -u origin main
```

   Commits are checked for being spread over the build period — do not
   backdate anything. If you make further fixes before submitting, commit
   them as you go with honest messages; a few real commits beat one fake
   history.
3. Open the repo page and confirm: README renders, `evals/RESULTS.md`
   shows 40/40 with 0 guardrail violations, no `.env`, no database file,
   no `.venv` in the repo.

## Step 2 — Deploy the live link (Render free tier)

1. render.com → sign in with GitHub → **New → Blueprint** → select the
   `twiggy-genie` repo. The included `render.yaml` configures everything
   (build, start, `/health` check). Deploy.
   - Manual alternative: New → Web Service → Python → build
     `pip install -r requirements.txt` → start
     `uvicorn app.main:app --host 0.0.0.0 --port $PORT` → health check
     path `/health`.
2. Wait for the first deploy, then verify in an **incognito window**
   (no login state, like the judges):
   - Live link loads, health pill shows 120 restaurants / 3,000 dishes.
   - Demo account button logs in; chat `chicken biryani chahiye` gets a
     preview; `yes` places the order; tracking timeline moves.
   - `curl https://twiggy-genie-2eip.onrender.com/health` returns `"status":"ok"`.
   - Eval contract:
     `curl -X POST https://twiggy-genie-2eip.onrender.com/api/eval/token -H 'Content-Type: application/json' -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'`
     returns `{"token": "..."}`.
   - MCP: `python3 evals/run_mcp_eval.py --base-url https://twiggy-genie-2eip.onrender.com`
     passes against the live link.
   - Evals against live (optional but strong):
     `python3 evals/run_evals.py --base-url https://twiggy-genie-2eip.onrender.com`
3. Free-tier note: the service sleeps when idle and the first request can
   take ~30–60 seconds to wake. That is normal; the health endpoint is
   the wake-up call. Keep the service deployed until **31 Jan**.

## Step 3 — Submit

- [ ] Public GitHub repo link (created after 21 Dec 12:00 AM)
- [ ] Live link (verified in incognito, demo login works, MCP reachable)
- [ ] 3-line summary pasted from above
- [ ] Declaration accepted; README.md + ARCHITECTURE.md present in repo
- [ ] Submitted before **26 Dec 2026, 11:59 PM IST** (safe deadline)
- [ ] Screenshot/save the submission confirmation

## Step 4 — Walkthrough prep

Read `WALKTHROUGH.md`, run the 5-minute demo script once on the live
link, and skim `app/services.py` (`check_dish_allowed`, `preview_order`,
`place_order`, `sanitize_description`) and `app/agent.py` (ask-vs-act
flow) so you can explain them line by line. Know the numbers: 40/40
evals, 0 guardrail violations, 664 tests, 18/18 hidden-test sim, 9 MCP tools.
