"""动态容量与连续额度回归，仅合成资料，不请求真实服务。"""

import unittest

from app.services.learning.contracts import LearningError


class DynamicCapabilitiesTests(unittest.TestCase):
    def test_official_default_is_not_maximum_and_custom_requires_confirmation(self):
        from app.services.learning.model_capabilities import resolve_capabilities
        value = resolve_capabilities('https://api.deepseek.com/v1', 'deepseek-flash')
        self.assertEqual(value['request_output_tokens'], 65536)
        self.assertGreater(value['max_output_tokens'], value['request_output_tokens'])
        self.assertEqual(value['origin'], 'official')
        with self.assertRaises(LearningError):
            resolve_capabilities('https://example.invalid/v1', 'custom')

    def test_override_bound_to_current_target_and_not_secret(self):
        from app.services.learning.model_capabilities import resolve_capabilities
        value = resolve_capabilities('https://example.invalid/v1', 'custom', {
            'context_tokens': 16000, 'max_output_tokens': 8000, 'request_output_tokens': 4000,
            'read_timeout_seconds': 300, 'thinking': False})
        self.assertEqual(value['origin'], 'manual')
        self.assertFalse(value['thinking'])
        self.assertNotIn('api_key', value)





if __name__ == '__main__':
    unittest.main()
