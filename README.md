# Night Watch — real-time fraud rule engine

RUET CSE Fest 2K27 · BYTE CITY AI Hackathon · Mission 01 (online preliminary).

One HTTP service that runs Byte City Bank's live fraud rules. Every event of a
simulated night goes through `POST /decide`. The service orders the night,
keeps the ledger, turns rules spoken in English into exact rules, evaluates
them and returns the one correct decision synchronously.

## Endpoints

| Method | Path | |
|---|---|---|
| GET | `/health` | `{"status":"ok"}` |
| POST | `/decide` | one event in, one decision out (Problem Statement §7–§8) |

## Run locally

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt      # Windows (use .venv/bin on Linux/macOS)
cp .env.example .env                                # then put your key in .env
.venv/Scripts/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

**Always run exactly one worker / one instance**: a night's state lives in memory.

### Environment variables

| Variable | Meaning |
|---|---|
| `NIGHTWATCH_LLM_BASE_URL` | Messages API base URL (default `https://api.anthropic.com`; proxy: `https://api.fableaiapi.com`) |
| `NIGHTWATCH_LLM_TOKEN` | Bearer token (proxy keys) — or `NIGHTWATCH_LLM_API_KEY` for a direct Anthropic key (`x-api-key`) |
| `NIGHTWATCH_MODELS` | Compiler models, primary first (default `claude-opus-5-5,claude-sonnet-5-5`) |
| `NIGHTWATCH_RPM` | Max LLM requests per minute (default 50) |
| `PORT` | Port for the Docker / Procfile start command |

Night Watch names are used on purpose: tools such as coding assistants set their own
`ANTHROPIC_*` variables in the shell, which used to send our proxy token to the wrong
server. Resolution order: `NIGHTWATCH_LLM_*` in the host environment, then in `.env`,
then legacy `ANTHROPIC_*` written in `.env`, then the host's `ANTHROPIC_*`. The base URL
and the credential always come from the same source.

`GET /` reports the live LLM state (`llm_status`: source, base URL, calls, ok, errors,
last error). Check it right after deploying: `errors` must stay 0.

Without any key the service still works: rules are compiled by the built-in deterministic parser.

## Deploy

* **Docker** (Railway, Fly.io, Render, any VPS): `docker build -t nightwatch . && docker run -p 8000:8000 --env-file .env nightwatch`
* **Procfile** platforms (Railway / Heroku-style): the `Procfile` starts uvicorn with one worker on `$PORT`.

Keep one worker and one instance running until finalists are announced on
**14 December 2026, 10:00 PM Bangladesh time (UTC+06:00)**. State is in memory:
a process restart loses active nights. Disable automatic deployments before the
submission deadline so later repository activity cannot replace the live service.
Generated `cache/compiled_rules.json` entries are versioned: obsolete cache formats
are ignored automatically so older translations cannot mask compiler fixes.
Docker builds exclude this generated cache; official seed translations remain in
`app/seed_rules.json`. Host environment variables take precedence over `.env` defaults.

## Submission checklist

* Before **10 December 2026, 10:00 PM BST**, the team leader submits the public HTTPS
  API base URL, GitHub repository link and explanation video through the official form.
* Verify `GET /health` returns HTTP 200 and `{"status":"ok"}` on the deployed URL.
  Record the exact deployed commit hash for submission / review.
* Keep the repository **private until 10:00 PM**, then make it **public by 10:05 PM**.
  Changing repository visibility does not require a commit or redeployment.
* After 10:00 PM, make **no commits or redeployments** and keep the service live and
  unchanged until finalists are announced. These dates follow the supplied round
  announcement; the problem statement's shorter 48-hour evaluation window does not
  shorten the announcement's uptime requirement.
* Every team member must be able to explain the implementation. Check the official
  submission form and Participant Guidelines for any additional instructions.

## Stack, credits and AI tools

Python 3, FastAPI (HTTP API), Uvicorn (ASGI server), and HTTPX (HTTP client) are the
open-source runtime dependencies. Tests use Python's standard-library unittest and
asyncio alongside HTTPX. Dependency declarations are in `requirements.txt`.

