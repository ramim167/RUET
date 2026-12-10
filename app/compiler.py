"""Compiles spoken rule texts into executable rules.

Strategy:
  1. exact cache (memory + disk, seeded with known texts)        -> instant
  2. LLM (Anthropic Messages API, temperature 0, strict schema)  -> ~2-5 s
  3. deterministic parser of the desk's conventions (fallback)   -> instant
Compiled results are validated against the keyword table and the language.
"""
import asyncio
import re
import hashlib
import json
import logging
import os
import time
from pathlib import Path

import httpx

from .keywords import ALL_KEYWORDS, DECISIONS, OPERATORS, REASONS
from .prompt import SYSTEM_PROMPT
from . import parser as rule_parser

log = logging.getLogger("nightwatch.compiler")

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = Path(os.environ.get("NIGHTWATCH_CACHE_DIR", ROOT / "cache"))
SEED_FILE = ROOT / "app" / "seed_rules.json"
CACHE_SCHEMA_VERSION = 2


DOTENV = {}


def load_env_file():
    """Load local defaults without overriding explicitly configured host values.

    The raw .env values are also kept in DOTENV, so LLM credentials written in
    .env are never mixed with unrelated ANTHROPIC_* variables of the shell
    (e.g. the ones a coding assistant sets for itself).
    """
    DOTENV.clear()
    p = ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if v:
            DOTENV[k] = v
            os.environ.setdefault(k, v)


load_env_file()


DEFAULT_BASE = "https://api.anthropic.com"


def _llm_credentials():
    """(base_url, bearer_token, api_key, source) from one consistent source.

    Priority: NIGHTWATCH_LLM_* (host env, then .env)  >  ANTHROPIC_* written in
    .env  >  ANTHROPIC_* of the host environment.  Base URL and credential are
    always taken from the same source, so they can never be mixed up.
    """
    for src, label in ((os.environ, "env:NIGHTWATCH_LLM_*"), (DOTENV, ".env:NIGHTWATCH_LLM_*")):
        tok, key = src.get("NIGHTWATCH_LLM_TOKEN", ""), src.get("NIGHTWATCH_LLM_API_KEY", "")
        if tok or key:
            return (src.get("NIGHTWATCH_LLM_BASE_URL") or DEFAULT_BASE).rstrip("/"), tok, key, label
    tok, key = DOTENV.get("ANTHROPIC_AUTH_TOKEN", ""), DOTENV.get("ANTHROPIC_API_KEY", "")
    if tok or key:
        return (DOTENV.get("ANTHROPIC_BASE_URL") or DEFAULT_BASE).rstrip("/"), tok, key, ".env:ANTHROPIC_*"
    env = os.environ
    return ((env.get("ANTHROPIC_BASE_URL") or DEFAULT_BASE).rstrip("/"),
            env.get("ANTHROPIC_AUTH_TOKEN", ""), env.get("ANTHROPIC_API_KEY", ""), "env:ANTHROPIC_*")


def _settings():
    base, token, key, source = _llm_credentials()
    return {
        "base": base,
        "token": token,
        "key": key,
        "source": source,
        "model": os.environ.get("NIGHTWATCH_MODEL", "claude-sonnet-5-5"),
        "timeout": float(os.environ.get("NIGHTWATCH_LLM_TIMEOUT", "6.0")),
    }


def llm_configured():
    if os.environ.get("NIGHTWATCH_DISABLE_LLM") == "1":
        return False
    s = _settings()
    return bool(s["token"] or s["key"])


# ---------------------------------------------------------------------------
# Validation of a compiled rule
# ---------------------------------------------------------------------------

class BadRule(Exception):
    pass


