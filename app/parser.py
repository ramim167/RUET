"""Deterministic fallback parser for the desk's spoken rules (Rule Language §1.7).

Used only when the LLM is unavailable or fails.  It relies on the published
conventions: fixed outcome words, fixed boundary words, quoted open values,
explicit grouping words, and features described by what/which/key/window.
Returns a compiled rule dict, or None if any part cannot be understood.
"""
import json
import re

from .keywords import FEATURES, OUT

NUM = r"(-?\d+)"
RECENT = r"\b(?:most recent|latest|last|previous)\b"
HISTORICAL_MEMO = rf"(?=.*\bmemo\b)(?=.*{RECENT})(?=.*\btransfers?\b)"
HISTORY_WINDOW = re.compile(
    r"\b(?:in|within|during|over)\s+the\s+"
    r"(?:(?:last|previous|preceding)\s+(\d+)\s+minutes\b|"
    r"(\d+)\s+minutes\s+(?:immediately\s+)?(?:before|preceding)\b)"
)
ELAPSED = re.compile(r"\b(?:minutes? (?:since|ago|have passed|has passed|had passed|elapsed)|"
                     r"(?:time|minutes) (?:has |have |had )?(?:passed|elapsed) since|"
                     r"(?:has|have|had) (?:passed|elapsed) since|"
                     r"since the (?:customer's )?(?:latest|last))\b")
DEVICE_CHANGE = re.compile(r"\b(?:device changes?|changed (?:their |the )?devices?|"
                           r"switched (?:their |the )?devices?|switched to (?:a )?(?:new|another) device|"
                           r"moved (?:the account )?to (?:a )?(?:new|another) device|moved the account)\b")
EVENT_AMOUNT_FILTER = re.compile(
    r"\b(?:(?:whose|with)\s+(?:an?\s+)?amounts?\s+(?:is\s+|of\s+)?|"
    r"(?:transfers?|cash-?outs?|card payments?)\s+of\s+)"
    r"(?:(at least|at most|no more than|more than|less than)\s+(-?\d+)|"
    r"(-?\d+)\s*(?:Taka\s+)?or\s+(more|less))", re.I
)
FAILED_LOGIN = re.compile(r"\b(?:fail(?:ed|ures?|ing)?|unsuccessful(?:ly)?|"
                          r"did not (?:succeed|work)|success (?:equals|is) false)\b")
SUCCESSFUL_LOGIN = re.compile(r"\b(?:successful(?:ly)?|succeeded|success (?:equals|is) true)\b")
EVENT_LOGIN_FILTER = re.compile(
    r"\b(?:whose|with)\s+(?:login )?success\s+(?:equals|is(?: equal to)?)\s+(true|false)\b",
    re.I,
)
EVENT_FIRST_PAID_FILTER = re.compile(
    r"\b(?:whose|with)\s+(?:(?:the\s+)?payee(?:'s)?\s+)?"
    r"(?:first[- ]paid date|(?:date\s+)?(?:the\s+)?(?:payee\s+was\s+)?first\s+paid|"
    r"date\s+(?:they|the customer)\s+first\s+paid\s+(?:the\s+)?payee)"
    r"\s+is\s+missing\s+or\s+null\b", re.I,
)


class ParseError(Exception):
    pass


# ----------------------------------------------------------------- outcome

REASON_WORDS = [
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]

OUTCOME_PATTERNS = [
    r"(?:,\s*)?(?:and\s+)?(?:then\s+)?\b(?:approve|hold|decline)\s+it\b(?:\s+for\s+the\s+analysts)?"
    r"(?:\s*,?\s*(?:as\s+(?:an?\s+)?(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation)|with\s+no\s+fraud\s+reason))?",
    r"(?:,\s*)?(?:and\s+)?\bfreeze\s+the\s+account\b",
    r"(?:,\s*)?(?:and\s+)?(?:then\s+)?\b(?:do\s*n[o']t|do not|never)\s+check\s+any\s+further\s+rules\b",
    r"(?:,\s*)?(?:and\s+)?(?:then\s+)?\bkeep\s+checking\s+the\s+rest\b",
    r"\bonce\s+(?:that|this|it)\s+matches\s*,?",
    r"\bif\s+(?:that|this|it)\s+matches\s*,?",
]


def parse_outcome(text):
    low = text.lower()
    m = re.search(r"\b(approve|hold|decline)\s+it\b", low)
    if not m:
        raise ParseError("no decision")
    decision = m.group(1).upper()
    reason = None
    for w, code in REASON_WORDS:
        if re.search(r"\bas\s+(?:an?\s+)?" + w + r"\b", low) or (code == "NONE" and w in low):
            reason = code
            break
    if reason is None:
        raise ParseError("no reason")
    freeze = "freeze the account" in low and decision == "DECLINE"
    if re.search(r"further\s+rules", low):
        stop = True
    elif re.search(r"checking\s+the\s+rest|check(?:ing)?\s+the\s+rest", low):
        stop = False
    else:
        raise ParseError("no stop flag")
    return {"decision": decision, "reason": reason, "freeze": freeze}, stop


