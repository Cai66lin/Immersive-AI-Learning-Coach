"""请求估算覆盖图片和工具，冲突不改写参数或删除资料。"""

from copy import deepcopy
import unittest

from bilinote_runtime.model_runtime_policy import resolve_runtime_profile
from model_runtime_test_support import module

budget = module('app/services/model_request_budget.py')


class BudgetTests(unittest.TestCase):
    def test_unknown_model_uses_estimated_budget(self):
        profile = resolve_runtime_profile('https://synthetic.example/v1', 'model')
        result = budget.ensure_request_budget([{'role': 'user', 'content': '合成资料'}], profile)
        self.assertGreater(result['estimated_input_tokens'], 0)
        self.assertEqual(result['requested_output_tokens'], 8192)

    def test_image_reservation_does_not_tokenize_base64_as_text(self):
        short = {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}}
        long = {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + 'A' * 100000}}
        self.assertEqual(budget.estimate_tokens(short), budget.estimate_tokens(long))
        self.assertGreater(budget.estimate_tokens(short), 1000)

    def test_images_and_tools_both_consume_budget_without_mutation(self):
        profile = resolve_runtime_profile('https://synthetic.example/v1', 'model',
            defaults={'context_tokens': 5000, 'request_output_tokens': 1000})
        messages = [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'https://synthetic/image'}}]}]
        before = deepcopy(messages)
        with self.assertRaises(budget.RequestBudgetError):
            budget.ensure_request_budget(messages, profile, [{'description': '合成工具' * 1000}])
        self.assertEqual(messages, before)

    def test_known_limit_does_not_clip_requested_output(self):
        profile = resolve_runtime_profile('https://synthetic.example/v1', 'model',
            {'request_output_tokens': 12000}, metadata={'limits': {'max_output_tokens': 4000}})
        with self.assertRaises(budget.RequestBudgetError) as found:
            budget.ensure_request_budget([{'role': 'user', 'content': '资料'}], profile)
        self.assertEqual(found.exception.field, 'max_output_tokens')
        self.assertEqual(profile['runtime']['request_output_tokens'], 12000)

    def test_known_unsupported_vision_is_stopped_instead_of_downgraded(self):
        profile = resolve_runtime_profile('https://synthetic.example/v1', 'model',
            metadata={'limits': {'vision': False}})
        with self.assertRaises(budget.RequestBudgetError) as found:
            budget.ensure_request_budget([{'type': 'image_url', 'image_url': {'url': 'synthetic'}}], profile)
        self.assertEqual(found.exception.field, 'vision')


if __name__ == '__main__':
    unittest.main()
