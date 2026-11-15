"""原始计量、尝试去重和显式假价估算。"""

from copy import deepcopy
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app/services/learning"))
from agent.cost_evidence import usage, request_evidence, estimate, attempts
from agent.contracts import AgentError


class EvidenceTests(unittest.TestCase):
    rates = {'source': '合成价目', 'at': '2026-10-29T00:00:00Z', 'currency': 'TEST',
        'endpoint': 'https://api.example.invalid', 'model': 'synthetic',
        'input': '2', 'cache_read': '.2', 'output': '4', 'cache_write_applicable': False}
    raw = {'prompt_tokens': 1000, 'completion_tokens': 100, 'total_tokens': 1100,
        'prompt_cache_hit_tokens': 800, 'prompt_cache_miss_tokens': 200,
        'completion_tokens_details': {'reasoning_tokens': 40}}

    def test_cache_is_counted_once_and_reasoning_is_part_of_output(self):
        result = estimate(self.raw, self.rates, self.rates)
        self.assertEqual(result['kind'], 'estimate')
        self.assertEqual(result['amount'], '0.00096')
        self.assertEqual(result['usage']['raw'], self.raw)

    def test_absent_usage_or_price_stays_unknown(self):
        for raw, rates in (({}, self.rates), (self.raw, None), ({'prompt_tokens': 1000, 'completion_tokens': 10}, self.rates)):
            self.assertEqual(estimate(raw, rates, self.rates)['kind'], 'unknown')

    def test_price_must_match_exact_endpoint_and_model(self):
        for key in ('endpoint', 'model'):
            request = {**self.rates, key: 'other'}
            self.assertEqual(estimate(self.raw, self.rates, request)['reason'], 'price_binding_mismatch')

    def test_cache_and_total_conflicts_are_visible(self):
        for changes in ({'prompt_cache_hit_tokens': 1100}, {'total_tokens': 1111},
                        {'completion_tokens_details': {'reasoning_tokens': 101}}):
            self.assertFalse(usage({**self.raw, **changes})['valid'])
        for details in ({'cache_creation_input_tokens': -1}, {'cached_tokens': 799}):
            self.assertEqual(estimate({**self.raw, 'prompt_tokens_details': details}, self.rates, self.rates)['kind'], 'unknown')

    def test_qwen_cache_measurement_is_normalized_without_inventing_writes(self):
        raw = {'prompt_tokens': 1000, 'completion_tokens': 100, 'prompt_tokens_details': {'cached_tokens': 800}}
        self.assertEqual(usage(raw)['cache_read_tokens'], 800)
        self.assertIsNone(usage(raw)['cache_write_tokens'])

    def test_logical_retries_are_distinct_but_repeated_reads_are_deduplicated(self):
        first = {'attempt_id': 'one', 'receipt': 'logical', 'status': 'uncertain', 'request': self.rates}
        second = {**first, 'attempt_id': 'two', 'status': 'complete', 'usage': self.raw}
        rows = attempts([first, second, deepcopy(second)], self.rates)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['cost']['kind'], 'unknown')
        self.assertEqual(rows[1]['cost']['kind'], 'estimate')
        with self.assertRaises(AgentError):
            attempts([second, {**second, 'usage': {}}])

    def test_fingerprint_freezes_messages_tools_binding_and_parameters(self):
        args = ([{'role': 'user', 'content': '合成正文'}], [{'tool': 'fixed'}], {'id': 1}, {'max_tokens': 100})
        first = request_evidence(*args)
        for index in range(4):
            changed = list(deepcopy(args))
            changed[index] = [] if index < 2 else {'changed': True}
            self.assertNotEqual(first['fingerprint'], request_evidence(*changed)['fingerprint'])
