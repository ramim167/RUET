# Decisions log (Night Watch, RUET CSE Fest 2K27 preliminary)

Every place where the problem statement left room for interpretation, or where an
engineering choice was needed, is written down here with the reason.

## Interpretation of the specification

Items 1, 2 and 4 below preserve the implementation's interpretations where the
supplied pack is not explicit. Confirm these with the organizers if clarification
is available; passing Night 0 does not independently prove these assumptions.

| # | Question | Decision | Why |
|---|----------|----------|-----|
| 1 | Several matched rules with different decisions: which one wins? | The most severe decision among matched rules: DECLINE > HOLD > APPROVE. If nothing matches, the ruleset `default` applies. | The spec never says "first match wins"; "keep checking the rest" only makes sense if later matches can still change the outcome. Severity is the standard fraud-engine convention. Night 0 is consistent with it. |
| 2 | `reason_codes` when several rules match | Reasons of all matched rules in evaluation order, duplicates removed, `NONE` dropped unless it is the only reason. No match: `[default.reason]`. | §8.2: "From the matched rules … Order matters." |
| 3 | `facts` contents | Every built-in fact and feature (`account.*`, `txn.*`, `counterparty.*`, `f.*`) that any enabled rule of the live ruleset reads, including rules that were not evaluated because an earlier rule stopped. Missing → `null`. Never `event.*`, never names that are not in the keyword table (`undefined.*`). | §8.2 wording; matches Night 0 (facts of both R-ATO-02 and R-ATO-03 are present). |
| 4 | Duplicate detection: what is "the same payload"? | The whole event JSON **except `received_at`**. | `received_at` is network data (§7.2: "delayed by the network … has no order"). A re-delivery can carry another `received_at`; it is still the same event. |
| 5 | `received_at` earlier than `ts` | 400 `INVALID_FIELD`. | §7.2 says it is never earlier than `ts`, so it is an impossible value. |
| 6 | `SESSION_START` with `seq` other than 1 | 400 `INVALID_FIELD`; a different `SESSION_START` at seq 1 for a live night is 409 `PAYLOAD_MISMATCH`. | §6: seq 1 is always SESSION_START. |
| 7 | Gap timeout start | A missing slot's wait is measured from the earliest parked event proving that gap. Processing an earlier buffered event never resets an elapsed wait. All missing seqs below the lowest waiting seq are given up together. | Interleaved gaps in one burst share elapsed waiting time instead of accumulating 1.5 s per gap. An ooo wave (≤100 ms stagger) fits inside the wait. A late copy gets 409 `STALE_SEQ`. |
| 8 | Event order among valid events | Strictly by `seq`. `ts` / `received_at` never decide order. | §7.2. |
| 9 | 422 `COMPILATION_FAILED` | Never returned. SESSION_START / RULES_UPDATE get the plain ACK at once; compilation runs in the background and the next money event waits for it. Every enabled rule that compiles is used (LLM, else cache / parser fallback). If no rule of a RULES_UPDATE compiles, the previous ruleset stays; if no rule of a SESSION_START compiles, the night runs on its default. | Rule Language §1.8: the expected answer is always the ACK, so 422 always loses that check, and dropping a whole ruleset because one rule failed made every later decision wrong (audit, reproduced: a valid HOLD rule was lost). Answering the ACK at once also keeps SESSION_START far below the 8 s limit. |
| 10 | Compile time vs 8 s limit | Compilation starts as soon as SESSION_START / RULES_UPDATE arrives (even out of order), with a 6.5 s budget enforced for the whole ruleset. Results are cached by exact text. | Leaves headroom inside the 8 s request limit; expired missing-slot waits are not restarted behind compilation. |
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
| E | Compiled rules cached by exact text in memory and in versioned `cache/compiled_rules.json`; obsolete generated formats are ignored. Night 0 rules are seeded in `app/seed_rules.json`. | Same text → same rule, instant, no API cost; obsolete cached translations cannot mask fixed bugs. |
| F | LLM key read from host environment variables, with `.env` providing defaults only. `.env` is git-ignored. | A stale local file cannot override deployment credentials/settings. Secrets never go to GitHub. |
| G | Sessions are forgotten 6 h after their last event. | Bounded memory over 48 h. |
| H | Any unexpected exception inside one event never kills the night; the night keeps going. | Reliability. |
| I | Store every processed event and maintain indexes for all five feature keys regardless of current rules. Use binary searches for window boundaries. | Preserve rules-update history while avoiding full-night scans for every feature. |
| J | Compare votes after canonicalizing commutative AND/OR children and same-kind nesting; preserve all leaves. | Equivalent translations agree without equating candidates that read different facts. |

## Audit fixes (10 Dec, evening)

| # | Problem found | Fix |
|---|---|---|
| I | One uncompilable rule made the whole ruleset 422, so a night could run with no rules at all. | Best-effort ruleset (see #9). |
| II | `.env` lost to the shell's `ANTHROPIC_*` variables: the proxy token went to api.anthropic.com and every LLM call failed with 401, silently falling back to the parser. | `NIGHTWATCH_LLM_*` names, one consistent source for URL + credential, 401/403 logged loudly with a 60 s parser cool-down, live status on `GET /`. |
| III | SESSION_START waited for compilation (up to 6.5 s) before the ACK. | ACK at once; compilation queued per night in seq order. |
| IV | Parser mapped unknown numeric phrases onto text fields (`event.device_id lt 3`). | Numeric comparison on a text field becomes an `undefined.*` fact (always missing). |
| V | The provider limit (60 req/min) is per key, not per process. | Do not run the LLM test suite against the same key while the deployed service is being graded. |

## Things the user still has to do

1. Deploy (any always-on host, one instance, one worker). Set `NIGHTWATCH_LLM_BASE_URL=https://api.fableaiapi.com` and `NIGHTWATCH_LLM_TOKEN=<key>` on the host, then open `GET /` and check `llm_status.errors` stays 0 after the first night.
2. Keep it live and unchanged until finalists are announced on 14 Dec 2026, 10:00 PM (BST), following the supplied round announcement and rulebook. Do not redeploy or commit after 10:00 PM on 10 Dec. Disable auto-deploy before the deadline.
3. Submit the repository link while it is private before 10:00 PM; keep it private until 10:00 PM, then make it public by 10:05 PM. Include the HTTPS base URL and explanation video in the official submission form; retain the deployed commit hash.
4. Record a short explanation video demonstrating the architecture and a working example. A 2–3 minute duration is a suggestion, not an organizer requirement established by the supplied announcement.
5. Check the API key's credit / rate limit on the fableaiapi dashboard.
