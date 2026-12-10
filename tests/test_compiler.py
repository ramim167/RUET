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
    def test_type_guard_preserves_empty_membership_and_deliberate_type_mismatches(self):
        for op, value in [('in', []), ('eq', None), ('eq', 1), ('eq', True), ('in', [None, 1])]:
            with self.subTest(op=op, value=value):
                condition = {'all': [{'fact': 'event.type', 'op': op, 'value': value},
                                     {'fact': 'event.amount', 'op': 'gte', 'value': 1000}]}
                original = rule(condition)
                guarded = compiler._guard_event_type('The event type comparison is intentionally false.',
                                                      copy.deepcopy(original))
                self.assertEqual(guarded, original)

    async def test_provider_errors_and_invalid_output_use_parser_fallback(self):
        text = ('If the amount is at least 19437, hold it as mule activity '
                'and keep checking the rest.')
        for problem in ('rate_limit', 'unavailable', 'invalid_json'):
            with self.subTest(problem=problem):
                reply = ('not JSON' if problem == 'invalid_json' else None)
                error = RuntimeError('LLM HTTP 429' if problem == 'rate_limit' else 'LLM HTTP 503')
                with patch('app.compiler.llm_configured', return_value=True), \
                     patch('app.compiler._llm_call', return_value=reply,
                           side_effect=None if reply is not None else error), \
                     patch('app.compiler.CACHE') as cache, \
                     patch('app.compiler.LIMITER', compiler.RateLimiter(50)):
                    result = await compiler._compile_uncached(text, 0.5)
                self.assertIsNotNone(result)
                self.assertEqual(result['when'], {'fact': 'event.amount', 'op': 'gte', 'value': 19437})
                self.assertEqual(result['then']['decision'], 'HOLD')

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

    def test_llm_credentials_never_mix_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, '.env').write_text(
                'NIGHTWATCH_LLM_BASE_URL=https://proxy.example\nNIGHTWATCH_LLM_TOKEN=tok-from-dotenv\n', encoding='utf-8')
            shell = {'ANTHROPIC_BASE_URL': 'https://api.anthropic.com', 'ANTHROPIC_API_KEY': 'wrong-key'}
            with patch('app.compiler.ROOT', Path(directory)), patch.dict(os.environ, shell, clear=True):
                compiler.load_env_file()
                s = compiler._settings()
                self.assertEqual((s['base'], s['token']), ('https://proxy.example', 'tok-from-dotenv'))
            # legacy ANTHROPIC_* names inside .env still beat the shell's ANTHROPIC_*
            Path(directory, '.env').write_text(
                'ANTHROPIC_BASE_URL=https://proxy.example\nANTHROPIC_AUTH_TOKEN=legacy\n', encoding='utf-8')
            with patch('app.compiler.ROOT', Path(directory)), patch.dict(os.environ, shell, clear=True):
                compiler.load_env_file()
                s = compiler._settings()
                self.assertEqual((s['base'], s['token']), ('https://proxy.example', 'legacy'))
            # host variables win over .env
            with patch('app.compiler.ROOT', Path(directory)), patch.dict(os.environ, dict(
                    shell, NIGHTWATCH_LLM_BASE_URL='https://host.example', NIGHTWATCH_LLM_TOKEN='host'), clear=True):
                compiler.load_env_file()
                s = compiler._settings()
                self.assertEqual((s['base'], s['token']), ('https://host.example', 'host'))
        compiler.load_env_file()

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
