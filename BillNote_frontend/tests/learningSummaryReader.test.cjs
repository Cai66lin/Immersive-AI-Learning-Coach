const test = require('node:test'), assert = require('node:assert/strict')
const fixture = require('./helpers/learningTeaching.cjs'), { nodes, text, deferred, button } = fixture
const makeLoader = require('./helpers/loadTypescript.cjs')
const markdown = '# 等待\n\n## 1 等待\n\n<a id="k-wait"></a>\n### 1.1 读取等待\n读取间隔。\n'
const document = () => ({ course_id: 'course', unit_id: 'unit', revision: 'view-one', disputes: [], recovery: null,
  outline: [{ module_id: 'module', note_id: 'note', title: '等待', chapters: [{ unit_id: 'unit', title: '读取', sections: [] }] }],
  published: [{ module_id: 'module', note_id: 'note', revision_id: 'head', markdown }], documents: [] })
function reader(options = {}) {
  const calls = [], current = { currentTaskId: null }
  const state = { notesDraft: null, notesError: '', pendingNotesWrite: null,
    restoreNotesWrite: value => { if (value.recovery) state.pendingNotesWrite = { courseId: 'course', command: value.recovery } },
    saveNotesDraft: async () => { calls.push('draft'); return true }, ...options.state }
  const store = Object.assign(() => state, { getState: () => state })
  const api = { knowledgeNotes: async () => document(), course: async id => ({ id, status: 'learning', readonly: false }), ...options.api }
  const notes = { refresh: async () => { calls.push('repo') }, load: async id => ({ id, head: 'head' }) }
  const view = fixture('pages/LearningAgentPage/KnowledgeSummaryReader.tsx', {
    '@/services/learningAgent': { learningAgent: api }, '@/store/learningAgentStore': { useLearningAgentStore: store },
    '@/store/noteRepository': { useNoteRepository: { getState: () => notes } },
    '@/store/noteRepository/editing': { noteEditing: { settle: async () => calls.push('body-draft') } },
    '@/store/taskStore': { useTaskStore: { getState: () => ({ ...current, setCurrentTask: id => { current.currentTaskId = id; calls.push('select:' + id) } }) } },
    '@/pages/HomePage/components/MarkdownViewer': { __esModule: true, default: 'shared-markdown' },
    '@/pages/HomePage/utils/markdownExport': { exportKnowledgeNotesToFolder: async () => ({ documents: 1, images: 0, folder: 'synthetic' }) },
    './KnowledgeSummary': { __esModule: true, default: 'proposal-review', NoteTaskList: 'note-tasks' },
  })
  view.render({ courseId: 'course', moduleId: 'module', onReturn: () => calls.push('return') })
  return { view, calls, state, current }
}
test('两处入口读取同一笔记正文，展开重读不发模型动作', async () => {
  const f = reader(); await f.view.flush()
  assert.match(text(f.view.tree()), /课程知识笔记|读取/)
  assert.equal(f.calls.filter(row => row === 'select:note').length, 1)
  assert.ok(nodes(f.view.tree()).some(row => row.type === 'shared-markdown'))
  f.view.render(); await f.view.flush()
  assert.equal(f.calls.filter(row => row === 'select:note').length, 1)
})
test('返回依次保存共享正文草稿和待审修改，保存失败阻止导航', async () => {
  const f = reader(); await f.view.flush(); f.calls.length = 0
  button(f.view, '返回课程').props.onClick(); await f.view.flush()
  assert.deepEqual(f.calls, ['body-draft', 'draft', 'return'])
  const failed = reader({ state: { saveNotesDraft: async () => false } }); await failed.view.flush()
  button(failed.view, '返回课程').props.onClick(); await failed.view.flush()
  assert.equal(failed.calls.includes('return'), false)
})
test('卸载后迟到的读取不切换笔记', async () => {
  const late = deferred(), f = reader({ api: { knowledgeNotes: () => late.promise } })
  f.view.unmount(); late.resolve(document()); await new Promise(resolve => setImmediate(resolve))
  assert.equal(f.calls.some(row => String(row).startsWith('select:')), false)
})
test('重开读取原待完成发布意图，等待本人操作', async () => {
  const value = document(); value.recovery = { kind: 'review_notes', request_id: 'same-id', documents: [{ module_id: 'module', markdown }] }
  const f = reader({ api: { knowledgeNotes: async () => value } }); await f.view.flush()
  assert.equal(f.state.pendingNotesWrite.command.request_id, 'same-id')
  assert.ok(button(f.view, '完成待保存更新'))
})
function notesStore(overrides = {}) {
  class AgentRequestError extends Error { constructor(category) { super(category); this.category = category } }
  const calls = []; let status = 'not_found'
  let value = document(); value.published = []; value.documents = [{ module_id: 'module', revision: 'proposal-one', markdown }]
  const api = {
    knowledgeNotes: async () => value,
    saveKnowledgeDraft: async (id, module, request) => { calls.push(['draft', request]);
      value = { ...value, revision: 'view-two', documents: [{ module_id: module, revision: 'proposal-two', markdown: request.markdown }] }
      return { saved: true, revision: 'proposal-two' } },
    notesOperation: async () => ({ status }),
    publishNotes: async (id, request) => { calls.push(['publish', request]); status = 'complete'; value = { ...value, documents: [] }; return { run_id: 'run' } },
    course: async () => ({ id: 'course', revision: 3, transport_status: 'interrupted', status: 'paused', activity: { id: 'same' } }),
    ...overrides,
  }
  const load = makeLoader({ '@/services/learningAgent': { learningAgent: api, AgentRequestError, watchRun: async () => {} } })
  const learning = load('store/learningAgentStore/index.ts')
  learning.useLearningAgentStore.setState({ notesDraft: { courseId: 'course', revision: 'view-one',
    documents: [{ module_id: 'module', revision: 'proposal-one', markdown: markdown + '本人修改' }], dirty: true } })
  return { ...learning, calls, api, value: () => value, complete: () => { status = 'complete' } }
}
test('待审MD在关闭前保存，重复保存0额外写入', async () => {
  const f = notesStore(); assert.equal(await f.useLearningAgentStore.getState().save(), true)
  assert.equal(await f.useLearningAgentStore.getState().save(), true)
  assert.equal(f.calls.filter(row => row[0] === 'draft').length, 1)
})
test('双击确认只发布一个操作，成功后释放等待', async () => {
  const f = notesStore()
  await Promise.all([f.useLearningAgentStore.getState().submitNotes(), f.useLearningAgentStore.getState().submitNotes()])
  assert.equal(f.calls.filter(row => row[0] === 'publish').length, 1)
  assert.equal(f.useLearningAgentStore.getState().pendingNotesWrite, null)
})
test('响应丢失保留固定操作，核对已完成时不重复发布', async () => {
  const f = notesStore({ publishNotes: async (id, request) => { f.calls.push(['publish', request]); throw new Error('synthetic lost') } })
  await f.useLearningAgentStore.getState().submitNotes()
  const pending = f.useLearningAgentStore.getState().pendingNotesWrite
  assert.ok(pending.command.request_id); f.complete()
  await f.useLearningAgentStore.getState().submitNotes()
  assert.equal(f.calls.filter(row => row[0] === 'publish').length, 1)
})