def strip_outcome(text):
    s = text
    for p in OUTCOME_PATTERNS:
        s = re.sub(p, " ", s, flags=re.I)
    return s


# --------------------------------------------------------------- tokenising

OUTKIND_RE = re.compile(
    r"\(\s*(?:an?\s+)?transfers?\s*,\s*(?:an?\s+)?mfs\s+cash-?outs?\s*,\s*(?:an?\s+)?card\s+payments?\s*,?\s*or\s+(?:an?\s+)?bill\s+payments?\s*\)",
    re.I)


def protect(text):
    """Replace quoted strings with placeholders; return (text, values)."""
    vals = []

    def rep(m):
        if m.group(1) is not None:
            try:
                value = json.loads(m.group(0))
            except ValueError:
                value = m.group(1)
        else:
            value = m.group(2)
        vals.append(value)
        return f" QSTR{len(vals) - 1} "
    t = re.sub(r'"((?:\\.|[^"\\])*)"|“([^”]*)”', rep, text)
    t = t.replace("’", "'")
    t = OUTKIND_RE.sub(" OUTKINDS ", t)
    return t, vals


def clean(s):
    s = re.sub(r"\s+", " ", s).strip(" ,.;:")
    s = re.sub(r"^(?:and|then|if|when|that|so|also)\s+", "", s, flags=re.I)
    s = re.sub(r"^(?:and|then|if|when|that|so|also)\s+", "", s, flags=re.I)
    return s.strip(" ,.;:")


TYPED_VALUE_START = r'the\s+(?:number(?=\s+-?\d)|string(?=\s+QSTR\d))'
VALUE_START = (rf'(?:QSTR\d+|{TYPED_VALUE_START}|true|false|null|-?\d+|'
               r'elderly|students?|salaried|business customers?|expat famil\w*|general customers?|'
               r'NPSB|BEFTN|RTGS|INTERNAL|ONLINE|POS|FRAUD|LEGIT|aged\s+\d+)\b')
LIST_COMPARISON = re.compile(
    r"\b(?:(?:one|none) of|contains any of)\b", re.I
)


# ---------------------------------------------------------------- grouping

def split_list(s):
    """Split 'A, B, and C' / 'A; B; C' / 'A, B or C' at top level."""
    parts = re.split(r"\s*;\s*|\s*,\s*(?:and|or)\s+|\s*,\s*|\s+(?:and|or)\s+(?=(?:the|it|its|this|their|his|her|a|an|whether|either|both|it's)\b)", s)
    return [clean(p) for p in parts if clean(p)]


def split_pair(s):
    """Find the outer separator of nested prefix 'both/either' groups.

    Each prefix owns exactly two operands. An inner group is complete after its
    second operand, so its parent's next separator must not be swallowed.
    """
    stack = []
    operand_start = 0
    for token in re.finditer(r'\b(both|either|and|or)\b', s, re.I):
        word = token.group().lower()
        tail = s[token.end():].lstrip().lower()
        if word == 'or' and re.match(r'(?:null\b|(?:more|less|fewer)\b(?!\s+than\b))', tail):
            continue
        if word == 'or':
            # Published history keywords can combine two past event types.
            left = s[operand_start:token.start()]
            transfer_first = (re.search(r'\btransfers?\s*$', left, re.I)
                              and re.match(r'(?:logins?|mfs cash-outs?|card payments?|bill payments?)\b', tail))
            transfer_second = (re.search(r'\b(?:logins?|mfs cash-outs?)\s*$', left, re.I)
                               and re.match(r'transfers?\b', tail))
            if transfer_first or transfer_second:
                continue
        if (word in ('and', 'or') and re.match(VALUE_START, tail, re.I)
                and LIST_COMPARISON.search(s, operand_start, token.start())):
            # Connectors between list values belong to the leaf, not the group.
            continue
        if word in ('both', 'either'):
            if word == 'both' and re.match(r'(?:ends|sides)\b', tail):
                continue
            stack.append(['and' if word == 'both' else 'or', False])
            operand_start = token.end()
            continue
        while stack and stack[-1][1]:
            stack.pop()
        if stack and word == stack[-1][0]:
            if len(stack) == 1:
                prefix_end = re.match(r'(?:both|either)\s+', s, re.I).end()
                return s[prefix_end:token.start()], s[token.end():]
            stack[-1][1] = True
            operand_start = token.end()
    raise ParseError('unclosed both/either group')


