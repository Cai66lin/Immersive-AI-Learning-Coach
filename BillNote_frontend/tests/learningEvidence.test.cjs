const test = require('node:test'),
  assert = require('node:assert/strict')
const fixture = require('./helpers/learningTeaching.cjs'),
  { nodes, text, deferred, button } = fixture
const tools = {
  enabled: true,
  web: true,
  memory: true,
  transcript: false,
  limits: { search_requests: 2, model_requests: 10 },
}
const course = {
  id: 'a',
  learning_tools: tools,
  evidence: [
    {
      id: 'evidence-synthetic',
      kind: 'web',
      title: '官方来源',
      representation: 'body',
      available: true,
    },
  ],
}

test('准备范围读取实际账本，勾选仅改变明确能力且保留独立版本输入', async () => {
  const calls = [],
    flags = { web: true, memory: false, transcript: false, download: false, audio: false }
  const view = fixture('pages/LearningAgentPage/CourseEvidence.tsx', {
    './Content': 'content',
    '@/services/learningAgent': { learningAgent: {} },
  })
  view.render({
    course: {
      ...course,
      resource_budget: { limits: { model_requests: 16 }, used: { model_requests: 4 } },
    },
    settings: { learning_tools: tools },
    authorizing: true,
    capabilities: flags,
    environment: 'Python=3.12',
    onCapabilities: value => calls.push(['flags', value]),
    onEnvironment: value => calls.push(['version', value]),
  })
  await view.flush()
  assert.match(text(view.tree()), /模型请求次数\s+4/)
  assert.doesNotMatch(text(view.tree()), /4\s*\/\s*16/)
  assert.doesNotMatch(text(view.tree()), /0\s*\/\s*16/)
  const labels = nodes(view.tree()).filter(row => row.type === 'label')
  const memory = labels.find(row => text(row).includes('跨课记忆'))
  nodes(memory)
    .find(row => row.type === 'input')
    .props.onChange({ target: { checked: true } })
  nodes(view.tree())
    .find(row => row.type === 'textarea')
    .props.onChange({ target: { value: 'Python=3.13' } })
  assert.deepEqual(calls, [
    ['flags', { ...flags, memory: true }],
    ['version', 'Python=3.13'],
  ])
  assert.equal(
    nodes(labels.find(row => text(row).includes('处理课程音频'))).find(row => row.type === 'input')
      .props.disabled,
    true
  )
})

test('现有课程先保存技术版本，补授权需明确确认并等待新修订反馈', async () => {
  const calls = [],
    flags = { web: true, memory: true, transcript: false, download: false, audio: false }
  let accepted = deferred()
  const view = fixture('pages/LearningAgentPage/CourseEvidence.tsx', {
    './Content': 'content',
    '@/services/learningAgent': { learningAgent: {} },
  })
  const props = {
    course: { ...course, status: 'paused', tools_revision: 'old' },
    settings: { learning_tools: { ...tools, configuration_revision: 'configured' } },
    environment: 'Python=3.12',
    capabilities: flags,
    action: (...args) => {
      calls.push(args)
      return accepted.promise
    },
  }
  view.render(props)
  await view.flush()
  button(view, '调整本课能力授权').props.onClick()
  view.render()
  assert.equal(button(view, '应用本课能力授权').props.disabled, true)
  button(view, '保存课程版本').props.onClick()
  button(view, '保存课程版本').props.onClick()
  await view.flush()
  assert.equal(calls.length, 1)
  assert.deepEqual(calls[0], [
    'apply_learning_tools',
    { knowledge_environment: { python: '3.12' } },
  ])
  view.render({ ...props, busy: true })
  await view.flush()
  accepted.resolve()
  await view.flush()
  view.render({ ...props, course: { ...props.course, tools_revision: 'versions-new' } })
  await view.flush()
  assert.match(text(view.tree()), /课程版本已保存/)
  accepted = deferred()
  button(view, '调整本课能力授权').props.onClick()
  view.render({
    ...props,
    consent: true,
    course: { ...props.course, tools_revision: 'versions-new' },
  })
  await view.flush()
  button(view, '应用本课能力授权').props.onClick()
  await view.flush()
  assert.deepEqual(calls[1], [
    'apply_learning_tools',
    {
      knowledge_environment: { python: '3.12' },
      learning_tools: {
        confirmed: true,
        configuration_revision: 'configured',
        capabilities: flags,
      },
    },
  ])
  view.render({ ...props, course: { ...props.course, id: 'other' } })
  await view.flush()
  accepted.resolve()
  await view.flush()
  assert.doesNotMatch(text(view.tree()), /本课范围与额度已应用/)
})

