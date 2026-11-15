from learning_teaching_test_support import TeachingTest, policy
from agent.archive import Archive
from agent.contracts import AgentError
from agent.resource_budget import ResourceBudget, validate_counts


class BudgetTests(TeachingTest):
    async def test_explicit_policy_update_reuses_completed_receipt_without_resetting_ledger(self):
        from copy import deepcopy
        archive = Archive(self.store, 'a')
        old = policy()
        budget = ResourceBudget(archive, old)
        await budget.reserve('saved', {'model_requests': 1}, {'input': '原请求'})
        await budget.settle('saved', {'model_requests': 1})
        before = deepcopy(await archive.get('resource_budget', 'current'))
        changed = policy()
        changed['tool_authorizations'] = [{'previous': old['learning_tools']}]
        current = ResourceBudget(archive, changed)
        await current.validate_update(changed['learning_tools'])
        await current.reserve('saved', {'model_requests': 1}, {'input': '原请求'})
        self.assertEqual(await archive.get('resource_budget', 'current'), before)
        with self.assertRaisesRegex(AgentError, 'operation_conflict'):
            await current.reserve('saved', {'model_requests': 1}, {'input': '改动请求'})
        await current.validate_update(policy()['learning_tools'])
        await current.reserve('pending', {'model_requests': 1}, {})
        with self.assertRaisesRegex(AgentError, 'resource_request_uncertain'):
            await current.validate_update(changed['learning_tools'])

    async def test_acknowledging_unknown_model_usage_does_not_create_a_tool_retry_grant(self):
        archive = Archive(self.store, 'a'); budget = ResourceBudget(archive, policy())
        await budget.reserve('model-one', {'model_requests': 1}, {})
        await budget.sent('model-one'); await budget.settle('model-one', uncertain=True)
        row = (await budget.status())['pending'][0]
        await budget.retry(row['id'], row['receipt'], 'acknowledge')
        self.assertEqual((await budget.status())['pending'], [])
        self.assertTrue((await budget.status())['unknown_usage'])
        await budget.reserve('model-two', {'model_requests': 1}, {})
        await budget.sent('model-two')
        self.assertEqual((await budget.status())['used']['model_requests'], 2)
    async def test_only_proven_unsent_reservations_can_be_released(self):
        archive = Archive(self.store, 'a'); budget = ResourceBudget(archive, policy())
        await budget.reserve('not-sent', {'search_requests': 1}, {})
        await budget.release_unsent()
        self.assertEqual((await budget.status())['used']['search_requests'], 0)
        replacement = await budget.attempt_id('not-sent')
        self.assertNotEqual(replacement, 'not-sent')
        await budget.reserve(replacement, {'search_requests': 1}, {}, root_operation='not-sent')
        await budget.sent(replacement)
        await budget.release_unsent()
        self.assertEqual((await budget.status())['used']['search_requests'], 1)
        self.assertTrue((await budget.status())['uncertain'])

    async def test_explicit_retry_keeps_unknown_usage_and_allows_only_one_new_attempt(self):
        archive = Archive(self.store, 'a'); budget = ResourceBudget(archive, policy())
        await budget.reserve('root', {'search_requests': 1}, {})
        await budget.sent('root'); await budget.settle('root', uncertain=True)
        old = (await budget.status())['pending'][0]
        await budget.retry('root', old['receipt'], 'confirmed-one')
        self.assertTrue((await budget.status())['unknown_usage'])
        self.assertEqual((await budget.status())['used']['search_requests'], 1)
        attempt = await budget.attempt_id('root')
        await budget.reserve(attempt, {'search_requests': 1}, {}, root_operation='root')
        await budget.sent(attempt); await budget.settle(attempt, uncertain=True)
        pending = (await budget.status())['pending'][0]
        self.assertFalse(pending['retry_available'])
        with self.assertRaisesRegex(AgentError, 'resource_retry_used'):
            await budget.retry(attempt, pending['receipt'], 'confirmed-two')
        self.assertEqual((await budget.status())['used']['search_requests'], 2)
    async def test_duplicate_complete_reservation_is_idempotent_and_conflict_is_rejected(self):
        budget = ResourceBudget(Archive(self.store, 'a'), policy())
        await budget.reserve('one', {'search_requests': 1}, {'query': '原理'})
        await budget.settle('one', {'search_requests': 1})
        await budget.reserve('one', {'search_requests': 1}, {'query': '原理'})
        self.assertEqual((await budget.status())['used'], {'search_requests': 1})
        with self.assertRaisesRegex(AgentError, 'operation_conflict'):
            await budget.reserve('one', {'search_requests': 1}, {'query': '改变'})

    async def test_high_request_counts_keep_progress_and_do_not_create_a_limit(self):
        budget = ResourceBudget(Archive(self.store, 'a'), policy())
        for number in range(105):
            await budget.reserve(str(number), {'search_requests': 1}, {'question': number})
            await budget.sent(str(number))
            await budget.settle(str(number), {'search_requests': 1})
        status = await budget.status()
        self.assertEqual(status['used']['search_requests'], 105)
        self.assertFalse(status['money']['waiting'])

    async def test_money_warning_boundary_and_explicit_continuation_are_separate(self):
        price = {'service': 'search', 'source': '合成价目', 'at': '2026-11-02T00:00:00+08:00',
                 'currency': 'CNY', 'per_request': '0.4'}
        course = {**policy(money_budget={'enabled': True, 'amount': '1'}, rates=[price]), 'id': 'a'}
        budget = ResourceBudget(Archive(self.store, 'a'), course)
        for i in range(3):
            await budget.reserve(str(i), {'search_requests': 1}, {})
            await budget.sent(str(i)); await budget.settle(str(i), {'search_requests': 1})
        current = await budget.status()
        self.assertEqual(current['money']['amount'], '1.2')
        self.assertTrue(current['money']['warning'])
        with self.assertRaisesRegex(AgentError, 'money_budget_waiting'):
            await budget.reserve('held', {'search_requests': 1}, {})
        await budget.allow_until_boundary(current['money']['event_id'], current['revision'], 'continue-one')
        for i in ('four','five'):
            await budget.reserve(i, {'search_requests': 1}, {})
            await budget.sent(i); await budget.settle(i, {'search_requests': 1})
        self.assertTrue((await budget.status())['money']['continue_until_boundary'])
        await budget.boundary()
        self.assertTrue((await budget.status())['money']['waiting'])
        await budget.allow_until_boundary(current['money']['event_id'], current['revision'], 'continue-one')
        self.assertTrue((await budget.status())['money']['waiting'])

    async def test_unknown_cost_only_holds_an_enabled_money_budget(self):
        archive = Archive(self.store, 'a'); budget = ResourceBudget(archive, policy())
        await budget.reserve('one', {'model_requests': 1}, {})
        await budget.sent('one')
        await budget.settle('one', {'model_requests': 1, 'model_input_tokens': None, 'model_output_tokens': None})
        self.assertFalse((await budget.status())['uncertain'])
        self.assertTrue((await budget.status())['unknown_usage'])
        self.assertFalse((await budget.status())['money']['waiting'])
        enabled = ResourceBudget(archive, policy(money_budget={'enabled': True, 'amount': '1'}))
        self.assertTrue((await enabled.status())['money']['waiting'])
        with self.assertRaisesRegex(AgentError, 'money_budget_waiting'):
            await enabled.reserve('two', {'model_requests': 1}, {})

    async def test_old_ledger_is_rejected(self):
        archive=Archive(self.store,'a')
        await archive.put('resource_budget','current',{'used':{},'operations':{}})
        with self.assertRaisesRegex(AgentError,'learning_state_invalid'):
            await ResourceBudget(archive,policy()).status()

    async def test_uncertain_receipt_blocks_later_requests_and_old_course_is_compatible(self):
        archive = Archive(self.store, 'a')
        budget = ResourceBudget(archive, policy())
        await budget.reserve('one', {'model_requests': 1}, {})
        await budget.settle('one', uncertain=True)
        with self.assertRaisesRegex(AgentError, 'resource_request_uncertain'):
            await budget.reserve('two', {'model_requests': 1}, {})
        with self.assertRaisesRegex(AgentError, 'resource_request_uncertain'):
            await ResourceBudget(archive, {}).reserve('new', {'model_requests': 9}, {})

    async def test_failed_intent_write_cannot_publish_reservation(self):
        self.store.fail = lambda *args: True
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await ResourceBudget(Archive(self.store, 'a'), policy()).reserve('x', {'search_requests': 1}, {})
        self.assertEqual(self.store.data, {})
        for value in ({'unknown': 1}, {'search_requests': True}, {'search_requests': -1}):
            with self.assertRaises(AgentError):
                validate_counts(value)