def parse_cond(s, vals):
    s = clean(s)
    low = s.lower()
    if not s:
        raise ParseError("empty condition")
    # not
    m = re.match(r"(?:it\s+is|it's)\s+not\s+the\s+case\s+that\s+(.*)$", s, re.I)
    if m:
        return {"not": parse_cond(m.group(1), vals)}
    # explicit list groups
    m = re.match(r"(?:all of these(?: are true| are met| hold)?|all of the following|(?:two|three|four|five|six|\d+) things(?: come together| hold| are true)?)\s*:\s*(.*)$", s, re.I)
    if m:
        return {"all": [parse_cond(p, vals) for p in split_items(m.group(1))]}
    m = re.match(r"(?:any one of these|any of these conditions|at least one of these|any one of the following)\s*:\s*(.*)$", s, re.I)
    if m:
        return {"any": [parse_cond(p, vals) for p in split_items(m.group(1))]}
    # "A, B, and on top of both of those either C or D"
    m = re.match(r"(.*?)\s*,?\s*(?:and\s+)?on top of (?:both of )?(?:those|that|these)\s*,?\s*(.*)$", s, re.I)
    if m:
        left = parse_cond(m.group(1), vals)
        right = parse_cond(m.group(2), vals)
        items = left["all"] if "all" in left else [left]
        return {"all": items + [right]}
    if re.match(r'(?:both|either)\s+', s, re.I):
        left, right = split_pair(s)
        kind = 'all' if low.startswith('both ') else 'any'
        return {kind: [parse_cond(left, vals), parse_cond(right, vals)]}
    # top-level conjunction "A, and B, and either C or D"
    parts = split_top_and(s)
    if len(parts) > 1:
        return {"all": [parse_cond(p, vals) for p in parts]}
    # Resolve constants only after their enclosing groups and negation. An
    # empty child must never erase its siblings or a surrounding `not`.
    if re.search(r"all of an empty list of conditions", low):
        return {"all": []}
    if re.search(r"any (?:one )?of an empty list of conditions", low):
        return {"any": []}
    return parse_leaf(s, vals)


def split_items(s):
    separators = re.compile(
        r"\s*;\s*|\s*,\s*(?:and|or)\s+|"
        rf"\s*,\s+(?!{TYPED_VALUE_START})(?=(?:the|it|its|this|their|a|an|whether|either|both|it's|they|he|she)\b)",
        re.I,
    )
    parts, start = [], 0
    for sep in separators.finditer(s):
        if (";" not in sep.group()
                and re.match(VALUE_START, s[sep.end():], re.I)
                and LIST_COMPARISON.search(s, start, sep.start())):
            continue
        parts.append(s[start:sep.start()])
        start = sep.end()
    parts.append(s[start:])
    return [clean(p) for p in parts if clean(p)]


def split_top_and(s):
    """Split on ' and ' / ', and ' outside either/both constructs."""
    tokens = re.split(
        rf"(\s*,\s*and\s+|\s+and\s+|\s*,\s+(?!{TYPED_VALUE_START})(?=(?:either|both|it's|it is|the|their|this)\b))",
        s,
        flags=re.I,
    )
    parts, cur, depth = [], "", 0
    for i, tok in enumerate(tokens):
        if i % 2 == 1:
            # separator
            if (i+1 < len(tokens) and re.match(VALUE_START, tokens[i+1].lstrip(), re.I)
                    and LIST_COMPARISON.search(cur)):
                cur += tok
                continue
            if depth == 0 and cur.strip():
                parts.append(cur)
                cur = ""
            else:
                cur += tok
            continue
        low = tok.lower()
        if re.search(r"\b(?:either|both)\b", low):
            depth = 1
        cur += tok
        if depth and re.search(r"\bor\b(?!\s+(?:more|less|fewer)\b)", low) and "either" in cur.lower():
            depth = 0
    if cur.strip():
        parts.append(cur)
    parts = [clean(p) for p in parts if clean(p)]
    return parts


# ------------------------------------------------------------------- leaves

ENUM_WORDS = [
    (r"\belderly\b", "event.customer.segment", "ELDERLY"),
    (r"\bstudents?\b", "event.customer.segment", "STUDENT"),
    (r"\bsalaried\b", "event.customer.segment", "SALARIED"),
    (r"\bbusiness (?:customers?|segment)\b", "event.customer.segment", "BUSINESS"),
    (r"\bexpat famil", "event.customer.segment", "EXPAT_FAMILY"),
    (r"\bgeneral (?:customers?|segment)\b", "event.customer.segment", "GENERAL"),
]
AGE_WORDS = [(r"60 or more|60\+|over 60|60 and (?:over|above)|aged 60", "60+"),
             (r"46\s*(?:-|to)\s*59", "46-59"), (r"36\s*(?:-|to)\s*45", "36-45"),
             (r"26\s*(?:-|to)\s*35", "26-35"), (r"18\s*(?:-|to)\s*25", "18-25")]
