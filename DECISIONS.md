# Decisions log (Night Watch, RUET CSE Fest 2K27 preliminary)

Every place where the problem statement left room for interpretation, or where an
engineering choice was needed, is written down here with the reason.

## Interpretation of the specification

| # | Question | Decision | Why |
|---|----------|----------|-----|
| 1 | Several matched rules with different decisions: which one wins? | The most severe decision among matched rules: DECLINE > HOLD > APPROVE. If nothing matches, the ruleset `default` applies. | The spec never says "first match wins"; "keep checking the rest" only makes sense if later matches can still change the outcome. Severity is the standard fraud-engine convention. Night 0 is consistent with it. |
| 2 | `reason_codes` when several rules match | Reasons of all matched rules in evaluation order, duplicates removed, `NONE` dropped unless it is the only reason. No match: `[default.reason]`. | §8.2: "From the matched rules … Order matters." |
| 3 | `facts` contents | Every built-in fact and feature (`account.*`, `txn.*`, `counterparty.*`, `f.*`) that any enabled rule of the live ruleset reads, including rules that were not evaluated because an earlier rule stopped. Missing → `null`. Never `event.*`, never names that are not in the keyword table (`undefined.*`). | §8.2 wording; matches Night 0 (facts of both R-ATO-02 and R-ATO-03 are present). |
| 4 | Duplicate detection: what is "the same payload"? | The whole event JSON **except `received_at`**. | `received_at` is network data (§7.2: "delayed by the network … has no order"). A re-delivery can carry another `received_at`; it is still the same event. |
| 5 | `received_at` earlier than `ts` | 400 `INVALID_FIELD`. | §7.2 says it is never earlier than `ts`, so it is an impossible value. |
| 6 | `SESSION_START` with `seq` other than 1 | 400 `INVALID_FIELD`; a different `SESSION_START` at seq 1 for a live night is 409 `PAYLOAD_MISMATCH`. | §6: seq 1 is always SESSION_START. |
| 7 | Gap timeout start | When a later event is waiting for a missing seq, the missing seq is given up `gap_timeout_ms` after max(arrival of the earliest waiting event, moment the previous seq finished). All missing seqs below the lowest waiting seq are given up together. | Never waits forever, never waits longer than needed, and an ooo wave (≤100 ms stagger) is never broken. A late copy (≥4 s later) gets 409 `STALE_SEQ`. |
| 8 | Event order among valid events | Strictly by `seq`. `ts` / `received_at` never decide order. | §7.2. |
| 9 | 422 `COMPILATION_FAILED` | Never returned. SESSION_START / RULES_UPDATE are always ACKed (the expected answer is always ACK, §1.8); compilation runs in the background and the next money event waits for it. A rule that can not be compiled at all is skipped. | Returning 422 always loses that event's checks, ACK never does. |
| 10 | Compile time vs 8 s limit | Rules are compiled as soon as a SESSION_START / RULES_UPDATE arrives (even out of order), with a 6.5 s budget, cached by exact text (memory + disk + seeds). | Keeps every request well under 8 s. |
| 11 | Rules mentioning something not in the keyword table | Compiled with a fact named `undefined.<…>`, which always reads as missing. | Rule Language §1.6 item 5: never compute it yourself. |
| 12 | Unstated event-type checks produced by the LLM | Removed by a guard when the text never names that event type. | §1.7 "Nothing extra". |
| 13 | Hold capacity hour | Calendar hour (date + hour) of the held event's `ts`, Dhaka clock. Only final HOLDs consume capacity. | §10.3. |
| 14 | Analyst verdict on an event that is not an open HOLD | No money effect. FRAUD on any processed TRANSFER still marks its payee as confirmed fraud. Verdicts about a seq we never processed do nothing. | §10.4. |
| 15 | INTERNAL transfer to a frozen account | Credited (money coming in is always credited). | §10.1. |
| 16 | `balance_after` on DECLINE / HOLD | Available balance after the event (HOLD reserves the amount). | §10.1, matches Night 0 (65000 after holding 15000 of 80000). |
| 17 | Money-in responses | `APPROVE`, `["NONE"]`, `matched_rules: []`, `facts: {}`, balance after credit. | §10.2 step 1. |
| 18 | Unknown extra fields | Ignored. `memo` may be absent or null; any other required field that is null → `MISSING_FIELD`. | §7.3 / §8.4. |
| 19 | Strict typing | `true` is never equal to `1`; numbers in `gt/gte/lt/lte` must be integers (bool excluded); `contains_any` uses NFC + lower-case. | Rule Language §1.4. |

## Engineering decisions

| # | Decision | Why |
|---|----------|-----|
| A | Python 3 + FastAPI + uvicorn, **one worker**, state in memory. | State must be shared by every request of a night; one async worker easily handles bursts of 30 requests. Do NOT run more than one worker/instance. |
| B | One ordered processor task per night; requests only wait on a future. | Events of one night are applied one at a time in seq order, so balances can never race; nights stay fully isolated and run in parallel. |
| C | Rule compiler = LLM + deterministic parser vote. Primary model `claude-opus-5-5`; if the parser agrees → done (1 call). If not, `claude-sonnet-5-5` is asked and the majority of the three wins. | The proxy key allows only **60 requests/minute**. This uses ~1 call per new rule text, is more accurate than one model alone (34/34 on our test set), and keeps working if the LLM is down. |
| D | Global rate limiter (50 req/min, `NIGHTWATCH_RPM`), 20 s cool-down after a 429; on a 429 the parser result is used directly. | Never blow the provider limit during the 48 h evaluation. |
| E | Compiled rules cached by exact text in memory and in `cache/compiled_rules.json`; Night 0 rules seeded in `app/seed_rules.json`. | Same text → same rule, instant, no API cost. |
| F | LLM key read from `.env` (`ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`) or the host's environment variables. `.env` is git-ignored. | Secrets never go to GitHub. |
| G | Sessions are forgotten 6 h after their last event. | Bounded memory over 48 h. |
| H | Any unexpected exception inside one event never kills the night; the night keeps going. | Reliability. |

## Things the user still has to do

1. Deploy (any always-on host, one instance, one worker). Set `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` as environment variables on the host.
2. Keep it up until 12 Dec 2026, 10:00 PM (BST). Do not redeploy or commit after 10:00 PM on 10 Dec.
3. Make the GitHub repo public (or share it with the organizer account) before submitting.
4. Record the 2–3 minute explanation video in your own voice (no AI voice).
5. Check the API key's credit / rate limit on the fableaiapi dashboard.
