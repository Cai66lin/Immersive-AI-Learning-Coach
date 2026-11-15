const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')

const summaryMarkdown = '# 合成知识\n\n<a id="k-one"></a>\n### 1.1 等待\n本人确认的正文。\n'
function publishedSummary() {
  return { course_id: 'synthetic', revision: 'published-view', documents: [], edit_recoveries: [], recovery: null,
    outline: [{ module_id: 'module', note_id: 'note' }],
    published: [{ module_id: 'module', note_id: 'note', revision_id: 'head', course_id: 'synthetic', confirmed: true, markdown: summaryMarkdown }] }
}
test('已完成的原发布意图只读收尾后放行保存，不重新派发', async () => {
  const reads = [], sent = [], view = publishedSummary()
  const f = fixture({ notesOperation: async (id, operation) => { reads.push([id, operation]); return { status: 'complete' } },
    knowledgeNotes: async () => view, publishNotes: async value => sent.push(value) })
  f.store.setState({ course: f.course, pendingNotesWrite: { courseId: 'synthetic', command: { kind: 'review_notes', request_id: 'original-publication',
    documents: [{ module_id: 'module', markdown: summaryMarkdown }] } } })
  assert.equal(await f.store.getState().save(), true)
  assert.deepEqual(reads, [['synthetic', 'original-publication']])
  assert.equal(f.store.getState().pendingNotesWrite, null)
  assert.deepEqual(sent, [])
})
test('未完成或查询失败的原发布意图保留，保存门禁不自动重发', async () => {
  for (const status of ['not_found', 'pending', 'failure']) {
    const reads = [], sent = []
    const f = fixture({ notesOperation: async (_id, operation) => { reads.push(operation); if (status === 'failure') throw Error('synthetic'); return { status, dispatched: true } },
      publishNotes: async value => sent.push(value) })
    const write = { courseId: 'synthetic', command: { request_id: 'same-operation' } }
    f.store.setState({ course: f.course, pendingNotesWrite: write })
    assert.equal(await f.store.getState().save(), false)
    assert.equal(f.store.getState().pendingNotesWrite, write)
    assert.deepEqual(reads, ['same-operation']); assert.deepEqual(sent, [])
    assert.ok(f.store.getState().notesError)
  }
})
test('发布期间恢复的草稿在正式正文已一致时结束旧保存门禁', async () => {
  const sent = [], f = fixture({ knowledgeNotes: async () => publishedSummary(), saveKnowledgeDraft: async value => sent.push(value) })
  f.store.setState({ course: f.course })
  f.store.getState().restoreNotesWrite({ course_id: 'synthetic', revision: 'old-view', documents: [], edit_recoveries: [
    { module_id: 'module', command: { operation_id: 'old-edit', expected_revision: 'old-proposal', markdown: summaryMarkdown } },
  ] })
  assert.equal(await f.store.getState().save(), true)
  assert.ok(!f.store.getState().notesDraft?.dirty)
  assert.deepEqual(sent, [])
})

