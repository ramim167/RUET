"""Compiler reliability tests without external model requests or project writes."""
import asyncio
import copy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app import compiler


def rule(when):
    return {'when': when, 'then': {'decision': 'HOLD', 'reason': 'MULE_ACTIVITY',
                                  'freeze': False}, 'stop': False}


class CompilerReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_equivalent_ast_order_votes_together(self):
        a = {'fact': 'event.amount', 'op': 'gte', 'value': 1000}
        b = {'fact': 'event.rail', 'op': 'eq', 'value': 'RTGS'}
        expected = rule({'all': [a, b]})
        secondary = rule({'all': [b, {'all': [a]}]})
        wrong = rule(a)
        with patch('app.compiler._parsed', return_value=expected), \
             patch('app.compiler._compile_one', side_effect=[wrong, secondary]), \
             patch.dict(os.environ, {'NIGHTWATCH_MODELS': 'primary,secondary'}):
            result = await compiler._compile_llm('test text', time.monotonic()+1)
        self.assertEqual(compiler._canon(result), compiler._canon(expected))

    async def test_singleflight_survives_one_waiter_cancellation(self):
        entered, release = asyncio.Event(), asyncio.Event()
        expected = rule({'all': []})
        async def compile_once(text, budget):
            entered.set()
            await release.wait()
            return expected
        text = 'unique cancellation fixture'
        with patch('app.compiler._compile_uncached', side_effect=compile_once) as translate:
            first = asyncio.create_task(compiler.compile_rule(text))
            await entered.wait()
            second = asyncio.create_task(compiler.compile_rule(text))
            await asyncio.sleep(0)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            release.set()
            self.assertEqual(await second, expected)
            self.assertEqual(translate.call_count, 1)

    def test_environment_file_does_not_override_host_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, '.env').write_text('NIGHTWATCH_MODEL=local-model\nLOCAL_ONLY=yes\n', encoding='utf-8')
            with patch('app.compiler.ROOT', Path(directory)), \
                 patch.dict(os.environ, {'NIGHTWATCH_MODEL': 'host-model'}, clear=True):
                compiler.load_env_file()
                self.assertEqual(os.environ['NIGHTWATCH_MODEL'], 'host-model')
                self.assertEqual(os.environ['LOCAL_ONLY'], 'yes')

    def test_cache_ignores_legacy_translations_and_persists_new_schema(self):
        text = 'cache fixture'
        compiled = rule({'all': []})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, 'compiled_rules.json')
            path.write_text(json.dumps({compiler._h(text): {'rule': compiled}}), encoding='utf-8')
            with patch('app.compiler.CACHE_DIR', Path(directory)):
                cache = compiler.RuleCache()
                self.assertIsNone(cache.get(text))
                cache.put(text, compiled, 'llm')
                restored = compiler.RuleCache()
                self.assertEqual(restored.get(text)['when'], compiled['when'])
                data = json.loads(path.read_text(encoding='utf-8'))
                self.assertEqual(data['schema_version'], compiler.CACHE_SCHEMA_VERSION)


if __name__ == '__main__':
    unittest.main()