AGE_BAND = r"(?:18-25|26-35|36-45|46-59|60\+)"
AGE_FIELD = r"\bage (?:band|group|bracket)\b"
RAILS = ["NPSB", "BEFTN", "RTGS", "INTERNAL"]
EVENT_TYPE_NAMES = {
    'login': 'LOGIN', 'device change': 'DEVICE_CHANGE', 'sim swap': 'SIM_SWAP',
    'password reset': 'PASSWORD_RESET', 'beneficiary add': 'BENEFICIARY_ADD',
    'transfer': 'TRANSFER', 'mfs cash-out': 'MFS_CASHOUT', 'mfs cash out': 'MFS_CASHOUT',
    'card payment': 'CARD_TXN', 'bill payment': 'BILL_PAY',
    'salary credit': 'SALARY_CREDIT', 'incoming remittance': 'REMITTANCE_IN',
    'analyst verdict': 'ANALYST_VERDICT', 'rules update': 'RULES_UPDATE',
    'session start': 'SESSION_START', 'session end': 'SESSION_END',
}


def parse_value_list(s, vals):
    items = []
    for item in re.split(r'\s*,\s*(?:(?:and|or)\s+)?'
                         r'|\s+(?:and|or)\s+(?!more\b|less\b|fewer\b|over\b|above\b)', s, flags=re.I):
        item = clean(item)
        if not item:
            continue
        item = re.sub(r'\s+(?:Taka|minutes|days)$', '', item, flags=re.I)
        if re.fullmatch(r'(?:the\s+(?:number|string)\s+)?(?:QSTR\d+|-?\d+|true|false|null)', item):
            items.append(typed_value(item, vals))
        elif re.fullmatch(AGE_BAND, item):
            items.append(item)
        elif re.fullmatch(r'[A-Z][A-Z0-9_+-]+', item):
            items.append(item)
        else:
            low = re.sub(r'^an?\s+', '', item.lower())
            if low in EVENT_TYPE_NAMES:
                items.append(EVENT_TYPE_NAMES[low])
                continue
            fact, value = plain_enum(low)
            if fact is not None:
                items.append(value)
            elif low in ('fraud', 'legit'):
                items.append(low.upper())
            else:
                raise ParseError(f'unknown list value {item!r}')
    return items


def typed_value(s, vals):
    """Value after an equality word, honouring explicitly named types."""
    s = s.strip()
    m = re.match(r"the\s+number\s+" + NUM, s, re.I)
    if m:
        return int(m.group(1))
    m = re.match(r"the\s+string\s+QSTR(\d+)", s, re.I)
    if m:
        return vals[int(m.group(1))]
    m = re.match(r"QSTR(\d+)", s)
    if m:
        return vals[int(m.group(1))]
    m = re.match(r"(true|false|null)\b", s, re.I)
    if m:
        return {"true": True, "false": False, "null": None}[m.group(1).lower()]
    m = re.match(rf'({AGE_BAND})(?:\s|$)', s)
    if m:
        return m.group(1)
    m = re.match(NUM, s)
    if m:
        return int(m.group(1))
    m = re.match(r"([A-Z][A-Z0-9_+-]+)\b", s)
    if m:
        return m.group(1)
    low = re.sub(r'^an?\s+', '', s.lower())
    if low in EVENT_TYPE_NAMES:
        return EVENT_TYPE_NAMES[low]
    fact, value = plain_enum(low)
    if fact is not None:
        return value
    if low in ('fraud', 'legit'):
        return low.upper()
    raise ParseError(f"no value in {s!r}")