test('完成状态仍须核原正文和笔记身份，核对期间更换的原操作不被清除', async () => {
  for (const mode of ['body', 'note', 'recovery', 'busy', 'operation']) {
    const view = publishedSummary()
    if (mode === 'body') view.published[0].markdown += '另一版'
    if (mode === 'note') view.published[0].note_id = 'another'
    if (mode === 'recovery') view.recovery = { request_id: 'still-pending' }
    let replacement
    const f = fixture({ notesOperation: async () => {
      if (mode === 'operation') { replacement = { courseId: 'synthetic', command: { request_id: 'new-original' } }; f.store.setState({ pendingNotesWrite: replacement }) }
      return { status: 'complete' }
    }, knowledgeNotes: async () => view })
    if (mode === 'busy') f.course.transport_status = 'busy'
    const write = { courseId: 'synthetic', command: { kind: 'review_notes', request_id: 'original', documents: [{ module_id: 'module', markdown: summaryMarkdown }] } }
    f.store.setState({ course: f.course, pendingNotesWrite: write })
    assert.equal(await f.store.getState().save(), false)
    assert.equal(f.store.getState().pendingNotesWrite, replacement || write)
  }
})
test('正式正文不同或未确认时，保留本人后续输入与待保存状态', async () => {
  for (const changed of ['body', 'confirmation', 'course']) {
    const view = publishedSummary(), sent = []
    if (changed === 'body') view.published[0].markdown += '另一版'
    if (changed === 'confirmation') view.published[0].confirmed = false
    if (changed === 'course') view.course_id = 'other'
    const f = fixture({ knowledgeNotes: async () => view, saveKnowledgeDraft: async value => sent.push(value) })
    const draft = { courseId: 'synthetic', revision: 'view', documents: [{ module_id: 'module', revision: 'proposal', markdown: summaryMarkdown }], dirty: true }
    f.store.setState({ course: f.course, notesDraft: draft })
    assert.equal(await f.store.getState().save(), false)
    assert.equal(f.store.getState().notesDraft.documents[0].markdown, summaryMarkdown)
    assert.equal(f.store.getState().notesDraft.dirty, true); assert.deepEqual(sent, [])
  }
})
test('草稿请求迟到于正式发布，已存原文收尾，之后的新输入保持', async () => {
  for (const newer of [false, true]) {
    let resolve, published = false
    const gate = new Promise(done => { resolve = done }), sent = []
    const proposed = { course_id: 'synthetic', revision: 'view', published: [], documents: [{ module_id: 'module', revision: 'proposal', markdown: '旧稿' }] }
    const f = fixture({ knowledgeNotes: async () => published ? publishedSummary() : proposed,
      saveKnowledgeDraft: async (_id, _module, command) => { sent.push(command); return gate } })
    f.store.setState({ course: f.course, notesDraft: { courseId: 'synthetic', revision: 'view', dirty: true,
      documents: [{ module_id: 'module', revision: 'proposal', markdown: summaryMarkdown }] } })
    const saving = f.store.getState().save()
    while (!sent.length) await new Promise(done => setImmediate(done))
    if (newer) f.store.setState({ notesDraft: { ...f.store.getState().notesDraft, documents: [{ module_id: 'module', revision: 'proposal', markdown: summaryMarkdown + '本人新输入' }] } })
    published = true; resolve({ saved: true, revision: 'saved-proposal' })
    assert.equal(await saving, !newer)
    assert.equal(sent.length, 1)
    if (newer) assert.equal(f.store.getState().notesDraft.documents[0].markdown, summaryMarkdown + '本人新输入')
  }
})

test('保存A期间继续输入B，下一保存采用A成功后的修订且保留B', async () => {
  let finish
  const gate = new Promise(resolve => { finish = resolve }), sent = []
  let current = { course_id: 'synthetic', revision: 'view', published: [],
    documents: [{ module_id: 'module', revision: 'R0', markdown: '初稿' }] }
  const f = fixture({ knowledgeNotes: async () => current, saveKnowledgeDraft: async (_id, _module, command) => {
    sent.push(command)
    if (sent.length === 1) await gate
    if (command.expected_revision !== current.documents[0].revision) throw Error('stale_summary')
    const revision = sent.length === 1 ? 'R1' : 'R2'
    current = { ...current, documents: [{ module_id: 'module', revision, markdown: command.markdown }] }
    return { saved: true, revision }
  } })
  f.store.setState({ course: f.course, notesDraft: { courseId: 'synthetic', revision: 'view', dirty: true,
    documents: [{ module_id: 'module', revision: 'R0', markdown: 'A' }] } })
  const saving = f.store.getState().save()
  while (!sent.length) await new Promise(resolve => setImmediate(resolve))
  f.store.setState({ notesDraft: { ...f.store.getState().notesDraft,
    documents: [{ module_id: 'module', revision: 'R0', markdown: 'B' }] } })
  finish()
  assert.equal(await saving, true)
  assert.deepEqual(sent.map(row => [row.expected_revision, row.markdown]), [['R0', 'A'], ['R1', 'B']])
  assert.equal(f.store.getState().notesDraft.documents[0].markdown, 'B')
  assert.equal(f.store.getState().notesDraft.dirty, false)
})

