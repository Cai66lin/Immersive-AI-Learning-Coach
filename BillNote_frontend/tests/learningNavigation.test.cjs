const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')
const fixture = require('./helpers/learningTeaching.cjs')
const makeLoader = require('./helpers/loadTypescript.cjs')
const { nodes, deferred } = fixture
const turn = () => new Promise(resolve => setImmediate(resolve))

function page(t, state, onReturn) {
  const events = new Map()
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window')
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: { scrollY: 0, addEventListener(name, listener) { events.set(name, listener) },
      removeEventListener(name) { events.delete(name) }, confirm: () => false } })
  t.mock.method(globalThis, 'fetch', () => { throw new Error('合成导航禁止网络') })
  const store = Object.assign(() => state, { getState: () => state })
  const denied = new Proxy({}, { get: () => () => { throw new Error('导航不应推进课程') } })
  const view = fixture('pages/LearningAgentPage/index.tsx', {
    '@/store/learningAgentStore': { useLearningAgentStore: store },
    '@/store/taskStore': { useTaskStore: select => select({ tasks: [], groups: [], assignments: {}, groupOrder: {} }) },
    '@/services/learningAgent': { learningAgent: denied },
    '@/services/projectData': { freezeProjectSources: denied.freeze },
    '@/utils/projectData': { learningNotes: denied.notes },
    '@/utils/apiBase': { isProjectDesktop: true, apiUrl: value => value },
    '@/components/WorkspaceNavigation': { default: 'navigation' },
    './historySources': { historySourceRows: () => [], selectedHistorySources: denied.select },
    './CourseEvidence.tsx': { default: 'evidence' },
    ...Object.fromEntries(['Activity', 'Content', 'ModelPanel', 'CourseModelPlan', 'Reviews', 'HistorySourceSelector',
      'CourseFramework'].map(name => ['./' + name, { default: name }])),
    './learning-agent.css': {},
    'lucide-react': Object.fromEntries(['BookOpen', 'ChevronLeft', 'List', 'Settings2', 'Pause', 'RefreshCw', 'History'].map(name => [name, name])),
  })
  view.render({ onReturn })
  view.events = events
  t.after(() => {
    try { view.unmount() }
    finally { if (previous) Object.defineProperty(globalThis, 'window', previous); else delete globalThis.window }
  })
  return view
}

function course() {
  return { id: 'synthetic-course', revision: 1, name: '合成课程', phase: 'analyse', status: 'paused',
    preparation: { analysed: 39, total: 88 }, units: [], events: [] }
}

function pageState() {
  return { course: course(), busy: false, leaving: false, catalogue: [], courses: [], progress: null,
    draftState: 'saved', settings: { mode: 'real' }, boot: async () => {}, action: async () => {}, refresh() {}, edit() {} }
}

test('旧草稿复制或舍弃后可返回列表，复制失败继续保留', async t => {
  const original = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  const copied = []
  let failure = true
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {
    clipboard: { writeText: async value => { if (failure) throw Error('合成复制失败'); copied.push(value) } },
  } })
  t.after(() => original ? Object.defineProperty(globalThis, 'navigator', original) : delete globalThis.navigator)
  const state = pageState()
  const answer = { text: '完整旧草稿', help_direction: '保留换讲法方向', selected: 'chosen',
    summary_entries: [{ id: 'knowledge', reminder: '本人修改的小结' }], summary_revision: 'draft-revision' }
  state.staleDraft = { course_id: state.course.id, activity_id: 'old-activity', answer }
  state.discardStaleDraft = () => { state.staleDraft = null }
  state.leave = async () => { if (state.staleDraft) return false; state.course = null; return true }
  const view = page(t, state, () => {})
  assert.deepEqual(JSON.parse(nodes(view.tree()).find(row => row.props['aria-label'] === '旧草稿内容').props.value), answer)
  nodes(view.tree()).find(row => row.type === 'button' && fixture.text(row).includes('复制并继续')).props.onClick()
  await view.flush()
  assert.equal(state.staleDraft.answer.text, '完整旧草稿')
  let blocked = false
  view.events.get('beforeunload')({ preventDefault() { blocked = true } })
  assert.equal(blocked, true)
  failure = false
  await nodes(view.tree()).find(row => row.type === 'button' && fixture.text(row).includes('复制并继续')).props.onClick()
  view.render()
  assert.equal(copied.length, 1)
  assert.deepEqual(JSON.parse(copied[0]), answer)
  blocked = false
  view.events.get('beforeunload')({ preventDefault() { blocked = true } })
  assert.equal(blocked, false)
  nodes(view.tree()).find(row => row.props['aria-label'] === '返回课程列表').props.onClick()
  await turn()
  assert.equal(state.course, null)
  state.course = course()
  state.staleDraft = { answer: { text: '本人舍弃' } }
  view.render()
  nodes(view.tree()).find(row => row.type === 'button' && fixture.text(row).includes('舍弃旧草稿')).props.onClick()
  assert.equal(state.staleDraft, null)
})