def parse_leaf(s, vals):
    low = s.lower()
    # Only an explicit event-type statement adds an event.type condition.
    type_match = re.fullmatch(
        r"(?:(?:the|this) )?(?:event|event type|kind of (?:the )?event|type of (?:the )?event) "
        r"(is not equal to|is something other than|is equal to|equals|is|was) "
        r"(?:an? )?(.+)", low)
    if type_match and type_match.group(2) in EVENT_TYPE_NAMES:
        op = 'neq' if type_match.group(1) in ('is not equal to', 'is something other than') else 'eq'
        return {'fact': 'event.type', 'op': op, 'value': EVENT_TYPE_NAMES[type_match.group(2)]}
    if re.search(rf"\baged\b|{AGE_FIELD}", low) and not re.search(
            r'is not equal to|is something other than|is (?:one|none) of|is missing or null', low):
        for pat, av in AGE_WORDS:
            if re.search(pat, low):
                conds = []
                f, v = plain_enum(re.sub(r"aged.*$", "", low))
                if f is not None and f != "event.customer.age_band":
                    conds.append({"fact": f, "op": "eq", "value": v})
                conds.append({"fact": "event.customer.age_band", "op": "eq", "value": av})
                return conds[0] if len(conds) == 1 else {"all": conds}
    # operator detection
    op = value = None
    subj = s
    scan = s
    if HISTORY_WINDOW.search(low):
        # Filters on earlier events cannot supply the comparison on the feature.
        # Keep offsets stable so a matched operator still slices the original text.
        for event_filter in (EVENT_AMOUNT_FILTER, EVENT_LOGIN_FILTER, EVENT_FIRST_PAID_FILTER):
            scan = event_filter.sub(lambda m: " " * len(m.group()), scan)
    m = re.search(r"\bis\s+missing\s+or\s+null\b", scan, re.I)
    if m:
        op, value, subj = "is_missing", None, s[:m.start()]
    if op is None:
        m = re.search(r"\bcontains\s+any\s+of\s+(?:these|the following)(?:\s+words)?\s*,?\s*(?:ignoring\s+case)?\s*:?\s*(.*)$", s, re.I)
        if m:
            op, value, subj = "contains_any", [v for v in parse_value_list(m.group(1), vals) if isinstance(v, str)], s[:m.start()]
        elif re.search(r"contains any of an empty list", low):
            op, value, subj = "contains_any", [], s[:low.find("contains any")]
    if op is None:
        m = re.search(r"\b(?:is|are|was|were|came from|comes from|is from)\s+(none|one)\s+of\s+(.*)$", s, re.I)
        if m:
            op = "not_in" if m.group(1).lower() == "none" else "in"
            rest = re.sub(r'^(?:these|the following)(?:\s+(?:values|countries|words|segments|rails|types|methods|categories|(?:age )?(?:bands|groups|brackets)))?\s*:?\s*',
                          '', m.group(2), flags=re.I)
            value = [] if re.search(r"empty list", rest, re.I) else parse_value_list(rest, vals)
            subj = s[:m.start()]
        elif re.search(r"\bis\s+(?:none|one)\s+of\s+an\s+empty\s+list", low):
            op = "not_in" if "none of" in low else "in"
            value, subj = [], s[:re.search(r"\bis\s+(?:none|one)\s+of", low).start()]
    if op is None:
        m = re.search(r"\b(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than|does\s+not\s+equal)\s+(.*)$", scan, re.I)
        if m:
            op, value, subj = "neq", typed_value(m.group(1), vals), s[:m.start()]
    if op is None:
        for pat, o in ((NUM + r"\s*(?:taka\s+|minutes?\s+|days?\s+|times\s+|percent\s+)?(?:ago\s+)?or\s+more", "gte"),
                       (r"at\s+least\s+" + NUM, "gte"),
                       (NUM + r"\s*(?:taka\s+|minutes?\s+|days?\s+|times\s+|percent\s+)?(?:ago\s+)?or\s+(?:less|fewer)", "lte"),
                       (r"no\s+more\s+than\s+" + NUM, "lte"),
                       (r"more\s+than\s+" + NUM, "gt"),
                       (r"less\s+than\s+" + NUM, "lt"), (r"fewer\s+than\s+" + NUM, "lt")):
            m = re.search(pat, scan, re.I)
            if m:
                op, value = o, int(m.group(1))
                subj = s[:m.start()] + " NUMBER " + s[m.end():]
                break
    if op is None:
        m = re.search(r"\b(?i:equals|is\s+equal\s+to|is\s+exactly|is)\s+((?i:the\s+(?:number|string)\s+)?(?:QSTR\d+|-?\d+(?![\d-])|(?i:true|false|null)\b|[A-Z][A-Z0-9_+-]+\b))", scan)
        if m:
            op, value, subj = "eq", typed_value(m.group(1), vals), s[:m.start()] + " " + s[m.end():]
    if op is None:
        qs = re.findall(r"QSTR(\d+)", s)
        if len(qs) == 1:
            m = re.search(r"(?:the\s+string\s+)?QSTR\d+", s)
            op, value, subj = "eq", vals[int(qs[0])], s[:m.start()] + " " + s[m.end():]
    if op is None:
        f, v = plain_enum(low)
        age = None
        if re.search(r"\baged\b", low):
            for pat, av in AGE_WORDS:
                if re.search(pat, low):
                    age = av
                    break
        if f is not None and age is not None and f != "event.customer.age_band":
            return {"all": [{"fact": f, "op": "eq", "value": v},
                            {"fact": "event.customer.age_band", "op": "eq", "value": age}]}
        if f is not None and not re.search(r"home|never|fraudster|beneficiary", low):
            return {"fact": f, "op": "eq", "value": v}
    elif op in ("gte", "gt", "lte", "lt") and re.search(r"\baged\b", low) and re.search(r"elderly|student|salaried|business|expat|general", low):
        pass
    fact = identify_fact(subj, low, op, value)
    if fact is None and op in ('eq', 'neq'):
        enum_fact, _ = plain_enum(low)
        if enum_fact is not None:
            fact = enum_fact
    if fact is None and op is not None:
        name = re.sub(r"[^a-z0-9]+", "_", subj.lower().replace("number", "")).strip("_")[:40] or "fact"
        fact = "undefined." + name
    if fact is None:
        # enum words in plain language ("elderly customers", "sent by RTGS", "online")
        f, v = plain_enum(low)
        if f is None:
            raise ParseError(f"cannot identify fact in {s!r}")
        return {"fact": f, "op": "eq", "value": v}
    if isinstance(fact, dict):
        return fact
    if op is None:
        raise ParseError(f"no operator in {s!r}")
    return {"fact": fact, "op": op, "value": value}


