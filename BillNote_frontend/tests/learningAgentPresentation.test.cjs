const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const load = require('./helpers/loadTypescript.cjs')()
const { displayText, mergeCourse, errorText, safeLink, progressText } = load(
  'store/learningAgentStore/presentation.ts'
)
const fixture = require('./helpers/modelManagement.cjs')
const { nodes, text } = fixture

test('未发送补课失败提示允许重试，不提示重复收费确认', () => {
  const message = errorText('web_request_failed')
  assert.equal(message, '补课请求尚未发出，请重试。')
  assert.doesNotMatch(message, /不确定|重复计费|确认收费/)
})

function analysisPage(t, course, busy = false) {
  const actions = [],
    requests = []
  const state = {
    course,
    busy,
    catalogue: [],
    courses: [],
    progress: null,
    draftState: 'saved',
    settings: { mode: 'real' },
    boot: async () => {},
    action: (...args) => actions.push(args),
    refresh() {},
    leave() {},
    edit() {},
  }
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const window = {
    scrollY: 0,
    addEventListener() {},
    removeEventListener() {},
    confirm: () => false,
  }
  Object.defineProperty(globalThis, 'window', { configurable: true, value: window })
  t.after(() =>
    originalWindow
      ? Object.defineProperty(globalThis, 'window', originalWindow)
      : delete globalThis.window
  )
  t.mock.method(globalThis, 'fetch', (...args) => {
    requests.push(args)
    throw new Error('合成页面禁止联网')
  })
  const forbidden = new Proxy(
    {},
    {
      get:
        (_, method) =>
        (...args) => {
          requests.push([method, ...args])
          throw new Error('展示进度不应新增请求')
        },
    }
  )
  const view = fixture('pages/LearningAgentPage/index.tsx', {
    '@/store/learningAgentStore': { useLearningAgentStore: () => state },
    '@/store/taskStore': {
      useTaskStore: select => select({ tasks: [], groups: [], assignments: {}, groupOrder: {} }),
    },
    '@/services/learningAgent': { learningAgent: forbidden },
    '@/services/projectData': { freezeProjectSources: forbidden.freeze },
    '@/utils/projectData': { learningNotes: forbidden.notes },
    '@/utils/apiBase': { isProjectDesktop: true, apiUrl: value => value },
    '@/components/WorkspaceNavigation': { default: 'navigation' },
    './historySources': { historySourceRows: () => [], selectedHistorySources: forbidden.select },
    ...Object.fromEntries(
      [
        'Activity',
        'Content',
        'ModelPanel',
        'CourseModelPlan',
        'Reviews',
        'HistorySourceSelector',
        'CourseFramework',
      ].map(name => ['./' + name, { default: name }])
    ),
    './learning-agent.css': {},
    'lucide-react': Object.fromEntries(
      ['BookOpen', 'ChevronLeft', 'List', 'Settings2', 'Pause', 'RefreshCw', 'History'].map(
        name => [name, name]
      )
    ),
  })
  view.render()
  return {
    view,
    state,
    actions,
    requests,
    window,
    progress: () => nodes(view.tree()).find(row => row.props.className === 'la-progress'),
  }
}

const savedCourse = (overrides = {}) => ({
  id: 'synthetic-course',
  name: '合成课程',
  phase: 'analyse',
  status: 'paused',
  revision: 1,
  preparation: { analysed: 39, total: 88 },
  units: [],
  events: [],
  ...overrides,
})

test('实际创建页沿用目录确认，移除课程次数与Token限额', async t => {
  const f = analysisPage(t, null)
  f.state.settings.learning_tools = {
    enabled: true,
    configuration_revision: 'synthetic-budget',
    limits: { model_requests: 24, model_input_tokens: 500000, model_output_tokens: 200000 },
  }
  f.view.render()
  assert.doesNotMatch(text(f.view.tree()), /本课模型额度|500000|200000/)
  assert.equal(
    nodes(f.view.tree()).filter(row => row.type === 'input' && row.props.type === 'checkbox')
      .length,
    1
  )
  f.state.settings.learning_tools.enabled = false
  f.view.render()
  assert.doesNotMatch(text(f.view.tree()), /本课模型额度/)
  assert.deepEqual(f.requests, [])
})

test('实际分析页在暂停、失败和待确认时保留已保存数量且不发额外请求', async t => {
  for (const [status, label] of [
    ['paused', '已暂停'],
    ['failed', '分析已停止'],
    ['uncertain', '请求结果待确认'],
  ]) {
    await t.test(status, async t => {
      const f = analysisPage(t, savedCourse({ status }))
      await f.view.flush()
      assert.ok(f.progress(), '停点必须保留进度区域')
      assert.match(text(f.progress()), /已分析 39 \/ 88/)
      assert.match(text(f.progress()), new RegExp(label))
      assert.equal(
        nodes(f.progress()).some(row => row.props.className === 'la-spinner'),
        false
      )
      assert.deepEqual(f.actions, [])
      assert.deepEqual(f.requests, [])
    })
  }
})