def _check_cond(c, depth=0):
    if depth > 12 or not isinstance(c, dict):
        raise BadRule("condition is not an object")
    keys = set(c)
    if keys == {"all"} or keys == {"any"}:
        lst = c[next(iter(keys))]
        if not isinstance(lst, list):
            raise BadRule("all/any must be a list")
        for x in lst:
            _check_cond(x, depth + 1)
        return
    if keys == {"not"}:
        _check_cond(c["not"], depth + 1)
        return
    if "fact" in c and "op" in c:
        if not isinstance(c["fact"], str):
            raise BadRule("fact must be a string")
        op = c["op"]
        if op not in OPERATORS:
            raise BadRule(f"unknown operator {op}")
        v = c.get("value")
        if op in ("gt", "gte", "lt", "lte"):
            if not (isinstance(v, int) and not isinstance(v, bool)):
                raise BadRule(f"{op} needs an integer value")
        if op in ("in", "not_in", "contains_any") and not isinstance(v, list):
            raise BadRule(f"{op} needs a list value")
        if op == "contains_any" and not all(isinstance(x, str) for x in v):
            raise BadRule("contains_any needs strings")
        f = c["fact"]
        if f not in ALL_KEYWORDS and not f.startswith("undefined."):
            raise BadRule(f"unknown fact {f}")
        return
    raise BadRule(f"bad condition keys {sorted(keys)}")


def normalize(rule):
    if not isinstance(rule, dict):
        raise BadRule("rule is not an object")
    when = rule.get("when")
    then = rule.get("then")
    if not isinstance(then, dict):
        raise BadRule("missing then")
    _check_cond(when)
    d = then.get("decision")
    r = then.get("reason")
    if d not in DECISIONS:
        raise BadRule(f"bad decision {d}")
    if r not in REASONS:
        raise BadRule(f"bad reason {r}")
    freeze = then.get("freeze", False) is True and d == "DECLINE"
    stop = rule.get("stop")
    if not isinstance(stop, bool):
        raise BadRule("stop must be boolean")
    return {"when": when, "then": {"decision": d, "reason": r, "freeze": freeze}, "stop": stop}


def _extract_json(text):
    s = text.find("{")
    if s < 0:
        raise BadRule("no JSON in reply")
    obj, _ = json.JSONDecoder().raw_decode(text[s:])
    return obj


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

def _h(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class RuleCache:
    def __init__(self):
        self.mem = {}
        self.path = CACHE_DIR / "compiled_rules.json"
        for p in (SEED_FILE, self.path):
            try:
                data = json.loads(Path(p).read_text(encoding="utf-8"))
                if p == self.path:
                    if data.get("schema_version") != CACHE_SCHEMA_VERSION:
                        continue  # old generated translations may contain fixed parser bugs
                    data = data["rules"]
                for k, v in data.items():
                    try:
                        self.mem[k] = normalize(v["rule"]) | {"source": v.get("source", "seed")}
                    except Exception:
                        pass
            except Exception:
                pass

    def get(self, text):
        return self.mem.get(_h(text))

    def put(self, text, rule, source):
        self.mem[_h(text)] = dict(rule, source=source)
        if source == "parser":
            return  # only persist LLM / seed results
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            out = {}
            if self.path.exists():
                previous = json.loads(self.path.read_text(encoding="utf-8"))
                if previous.get("schema_version") == CACHE_SCHEMA_VERSION:
                    out = previous["rules"]
            out[_h(text)] = {"text": text, "rule": {k: v for k, v in rule.items() if k != "source"},
                             "source": source}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"schema_version": CACHE_SCHEMA_VERSION, "rules": out},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except Exception as e:  # cache persistence is best effort
            log.warning("cache write failed: %s", e)


CACHE = RuleCache()
_inflight = {}
_client = None


def _http():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0),
                                    limits=httpx.Limits(max_connections=50))
    return _client


LLM_STATUS = {"calls": 0, "ok": 0, "errors": 0, "last_ok": None, "last_error": None}


def llm_status():
    s = _settings()
    return {"configured": llm_configured(), "source": s["source"], "base_url": s["base"],
            "models": [m.strip() for m in os.environ.get(
                "NIGHTWATCH_MODELS", "claude-opus-5-5,claude-sonnet-5-5").split(",") if m.strip()],
            **LLM_STATUS}


