const { test } = require('node:test')
const assert = require('node:assert/strict')
const fixture = require('./helpers/learningTeaching.cjs')
const { button, deferred } = fixture

function setup(task, submitNotes) {
  const state = { submitNotes, refresh: async () => {}, notesError: '' }
  const view = fixture('pages/LearningAgentPage/KnowledgeSummary.tsx', {
    './Content': { default: 'markdown' },
    '@/store/learningAgentStore': { useLearningAgentStore: Object.assign(() => state, { getState: () => state }) },
  }, 'NoteTaskList')
  view.render({ draft: { course_id: 'course-a', tasks: [task] }, disabled: false })
  return view
}

test('未就绪的活动整理任务仍可保存后先学习，按原课程提交', async () => {
  const sent = []
  const view = setup({ id: 'task-a', title: '整理知识', status: 'queued', active: true }, async (...args) => { sent.push(args); return {} })
  await button(view, '先继续学习').props.onClick()
  assert.deepEqual(sent, [['course-a', { action: 'defer_note_task', task_id: 'task-a' }]])
})

test('待整理只在本人点击时调用，连续点击保留同一操作', async () => {
  const pending = deferred(), sent = []
  const view = setup({ id: 'task-a', title: '整理知识', status: 'deferred', active: false }, (...args) => { sent.push(args); return pending.promise })
  assert.equal(sent.length, 0)
  button(view, '补整理').props.onClick()
  view.render()
  assert.equal(button(view, '补整理').props.disabled, true)
  pending.resolve({})
  await view.flush()
  assert.equal(sent.length, 1)
  assert.equal(sent[0][1].action, 'organize_notes')
})

test('引用待修的已起草任务可以按本人看到的提案版本补整理', async () => {
  const sent = []
  const view = setup({ id: 'task-a', title: '整理知识', status: 'proposed', repairable: true },
    async (...args) => { sent.push(args); return {} })
  view.render({ draft: { course_id: 'course-a', revision: 'original-proposal',
    tasks: [{ id: 'task-a', title: '整理知识', status: 'proposed', repairable: true }] }, disabled: false })
  assert.ok(button(view, '补整理'))
  await button(view, '补整理').props.onClick()
  assert.equal(sent[0][1].proposal_revision, 'original-proposal')
})

test('离开阅读页后迟到结果不触发刷新课程', async () => {
  const pending = deferred()
  let reloaded = 0
  const view = setup({ id: 'task-a', title: '整理知识', status: 'deferred' }, () => pending.promise)
  view.render({ draft: { course_id: 'course-a', tasks: [{ id: 'task-a', title: '整理知识', status: 'deferred' }] }, disabled: false, reload: async () => { reloaded++ } })
  await view.flush()
  button(view, '补整理').props.onClick()
  view.unmount()
  pending.resolve({})
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(reloaded, 0)
})

test('本人继续编辑后，迟到的结构预览保持本次输入', async () => {
  const pending = deferred()
  const draft = { markdown: '# 原文', baseHead: 'head-one', dirty: true, saving: false }
  const editing = { snapshot: () => draft, subscribe: () => () => {}, open: async () => {}, saveDraft: async () => {},
    change(_id, value) { draft.markdown = value } }
  const view = fixture('pages/HomePage/components/MarkdownEditor.tsx', {
    '@/store/noteRepository/editing': { noteEditing: editing },
    '@/store/noteRepository': { useNoteRepository: { getState: () => ({}) } },
    '@/services/noteRepository': { noteRepository: { knowledgePreview: () => pending.promise }, RepositoryRequestError: class extends Error {} },
  })
  view.render({ noteId: 'knowledge-a', head: 'head-one', markdown: '# 原文', knowledge: true, onSaved() {}, onClose() {} })
  const waiting = button(view, '核对编号与目录').props.onClick()
  draft.markdown = '# 本人新输入'
  pending.resolve({ markdown: '# 已编排内容' })
  await waiting
  assert.equal(draft.markdown, '# 本人新输入')
})