def plain_enum(low):
    for pat, f, v in ENUM_WORDS:
        if re.search(pat, low):
            return f, v
    if re.search(rf"\baged\b|{AGE_FIELD}", low):
        for pat, v in AGE_WORDS:
            if re.search(pat, low):
                return "event.customer.age_band", v
    for r in RAILS:
        if re.search(r"\b" + r.lower() + r"\b", low):
            return "event.rail", r
    if re.search(r"\bonline\b", low):
        return "event.entry_mode", "ONLINE"
    if re.search(r"point of sale|\bpos\b", low):
        return "event.entry_mode", "POS"
    return None, None


def _kinds(low):
    k = set()
    if "outkinds" in low or "outgoing payment" in low:
        k |= set(OUT)
    if re.search(r"\btransfers?\b", low) and "outgoing" not in low:
        k.add("TRANSFER")
    if re.search(r"cash-?outs?", low) and "outgoing" not in low:
        k.add("MFS_CASHOUT")
    if re.search(r"card payments?|card transactions?|card purchases?|times the card|card was used|card has (?:made|been used)", low) and "outgoing" not in low:
        k.add("CARD_TXN")
    if re.search(r"bill payments?|bills? paid|paid \d* ?bills?", low) and "outgoing" not in low:
        k.add("BILL_PAY")
    if re.search(r"\b(?:log ?ins?|logged in|log in|sign[- ]ins?|signed in|sign in)\b", low):
        k.add("LOGIN")
    return k


def _key(low, kinds):
    if re.search(r"same card|this card|the card\b", low):
        return "card"
    if re.search(r"same device|this device|the device\b", low):
        return "device"
    if re.search(r"same payee|this payee|the payee|to the same (?:payee )?account|payee account", low):
        return "payee"
    if re.search(r"same customer|the customer|this customer|they\b|their\b", low) and not re.search(r"same account|this account|the account\b", low):
        return "customer"
    if re.search(r"same account|this account|the account\b|from the account", low):
        return "account"
    return None


def identify_feature(low):
    win = HISTORY_WINDOW.search(low)
    window = int(win.group(1) or win.group(2)) if win else None
    inc = bool(re.search(r"(?<!not )(?<!without )(?:including this one|counting this one|this one (?:too|also|included)|this one counts|current (?:one|event) (?:also )?counts|also counts|including the current)", low))         and not re.search(r"not counting this one|not including this one|excluding this one|this one does not count|without this one", low)
    kinds = _kinds(low)
    if re.search(r"(?:different|distinct) (?:mfs )?agents?", low):
        kind, field = "distinct", "agent_id"
    elif re.search(r"(?:different|distinct) (?:(?:sending |sender |source )?accounts?|senders?|payers?)", low):
        kind, field = "distinct", "account_id"
    elif re.search(r"(?:different|distinct) (?:customers|people)", low):
        kind, field = "distinct", "customer.id"
    elif re.search(r"(?:different|distinct) devices", low):
        kind, field = "distinct", "device_id"
    elif re.search(r"\b(?:largest|biggest|highest|maximum|max)\b", low):
        kind, field = "max", "amount"
    elif re.search(r"\b(?:sum|total)\b", low):
        kind, field = "sum", "amount"
    elif ELAPSED.search(low) and window is None:
        kind, field = "mins_since", None
    elif re.search(HISTORICAL_MEMO, low):
        kind, field = "latest", "memo"
    elif re.search(r"reset method|method of the (?:latest|last)|how .* password was reset", low) and re.search(r"latest|last|previous", low):
        kind, field = "latest", "method"
    elif re.search(r"new device of|device .* changed to|new device id|device they (?:last )?(?:moved|changed) to", low):
        kind, field = "latest", "new_device_id"
    else:
        kind, field = "count", None
    if kind == "mins_since" or (kind == "latest"):
        if "sim" in low:
            kinds = {"SIM_SWAP"}
        elif DEVICE_CHANGE.search(low) and kind == "mins_since":
            kinds = {"DEVICE_CHANGE"}
        elif "password" in low or "reset" in low:
            kinds = {"PASSWORD_RESET"}
        elif kind == "latest" and field == "new_device_id":
            kinds = {"DEVICE_CHANGE"}
    filt = None
    if "LOGIN" in kinds or re.search(r"failed to log in|failed login", low):
        login_filter = EVENT_LOGIN_FILTER.search(low)
        if login_filter:
            filt = login_filter.group(1)
        elif FAILED_LOGIN.search(low):
            filt = "false"
            kinds = {"LOGIN"} if kind != "sum" else kinds | {"LOGIN"}
        elif SUCCESSFUL_LOGIN.search(low) or kind == "mins_since" and re.search(r"\b(?:logged|signed) in\b", low):
            filt = "true"
    amount_filter = EVENT_AMOUNT_FILTER.search(low)
    if amount_filter:
        prefix, prefix_value, suffix_value, suffix = amount_filter.groups()
        bound = int(prefix_value or suffix_value)
        if bound == 10000 and (prefix == "at least" or suffix == "more"):
            filt = "big"
        elif bound == 100 and (prefix in ("at most", "no more than") or suffix == "less"):
            filt = "small"
        else:
            return None
    if EVENT_FIRST_PAID_FILTER.search(low) or re.search(r"never paid before|new payees?|payees? .* never", low):
        filt = "new"
    key = _key(low, kinds)
    if key is None:
        key = "account" if kinds & set(OUT) else "customer"
    for name, spec in FEATURES.items():
        if spec["kind"] != kind or spec["window"] != window or spec["types"] != kinds:
            continue
        if spec["key"] != key:
            continue
        if spec["field"] and field and spec["field"] != field:
            continue
        if spec["window"] is not None and spec["kind"] in ("count", "distinct", "sum", "max") and spec["inc"] != inc:
            continue
        sf = spec["filter"]
        sfn = getattr(sf, "__name__", "") if sf else ""
        want = {"false": "_is_false", "true": "_is_true", "new": "_payee_new"}.get(filt, "")
        if filt in ("big", "small"):
            if not sf or sfn != "f":
                continue
            probe = {"amount": 10000 if filt == "big" else 100}
            if not sf(probe):
                continue
            probe2 = {"amount": 9999 if filt == "big" else 101}
            if sf(probe2):
                continue
        elif want != sfn and not (not want and not sf):
            continue
        return name
    return None