test('重开待保存草稿沿原ID和原输入完成，保留之后的新输入', async () => {
  const f = notesStore(), original = { operation_id: 'recover-edit', expected_revision: 'proposal-one', markdown: markdown + '原输入' }
  f.useLearningAgentStore.setState({ notesDraft: null })
  f.useLearningAgentStore.getState().restoreNotesWrite({ ...f.value(), edit_recoveries: [{ module_id: 'module', command: original }] })
  assert.equal(f.calls.length, 0)
  assert.equal(await f.useLearningAgentStore.getState().saveNotesDraft(), true)
  assert.deepEqual(f.calls.find(row => row[0] === 'draft')[1], original)
})
test('同课发布收尾更新修订，保留当前回答；迟到结果隔离别课', async () => {
  const f = notesStore(); f.useLearningAgentStore.setState({ course: { id: 'course', revision: 2, activity: { id: 'same' } },
    answer: { text: '本人未提交回答' }, draftState: 'dirty' })
  await f.useLearningAgentStore.getState().submitNotes()
  assert.equal(f.useLearningAgentStore.getState().course.revision, 3)
  assert.equal(f.useLearningAgentStore.getState().answer.text, '本人未提交回答')
  const gate = deferred(), late = notesStore({ publishNotes: () => gate.promise })
  const saving = late.useLearningAgentStore.getState().submitNotes(); await new Promise(resolve => setImmediate(resolve))
  late.useLearningAgentStore.setState({ course: { id: 'other', revision: 8 } }); late.complete(); gate.resolve({ run_id: 'run' }); await saving
  assert.equal(late.useLearningAgentStore.getState().course.id, 'other')
})


