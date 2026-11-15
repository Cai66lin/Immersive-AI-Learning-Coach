const test = require('node:test')
const assert = require('node:assert/strict')
const fixture = require('./helpers/modelManagement.cjs')
const makeLoader = require('./helpers/loadTypescript.cjs')
const { nodes, text } = fixture

test('旧模型失效时面板仅为安全停点开放显式方案应用', async () => {
  const state = { course: { readonly: true, readonly_reason: 'model_changed', model_switch_available: true }, busy: false,
    applyModelPlan: async () => {} }
  const page = fixture('pages/LearningAgentPage/CourseModelPlan.tsx', {
    '@/store/learningAgentStore': { useLearningAgentStore: () => state },
    '@/services/learningAgent': { learningAgent: { settings: async () => ({ learning_plan_revision: 'synthetic-new' }) } },
  })
  page.render(); await page.flush()
  const button = () => nodes(page.tree()).find(node => node.type === 'button')
  assert.equal(button().props.disabled, false)
  for (const change of [{ busy: true }, { course: { ...state.course, model_switch_available: false } },
    { course: { ...state.course, readonly_reason: 'source_changed' } }]) {
    const original = { ...state }
    Object.assign(state, change); page.render(); await page.flush()
    assert.equal(button().props.disabled, true)
    Object.assign(state, original)
  }
})

test('课程面板展示实际方案，集中设置且应用操作不测试或配置密钥', async () => {
  const calls = []
  const plan = { version: 1, roles: Object.fromEntries(['guide', 'analyse', 'route', 'teach'].map(role => [role,
    { model: role + '-old', provider_name: '原供应商', inherited: true }])) }
  const latest = { ...plan, roles: Object.fromEntries(Object.entries(plan.roles).map(([role, row]) => [role, { ...row, model: role + '-new' }])) }
  const state = { settings: { model_managed: true }, course: { model_plan: plan, model_switch_available: true }, busy: false,
    applyModelPlan: async revision => calls.push(revision), configure: async () => assert.fail('不得配置第二份密钥') }
  const page = fixture('pages/LearningAgentPage/CourseModelPlan.tsx', {
    '@/store/learningAgentStore': { useLearningAgentStore: () => state },
    '@/utils/apiBase': { isProjectDesktop: true },
    '@/services/learningAgent': { learningAgent: { settings: async () => ({ learning_plan: latest, learning_plan_revision: 'latest-synthetic' }) } },
  })
  page.render({ close() {}, manageModels() {} }); await page.flush()
  assert.match(text(page.tree()), /本课程实际方案/)
  assert.match(text(page.tree()), /guide-old/)
  assert.match(text(page.tree()), /guide-new/)
  assert.doesNotMatch(text(page.tree()), /保存模型配置|API密钥|接口地址/)
  assert.equal(calls.length, 0)
  const previous = global.confirm
  global.confirm = () => true
  try { nodes(page.tree()).find(node => node.type === 'button' && /对后续活动应用/.test(text(node))).props.onClick(); await page.flush() }
  finally { global.confirm = previous }
  assert.deepEqual(calls, ['latest-synthetic'])
})

test('应用方案先保存草稿、只发显式图动作，不隐式作答或继续', async () => {
  const calls = []
  const api = { saveDraft: async () => { calls.push('draft'); return { saved: true } }, action: async (id, value) => {
    calls.push(value); return { run_id: 'synthetic-run' }
  }, course: async () => ({ id: 'synthetic', revision: 4, model_switch_available: true, activity: { id: 'activity' } }),
  draft: async () => ({ answer: {} }) }
  const load = makeLoader({ '@/services/learningAgent': { learningAgent: api, AgentRequestError: Error, watchRun: async () => {} } })
  const store = load('store/learningAgentStore/index.ts').useLearningAgentStore
  store.setState({ course: { id: 'synthetic', revision: 3, model_switch_available: true, activity: { id: 'activity' } },
    answer: { selected: '合成选择' }, draftState: 'dirty' })
  await store.getState().applyModelPlan('synthetic-plan')
  assert.equal(calls[0], 'draft')
  assert.equal(calls[1].kind, 'apply_model_plan')
  assert.equal(calls[1].confirm_model_plan, true)
  assert.equal(calls[1].expected_plan_revision, 'synthetic-plan')
  assert.equal(calls.length, 2)
})

test('职责编辑不自动保存，未覆盖明确继承学习默认', async () => {
  const calls = []
  const shared = { providers: [{ id: 'a', name: '合成A', enabled: 1 }], models: [{ id: 1, provider_id: 'a', model_name: '同名模型' }],
    defaults: { learning: 1 }, learning_routes: {} }
  const page = fixture('pages/SettingPage/LearningModelRoutes.tsx', {
    '@/store/modelStore': { useModelStore: { getState: () => ({ loadRuntime: async () => {} }) } }, '@/services/model': {
    getSharedModels: async () => shared, saveLearningRoutes: async value => { calls.push(value); return shared },
    selectSharedModel: async () => assert.fail('不应自动改变默认'), saveModelCapabilities: async () => assert.fail('不应自动修改能力'),
  } })
  page.render({ learning: true }); await page.flush()
  assert.equal(calls.length, 0)
  assert.match(text(page.tree()), /继承学习默认/)
  const selects = nodes(page.tree()).filter(node => node.type === 'select')
  selects.find(node => node.props['aria-label'] === '资料分析').props.onChange({ target: { value: '1' } })
  await page.flush()
  assert.equal(calls.length, 0)
  nodes(page.tree()).find(node => node.type === 'button' && /保存职责方案/.test(text(node))).props.onClick()
  await page.flush()
  assert.equal(calls.length, 1)
  assert.deepEqual(calls[0], { guide: null, analyse: 1, route: null, teach: null })
})