def identify_fact(subj, full_low, op, value):
    low = subj.lower()
    lowall = full_low
    if re.search(HISTORICAL_MEMO, low):
        return identify_feature(low) or "undefined.earlier_memo"
    # built-ins and simple fields first
    windowed = HISTORY_WINDOW.search(lowall)
    elapsed = ELAPSED.search(lowall)
    is_hist = windowed or re.search(r"\b(?:sum|total|number of|largest|biggest|different)\b", lowall)
    if re.search(r"never (?:paid|sent money to|transferred to)|new payee|payee .* is new|payee is new", lowall) and not is_hist:
        if op is None:
            return {"fact": "counterparty.is_new", "op": "eq", "value": True}
        return "counterparty.is_new"
    if re.search(r"confirmed .* (?:fraudster|fraud)|fraudster", lowall):
        if op is None:
            return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}
        return "counterparty.confirmed_fraud"
    if re.search(r"added .* (?:as a )?beneficiary|beneficiary .* added", lowall) and re.search(r"minutes", lowall):
        return "counterparty.mins_since_beneficiary_add"
    if re.search(r"first paid|first sent|first transferred", lowall) and re.search(r"days", lowall):
        return "counterparty.first_seen_days"
    if re.search(r"percent|percentage|% of", lowall) and re.search(r"average monthly", lowall):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"customer'?s? home (?:place|city|district)|their home (?:place|city|district)|usual (?:city|place|district)", low) \
            and op in ("eq", "neq", "in", "not_in", "contains_any", "is_missing") and not isinstance(value, bool):
        return "event.customer.home_geo"
    if re.search(r"\bhome\b", lowall) and re.search(r"place|city|district|geo|where", lowall) and not re.search(r"is QSTR|one of", low):
        if op is None:
            neg = bool(re.search(r"\bnot\b|n't\b|away from home|outside|is false", lowall))
            return {"fact": "txn.geo_is_home", "op": "eq", "value": not neg}
        return "txn.geo_is_home"
    if re.search(r"\bhour\b|o'clock", lowall):
        return "txn.hour"
    if re.search(r"\bbalance\b|could still spend|\b(?:available|spendable) funds\b|funds (?:still )?available", low):
        return "account.balance"
    if re.search(RECENT, low) and re.search(r"\bpassword (?:was )?reset\b", low) and re.search(
        r"\b(?:method|how|done by|was reset by|by way of|using)\b", low
    ):
        return "f.last_reset_method"
    if re.search(r"\bdevice\b", low) and (
        re.search(RECENT, low) and DEVICE_CHANGE.search(low)
        or re.search(r"device .* (?:last|most recently) (?:moved|changed|switched) to", low)
    ) and not ELAPSED.search(low):
        return "f.new_device"
    if re.search(r'account (?:was )?opened|account age|age of the account|days since the account', low):
        return 'event.customer.account_age_days'
    if re.search(r'last active|inactive|dormant for', low):
        return 'event.customer.last_active_days'
    # features (history)
    if windowed or elapsed or re.search(r"since the|latest|last (?:transfer|memo|reset|device)|different|number of|times|sum|total|largest|biggest|highest|already (?:sent|made)", lowall):
        f = identify_feature(lowall)
        if f:
            return f
        if windowed or elapsed or re.search(r"number of|times|different|sum|total|largest|already", lowall):
            name = re.sub(r"[^a-z0-9]+", "_", low).strip("_")[:40] or "feature"
            return "undefined." + name
    # event fields
    table = [
        (r"memo", "event.memo"),
        (r"merchant'?s? category|category of the merchant|merchant category", "event.merchant.category"),
        (r"merchant'?s? country|country of the merchant", "event.merchant.country"),
        (r"merchant", "event.merchant.id"),
        (r"biller|kind of bill|bill (?:is )?for|bill category", "event.biller_category"),
        (r"source country|came from|sent from|country (?:it|the remittance)", "event.source_country"),
        (r"paid the salary|salary source|employer", "event.source"),
        (r"agent", "event.agent_id"),
        (r"saved payee'?s? bank|bank of the saved payee|beneficiary'?s? bank", "event.beneficiary.bank"),
        (r"saved payee'?s? name|name of the saved payee|beneficiary'?s? name", "event.beneficiary.name"),
        (r"saved payee'?s? account|account saved as a payee", "event.beneficiary.account_id"),
        (r"payee'?s? bank|bank of the payee", "event.counterparty.bank"),
        (r"payee'?s? name|name of the payee", "event.counterparty.name"),
        (r"date .* first paid|first paid .* date|first seen date", "event.counterparty.first_seen"),
        (r"payee'?s? account|account of the payee|payee account", "event.counterparty.account_id"),
        (r"beneficiary'?s? bank", "event.beneficiary.bank"),
        (r"beneficiary'?s? name", "event.beneficiary.name"),
        (r"beneficiary", "event.beneficiary.account_id"),
        (r"reset method|password was reset|method", "event.method"),
        (r"entry mode|how the card was used", "event.entry_mode"),
        (r"card", "event.card_id"),
        (r"rail|sent by|sent over|sent via", "event.rail"),
        (r"old device|device before (?:the )?change", "event.old_device_id"),
        (r"new device|device after (?:the )?change", "event.new_device_id"),
        (r"device", "event.device_id"),
        (r"account (?:was )?opened|account age|age of the account|days since the account", "event.customer.account_age_days"),
        (r"last active|inactive|dormant for", "event.customer.last_active_days"),
        (r"average monthly", "event.customer.avg_monthly_out"),
        (r"home (?:place|city|district)|usual (?:city|place)", "event.customer.home_geo"),
        (r"segment", "event.customer.segment"),
        (AGE_FIELD, "event.customer.age_band"),
        (r"customer'?s? (?:id|identifier)|customer identifier", "event.customer.id"),
        (r"customer'?s? (?:own )?account(?: at (?:the|this) bank)?\s*$|"
         r"own account(?: at (?:the|this) bank)?\s*$|source account\s*$|account of the customer\s*$",
         "event.account_id"),
        (r"where .* made|place|city|district|location|geo", "event.geo"),
        (r"login (?:succeeded|worked|was successful)|whether the login", "event.success"),
        (r"ref(?:erenced)?_?seq|sequence number|seq of|earlier event.*(?:number|reference)", "event.ref_seq"),
        (r"verdict", "event.verdict"),
        (r"remittance(?!'?s? amount| amount)", "event.source_country"),
        (r"amount|taka", "event.amount"),
        (r"event type|kind of (?:the )?event|type of (?:the )?event", "event.type"),
    ]
    for pat, f in table:
        if re.search(pat, low):
            return f
    return None