test('运行中区分保存数量和在途事件，保留暂停保存反馈与忙碌门禁', async t => {
  const f = analysisPage(t, savedCourse({ status: 'active' }), true)
  f.state.progress = { phase: 'analyse', completed: 40, total: 88 }
  await f.view.flush()
  assert.match(text(f.progress()), /已分析 39 \/ 88/)
  assert.equal(
    nodes(f.progress()).some(row => row.props.className === 'la-spinner'),
    true
  )
  f.state.progress = { phase: 'pausing' }
  f.view.render()
  assert.match(text(f.progress()), /正在保存当前进度/)
  f.state.course.status = 'paused'
  f.view.render()
  assert.equal(
    nodes(f.view.tree()).find(row => row.type === 'button' && text(row) === '确认继续').props
      .disabled,
    true
  )
  assert.deepEqual(f.actions, [])
  assert.deepEqual(f.requests, [])
})

test('重开、切换课程和缺失计数均使用当前快照，不沿用旧事件数量', async t => {
  const f = analysisPage(t, savedCourse())
  await f.view.flush()
  assert.match(text(f.progress()), /39 \/ 88/)
  f.state.progress = { phase: 'analyse', completed: 80, total: 88 }
  f.state.course = savedCourse({ id: 'another-course', preparation: { analysed: 2, total: 12 } })
  f.view.render()
  assert.match(text(f.progress()), /已分析 2 \/ 12/)
  assert.doesNotMatch(text(f.progress()), /39 \/ 88|80 \/ 88/)
  f.state.course = savedCourse({ preparation: undefined })
  f.view.render()
  assert.equal(f.progress(), undefined)
  f.state.course = savedCourse({ preparation: { analysed: 0, total: 88 } })
  f.view.render()
  assert.match(text(f.progress()), /已分析 0 \/ 88/)
  f.state.course = savedCourse({ phase: 'learn' })
  f.view.render()
  assert.equal(f.progress(), undefined)
  assert.deepEqual(f.actions, [])
  assert.deepEqual(f.requests, [])
})

test('进度展示保留原继续动作和收费确认，查看过程只展开现有面板', async t => {
  const f = analysisPage(t, savedCourse())
  await f.view.flush()
  nodes(f.progress())
    .find(row => row.type === 'button')
    .props.onClick()
  f.view.render()
  assert.ok(nodes(f.view.tree()).some(row => row.props.role === 'dialog'))
  assert.deepEqual(f.requests, [])
  assert.deepEqual(f.actions, [])
  const resume = () =>
    nodes(f.view.tree()).find(row => row.type === 'button' && text(row) === '确认继续')
  resume().props.onClick()
  assert.deepEqual(f.actions.pop(), ['continue', { confirm_possible_charge: false }])
  f.state.course.status = 'uncertain'
  f.view.render()
  resume().props.onClick()
  assert.deepEqual(f.actions, [])
  f.window.confirm = () => true
  resume().props.onClick()
  assert.deepEqual(f.actions, [['confirm_retry', { confirm_possible_charge: true }]])
  assert.deepEqual(f.requests, [])
})

test('说明换行生效，围栏及行内代码的转义保持原样', () => {
  assert.equal(
    displayText('第一行\\n第二行 `print("\\n")`\n```py\nprint("\\n")\n```'),
    '第一行\n第二行 `print("\\n")`\n```py\nprint("\\n")\n```'
  )
})
test('迟到事件不能让同课程版本回退，切换课程独立', () => {
  const current = { id: 'a', revision: 4 }
  assert.equal(mergeCourse(current, { id: 'a', revision: 3 }), current)
  assert.equal(mergeCourse(current, { id: 'b', revision: 1 }).id, 'b')
})
test('危险链接不可点击，不把远程图片当成已分析内容', () => {
  assert.equal(safeLink('javascript:alert(1)'), undefined)
  assert.equal(safeLink('data:text/html,test'), undefined)
  assert.equal(safeLink('https://example.invalid/course'), 'https://example.invalid/course')
})
test('显著进度使用阶段与已保存计数，不编造百分比', () => {
  assert.match(
    progressText({ phase: 'analyse', preparation: { analysed: 8, total: 88 } }, null),
    /8 \/ 88/
  )
  assert.match(errorText('request_uncertain'), /计费/)
  assert.match(errorText('save_failed'), /当前页面重试/)
})

test('独立学习页恢复窗口滚动，未把滚动转入教学内容容器', () => {
  const css = readFileSync(
    path.join(__dirname, '../src/pages/LearningAgentPage/learning-agent.css'),
    'utf8'
  )
  const scope = 'html:has(body > #root .la-shell)'
  const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(match => ({
    selectors: match[1].split(',').map(selector => selector.trim()),
    declarations: match[2],
  }))
  const viewport = rules.find(rule => rule.selectors.length === 1 && rule.selectors[0] === scope)
  assert.ok(viewport, '独立页没有文档滚动覆盖，会继承共享根容器的滚动锁')
  assert.match(viewport.declarations, /overflow-y\s*:\s*auto\s*;/)
  const content = rules.find(
    rule =>
      rule.selectors.length === 2 &&
      rule.selectors.includes(`${scope} body`) &&
      rule.selectors.includes(`${scope} #root`)
  )
  assert.ok(content, '正文和挂载根必须解除定高裁切')
  assert.match(content.declarations, /height\s*:\s*auto\s*;/)
  assert.match(content.declarations, /overflow\s*:\s*visible\s*;/)
  const main = rules.find(rule => rule.selectors.length === 1 && rule.selectors[0] === '.la-main')
  assert.doesNotMatch(main.declarations, /overflow(?:-y)?\s*:\s*(?:auto|scroll)\s*;/)
})