**AI coding assistants used: Anthropic Claude and OpenAI Codex.** They assisted
implementation, review, fixes and regression tests. The optional runtime rule
compiler also uses the Anthropic-compatible models configured by `NIGHTWATCH_MODELS`;
this is separate from the coding-assistant disclosure. The deterministic parser
handles compilation when no API key is configured or a model is unavailable.

## How it works

```
POST /decide ──► validate (400 codes) ──► session lookup / UNKNOWN_SESSION / UNKNOWN_ACCOUNT
                        │
                        ├─ seq already answered ─► same answer (or 409 PAYLOAD_MISMATCH)
                        ├─ seq given up          ─► 409 STALE_SEQ
                        └─ park future ─► per-night processor (strict seq order, gap timeout)
                                              │
                                              ├─ money in  → credit, APPROVE
                                              ├─ money out → frozen? → funds? → rules → hold capacity → freeze → apply
                                              ├─ SESSION_START / RULES_UPDATE → ACK at once, compile in background
                                              └─ ANALYST_VERDICT → release / capture / confirmed-fraud payee
```

* `app/validation.py` — every 400 error of §8.4.
* `app/engine.py` — sessions, ordering & gap timeout, idempotency, ledger, the §10.2 pipeline, verdicts.
* `app/evaluator.py` — facts, all keyword-table features, strict operators (missing / type rules of §1.4).
* `app/history.py` — complete per-night history indexed by account, customer, card,
  device and payee, with binary searches for inclusive time windows. New rules can
  immediately query events processed before their update.
* `app/keywords.py` — the keyword table as data (feature = kind, event types, key, window, current-counts, filter).
* `app/compiler.py` + `app/prompt.py` — English → rule: cache → LLM (Opus) voted against the deterministic parser, Sonnet breaks ties; rate limited; output validated against the language and the keyword table.
* `app/parser.py` — deterministic parser of the desk's conventions (fallback and voter).

Compiler voting compares equivalent AND/OR structures independently of child order
and redundant group nesting. Quoted text remains data throughout parsing, including
escaped quotes and outcome words. Nested groups, empty groups, typed lists and all
published event fields have dedicated regression coverage.

Design choices and every interpretation of the spec are listed in [DECISIONS.md](DECISIONS.md).

## Tests

```bash
python -m tests.test_engine                                   # 60+ edge-case checks, no LLM needed
python -m tests.test_features                                 # keyword features and strict operators
python -m unittest tests.test_parser tests.test_regressions   # parser / HTTP regressions; no LLM calls
python -m unittest discover -s tests -p "test_*.py"           # generated grammar, ledger, compiler and index checks
python -m tests.replay tests/data/Night_Watch_Night_0.json    # official practice night (in-process)
python -m tests.replay tests/data/Night_Watch_Night_0.json http://localhost:8000   # against a server
python -m tests.eval_compiler parser all                      # parser on all 44 rule fixtures
python -m tests.eval_compiler llm all                         # live compiler on all 44 fixtures
```

For offline verification set `NIGHTWATCH_DISABLE_LLM=1` (PowerShell:
`$env:NIGHTWATCH_DISABLE_LLM='1'`). This disables API calls for engine/replay tests;
the explicit `eval_compiler llm` command calls the provider and needs credentials.

Ruleset compilation has a 6.5-second budget and runs in the background: SESSION_START
and RULES_UPDATE are answered with the plain ACK at once (the expected answer is always
the ACK, Rule Language §1.8), and the next money event waits for the compilation.
422 is never returned. Every enabled rule that compiles is used; a rule the LLM cannot
compile in time falls back to the cache / deterministic parser; a rule nothing can
compile is left out. If no rule of a RULES_UPDATE compiles, the previous ruleset stays
in force; if no rule of a SESSION_START compiles, the night runs on its default.
Missing-slot timers start when a later event first demonstrates the gap;
processing another buffered event does not restart an already elapsed wait.

The generated tests round-trip 300 spoken conditions through depth five, compare
every indexed feature against a full-history scan, and check shuffled randomized
nights against an independent ledger model. Compiler tests simulate provider
rate limits, unavailable models, invalid output, cancellation, and cache upgrades
without sending API requests. These checks supplement the official practice night;
they do not predict the hidden grader's score.