test('疑点选择响应丢失后，重开核对原操作，不重复发送', async () => {
  let stored = null, complete = false
  const f = notesStore({
    notesOperation: async () => ({ status: complete ? 'complete' : stored ? 'pending' : 'not_found', dispatched: !!stored }),
    publishNotes: async (id, command) => { stored = command; f.calls.push(['decision', command]); throw new Error('响应丢失') },
  })
  f.useLearningAgentStore.setState({ notesDraft: null })
  assert.equal(await f.useLearningAgentStore.getState().submitNotes('course', { action: 'decide_dispute', dispute_id: 'issue', decision: 'verify' }), null)
  assert.equal(stored.kind, 'decide_note_dispute')
  const reopened = notesStore({ notesOperation: async () => ({ status: 'complete' }),
    publishNotes: async () => { throw new Error('不应再次发送') } })
  reopened.useLearningAgentStore.setState({ notesDraft: null })
  reopened.useLearningAgentStore.getState().restoreNotesWrite({ ...document(), recovery: stored })
  assert.ok(await reopened.useLearningAgentStore.getState().submitNotes())
  assert.equal(f.calls.filter(row => row[0] === 'decision').length, 1)
})

test('已受理的稍后审阅运行报错，保留原操作和错误，不返回成功', async () => {
  let accepted = false
  const f = notesStore({ notesOperation: async () => ({ status: accepted ? 'pending' : 'not_found', dispatched: accepted, run_id: accepted ? 'run' : undefined }),
    course: async () => ({ id: 'course', revision: 3, status: 'waiting', transport_status: accepted ? 'error' : 'interrupted', activity: { id: 'summary', kind: 'summary' } }),
    publishNotes: async (id, command) => { accepted = true; f.calls.push(['defer', command]); return { run_id: 'run' } } })
  f.useLearningAgentStore.setState({ notesDraft: null })
  assert.equal(await f.useLearningAgentStore.getState().submitNotes('course', { action: 'defer_notes' }), null)
  assert.equal(f.useLearningAgentStore.getState().pendingNotesWrite.command.answer.action, 'defer_notes')
  assert.ok(f.useLearningAgentStore.getState().notesError)
  assert.equal(await f.useLearningAgentStore.getState().submitNotes(), null)
  assert.equal(f.calls.filter(row => row[0] === 'defer').length, 1)
})

test('关闭等待独立阅读页命令收尾，关闭后新选择不发送', async () => {
  const gate = deferred(); let accepted = false
  const f = notesStore({ notesOperation: async () => ({ status: accepted ? 'complete' : 'not_found' }),
    publishNotes: async () => { await gate.promise; accepted = true; return {} } })
  f.useLearningAgentStore.setState({ notesDraft: null })
  const writing = f.useLearningAgentStore.getState().submitNotes('course', { action: 'decide_dispute', dispute_id: 'issue', decision: 'later' })
  await new Promise(resolve => setImmediate(resolve))
  let closed = false
  const closing = f.prepareLearningAgentClose().then(() => { closed = true }, () => {})
  await new Promise(resolve => setImmediate(resolve)); assert.equal(closed, false)
  gate.resolve(); await writing; await closing
  assert.equal(await f.useLearningAgentStore.getState().submitNotes('course', { action: 'decide_dispute', dispute_id: 'issue', decision: 'verify' }), null)
})


test('阅读页稍后审阅失败保留页面；迟到成功隔离已离开的页面', async () => {
  const value = document(); value.documents = [{ module_id: 'module', markdown, revision: 'proposal' }]
  const failed = reader({ api: { knowledgeNotes: async () => value }, state: {
    submitNotes: async () => null, notesError: '实际运行失败' } })
  await failed.view.flush(); button(failed.view, '审阅待更新的').props.onClick(); failed.view.render()
  const proposal = nodes(failed.view.tree()).find(row => row.type === 'proposal-review')
  assert.ok(proposal, JSON.stringify(nodes(failed.view.tree()).map(row => row.type)))
  proposal.props.submit({ action: 'defer_notes' })
  await failed.view.flush(); assert.equal(failed.calls.includes('return'), false)
  assert.match(text(failed.view.tree()), /实际运行失败/)
  const gate = deferred(), late = reader({ api: { knowledgeNotes: async () => value }, state: { submitNotes: () => gate.promise } })
  await late.view.flush(); button(late.view, '审阅待更新的').props.onClick(); late.view.render()
  nodes(late.view.tree()).find(row => row.type === 'proposal-review').props.submit({ action: 'defer_notes' })
  late.view.unmount(); gate.resolve(value); await new Promise(resolve => setImmediate(resolve))
  assert.equal(late.calls.includes('return'), false)
})