test('保存失败或已换草稿基线及操作时，保留B与本人当前保存身份', async () => {
  for (const mode of ['failed', 'baseline', 'operation']) {
    let finish
    const gate = new Promise(resolve => { finish = resolve }), sent = []
    const view = { course_id: 'synthetic', revision: 'view', published: [], documents: [{ module_id: 'module', revision: 'R0', markdown: '初稿' }] }
    const f = fixture({ knowledgeNotes: async () => view, saveKnowledgeDraft: async (_id, _module, command) => {
      sent.push(command)
      if (sent.length === 1) { await gate; if (mode === 'failed') throw Error('合成保存失败'); return { saved: true, revision: 'R1' } }
      throw Error('新基线待核对')
    } })
    f.store.setState({ course: f.course, notesDraft: { courseId: 'synthetic', revision: 'view', dirty: true,
      documents: [{ module_id: 'module', revision: 'R0', markdown: 'A' }] } })
    const saving = f.store.getState().save()
    while (!sent.length) await new Promise(resolve => setImmediate(resolve))
    f.store.setState({ notesDraft: { ...f.store.getState().notesDraft,
      documents: [{ module_id: 'module', revision: mode === 'failed' ? 'R0' : 'R9', markdown: 'B' }] } })
    if (mode === 'operation') f.store.getState().restoreNotesWrite({ ...view, edit_recoveries: [{ module_id: 'module',
      command: { operation_id: 'new-original', expected_revision: 'R9', markdown: 'B' } }] })
    finish()
    assert.equal(await saving, false)
    assert.equal(f.store.getState().notesDraft.documents[0].markdown, 'B')
    assert.equal(f.store.getState().notesDraft.dirty, true)
    if (mode !== 'failed') assert.equal(f.store.getState().notesDraft.documents[0].revision, 'R9')
    if (mode === 'operation') {
      assert.equal(sent.length, 1)
      assert.equal(await f.store.getState().save(), false)
      assert.equal(sent[1].operation_id, 'new-original')
    }
  }
})

function fixture(overrides = {}) {
  const calls = []
  const course = { id: 'synthetic', revision: 3, status: 'waiting', phase: 'guide', activity: { id: 'activity', kind: 'choice' }, units: [], events: [] }
  const api = {
    health: async () => ({ service: 'bilinote-learning-agent', protocol: 4 }), settings: async () => ({}), catalogue: async () => ({ items: [] }), courses: async () => ({ items: [] }),
    course: async () => course, draft: async () => ({ answer: {} }), saveDraft: async value => { calls.push(['save', value]); return { saved: true } },
    create: async value => { calls.push(['create', value]); return { course_id: value.course_id } },
    action: async (id, value) => { calls.push(['action', value]); return { course_id: id } }, ...overrides,
  }
  class ErrorType extends Error { constructor(category) { super(category); this.category = category } }
  const load = makeLoader({ '@/services/learningAgent': { learningAgent: api, AgentRequestError: ErrorType, watchRun: async () => {} } })
  return { store: load('store/learningAgentStore/index.ts').useLearningAgentStore, calls, course, ErrorType }
}

test('反馈明确冲突后保留新输入，停止旧命令并由本人按所见版本恢复', async () => {
  const sent = []
  let current = { course_id: 'synthetic', revision: 'seen', documents: [], published: [], feedback_draft: null }
  const f = fixture({ knowledgeNotes: async () => current, saveKnowledgeFeedback: async (_id, command) => {
    sent.push(command)
    if (sent.length === 1) {
      current = { ...current, revision: 'new-view', feedback_draft: { operation_id: 'other', text: '另一份已存反馈', status: 'draft' } }
      f.store.setState({ notesDraft: { ...f.store.getState().notesDraft, feedback: '本人后输入B' } })
      throw new f.ErrorType('stale_summary')
    }
    current = { ...current, feedback_draft: { ...command, status: 'draft' } }
    return { saved: true, operation_id: command.operation_id }
  } })
  f.store.setState({ course: f.course, notesDraft: { courseId: 'synthetic', revision: 'seen', documents: [], feedback: 'A', dirty: true } })
  assert.equal(await f.store.getState().saveNotesDraft(), false)
  assert.equal(await f.store.getState().saveNotesDraft(), false)
  assert.equal(sent.length, 1)
  assert.equal(f.store.getState().notesFeedbackConflict.courseId, 'synthetic')
  assert.equal(f.store.getState().notesDraft.feedback, '本人后输入B')
  assert.equal(await f.store.getState().recoverNotesFeedback('synthetic', 'seen', null), false)
  assert.equal(sent.length, 1)
  assert.equal(await f.store.getState().recoverNotesFeedback('synthetic', 'new-view', 'other'), true)
  assert.notEqual(sent[0].operation_id, sent[1].operation_id)
  assert.equal(sent[1].previous_operation, 'other')
  assert.equal(sent[1].proposal_revision, 'new-view')
  assert.equal(current.feedback_draft.text, '本人后输入B')
  assert.equal(f.store.getState().notesDraft.dirty, false)
})

