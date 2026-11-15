const { test } = require('node:test')
const assert = require('node:assert/strict')
const fixture = require('./helpers/learningTeaching.cjs')
const { button, deferred } = fixture

function setup(submitNotes) {
  const state = { submitNotes, refresh: async () => {}, notesError: '', notesDraft: null,
    notesFeedbackConflict: null,
    editNotesDraft(value) { this.notesDraft = value } }
  const view = fixture('pages/LearningAgentPage/KnowledgeSummary.tsx', {
    './Content': { default: 'markdown' },
    '@/store/learningAgentStore': { useLearningAgentStore: Object.assign(selector => selector ? selector(state) : state, { getState: () => state }) },
  }, 'NoteTaskList')
  const draft = { course_id: 'course-a', revision: 'seen-proposal',
    tasks: [{ id: 'task-a', title: '整理知识', status: 'proposed', repairable: true }] }
  view.render({ draft, disabled: false })
  return { view, draft, state }
}

test('补整理立即反馈并冻结本人问题与所见版本，收尾消息不随任务列表消失', async () => {
  const sent = [], pending = deferred()
  const { view, draft } = setup((...args) => { sent.push(args); return pending.promise })
  await view.flush()
  fixture.nodes(view.tree()).find(node => node.props?.['aria-label'] === '整理反馈').props.onChange({ target: { value: '请核对适用条件。' } })
  view.render()
  button(view, '补整理').props.onClick()
  view.render()
  assert.match(fixture.text(view.tree()), /正在整理/)
  assert.equal(sent[0][1].feedback, '请核对适用条件。')
  assert.equal(sent[0][1].proposal_revision, 'seen-proposal')
  pending.resolve({})
  await view.flush()
  view.render({ draft: { ...draft, tasks: [] }, disabled: false })
  assert.match(fixture.text(view.tree()), /整理任务已保存/)
})

test('切课后的迟到整理结果与反馈不会出现在新课程', async () => {
  const pending = deferred()
  const { view, draft } = setup(() => pending.promise)
  await view.flush()
  button(view, '补整理').props.onClick()
  view.render({ draft: { ...draft, course_id: 'course-b', tasks: [] }, disabled: false })
  pending.resolve({})
  await view.flush()
  assert.doesNotMatch(fixture.text(view.tree()), /整理任务已保存|正在整理/)
})

test('提交前核验在切课后拒绝，旧课恢复提示不进入新课程', async () => {
  const pending = deferred(), sent = []
  const { view, draft } = setup((...args) => sent.push(args))
  await view.flush()
  view.render({ draft, disabled: false, beforeSubmit: () => pending.promise })
  button(view, '补整理').props.onClick()
  view.render({ draft: { ...draft, course_id: 'course-b', tasks: [] }, disabled: false })
  pending.resolve(false)
  await view.flush()
  assert.deepEqual(sent, [])
  assert.doesNotMatch(fixture.text(view.tree()), /请返回课程恢复|正在整理/)
})

test('同课核验拒绝保留恢复提示；卸载后的迟到拒绝不派发', async () => {
  const pending = deferred(), sent = []
  const { view, draft } = setup((...args) => sent.push(args))
  await view.flush()
  view.render({ draft, disabled: false, beforeSubmit: async () => false })
  button(view, '补整理').props.onClick()
  await view.flush()
  assert.match(fixture.text(view.tree()), /请返回课程恢复/)
  view.render({ draft, disabled: false, beforeSubmit: () => pending.promise })
  button(view, '补整理').props.onClick()
  view.unmount()
  pending.resolve(false)
  await view.flush()
  assert.deepEqual(sent, [])
})

test('反馈冲突即使任务已退出列表仍显示本人恢复入口，并交所见版本', async () => {
  const calls = [], { view, draft, state } = setup(() => { throw Error('不应派发整理') })
  await view.flush()
  state.notesFeedbackConflict = { courseId: draft.course_id, operationId: 'rejected' }
  state.notesDraft = { courseId: draft.course_id, feedback: '本人输入仍在' }
  state.recoverNotesFeedback = async (...args) => { calls.push(args); return true }
  const next = { ...draft, tasks: [], feedback_draft: { operation_id: 'current-feedback', text: '已存版本' } }
  view.render({ draft: next, disabled: false })
  assert.match(fixture.text(view.tree()), /当前输入已保留/)
  assert.equal(fixture.nodes(view.tree()).find(node => node.props?.['aria-label'] === '整理反馈').props.value, '本人输入仍在')
  button(view, '按当前版本重新保存反馈').props.onClick()
  await view.flush()
  assert.deepEqual(calls, [[draft.course_id, draft.revision, 'current-feedback']])
  assert.match(fixture.text(view.tree()), /反馈已保存/)
})