test('只读旧模型仅在冻结完整结果可恢复时展示保存入口', async t => {
  const state = pageState(), sent = []
  state.course = { ...course(), readonly: true, readonly_reason: 'model_changed', saved_result_available: true }
  state.action = kind => sent.push(kind)
  const view = page(t, state)
  nodes(view.tree()).find(row => row.type === 'button' && fixture.text(row).includes('保存已完成结果')).props.onClick()
  assert.deepEqual(sent, ['continue'])
  for (const changes of [{ saved_result_available: false }, { readonly_reason: 'source_changed' }]) {
    state.course = { ...course(), readonly: true, readonly_reason: 'model_changed', saved_result_available: true, ...changes }
    view.render()
    assert.equal(nodes(view.tree()).some(row => row.type === 'button' && fixture.text(row).includes('保存已完成结果')), false)
  }
})

test('顶栏一次点击回列表，列表上的下一次明确点击才回笔记', async t => {
  const state = pageState(), calls = []
  state.leave = async () => { calls.push('list'); state.course = null; return true }
  const view = page(t, state, () => calls.push('notes'))
  nodes(view.tree()).find(row => row.props['aria-label'] === '返回课程列表').props.onClick()
  await turn()
  assert.deepEqual(calls, ['list'])
  view.render({ onReturn: () => calls.push('notes') })
  nodes(view.tree()).find(row => row.props['aria-label'] === '返回笔记').props.onClick()
  assert.deepEqual(calls, ['list', 'notes'])
})

test('等待列表加载时连续点击沿用一次返回，不越过下一层', async t => {
  const state = pageState(), pending = deferred(), calls = []
  state.leave = () => {
    state.leaving = true; calls.push('list')
    return pending.promise.then(() => { state.course = null; state.leaving = false; return true })
  }
  const view = page(t, state, () => calls.push('notes'))
  const back = nodes(view.tree()).find(row => row.props['aria-label'] === '返回课程列表')
  back.props.onClick(); back.props.onClick()
  assert.deepEqual(calls, ['list'])
  pending.resolve(); await turn()
  assert.deepEqual(calls, ['list'])
})