NUMERIC_EVENT_FIELDS = {"event.amount", "event.customer.account_age_days",
                        "event.customer.last_active_days", "event.customer.avg_monthly_out",
                        "event.ref_seq"}


def _undefine_text_comparisons(c):
    """A numeric comparison on a text field means the phrase named something the
    keyword table does not define (e.g. "the device has been registered for less
    than 3 days"): make it an explicitly undefined fact (always missing)."""
    if not isinstance(c, dict):
        return c
    for k in ("all", "any"):
        if k in c:
            return {k: [_undefine_text_comparisons(x) for x in c[k]]}
    if "not" in c:
        return {"not": _undefine_text_comparisons(c["not"])}
    f = c.get("fact")
    if isinstance(f, str) and f.startswith("event.") and f not in NUMERIC_EVENT_FIELDS             and c.get("op") in ("gt", "gte", "lt", "lte"):
        return dict(c, fact="undefined." + f[len("event."):].replace(".", "_") + "_number")
    return c


def flatten(c):
    """Merge nested all-in-all / any-in-any groups (same meaning, canonical shape)."""
    if not isinstance(c, dict):
        return c
    for k in ("all", "any"):
        if k in c:
            out = []
            for x in c[k]:
                x = flatten(x)
                if isinstance(x, dict) and set(x) == {k}:
                    out.extend(x[k])
                else:
                    out.append(x)
            return {k: out}
    if "not" in c:
        return {"not": flatten(c["not"])}
    return c


def parse_rule(text):
    try:
        # Quoted values are data, even when they contain outcome/grouping words.
        protected, vals = protect(text)
        then, stop = parse_outcome(protected)
        cond_text = strip_outcome(protected)
        cond_text = re.sub(r"\b(?:when|if)\b", " ", cond_text, count=1, flags=re.I)
        cond_text = re.sub(r"\s+", " ", cond_text)
        when = _undefine_text_comparisons(flatten(parse_cond(cond_text, vals)))
        return {"when": when, "then": then, "stop": stop}
    except ParseError:
        return None
    except Exception:
        return None
