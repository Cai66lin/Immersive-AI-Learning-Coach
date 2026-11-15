const test = require('node:test'),
  assert = require('node:assert/strict')
const fixture = require('./helpers/learningTeaching.cjs'),
  { text, button, deferred } = fixture
test('补课设置保存单次完整方案，转录快照采用读取结果', async () => {
  const calls = [],
    engine = deferred()
  const policy = {
    version: 2,
    enabled: true,
    web: true,
    transcript: true,
    memory: true,
    download: true,
    audio: true,
    search_provider_id: 'ds',
    transcriber: null,
    configuration_revision: 'synthetic',
    rates: [],
    monitoring: { repeat_limit: 3, stall_seconds: 120, long_seconds: 600, recheck_seconds: 300 },
    money_budget: { enabled: false, amount: null, currency: 'CNY', warning_ratio: 0.8 },
  }
  const state = {
    settings: { learning_tools: policy },
    configure: async (kind, value) => {
      calls.push([kind, value])
      return true
    },
  }
  const view = fixture('pages/SettingPage/LearningCoach.tsx', {
    './LearningModelRoutes': () => null,
    './LearningMemory': () => null,
    '@/store/learningAgentStore': { useLearningAgentStore: { getState: () => state } },
    '@/services/learningAgent': {
      learningAgent: {
        settings: async () => ({
          learning_tools: policy,
          search_providers: [{ id: 'ds', name: 'DeepSeek' }],
        }),
        transcriber: async () => engine.promise,
      },
    },
  })
  view.render()
  await view.flush()
  engine.resolve({ transcriber_type: 'synthetic' })
  await view.flush()
  button(view, '保存补课设置').props.onClick()
  button(view, '保存补课设置').props.onClick()
  await view.flush()
  assert.equal(calls.length, 1)
  assert.equal(calls[0][0], 'tools')
  assert.equal(calls[0][1].transcriber.transcriber_type, 'synthetic')
  assert.equal(calls[0][1].configuration_revision, undefined)
  assert.equal(calls[0][1].version, 2)
  assert.equal(calls[0][1].limits, undefined)
  assert.match(text(view.tree()), /补课设置已保存/)
})

test('服务价目可缺模型地址和型号，模型价目仍要求完整绑定且编辑说明包含计价单位', async () => {
  const rates = [
    { service: 'search', source: '合成来源', at: '2026-11-02T00:00:00Z', currency: 'CNY', per_request: '0.1' },
    { service: 'fetch', source: '合成来源', at: '2026-11-02T00:00:00Z', currency: 'USD', per_request: '0.2' },
    { service: 'transcript', source: '合成来源', at: '2026-11-02T00:00:00Z', currency: 'CNY', engine: 'synthetic', per_second: '0.3' },
    { service: 'model', source: '合成来源', at: '2026-11-02T00:00:00Z', currency: 'CNY', endpoint: 'https://synthetic.invalid', model: 'synthetic', input: '1', output: '2' },
  ]
  const saved = []
  const policy = { version: 2, enabled: true, rates: [], transcriber: null, configuration_revision: 'synthetic',
    monitoring: { repeat_limit: 3, stall_seconds: 120, long_seconds: 600, recheck_seconds: 300 },
    money_budget: { enabled: false, amount: null, currency: 'CNY', warning_ratio: 0.8 } }
  const state = { settings: { learning_tools: policy }, configure: async (kind, value) => { saved.push(value); return true } }
  const view = fixture('pages/SettingPage/LearningCoach.tsx', {
    './LearningModelRoutes': () => null, './LearningMemory.tsx': () => null,
    '@/store/learningAgentStore': { useLearningAgentStore: { getState: () => state } },
    '@/services/learningAgent': { learningAgent: { settings: async () => state.settings, transcriber: async () => null } },
  })
  try {
    view.render(); await view.flush()
    assert.match(text(view.tree()), /每百万 Token/)
    assert.match(text(view.tree()), /每次/)
    assert.match(text(view.tree()), /每秒/)
    const input = fixture.nodes(view.tree()).find(row => row.props['aria-label'] === '价目资料')
    input.props.onChange({ target: { value: JSON.stringify(rates) } })
    view.render(); button(view, '保存补课设置').props.onClick(); await view.flush()
    assert.deepEqual(saved[0].rates, rates)
    for (const invalid of [{ ...rates[3], endpoint: '' }, { ...rates[3], model: undefined }, { ...rates[0], service: 'other' }]) {
      fixture.nodes(view.tree()).find(row => row.props['aria-label'] === '价目资料').props.onChange({ target: { value: JSON.stringify([invalid]) } })
      view.render(); button(view, '保存补课设置').props.onClick(); await view.flush()
      assert.equal(saved.length, 1)
    }
  } finally { view.unmount() }
})