test('回答草稿保存失败在busy之前返回，原位重试仍能进入实际Store动作', async t => {
  const loadTypescript = require('./helpers/loadTypescript.cjs')
  let fail = true,
    saves = 0
  const sent = []
  class RequestError extends Error {
    constructor(category) {
      super(category)
      this.category = category
    }
  }
  const current = {
    ...course,
    revision: 1,
    phase: 'learn',
    status: 'paused',
    tools_revision: 'old',
    activity: { id: 'practice', kind: 'practice', title: '当前题', body: '应用说明' },
  }
  const api = {
    saveDraft: async () => {
      saves++
      if (fail) throw new RequestError('save_failed')
    },
    action: async (...args) => {
      sent.push(args)
      return { course_id: current.id }
    },
  }
  const store = loadTypescript({
    '@/services/learningAgent': {
      learningAgent: api,
      AgentRequestError: RequestError,
      watchRun: () => {
        throw new Error('合成场景不启动运行')
      },
    },
  })('store/learningAgentStore/index.ts').useLearningAgentStore
  store.setState({ course: current })
  store.getState().edit({ text: '本人尚未保存的回答' })
  const view = fixture('pages/LearningAgentPage/CourseEvidence.tsx', {
    './Content': 'content',
    '@/services/learningAgent': { learningAgent: {} },
  })
  t.after(view.unmount)
  view.render({
    course: current,
    settings: { learning_tools: { ...tools, configuration_revision: 'configured' } },
    consent: true,
    environment: 'Python=3.12',
    action: store.getState().action,
  })
  await view.flush()
  button(view, '调整本课能力授权').props.onClick()
  view.render()
  button(view, '应用本课能力授权').props.onClick()
  await view.flush()
  assert.equal(store.getState().busy, false)
  assert.equal(store.getState().draftState, 'failed')
  assert.ok(store.getState().error)
  assert.equal(sent.length, 0)
  assert.equal(store.getState().answer.text, '本人尚未保存的回答')
  assert.equal(button(view, '应用本课能力授权').props.disabled, false)
  assert.equal(nodes(view.tree()).find(row => row.type === 'textarea').props.value, 'Python=3.12')
  fail = false
  button(view, '应用本课能力授权').props.onClick()
  await view.flush()
  assert.equal(saves, 2)
  assert.equal(sent.length, 1)
  assert.equal(sent[0][1].kind, 'apply_learning_tools')
  assert.equal(store.getState().answer.text, '本人尚未保存的回答')
})

test('范围动作同步失败也能重试，切换课程后迟到失败不污染新页面', async () => {
  const pending = deferred(),
    calls = []
  let throwNow = true
  const view = fixture('pages/LearningAgentPage/CourseEvidence.tsx', {
    './Content': 'content',
    '@/services/learningAgent': { learningAgent: {} },
  })
  const props = {
    course: { ...course, status: 'paused' },
    environment: 'Python=3.12',
    action: () => {
      calls.push('submit')
      if (throwNow) throw new Error('合成提交失败')
      return pending.promise
    },
  }
  view.render(props)
  await view.flush()
  button(view, '调整本课能力授权').props.onClick()
  view.render()
  button(view, '保存课程版本').props.onClick()
  await view.flush()
  assert.match(text(view.tree()), /本次调整未完成/)
  assert.equal(button(view, '保存课程版本').props.disabled, false)
  throwNow = false
  button(view, '保存课程版本').props.onClick()
  await view.flush()
  assert.equal(calls.length, 2)
  view.render({ ...props, course: { ...props.course, id: 'new-course' } })
  await view.flush()
  pending.reject(new Error('旧课程迟到失败'))
  await view.flush()
  assert.doesNotMatch(text(view.tree()), /本次调整未完成|已保存/)
  assert.equal(button(view, '调整本课能力授权').props.disabled, false)
})

test('本次活动引用关联笔记与网页，各自调用既有读取接口', async () => {
  const calls = []
  const view = fixture('pages/LearningAgentPage/CourseEvidence.tsx', {
    './Content': 'content',
    '@/services/learningAgent': {
      learningAgent: {
        source: async (...args) => {
          calls.push(['note', ...args])
          return { text: '笔记依据', next_offset: null }
        },
        evidence: async (...args) => {
          calls.push(['web', ...args])
          return { content: '网页依据', next_offset: null }
        },
      },
    },
  })
  view.render({
    course: {
      ...course,
      sources: [{ id: 's', title: '课程原文' }],
      activity: { id: 'activity-one', references: ['s', 'evidence-synthetic'] },
    },
  })
  await view.flush()
  assert.match(text(view.tree()), /本次活动依据/)
  let actions = nodes(view.tree()).filter(
    row => row.type === 'button' && text(row).includes('查看这条依据')
  )
  actions[0].props.onClick()
  await view.flush()
  actions = nodes(view.tree()).filter(
    row => row.type === 'button' && text(row).includes('查看这条依据')
  )
  actions[1].props.onClick()
  await view.flush()
  assert.deepEqual(calls, [
    ['note', 'a', 's', 0],
    ['web', 'a', 'evidence-synthetic', 0],
  ])
})

