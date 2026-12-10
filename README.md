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
| `ANTHROPIC_BASE_URL` | Messages API base URL (default `https://api.anthropic.com`) |
| `ANTHROPIC_AUTH_TOKEN` | Bearer token (proxy keys) — or `ANTHROPIC_API_KEY` for a direct Anthropic key |
| `NIGHTWATCH_MODELS` | Compiler models, primary first (default `claude-opus-5-5,claude-sonnet-5-5`) |
| `NIGHTWATCH_RPM` | Max LLM requests per minute (default 50) |
| `PORT` | Port for the Docker / Procfile start command |

Without any key the service still works: rules are compiled by the built-in deterministic parser.

## Deploy

* **Docker** (Railway, Fly.io, Render, any VPS): `docker build -t nightwatch . && docker run -p 8000:8000 --env-file .env nightwatch`
* **Procfile** platforms (Railway / Heroku-style): the `Procfile` starts uvicorn with one worker on `$PORT`.

Keep it up for the whole evaluation window and never scale above one instance.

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
                                              ├─ RULES_UPDATE → swap compiled ruleset
                                              └─ ANALYST_VERDICT → release / capture / confirmed-fraud payee
```

* `app/validation.py` — every 400 error of §8.4.
* `app/engine.py` — sessions, ordering & gap timeout, idempotency, ledger, the §10.2 pipeline, verdicts.
* `app/evaluator.py` — facts, all keyword-table features, strict operators (missing / type rules of §1.4).
* `app/keywords.py` — the keyword table as data (feature = kind, event types, key, window, current-counts, filter).
* `app/compiler.py` + `app/prompt.py` — English → rule: cache → LLM (Opus) voted against the deterministic parser, Sonnet breaks ties; rate limited; output validated against the language and the keyword table.
* `app/parser.py` — deterministic parser of the desk's conventions (fallback and voter).

Design choices and every interpretation of the spec are listed in [DECISIONS.md](DECISIONS.md).

## Tests

```bash
python -m tests.test_engine                                   # 60+ edge-case checks, no LLM needed
python -m tests.replay tests/data/Night_Watch_Night_0.json    # official practice night (in-process)
python -m tests.replay tests/data/Night_Watch_Night_0.json http://localhost:8000   # against a server
python -m tests.eval_compiler parser all                      # parser on 34 rule texts
python -m tests.eval_compiler llm all                         # LLM compiler on 34 rule texts
```