async def _llm_call(text, model, timeout, feedback=None):
    try:
        reply = await _llm_call_raw(text, model, timeout, feedback)
    except Exception as e:
        LLM_STATUS["errors"] += 1
        LLM_STATUS["last_error"] = f"{time.strftime('%H:%M:%S')} {str(e)[:160]}"
        raise
    LLM_STATUS["ok"] += 1
    LLM_STATUS["last_ok"] = time.strftime("%H:%M:%S")
    return reply


async def _llm_call_raw(text, model, timeout, feedback=None):
    LLM_STATUS["calls"] += 1
    s = _settings()
    headers = {"anthropic-version": "2023-06-01", "content-type": "application/json"}
    if s["token"]:
        headers["authorization"] = f"Bearer {s['token']}"
    else:
        headers["x-api-key"] = s["key"]
    user = f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"
    messages = [{"role": "user", "content": user}]
    if feedback:
        messages += [{"role": "assistant", "content": feedback[0]},
                     {"role": "user", "content": f"That output is invalid: {feedback[1]}. "
                                                 "Return the corrected JSON object only."}]
    body = {
        "model": model,
        "max_tokens": 2000,
        "temperature": 0,
        "system": [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        "messages": messages,
    }
    r = await asyncio.wait_for(_http().post(f"{s['base']}/v1/messages", headers=headers, json=body),
                               timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"LLM HTTP {r.status_code}: {r.text[:200]}")
    data = r.json()
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


TYPE_WORDS = {
    "TRANSFER": ["transfer"],
    "MFS_CASHOUT": ["cash-out", "cash out", "cashout"],
    "CARD_TXN": ["card payment", "card transaction", "card purchase"],
    "BILL_PAY": ["bill payment", "bill"],
    "LOGIN": ["log in", "login", "logged in"],
    "DEVICE_CHANGE": ["device change", "changed device", "changed their device"],
    "SIM_SWAP": ["sim swap", "sim was swapped", "sim card"],
    "PASSWORD_RESET": ["password reset", "password was reset"],
    "BENEFICIARY_ADD": ["beneficiary"],
    "SALARY_CREDIT": ["salary"],
    "REMITTANCE_IN": ["remittance"],
    "ANALYST_VERDICT": ["verdict"],
}
OUT_LISTS = re.compile(r"\((?:a |an )?transfers?, (?:an )?mfs cash-outs?, (?:a )?card payments? or (?:a )?bill payments?\)")


def _guard_event_type(text, rule):
    """Drop top-level event.type checks whose type the text never names."""
    when = rule["when"]
    if not (isinstance(when, dict) and "all" in when):
        return rule
    low = OUT_LISTS.sub(" ", text.lower())
    kept = []
    for c in when["all"]:
        if isinstance(c, dict) and c.get("fact") == "event.type" and c.get("op") in ("eq", "in"):
            vals = c["value"] if isinstance(c.get("value"), list) else [c.get("value")]
            if not vals or any(not isinstance(v, str) for v in vals):
                # Empty membership and intentionally wrong JSON types are
                # meaningful false conditions, not inferred event-type guards.
                kept.append(c)
                continue
            named = any(w in low for v in vals for w in TYPE_WORDS.get(v, [str(v).lower()]))
            if not named:
                log.warning("dropping unstated event.type check %s", c)
                continue
        kept.append(c)
    if len(kept) == len(when["all"]):
        return rule
    new_when = kept[0] if len(kept) == 1 else {"all": kept}
    return dict(rule, when=new_when)


class RateLimited(Exception):
    pass


class RateLimiter:
    """Sliding-window limiter shared by every LLM call (the key allows 60/min)."""

    def __init__(self, per_minute):
        self.per_minute = per_minute
        self.stamps = []
        self.blocked_until = 0.0

    async def acquire(self, deadline):
        while True:
            now = time.monotonic()
            if now < self.blocked_until:
                raise RateLimited("provider rate limit cool-down")
            self.stamps = [t for t in self.stamps if now - t < 60.0]
            if len(self.stamps) < self.per_minute:
                self.stamps.append(now)
                return
            wait = 60.0 - (now - self.stamps[0]) + 0.01
            if now + wait > deadline - 1.0:
                raise RateLimited("local rate limit")
            await asyncio.sleep(wait)

    def cool_down(self, seconds=20.0):
        self.blocked_until = time.monotonic() + seconds


LIMITER = RateLimiter(int(os.environ.get("NIGHTWATCH_RPM", "50")))


async def _compile_one(text, model, deadline):
    feedback = None
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining < 0.5:
            raise TimeoutError("no time left for LLM")
        await LIMITER.acquire(deadline)
        try:
            reply = await _llm_call(text, model, deadline - time.monotonic(), feedback)
        except RuntimeError as e:
            if "HTTP 429" in str(e):
                LIMITER.cool_down()
                raise RateLimited(str(e))
            if "HTTP 401" in str(e) or "HTTP 403" in str(e):
                # wrong key or wrong base URL: do not hammer the provider,
                # the deterministic parser takes over for a while
                log.error("LLM authentication failed (%s via %s); check NIGHTWATCH_LLM_BASE_URL / "
                          "NIGHTWATCH_LLM_TOKEN. Using the parser for 60 s.", s_base(), _settings()["source"])
                LIMITER.cool_down(60.0)
                raise RateLimited(str(e))
            raise
        try:
            return _guard_event_type(text, normalize(_extract_json(reply)))
        except (BadRule, json.JSONDecodeError, ValueError) as e:
            feedback = (reply, str(e))
            log.warning("LLM output invalid (%s), retrying", e)
    raise BadRule("LLM output invalid twice")


def s_base():
    return _settings()["base"]


def _canon(x):
    """Voting identity: group order/nesting never changes a pure condition's meaning.

    Preserve every leaf so two candidates that read different facts do not agree.
    """
    def ordered(node):
        if isinstance(node, list):
            return [ordered(v) for v in node]
        if not isinstance(node, dict):
            return node
        for kind in ("all", "any"):
            if set(node) == {kind}:
                children = []
                for child in node[kind]:
                    child = ordered(child)
                    children.extend(child[kind] if isinstance(child, dict) and set(child) == {kind}
                                    else [child])
                return {kind: sorted(children, key=lambda c: json.dumps(c, sort_keys=True))}
        return {k: ordered(v) for k, v in node.items()}
    return json.dumps(ordered(x), sort_keys=True, ensure_ascii=False)


def _parsed(text):
    try:
        p = rule_parser.parse_rule(text)
        return normalize(p) if p is not None else None
    except Exception:
        return None


async def _compile_llm(text, deadline):
    """Primary model + deterministic parser vote; a second model breaks ties.

    Usually one LLM call per rule (keeps us far below the key's 60 req/min).
    """
    s = _settings()
    models = [m.strip() for m in os.environ.get(
        "NIGHTWATCH_MODELS", "claude-opus-5-5,claude-sonnet-5-5").split(",") if m.strip()]
    models = list(dict.fromkeys(models)) or [s["model"]]
    parsed = _parsed(text)
    r1 = None
    limited = False
    try:
        r1 = await _compile_one(text, models[0], deadline - (1.5 if len(models) > 1 else 0))
    except RateLimited as e:
        limited = True
        log.warning("rate limited: %s", e)
    except Exception as e:
        log.warning("primary model failed: %s", e)
    if r1 is not None and parsed is not None and _canon(r1) == _canon(parsed):
        return r1
    if limited and parsed is not None:
        return parsed
    if len(models) < 2:
        if r1 is not None:
            return r1
        if parsed is not None:
            return parsed
        raise BadRule("no compilation")
    r2 = None
    try:
        r2 = await _compile_one(text, models[1], deadline)
    except Exception as e:
        log.warning("secondary model failed: %s", e)
    cands = [c for c in (r1, r2, parsed) if c is not None]
    if not cands:
        raise BadRule("no compilation")
    # majority vote; ties go to the primary model, then the secondary
    for c in cands:
        if sum(_canon(c) == _canon(d) for d in cands) >= 2:
            return c
    return r1 or r2 or parsed


async def _compile_uncached(text, budget):
    deadline = time.monotonic() + budget
    if llm_configured():
        try:
            rule = await _compile_llm(text, deadline)
            CACHE.put(text, rule, "llm")
            return dict(rule, source="llm")
        except Exception as e:
            log.warning("LLM compile failed: %s", e)
    rule = rule_parser.parse_rule(text)
    if rule is not None:
        try:
            rule = normalize(rule)
            CACHE.put(text, rule, "parser")
            return dict(rule, source="parser")
        except BadRule as e:
            log.warning("parser output invalid: %s", e)
    return None


async def compile_rule(text, budget=6.5):
    """Return a compiled rule dict, or None if it cannot be compiled."""
    if not isinstance(text, str):
        return None
    hit = CACHE.get(text)
    if hit is not None:
        return hit
    key = _h(text)
    fut = _inflight.get(key)
    if fut is None:
        fut = asyncio.ensure_future(_compile_uncached(text, budget))
        _inflight[key] = fut
        fut.add_done_callback(lambda _f: _inflight.pop(key, None))
    return await asyncio.shield(fut)


def _sort_key(r):
    p = r.get("priority")
    if not (isinstance(p, int) and not isinstance(p, bool)):
        p = 0
    return (p, str(r.get("id", "")))


def _fallback(text):
    """Instant compilation without the LLM: cache, then the deterministic parser."""
    if not isinstance(text, str):
        return None
    hit = CACHE.get(text)
    if hit is not None:
        return hit
    p = _parsed(text)
    return dict(p, source="parser") if p is not None else None


async def compile_ruleset(rs, budget=6.5):
    """Compile a ruleset.  Returns (compiled_ruleset, ok).

    Best effort: every enabled rule that can be compiled is kept (a rule that
    cannot be compiled is left out and ok is False).  If the LLM is too slow,
    the remaining rules fall back to the cache / deterministic parser while
    the LLM keeps running in the background to fill the cache.
    """
    rules = rs.get("rules") or []
    default = rs.get("default") or {}
    ordered = sorted([r for r in rules if isinstance(r, dict)], key=_sort_key)
    enabled = [r for r in ordered if r.get("enabled") is True]
    rule_budget = max(0.0, budget - min(0.3, budget / 10))
    tasks = [asyncio.ensure_future(compile_rule(r.get("text"), rule_budget)) for r in enabled]
    if tasks:
        await asyncio.wait(tasks, timeout=budget)
    compiled = []
    ok = True
    for r, t in zip(enabled, tasks):
        c = None
        if t.done() and not t.cancelled() and t.exception() is None:
            c = t.result()
        else:
            if not t.done():
                t.cancel()
            elif not t.cancelled() and t.exception() is not None:
                log.warning("rule %s compile raised %r", r.get("id"), t.exception())
        if not isinstance(c, dict):
            c = _fallback(r.get("text"))
        if not isinstance(c, dict):
            ok = False
            log.error("could not compile rule %s: %r", r.get("id"), r.get("text"))
            continue
        compiled.append({"id": r.get("id"), "priority": r.get("priority"),
                         "when": c["when"], "then": c["then"], "stop": c["stop"],
                         "source": c.get("source")})
    d = default.get("decision") if default.get("decision") in DECISIONS else "APPROVE"
    reason = default.get("reason") if default.get("reason") in REASONS else "NONE"
    return {"version": rs.get("version"), "default": {"decision": d, "reason": reason},
            "rules": compiled, "failed": len(enabled) - len(compiled)}, ok