test('资源恢复先核对存证，明确勾选后提交精确收据的一次确认', async () => {
  const calls = []
  const view = fixture('pages/LearningAgentPage/CourseEvidence.tsx', {
    './Content': 'content',
    '@/services/learningAgent': { learningAgent: {} },
  })
  view.render({
    course: {
      ...course,
      resource_budget: {
        limits: {},
        used: {},
        uncertain: true,
        pending: [
          {
            id: 'one',
            receipt: 'exact-receipt',
            resources: ['search_requests'],
            uncertain: true,
            retry_available: true,
          },
        ],
      },
    },
    action: async (...args) => calls.push(args),
  })
  await view.flush()
  assert.equal(button(view, '确认本次重试').props.disabled, true)
  button(view, '核对已存结果').props.onClick()
  await view.flush()
  nodes(view.tree())
    .find(node => node.type === 'input')
    .props.onChange({ target: { checked: true } })
  view.render()
  assert.equal(button(view, '确认本次重试').props.disabled, false)
  button(view, '确认本次重试').props.onClick()
  await view.flush()
  assert.deepEqual(calls, [
    ['recover_resource'],
    [
      'confirm_resource',
      { operation_id: 'one', expected_receipt: 'exact-receipt', confirm_possible_charge: true },
    ],
  ])
  view.render({
    course: {
      ...course,
      resource_budget: {
        limits: {},
        used: {},
        uncertain: false,
        pending: [
          {
            id: 'one',
            receipt: 'saved-confirmation',
            resources: ['search_requests'],
            uncertain: false,
            retry_available: false,
            confirmed: true,
            confirmation_id: 'original-confirmation',
          },
        ],
      },
    },
    action: async (...args) => calls.push(args),
  })
  await view.flush()
  assert.equal(
    nodes(view.tree()).some(node => node.type === 'input'),
    false
  )
  button(view, '继续已确认的请求').props.onClick()
  await view.flush()
  assert.deepEqual(calls[2], [
    'confirm_resource',
    {
      operation_id: 'one',
      expected_receipt: 'saved-confirmation',
      confirmation_id: 'original-confirmation',
      confirm_possible_charge: true,
    },
  ])
})

test('课程授权展示能力，勾选本身仅回报选择', async () => {
  const selected = [],
    calls = []
  const view = fixture('pages/LearningAgentPage/CourseEvidence.tsx', {
    './Content': () => null,
    '@/services/learningAgent': {
      learningAgent: {
        evidence: async () => {
          calls.push('read')
        },
      },
    },
  })
  view.render({
    course,
    settings: { learning_tools: tools },
    authorizing: true,
    consent: false,
    onConsent: value => selected.push(value),
  })
  await view.flush()
  nodes(view.tree())
    .find(row => row.type === 'input')
    .props.onChange({ target: { checked: true } })
  assert.deepEqual(selected, [true])
  assert.match(text(view.tree()), /联网补课/)
  assert.doesNotMatch(text(view.tree()), /额度|搜索次数|模型请求次数/)
  assert.equal(calls.length, 0)
})

test('来源只在点击后读取，切换课程忽略旧响应', async () => {
  const pending = deferred(),
    calls = []
  const view = fixture('pages/LearningAgentPage/CourseEvidence.tsx', {
    './Content': () => null,
    '@/services/learningAgent': {
      learningAgent: {
        evidence: async (...args) => {
          calls.push(args)
          return pending.promise
        },
      },
    },
  })
  view.render({ course })
  await view.flush()
  assert.equal(calls.length, 0)
  button(view, '查看依据').props.onClick()
  view.render({ course: { ...course, id: 'b', evidence: [] } })
  await view.flush()
  pending.resolve({ content: '旧课程的私有合成片段', next_offset: null })
  await view.flush()
  assert.deepEqual(calls[0], ['a', 'evidence-synthetic', 0])
  assert.doesNotMatch(JSON.stringify(view.tree()), /旧课程的私有/)
})
