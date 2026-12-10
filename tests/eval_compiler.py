"""Measure compiler accuracy and latency on tests/compiler_cases.py.

  python -m tests.eval_compiler llm      # LLM only (bypasses cache)
  python -m tests.eval_compiler parser   # deterministic parser only
"""
import asyncio
import json
import sys
import time

from app import compiler, parser
from tests.compiler_cases import CASES
from tests.compiler_cases2 import CASES2
from tests.compiler_cases3 import CASES3
if len(sys.argv) > 2 and sys.argv[2] == "2":
    CASES = CASES2
elif len(sys.argv) > 2 and sys.argv[2] == "3":
    CASES = CASES3
elif len(sys.argv) > 2 and sys.argv[2] == "all":
    CASES = CASES + CASES2 + CASES3


def _undef(x):
    if isinstance(x, dict):
        return {k: ("undefined.*" if k == "fact" and isinstance(v, str) and v.startswith("undefined.") else _undef(v))
                for k, v in x.items()}
    if isinstance(x, list):
        return [_undef(v) for v in x]
    return x


def canon(x):
    return json.dumps(_undef(x), sort_keys=True, ensure_ascii=False)


async def main(mode):
    ok = 0
    async def one(text, exp):
        t0 = time.monotonic()
        try:
            if mode == "llm":
                got = await compiler._compile_llm(text, time.monotonic() + 20)
            else:
                got = parser.parse_rule(text)
                got = compiler.normalize(got) if got else None
        except Exception as e:
            got = f"ERROR {e}"
        return text, exp, got, time.monotonic() - t0

    res = await asyncio.gather(*(one(t, e) for t, e in CASES))
    for text, exp, got, dt in res:
        good = isinstance(got, dict) and canon(got) == canon(compiler.normalize(exp))
        ok += good
        print(f"{'OK ' if good else 'BAD'} {dt:5.2f}s  {text[:70]}")
        if not good:
            print("   expected:", canon(exp))
            print("   got:     ", canon(got) if isinstance(got, dict) else got)
    print(f"\n{ok}/{len(CASES)} correct")
    return len(CASES) - ok


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "llm")) else 0)