test('反馈冲突恢复读取失败或期间切课，不换ID或覆盖当前草稿', async () => {
  for (const mode of ['read-failure', 'course-changed', 'feedback-changed', 'pending']) {
    const sent = []
    let recovering = false
    const f = fixture({ knowledgeNotes: async () => {
      if (recovering && mode === 'read-failure') throw Error('读取失败')
      if (recovering && mode === 'course-changed') f.store.setState({ notesDraft: { courseId: 'other', revision: 'other', documents: [], feedback: '新课输入', dirty: true } })
      return { course_id: 'synthetic', revision: 'seen', documents: [], published: [],
        feedback_draft: recovering && mode === 'feedback-changed' ? { operation_id: 'new-other', text: '新反馈' } : null,
        feedback_recovery: recovering && mode === 'pending' ? { operation_id: 'pending' } : null }
    }, saveKnowledgeFeedback: async (_id, command) => { sent.push(command); throw new f.ErrorType('stale_summary') } })
    f.store.setState({ course: f.course, notesDraft: { courseId: 'synthetic', revision: 'seen', documents: [], feedback: '原输入', dirty: true } })
    assert.equal(await f.store.getState().saveNotesDraft(), false)
    const conflict = f.store.getState().notesFeedbackConflict
    recovering = true
    assert.equal(await f.store.getState().recoverNotesFeedback('synthetic', 'seen', null), false)
    assert.equal(sent.length, 1)
    assert.equal(f.store.getState().notesFeedbackConflict, conflict)
    assert.equal(f.store.getState().notesDraft.feedback, mode === 'course-changed' ? '新课输入' : '原输入')
  }
})

test('冲突期间刷新得到其他待收尾反馈，不替换本人已拒绝命令的恢复身份', async () => {
  let accepted = false, saved = null
  const sent = [], view = () => ({ course_id: 'synthetic', revision: 'seen', documents: [], published: [], feedback_draft: saved })
  const f = fixture({ knowledgeNotes: async () => view(), saveKnowledgeFeedback: async (_id, command) => {
    sent.push(command)
    if (!accepted) throw new f.ErrorType('stale_summary')
    saved = { ...command, status: 'draft' }
    return { saved: true, operation_id: command.operation_id }
  } })
  f.store.setState({ course: f.course, notesDraft: { courseId: 'synthetic', revision: 'seen', documents: [], feedback: '本人输入', dirty: true } })
  assert.equal(await f.store.getState().saveNotesDraft(), false)
  f.store.getState().restoreNotesWrite({ ...view(), feedback_recovery: {
    operation_id: 'other-pending', proposal_revision: 'seen', previous_operation: null, text: '其他待核输入' } })
  assert.equal(f.store.getState().notesDraft.feedback, '本人输入')
  accepted = true
  assert.equal(await f.store.getState().recoverNotesFeedback('synthetic', 'seen', null), true)
  assert.equal(sent.length, 2)
  assert.equal(sent[1].text, '本人输入')
})

test('补整理保持本人看到的提案版本，版本改变时停止发送', async () => {
  const { store, calls, course } = fixture({ knowledgeNotes: async () => ({ revision: 'newer-view', documents: [] }) })
  store.setState({ course })
  await store.getState().submitNotes(course.id, { action: 'organize_notes', task_id: 'task', proposal_revision: 'original-view' })
  assert.equal(calls.length, 0)
  assert.ok(store.getState().notesError)
  assert.equal(store.getState().pendingNotesWrite, null)
})

