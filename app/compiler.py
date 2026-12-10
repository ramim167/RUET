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


def load_env_file():
    """Load KEY=VALUE pairs from .env (non-empty values override the OS env)."""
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
            os.environ[k] = v


load_env_file()


def _settings():
    return {
        "base": os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/"),
        "token": os.environ.get("ANTHROPIC_AUTH_TOKEN", ""),
        "key": os.environ.get("ANTHROPIC_API_KEY", ""),
        "model": os.environ.get("NIGHTWATCH_MODEL", "claude-sonnet-5-5"),
        "timeout": float(os.environ.get("NIGHTWATCH_LLM_TIMEOUT", "6.0")),
    }


def llm_configured():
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
                out = json.loads(self.path.read_text(encoding="utf-8"))
            out[_h(text)] = {"text": text, "rule": {k: v for k, v in rule.items() if k != "source"},
                             "source": source}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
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


async def _llm_call(text, model, timeout, feedback=None):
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
            named = any(w in low for v in vals for w in TYPE_WORDS.get(v, [str(v).lower()]))
            if not named:
                log.warning("dropping unstated event.type check %s", c)
                continue
        kept.append(c)
    if len(kept) == len(when["all"]):
        return rule
    new_when = kept[0] if len(kept) == 1 else {"all": kept}
    return dict(rule, when=new_when)


async def _compile_one(text, model, deadline):
    feedback = None
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining < 0.5:
            raise TimeoutError("no time left for LLM")
        reply = await _llm_call(text, model, remaining, feedback)
        try:
            return _guard_event_type(text, normalize(_extract_json(reply)))
        except (BadRule, json.JSONDecodeError, ValueError) as e:
            feedback = (reply, str(e))
            log.warning("LLM output invalid (%s), retrying", e)
    raise BadRule("LLM output invalid twice")


def _canon(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


async def _arbitrate(text, cands, model, deadline):
    remaining = deadline - time.monotonic()
    if remaining < 0.8:
        raise TimeoutError("no time to arbitrate")
    note = ("Two compilers disagree on this text. Candidates:\n" +
            "\n".join(f"{i + 1}. {_canon(c)}" for i, c in enumerate(cands)) +
            "\nRe-read the text word by word against the conventions and keyword table and return the "
            "single correct compilation (it may differ from both). JSON object only.")
    reply = await _llm_call(text + "\n\n" + note, model, remaining)
    return _guard_event_type(text, normalize(_extract_json(reply)))


async def _compile_llm(text, deadline):
    """Compile with two models in parallel; arbitrate if they disagree."""
    s = _settings()
    models = [m.strip() for m in os.environ.get(
        "NIGHTWATCH_MODELS", f"{s['model']},claude-opus-5-5").split(",") if m.strip()]
    models = list(dict.fromkeys(models))[:2]
    vote_deadline = deadline - 1.8 if len(models) > 1 else deadline
    tasks = [asyncio.ensure_future(_compile_one(text, m, vote_deadline)) for m in models]
    results = []
    for t in tasks:
        try:
            results.append(await t)
        except Exception as e:
            log.warning("compile with one model failed: %s", e)
            results.append(None)
    good = [r for r in results if r is not None]
    if not good:
        # last chance: single model with whatever time is left
        return await _compile_one(text, models[0], deadline)
    if len(good) == 1 or all(_canon(g) == _canon(good[0]) for g in good):
        return good[0]
    # the deterministic parser breaks the tie when it agrees with one model
    try:
        p = rule_parser.parse_rule(text)
        if p is not None:
            p = normalize(p)
            for g in good:
                if _canon(g) == _canon(p):
                    log.info("parser broke the tie")
                    return g
    except Exception:
        pass
    try:
        return await _arbitrate(text, good, models[-1], deadline)
    except Exception as e:
        log.warning("arbitration failed: %s", e)
        return good[-1]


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


async def compile_ruleset(rs, budget=6.5):
    """Compile a ruleset.  Returns (compiled_ruleset, ok)."""
    rules = rs.get("rules") or []
    default = rs.get("default") or {}
    ordered = sorted([r for r in rules if isinstance(r, dict)], key=_sort_key)
    enabled = [r for r in ordered if r.get("enabled") is True]
    results = await asyncio.gather(*(compile_rule(r.get("text"), budget) for r in enabled))
    compiled = []
    ok = True
    for r, c in zip(enabled, results):
        if c is None:
            ok = False
            log.error("could not compile rule %s: %r", r.get("id"), r.get("text"))
            continue
        compiled.append({"id": r.get("id"), "priority": r.get("priority"),
                         "when": c["when"], "then": c["then"], "stop": c["stop"],
                         "source": c.get("source")})
    d = default.get("decision") if default.get("decision") in DECISIONS else "APPROVE"
    reason = default.get("reason") if default.get("reason") in REASONS else "NONE"
    return {"version": rs.get("version"), "default": {"decision": d, "reason": reason},
            "rules": compiled}, ok
