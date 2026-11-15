const test = require('node:test'), assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path')
const fixture = require('./helpers/learningSettingsNavigation.cjs'), { nodes, text } = fixture
test('业务默认按设置分区：AI不再包含学习职责，学习区不含普通问答', async () => {
  for (const learning of [false, true]) {
    const view = fixture('pages/SettingPage/LearningModelRoutes.tsx', { '@/services/model': { getSharedModels: async () => ({ models: [], providers: [], defaults: {} }) } })
    view.render({ learning }); await view.flush()
    assert.equal(nodes(view.tree()).some(row => row.props['aria-label'] === '学习默认'), learning)
    assert.equal(nodes(view.tree()).some(row => row.props['aria-label'] === '普通问答默认'), !learning)
    assert.equal(nodes(view.tree()).some(row => row.props['aria-label'] === '资料分析'), learning)
  }
})
test('学习全局入口只在设置；项目学习页无全局配置抽屉或额外设置跳转', () => {
  const root = path.join(__dirname, '../src')
  const menu = fs.readFileSync(path.join(root, 'pages/SettingPage/Menu.tsx'), 'utf8'), app = fs.readFileSync(path.join(root, 'App.tsx'), 'utf8')
  assert.match(menu, /path: '\/settings\/learning-coach'/)
  assert.match(app, /path="learning-coach" element={<LearningCoach/)
  assert.doesNotMatch(app, /onModels=/)
  const source = fs.readFileSync(path.join(root, 'pages/LearningAgentPage/index.tsx'), 'utf8')
  assert.doesNotMatch(source, /ModelPanel|panel === 'model'/)
  assert.match(source, /<CourseModelPlan/); assert.doesNotMatch(source, /isProjectDesktop|initialSources/)
})
test('追踪保存保留公开目标和原Key，仅明确授权后单次写入', async () => {
  const calls = [], previous = { tracing_enabled: true, trace_project: '合成追踪', trace_key_configured: true,
    trace_endpoint: 'https://apac.api.smith.langchain.com', trace_agent_id: 'synthetic', trace_environment: 'local' }
  const view = fixture('pages/SettingPage/LearningCoach.tsx', { './LearningModelRoutes': () => null,
    '@/store/learningAgentStore': { useLearningAgentStore: { getState: () => ({ settings: previous, configure: async (...args) => { calls.push(args); return true } }) } },
    '@/services/learningAgent': { learningAgent: { settings: async () => previous, transcriber: async () => ({ transcriber_type: 'synthetic' }), configure: async (...args) => { calls.push(args); return previous } } } })
  view.render(); await view.flush()
  const save = () => nodes(view.tree()).find(row => row.type === 'button')
  assert.equal(save().props.disabled, true)
  const consent = nodes(view.tree()).filter(row => row.type === 'input' && row.props.type === 'checkbox')[1]
  consent.props.onChange({ target: { checked: true } }); view.render()
  save().props.onClick(); save().props.onClick(); await view.flush()
  assert.equal(calls.length, 1); assert.equal(calls[0][0], 'observation')
  assert.equal(calls[0][1].api_key, undefined); assert.equal(calls[0][1].confirm_cloud_context, true)
  assert.equal(calls[0][1].endpoint, undefined)
  assert.match(text(view.tree()), /追踪设置已保存/)
})
test('本课没有冻结模型记录时保持未知，不以当前全局默认冒充', async () => {
  const view = fixture('pages/LearningAgentPage/CourseModelPlan.tsx', {
    '@/store/learningAgentStore': { useLearningAgentStore: () => ({ course: { id: 'synthetic', model_switch_available: false }, busy: false }) },
    '@/services/learningAgent': { learningAgent: { settings: async () => ({ learning_plan: null }) } },
  })
  // 无最新方案仍允许只看本课，不能暗中填充实际角色。
  view.render(); await view.flush()
  assert.equal((text(view.tree()).match(/未记录，无法核实实际模型/g) || []).length, 4)
})