test('独立阅读及待审自行提供完整学习页外壳，返回仍保留保存门禁', async () => {
  const value = document(); value.documents = [{ module_id: 'module', markdown, revision: 'proposal' }]
  const f = reader({ api: { knowledgeNotes: async () => value } }); await f.view.flush()
  assert.match(f.view.tree().props.className, /\bla-shell\b/)
  const header = nodes(f.view.tree()).find(row => row.type === 'header')
  assert.match(header.props.className, /\bla-header\b/)
  assert.match(nodes(f.view.tree()).find(row => row.type === 'main').props.className, /\bla-main\b/)
  button(f.view, '审阅待更新的').props.onClick(); f.view.render()
  assert.match(f.view.tree().props.className, /\bla-shell\b/)
  assert.match(nodes(f.view.tree()).find(row => row.type === 'main').props.className, /\bla-main-review\b/)
  button(f.view, '返回课程').props.onClick(); await f.view.flush()
  assert.deepEqual(f.calls.slice(-3), ['body-draft', 'draft', 'return'])
})

function proposal(f) {
  button(f.view, '审阅待更新的').props.onClick(); f.view.render()
  return nodes(f.view.tree()).find(row => row.type === 'proposal-review')
}
function pendingDocument() {
  return { ...document(), published: [], documents: [{ module_id: 'module', markdown, revision: 'proposal' }] }
}
for (const value of [{ status: 'paused' }, { status: 'failed' }, { status: 'uncertain' }, { status: 'learning', readonly: true }]) {
  test(`独立待审核本课程${JSON.stringify(value)}，可看正文但禁止新编辑和提交`, async () => {
    const sent = [], f = reader({ api: { knowledgeNotes: async () => pendingDocument(), course: async () => ({ id: 'course', ...value }) },
      state: { course: { id: 'other', status: 'learning' }, submitNotes: async () => { sent.push('send'); return document() } } })
    await f.view.flush(); const item = proposal(f)
    assert.equal(item.props.disabled, true)
    item.props.edit({ documents: [{ module_id: 'module', markdown: '不应写入的新内容' }] })
    item.props.submit({ action: 'defer_notes' }); await f.view.flush()
    assert.deepEqual(sent, [])
    assert.match(text(f.view.tree()), /返回课程/)
    assert.ok(nodes(f.view.tree()).some(row => row.type === 'proposal-review'))
  })
}
test('课程状态未核实或身份不符时保持阅读，禁止新动作', async () => {
  for (const course of [async () => { throw Error('synthetic offline') }, async () => ({ id: 'other', status: 'learning' })]) {
    const f = reader({ api: { course, knowledgeNotes: async () => pendingDocument() } }); await f.view.flush()
    assert.equal(proposal(f).props.disabled, true)
    assert.match(text(f.view.tree()), /课程状态待核对/)
  }
})
test('加载后状态改变，发布与疑点及稍后审阅提交前重核，0写入', async () => {
  for (const action of ['confirm_notes', 'decide_dispute', 'defer_notes']) {
    let status = 'learning'; const writes = []
    const f = reader({ api: { knowledgeNotes: async () => pendingDocument(), course: async () => ({ id: 'course', status }) },
      state: { editNotesDraft: () => writes.push('draft'), submitNotes: async () => { writes.push('submit'); return document() } } })
    await f.view.flush(); const item = proposal(f); assert.equal(item.props.disabled, false)
    status = 'paused'; item.props.submit({ action, documents: [{ module_id: 'module', markdown }] }); await f.view.flush()
    assert.deepEqual(writes, []); assert.equal(proposal(f).props.disabled, true)
  }
})
test('状态读取迟到遇卸载或切课，既不提交也不将旧课状态带入新课', async () => {
  for (const change of [false, true]) {
    const gate = deferred(); let calls = 0; const writes = []
    const f = reader({ api: { knowledgeNotes: async id => ({ ...pendingDocument(), course_id: id }),
      course: async id => ++calls === 2 ? gate.promise : ({ id, status: 'learning' }) },
      state: { submitNotes: async () => writes.push('send') } })
    await f.view.flush(); proposal(f).props.submit({ action: 'defer_notes' })
    if (change) { f.view.render({ courseId: 'other', onReturn: () => writes.push('return') }); await f.view.flush() }
    else f.view.unmount()
    gate.resolve({ id: 'course', status: 'learning' }); await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(writes, [])
  }
})
test('暂停下已受理保存沿原操作收尾，返回保留本人草稿', async () => {
  const sent = [], original = { request_id: 'same-id', documents: [{ module_id: 'module', markdown }] }
  const f = reader({ api: { knowledgeNotes: async () => pendingDocument(), course: async () => ({ id: 'course', status: 'paused' }) },
    state: { pendingNotesWrite: { courseId: 'course', command: original }, submitNotes: async () => { sent.push(original); return document() } } })
  await f.view.flush(); button(f.view, '完成待保存更新').props.onClick(); await f.view.flush()
  assert.deepEqual(sent, [original])
  button(f.view, '返回课程').props.onClick(); await f.view.flush()
  assert.deepEqual(f.calls.slice(-3), ['body-draft', 'draft', 'return'])
})
test('目录提示在标题下独立成行；暂停不禁用已发布共享正文', async () => {
  const f = reader({ api: { course: async () => ({ id: 'course', status: 'paused' }) } }); await f.view.flush()
  assert.ok(nodes(f.view.tree()).some(row => row.type === 'shared-markdown'))
  const p = reader({ api: { knowledgeNotes: async () => pendingDocument() } }); await p.view.flush()
  const hint = nodes(p.view.tree()).find(row => row.type === 'small' && text(row).includes('随学习形成正文'))
  assert.match(hint.props.className, /\bblock\b/)
})
test('补整理实际组件等待同课核验，拒绝及切课迟到0提交；无回调调用方沿原行为', async () => {
  for (const mode of ['allow', 'deny', 'late', 'ordinary']) {
    const gate = deferred(), sent = [], draft = { ...pendingDocument(), tasks: [{ id: 'task', title: '任务', status: 'queued', active: false }] }
    const view = fixture('pages/LearningAgentPage/KnowledgeSummary.tsx', {
      './Content': { __esModule: true, default: 'markdown' },
      '@/store/learningAgentStore': { useLearningAgentStore: Object.assign(() => ({}), { getState: () => ({ submitNotes: async (...args) => { sent.push(args); return null } }) }) },
    }, 'NoteTaskList')
    const props = { draft, disabled: false, ...(mode === 'ordinary' ? {} : { beforeSubmit: () => gate.promise }) }
    view.render(props); await view.flush(); button(view, '补整理').props.onClick()
    if (mode !== 'ordinary') assert.deepEqual(sent, [])
    if (mode === 'late') view.render({ ...props, draft: { ...draft, course_id: 'other' } })
    gate.resolve(mode !== 'deny'); await view.flush()
    assert.equal(sent.length, ['allow', 'ordinary'].includes(mode) ? 1 : 0)
  }
})
test('Reader的任务提交回调读取当前本课程状态，审阅内外均传同一门禁', async () => {
  let status = 'learning'
  const f = reader({ api: { knowledgeNotes: async () => pendingDocument(), course: async () => ({ id: 'course', status }) } })
  await f.view.flush()
  const task = nodes(f.view.tree()).find(row => row.type === 'note-tasks')
  assert.equal(await task.props.beforeSubmit(), true)
  status = 'paused'; assert.equal(await task.props.beforeSubmit(), false)
  assert.equal(await proposal(f).props.beforeSubmit(), false)
})
test('切课后新课可提交，旧课状态检查收尾不锁住或清除新课操作', async () => {
  const gate = deferred(), sent = []; let reads = 0
  const f = reader({ api: { knowledgeNotes: async id => ({ ...pendingDocument(), course_id: id }),
    course: async id => ++reads === 2 ? gate.promise : ({ id, status: 'learning' }) },
    state: { submitNotes: async (id, value) => { sent.push([id, value.action]); return pendingDocument() } } })
  await f.view.flush(); proposal(f).props.submit({ action: 'defer_notes' })
  f.view.render({ courseId: 'other', onReturn() {} }); await f.view.flush()
  proposal(f).props.submit({ action: 'defer_notes' }); await f.view.flush()
  gate.resolve({ id: 'course', status: 'learning' }); await f.view.flush()
  assert.deepEqual(sent, [['other', 'defer_notes']])
})
test('另一课程的待保存操作不能被本课程的新提交借用', async () => {
  const sent = [], f = reader({ api: { knowledgeNotes: async () => pendingDocument() },
    state: { pendingNotesWrite: { courseId: 'other', command: { request_id: 'other-id' } },
      submitNotes: async () => sent.push('send') } })
  await f.view.flush(); proposal(f).props.submit({ action: 'confirm_notes' }); await f.view.flush()
  assert.deepEqual(sent, [])
})
