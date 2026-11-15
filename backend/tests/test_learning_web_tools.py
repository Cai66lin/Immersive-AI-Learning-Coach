from copy import deepcopy
from types import SimpleNamespace

from learning_teaching_test_support import TeachingTest, policy
from agent.archive import Archive
from agent.contracts import AgentError, identity
from agent.evidence import Evidence
from agent.external_tools import ExternalTools, public_url
from agent.resource_budget import ResourceBudget


class WebTests(TeachingTest):
    async def test_client_setup_failure_before_post_releases_unsent_reservation(self):
        archive = Archive(self.store, 'a'); course = {**policy(), 'id': 'a'}
        class Client:
            async def __aenter__(self):
                raise RuntimeError('合成客户端创建失败')
            async def __aexit__(self, *args):
                pass
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), lambda **_: Client())
        with self.assertRaisesRegex(AgentError, 'web_request_failed'):
            await tool.execute(archive, course, 'search_web', {'query': '原理'}, 'one')
        ledger = await archive.get('resource_budget', 'current')
        self.assertTrue(ledger['operations']['one']['not_sent'])
        self.assertEqual(ledger['used']['search_requests'], 0)
        self.assertFalse((await ResourceBudget(archive, course).status())['pending'])

    async def test_gate_rejection_before_http_is_not_an_actual_service_send(self):
        from agent.monitoring import Monitor
        archive = Archive(self.store, 'a'); course = {**policy(), 'id': 'a'}
        monitor = Monitor(archive, course)
        factory, calls = self.client(value={'results': []})
        async def monitored(*_):
            return monitor
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), factory, monitored)
        original = monitor.before_send
        async def rejected(*args, **kwargs):
            raise AgentError('monitoring_waiting')
        monitor.before_send = rejected
        with self.assertRaisesRegex(AgentError, 'monitoring_waiting'):
            await tool.execute(archive, course, 'search_web', {'query': '原理'}, 'one')
        ledger = await archive.get('resource_budget', 'current')
        self.assertTrue(ledger['operations']['one']['not_sent'])
        self.assertEqual(ledger['used']['search_requests'], 0)
        self.assertFalse((await ResourceBudget(archive, course).status())['pending'])
        self.assertEqual(calls, [])
        monitor.before_send = original
        await tool.execute(archive, course, 'search_web', {'query': '原理'}, 'one')
        self.assertEqual(len(calls), 2)
        self.assertEqual((await ResourceBudget(archive, course).status())['used']['search_requests'], 1)
        await monitor.close()

    async def test_saved_only_recovery_never_reads_credentials_or_sends_new_request(self):
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: self.fail('核对存证读取了凭据')),
                             lambda **_: self.fail('核对存证触发了新请求'))
        course = {**policy(), 'resource_recover_only': True}
        with self.assertRaisesRegex(AgentError, 'paused'):
            await tool.execute(Archive(self.store, 'a'), course, 'search_web', {'query': '原理'}, 'one')
    async def test_failed_local_intent_can_recover_without_duplicate_provider_send(self):
        factory, calls = self.client(value={'results': []})
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), factory)
        archive = Archive(self.store, 'a'); course = policy()
        self.store.fail = lambda ns, key, value: ns[-1] == 'external_calls'
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await tool.execute(archive, course, 'search_web', {'query': '原理'}, 'one')
        self.assertEqual(calls, [])
        self.store.fail = None
        await tool.execute(archive, course, 'search_web', {'query': '原理'}, 'one')
        self.assertEqual(len(calls), 2)
        ledger = await archive.get('resource_budget', 'current')
        self.assertTrue(ledger['operations']['one']['not_sent'])
        self.assertEqual(ledger['used']['search_requests'], 1)
    def client(self, *, status=200, value=None, error=None):
        calls = []
        class Client:
            def __init__(self, **options):
                calls.append({'options': options})
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def post(self, path, **request):
                calls.append({'path': path, **deepcopy(request)})
                if error:
                    raise error
                return SimpleNamespace(status_code=status, json=lambda: value)
        return Client, calls

    async def test_success_is_saved_and_duplicate_never_resends(self):
        factory, calls = self.client(value={'results': [{'title': '原始文档', 'url': 'https://example.com/v1',
            'summary': '检索摘要', 'content': '合成正文 synthetic-key', 'date': None}]})
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), factory)
        archive = Archive(self.store, 'a')
        course = policy()
        first = await tool.execute(archive, course, 'search_web', {'query': '原理'}, 'one')
        second = await tool.execute(archive, course, 'search_web', {'query': '原理'}, 'one')
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 2)
        self.assertNotIn('synthetic-key', str(self.store.data))
        self.assertEqual(first['items'][0]['summary'], '检索摘要')
        self.assertEqual(calls[1]['path'], '/v1/tools/search')

    async def test_rejection_is_recorded_without_provider_error_text(self):
        factory, calls = self.client(status=402, value={'error': '密钥和响应正文'})
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), factory)
        archive = Archive(self.store, 'a')
        with self.assertRaisesRegex(AgentError, 'web_request_rejected'):
            await tool.execute(archive, policy(), 'fetch_web', {'url': 'https://example.com'}, 'x')
        row = await archive.get('external_calls', 'x')
        self.assertEqual(row['http_status'], 402)
        self.assertNotIn('响应正文', str(self.store.data))

    async def test_uncertain_request_is_not_automatically_repeated(self):
        factory, calls = self.client(error=TimeoutError('synthetic-key 秘密异常'))
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), factory)
        archive = Archive(self.store, 'a')
        for _ in range(2):
            with self.assertRaisesRegex(AgentError, 'resource_request_uncertain'):
                await tool.execute(archive, policy(), 'search_web', {'query': '原理'}, 'one')
        self.assertEqual(len(calls), 2)
        self.assertNotIn('秘密异常', str(self.store.data))

    async def test_authorization_and_target_validation_precede_transport(self):
        for url in ('file:///a', 'http://127.0.0.1/a', 'https://user:pass@example.com', 'http://localhost/a'):
            with self.assertRaises(AgentError):
                public_url(url)
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), lambda **_: self.fail('越权请求'))
        with self.assertRaisesRegex(AgentError, 'web_authorization_required'):
            await tool.execute(Archive(self.store, 'a'), {}, 'search_web', {'query': '原理'}, 'x')

    async def test_fragment_sources_preserve_urls_raw_result_and_evidence(self):
        urls = ['https://example.com/plain'] + [f'https://example.com/doc-{index}#usage' for index in range(4)]
        raw = {'results': [{'title': f'合成资料{index}', 'url': url, 'summary': '合成摘要',
                            'content': '合成完整正文', 'date': None} for index, url in enumerate(urls)]}
        factory, calls = self.client(value=raw)
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), factory)
        archive = Archive(self.store, 'a')
        course = policy()
        result = await tool.execute(archive, course, 'search_web', {'query': '合成资料'}, 'one')
        self.assertEqual([item['url'] for item in result['items']], urls)
        self.assertEqual(result['raw'], raw)
        references = await Evidence(archive, SimpleNamespace()).register(course, result['items'], 'one')
        self.assertEqual([item['url'] for item in references], urls)
        self.assertEqual(len(course['evidence_refs']), 5)
        self.assertEqual(len(calls), 2)

    async def test_fetch_fragment_separates_transport_reference_and_request_identity(self):
        original = 'https://example.com/doc?lang=zh#chapter-1'
        raw = {'title': '合成网页', 'content': '合成完整正文'}
        factory, calls = self.client(value=raw)
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), factory)
        archive = Archive(self.store, 'a')
        course = policy()
        first = await tool.execute(archive, course, 'fetch_web', {'url': original}, 'one')
        self.assertEqual(calls[1]['json'], {'url': 'https://example.com/doc?lang=zh'})
        self.assertEqual(first['items'][0]['url'], original)
        self.assertEqual(first['raw'], raw)
        request = {'tool': 'fetch_web', 'body': calls[1]['json'],
                   'provider': course['learning_tools']['search_provider_id'], 'source_url': original}
        self.assertEqual((await archive.get('external_calls', 'one'))['fingerprint'], identity(request))
        replay = await tool.execute(archive, course, 'fetch_web', {'url': original}, 'one')
        self.assertEqual(replay, first)
        with self.assertRaisesRegex(AgentError, 'operation_conflict'):
            await tool.execute(archive, course, 'fetch_web', {'url': 'https://example.com/doc?lang=zh#chapter-2'}, 'one')
        self.assertEqual(len(calls), 2)

    async def test_plain_and_empty_fragment_keep_legacy_request_fingerprint(self):
        for index, url in enumerate(('https://example.com/doc', 'https://example.com/doc#')):
            archive = Archive(self.store, f'legacy-{index}')
            course = policy()
            request = {'tool': 'fetch_web', 'body': {'url': url},
                       'provider': course['learning_tools']['search_provider_id']}
            budget = ResourceBudget(archive, course)
            await budget.reserve('old', {'fetch_requests': 1}, request)
            await budget.sent('old')
            await budget.settle('old', {'fetch_requests': 1})
            old = {'items': [{'kind': 'web', 'url': url, 'content': '旧完整正文'}],
                   'raw': {'title': '旧网页', 'content': '旧完整正文'}, 'tool': 'fetch_web', 'http_status': 200}
            await archive.put('external_calls', 'old', {'fingerprint': identity(request), 'status': 'complete', 'result': 'old'})
            await archive.put('external_results', 'old', old)
            tool = ExternalTools(SimpleNamespace(search_key=lambda _: self.fail('旧结果恢复读取了凭据')),
                                 lambda **_: self.fail('旧结果恢复触发新发送'))
            self.assertEqual(await tool.execute(archive, course, 'fetch_web', {'url': url}, 'old'), old)

    async def test_old_failed_search_keeps_receipt_and_does_not_resend(self):
        archive = Archive(self.store, 'old-failure')
        course = policy()
        request = {'tool': 'search_web', 'body': {'query': '原理', 'count': 5, 'need_content': True},
                   'provider': course['learning_tools']['search_provider_id']}
        budget = ResourceBudget(archive, course)
        await budget.reserve('old', {'search_requests': 1}, request)
        await budget.sent('old')
        await budget.settle('old', {'search_requests': 1}, failure='source_address_denied')
        old = {'fingerprint': identity(request), 'status': 'failed', 'tool': 'search_web',
               'error': 'source_address_denied', 'http_status': 200}
        await archive.put('external_calls', 'old', old)
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: self.fail('旧失败恢复读取了凭据')),
                             lambda **_: self.fail('旧失败恢复触发新发送'))
        with self.assertRaisesRegex(AgentError, 'source_address_denied'):
            await tool.execute(archive, course, 'search_web', {'query': '原理'}, 'old')
        self.assertEqual(await archive.get('external_calls', 'old'), old)

    async def test_invalid_and_private_fragment_addresses_still_stop(self):
        for url in ('file:///a#guide', 'http://127.0.0.1/a#guide', 'https://localhost/a#guide',
                    'https://user:pass@example.com/a#guide', 'http://169.254.169.254/a#guide', 'relative/path#guide'):
            with self.assertRaisesRegex(AgentError, 'source_address_denied'):
                public_url(url)
        factory, calls = self.client(value={'results': [
            {'title': '合成合法页', 'url': 'https://example.com/doc#guide', 'summary': '摘要', 'content': '正文'},
            {'title': '合成非法页', 'url': 'http://127.0.0.1/private#guide', 'summary': '摘要', 'content': '正文'}]})
        archive = Archive(self.store, 'mixed')
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), factory)
        with self.assertRaisesRegex(AgentError, 'source_address_denied'):
            await tool.execute(archive, policy(), 'search_web', {'query': '资料'}, 'one')
        self.assertIsNone(await archive.get('external_results', 'one'))
        self.assertEqual(len(calls), 2)

    async def test_fetch_fragment_save_failure_does_not_repeat(self):
        factory, calls = self.client(value={'title': '合成网页', 'content': '完整正文'})
        archive = Archive(self.store, 'save-failure')
        tool = ExternalTools(SimpleNamespace(search_key=lambda _: 'synthetic-key'), factory)
        course = policy()
        self.store.fail = lambda namespace, key, value: namespace[-1] == 'external_results'
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await tool.execute(archive, course, 'fetch_web', {'url': 'https://example.com/doc#guide'}, 'one')
        self.store.fail = None
        saved = await tool.execute(archive, course, 'fetch_web', {'url': 'https://example.com/doc#guide'}, 'one')
        self.assertEqual(saved['items'][0]['content'], '完整正文')
        self.assertEqual(len(calls), 2)