test('补整理发送并收尾原提案版本，沿原ID保存决定', async () => {
  let complete = false
  const sent = []
  const { store, course } = fixture({
    knowledgeNotes: async () => ({ revision: 'seen-view', documents: [] }),
    notesOperation: async () => ({ status: complete ? 'complete' : 'pending', dispatched: false }),
    publishNotes: async (_id, command) => { sent.push(command); complete = true; return { saved: true } },
  })
  store.setState({ course })
  await store.getState().submitNotes(course.id, { action: 'organize_notes', task_id: 'task', proposal_revision: 'seen-view', feedback: '请核对前提。' })
  assert.equal(sent.length, 1)
  assert.equal(sent[0].proposal_revision, 'seen-view')
  assert.equal(sent[0].kind, 'organize_notes')
  assert.equal(sent[0].feedback, '请核对前提。')
  assert.ok(sent[0].request_id)
  assert.equal(store.getState().pendingNotesWrite, null)
})

test('整理反馈保存失败保持原ID和本人新输入，重试后依次保存', async () => {
  const sent = []
  let feedback = null, fail = true, store
  const f = fixture({
    knowledgeNotes: async () => ({ course_id: 'synthetic', revision: 'seen', documents: [], published: [], feedback_draft: feedback }),
    saveKnowledgeFeedback: async (_id, command) => {
      sent.push(command)
      if (fail) {
        store.setState({ notesDraft: { ...store.getState().notesDraft, feedback: '后输入B' } })
        throw Error('合成保存失败')
      }
      feedback = { ...command, status: 'draft' }
      return { saved: true, operation_id: command.operation_id }
    },
  })
  store = f.store
  store.setState({ course: f.course, notesDraft: { courseId: 'synthetic', revision: 'seen', documents: [], feedback: '先输入A', dirty: true } })
  assert.equal(await store.getState().saveNotesDraft(), false)
  assert.equal(store.getState().notesDraft.feedback, '后输入B')
  fail = false
  assert.equal(await store.getState().saveNotesDraft(), true)
  assert.equal(sent[0].operation_id, sent[1].operation_id)
  assert.notEqual(sent[1].operation_id, sent[2].operation_id)
  assert.equal(feedback.text, '后输入B')
  assert.equal(store.getState().notesDraft.dirty, false)
})

test('正文继续编辑时保留同课待保存的整理反馈', t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const { store } = fixture()
  store.setState({ notesDraft: { courseId: 'synthetic', revision: 'seen', documents: [], feedback: '本人具体问题', dirty: true } })
  store.getState().editNotesDraft({ courseId: 'synthetic', revision: 'seen', documents: [
    { module_id: 'one', revision: 'one-v1', markdown: '# 本人修改正文' }], dirty: true })
  assert.equal(store.getState().notesDraft.feedback, '本人具体问题')
  store.getState().editNotesDraft({ courseId: 'other', revision: 'other-seen', documents: [], dirty: true })
  assert.equal(store.getState().notesDraft.feedback, undefined)
})

test('课程打开恢复原知识草稿意图，并显示原输入而不自动发送', async () => {
  const { store, calls, course } = fixture()
  const command = { operation_id: 'saved-edit', expected_revision: 'proposal', markdown: '# 本人原输入' }
  course.knowledge_summary = { course_id: course.id, revision: 'notes-view', documents: [], edit_recoveries: [{ module_id: 'module', command }] }
  await store.getState().open(course.id)
  assert.equal(store.getState().notesDraft.documents[0].markdown, command.markdown)
  assert.equal(store.getState().notesDraft.dirty, true)
  assert.equal(calls.length, 0)
})

test('本人重试已提交的整理决定只补存原ID，清除等待后保留课程失败状态', async () => {
  let complete = false
  const command = { kind: 'organize_notes', task_id: 'task', request_id: 'original-operation', expected_revision: 3 }
  const sent = []
  const { store, course } = fixture({
    notesOperation: async () => complete ? { status: 'complete' } : { status: 'pending', reason: 'summary_save_pending', dispatched: false },
    publishNotes: async (_id, value) => { sent.push(value); complete = true; return { saved: true } },
    knowledgeNotes: async () => ({ course_id: 'synthetic', documents: [] }),
  })
  Object.assign(course, { status: 'failed', transport_status: 'error', failure: 'save_failed' })
  store.setState({ course, pendingNotesWrite: { courseId: course.id, command, runId: 'already-failed-run' } })
  assert.equal(sent.length, 0)
  await store.getState().submitNotes(course.id)
  assert.deepEqual(sent, [command])
  assert.equal(store.getState().pendingNotesWrite, null)
  assert.equal(store.getState().course.failure, 'save_failed')
})