function route(store, navigate, options = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src/App.tsx'), 'utf8')
  const ast = ts.createSourceFile('App.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const declaration = ast.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'ProjectLearningRoute')
  assert.ok(declaration)
  const code = ts.transpileModule(declaration.getText(ast) + '\nexports.route = ProjectLearningRoute', {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText
  const cleanups = [], exported = {}, notices = []
  const jsx = (type, props) => ({ type, props })
  const toast = value => { notices.push(value); return 'notice' }
  for (const name of ['loading', 'error', 'dismiss']) toast[name] = value => { notices.push([name, value]); return 'notice' }
  new Function('require', 'exports', 'useLocation', 'useNavigate', 'useRef', 'useEffect', 'useLearningAgentStore', 'LearningAgentPage', 'noteEditing', 'toast', code)(
    name => { assert.equal(name, 'react/jsx-runtime'); return { jsx, jsxs: jsx } }, exported,
    () => ({ pathname: '/learning', search: '', state: null }), () => navigate, value => ({ current: value }),
    callback => { const cleanup = callback(); if (cleanup) cleanups.push(cleanup) }, { getState: () => store }, 'learning-page', { settle: options.settle || (async () => {}) }, toast)
  return { tree: exported.route(), notices, unmount: () => cleanups.forEach(cleanup => cleanup()) }
}

test('知识笔记入口显示保存进度，连续点击只保存和导航一次', async () => {
  const gate = deferred(), destinations = [], saves = []
  const view = route({ course: { id: 'one' }, save: () => { saves.push(1); return gate.promise } }, value => destinations.push(value))
  view.tree.props.onOpenSummary('one'); view.tree.props.onOpenSummary('one')
  await turn()
  assert.equal(saves.length, 1); assert.ok(view.notices.some(row => row[0] === 'loading'))
  gate.resolve(true); await turn()
  assert.equal(destinations.length, 1); assert.match(destinations[0], /knowledge_course=one/)
  view.unmount()
})

test('知识笔记入口保存失败或异常给出反馈，卸载及切课后的迟到结果不跳转', async () => {
  for (const mode of ['false', 'throw', 'unmount', 'switch']) {
    const gate = deferred(), destinations = [], state = { course: { id: 'one' }, save: () => gate.promise }
    const view = route(state, value => destinations.push(value))
    view.tree.props.onOpenSummary('one'); await turn()
    if (mode === 'unmount') view.unmount()
    if (mode === 'switch') state.course = { id: 'two' }
    if (mode === 'throw') gate.reject(Error('底层敏感路径不可展示'))
    else gate.resolve(mode !== 'false')
    await turn()
    assert.deepEqual(destinations, [])
    if (['false', 'throw'].includes(mode)) assert.ok(view.notices.some(row => row[0] === 'error' || typeof row === 'object' && row.props))
    assert.ok(!JSON.stringify(view.notices).includes('底层敏感路径'))
    if (mode !== 'unmount') view.unmount()
  }
})

test('原保存重试由本人点击后沿同课原ID收尾，显示期间不自动派发', async () => {
  let saved = false
  const write = { courseId: 'one', command: { request_id: 'original' } }, calls = [], destinations = []
  const state = { course: { id: 'one' }, pendingNotesWrite: write,
    save: async () => saved, submitNotes: async id => { calls.push(id); saved = true; return {} } }
  const view = route(state, value => destinations.push(value))
  view.tree.props.onOpenSummary('one'); await turn()
  assert.deepEqual(calls, [])
  const notice = view.notices.find(row => row?.props)
  assert.ok(notice)
  const button = notice.props.children.find(row => row?.type === 'button')
  assert.equal(button.props.children, '完成原保存')
  button.props.onClick(); await turn()
  assert.deepEqual(calls, ['one']); assert.equal(destinations.length, 1)
  view.unmount()
})

test('实际路由等待保存后只导航一次，连续回调不会提交两次离开', async () => {
  const pending = deferred(), calls = []
  const view = route({ leave: () => { calls.push('leave'); return pending.promise } }, value => calls.push(value))
  view.tree.props.onReturn(); view.tree.props.onReturn()
  await turn()
  assert.deepEqual(calls, ['leave'])
  pending.resolve(true); await turn()
  assert.deepEqual(calls, ['leave', '/'])
  view.unmount()
})

test('路由已卸载或保存失败时，迟到的完成结果保持当前页面', async () => {
  for (const unmount of [true, false]) {
    const pending = deferred(), destinations = []
    const view = route({ leave: () => pending.promise }, value => destinations.push(value))
    view.tree.props.onReturn()
    if (unmount) view.unmount()
    pending.resolve(unmount); await turn()
    assert.deepEqual(destinations, [])
    if (!unmount) view.unmount()
  }
})

function storeFixture(overrides = {}) {
  const calls = [], current = course()
  class RequestError extends Error { constructor(category) { super(category); this.category = category } }
  const api = {
    health: async () => ({ service: 'bilinote-learning-agent', protocol: 4 }), settings: async () => ({}),
    catalogue: async () => ({ items: [] }), courses: async () => ({ items: [] }),
    course: async id => { calls.push(['read', id]); return current },
    draft: async () => ({ answer: {} }), saveDraft: async () => ({ saved: true }),
    action: async (id, value) => { calls.push(['action', value]); return { course_id: id } }, ...overrides,
  }
  const load = makeLoader({ '@/services/learningAgent': { learningAgent: api, AgentRequestError: RequestError, watchRun: async () => {} } })
  const store = load('store/learningAgentStore/index.ts').useLearningAgentStore
  store.setState({ course: current })
  return { store, calls, current }
}

test('实际Store合并并发离开，在加载完成前阻止切换课程', async () => {
  const pending = deferred()
  const f = storeFixture({ courses: () => pending.promise })
  const first = f.store.getState().leave(), second = f.store.getState().leave()
  assert.equal(first, second)
  assert.equal(f.store.getState().leaving, true)
  await f.store.getState().open('other')
  assert.equal(f.calls.length, 0)
  pending.resolve({ items: [] })
  assert.equal(await first, true)
  assert.equal(f.store.getState().course, null)
  assert.equal(f.store.getState().leaving, false)
})

test('实际Store已返回列表后，之前打开课程的迟到响应被丢弃', async () => {
  const pending = deferred()
  const f = storeFixture({ course: () => pending.promise })
  const opening = f.store.getState().open('late-course')
  await turn()
  assert.equal(await f.store.getState().leave(), true)
  pending.resolve({ ...f.current, id: 'late-course' })
  await opening
  assert.equal(f.store.getState().course, null)
})

test('实际Store保存失败保留当前课程和输入，返回路由不跳转', async () => {
  const f = storeFixture({ saveDraft: async () => { throw new Error('合成保存失败') } })
  f.current.activity = { id: 'practice', kind: 'practice', title: '合成练习', body: '写下处理步骤' }
  f.store.getState().edit({ text: '未完成的合成回答' })
  const destinations = [], view = route(f.store.getState(), value => destinations.push(value))
  view.tree.props.onReturn(); await turn()
  assert.deepEqual(destinations, [])
  assert.equal(f.store.getState().course.id, f.current.id)
  assert.equal(f.store.getState().answer.text, '未完成的合成回答')
  assert.equal(f.store.getState().leaving, false)
  view.unmount()
})

test('小结保存失败后由本人重试时，实际API继续使用原操作ID', async () => {
  const requests = []
  const f = storeFixture({ action: async (id, value) => { requests.push(value); throw new Error('合成受理失败') },
    knowledgeNotes: async () => ({ revision: 'original', documents: [], recovery: null }) })
  f.store.getState().edit({ action: 'confirm_notes',
    notes_operation_id: 'fixed-summary-operation', proposal_revision: 'original', documents: [] })
  await f.store.getState().action('answer')
  assert.equal(requests.length, 1)
  await f.store.getState().action('answer')
  assert.equal(requests.length, 2)
  assert.equal(requests[0].request_id, 'fixed-summary-operation')
  assert.equal(requests[1].request_id, requests[0].request_id)
  assert.deepEqual(requests[1].answer, requests[0].answer)
})