test('旧模型失效的安全停点允许应用方案且不发送普通继续', async () => {
  const { store, calls, course } = fixture()
  Object.assign(course, { readonly: true, readonly_reason: 'model_changed', model_switch_available: true })
  store.setState({ course, draftState: 'saved' })
  await store.getState().action('continue')
  assert.equal(calls.length, 0)
  await store.getState().applyModelPlan('synthetic-new')
  assert.equal(calls.filter(row => row[0] === 'action').length, 1)
  assert.equal(calls.find(row => row[0] === 'action')[1].kind, 'apply_model_plan')
  for (const changes of [{ model_switch_available: false }, { readonly_reason: 'source_changed' }]) {
    store.setState({ course: { ...course, ...changes }, busy: false })
    await store.getState().applyModelPlan('synthetic-new')
    assert.equal(calls.filter(row => row[0] === 'action').length, 1)
  }
})

test('旧模型仅在已核完整结果时允许continue补存，普通只读与作答保持阻止', async () => {
  for (const change of [{}, { saved_result_available: false }, { readonly_reason: 'source_changed' }]) {
    const { store, calls, course } = fixture()
    store.setState({ course: { ...course, status: 'paused', readonly: true,
      readonly_reason: 'model_changed', saved_result_available: true, ...change } })
    await store.getState().action('answer')
    assert.equal(calls.length, 0)
    await store.getState().action('continue')
    assert.equal(calls.length, Object.keys(change).length ? 0 : 1)
    if (calls.length) {
      assert.equal(calls[0][1].kind, 'continue')
      assert.equal(calls[0][1].confirm_possible_charge, undefined)
    }
  }
})

test('双击创建只能提交一次，不因等待草稿的微任务间隙重复调用', async () => {
  const { store, calls } = fixture()
  await Promise.all([store.getState().createCourse(['synthetic'], true), store.getState().createCourse(['synthetic'], true)])
  assert.equal(calls.filter(item => item[0] === 'create').length, 1)
})

test('创建课程随原确认冻结当前启用的额度修订，关闭额度时保留旧入口', async () => {
  for (const enabled of [true, false]) {
    const { store, calls } = fixture()
    store.setState({ settings: { learning_tools: { enabled, configuration_revision: 'synthetic-budget' } } })
    await store.getState().createCourse(['synthetic'], false)
    assert.equal(calls.length, 0)
    await store.getState().createCourse(['synthetic'], true)
    const request = calls.find(row => row[0] === 'create')[1]
    assert.equal(request.consent_catalogue, true)
    assert.deepEqual(request.learning_tools, enabled
      ? { confirmed: true, configuration_revision: 'synthetic-budget' } : undefined)
  }
})
test('同一回答并发点击只发一个动作，失败不自动重发', async () => {
  const { store, calls, course } = fixture()
  store.setState({ course })
  await Promise.all([store.getState().action('answer'), store.getState().action('answer')])
  assert.equal(calls.filter(item => item[0] === 'action').length, 1)
})
test('保存失败阻止作答推进，保留当前文字', async () => {
  const { store, calls, course } = fixture({ saveDraft: async () => { throw new Error('synthetic-only') } })
  store.setState({ course })
  store.getState().edit({ text: '未保存的合成回答' })
  await store.getState().action('answer')
  assert.equal(calls.filter(item => item[0] === 'action').length, 0)
  assert.equal(store.getState().draftState, 'failed')
  assert.equal(store.getState().answer.text, '未保存的合成回答')
})
test('未明确确认目录发送时不创建；刷新只读取不推进', async () => {
  const { store, calls } = fixture()
  await store.getState().createCourse(['synthetic'], false)
  await store.getState().refresh()
  assert.equal(calls.length, 0)
})

test('模型设置读取失败不吞掉健康、资料和课程列表，保留失败分类', async () => {
  const { store } = fixture({ settings: async () => { throw new Error('合成配置缺项') },
    courses: async () => ({ items: [{ id: 'synthetic-course' }] }) })
  await store.getState().boot()
  assert.equal(store.getState().health.protocol, 4)
  assert.equal(store.getState().courses[0].id, 'synthetic-course')
  assert.equal(store.getState().errorReadOnly, true)
})
