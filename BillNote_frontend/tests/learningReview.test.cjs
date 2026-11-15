const test = require('node:test'), assert = require('node:assert/strict')
const fixture = require('./helpers/learningTeaching.cjs'), { button, text } = fixture

test('已更正或撤回记忆的旧复习卡保留历史并停用开始按钮', async () => {
  const course = { id: 'course', revision: 2, status: 'waiting', learning_tools: { enabled: true },
    review_suggestions: [{ id: 'old', title: '旧知识记录', status: 'withdrawn', due_at: '2020-01-01', due: false }] }
  const view = fixture('pages/LearningAgentPage/Reviews.tsx', { './Content': 'content',
    '@/store/learningAgentStore': { useLearningAgentStore: () => ({ course, busy: false, action: () => { throw new Error('撤回项不得开始') } }) },
    '@/services/learningAgent': { learningAgent: { history: async () => ({ items: [{ id: 'old', body: '历史正文', due_at: '2020-01-01' }], next_offset: null }) } } })
  view.render(); await view.flush()
  assert.match(text(view.tree()), /对应记忆已更新/)
  assert.equal(button(view, '开始复习').props.disabled, true)
  view.render({ suggestedOnly: true }); await view.flush()
  assert.equal(view.tree(), null)
})

test('未完成课程的自然停点按到期与相关情境建议，点击后才开始复习', async () => {
  const calls = []
  const course = { id: 'current', revision: 1, status: 'waiting', learning_tools: { enabled: true },
    review_suggestions: [{ id: 'due', title: '间隔到期', due_at: '2020-01-01', due: true, memory_ids: ['one'] },
      { id: 'later', title: '尚未到期', due_at: '2099-01-01', due: false, memory_ids: ['two'] }],
    related_memories: [{ id: 'one', title: '重复到期项' }, { id: 'three', title: '当前问题相关', emphasized: true }] }
  const view = fixture('pages/LearningAgentPage/Reviews.tsx', { './Content': 'content',
    '@/store/learningAgentStore': { useLearningAgentStore: () => ({ course, busy: false,
      action: (...args) => calls.push(args) }) },
    '@/services/learningAgent': { learningAgent: { history: async () => { throw new Error('建议不应读取历史正文') } } } })
  view.render({ suggestedOnly: true }); await view.flush()
  assert.match(text(view.tree()), /间隔到期/)
  assert.match(text(view.tree()), /当前问题相关/)
  assert.doesNotMatch(text(view.tree()), /尚未到期|重复到期项/)
  assert.deepEqual(calls, [])
  button(view, '开始复习').props.onClick()
  button(view, '回顾相关知识').props.onClick()
  assert.deepEqual(calls, [['start_review', { review_id: 'due' }], ['start_review', { memory_id: 'three' }]])
})

test('稍后复习保留未提交正文，求助反馈返回问题而非完成提示', async () => {
  const calls = []
  const view = fixture('pages/LearningAgentPage/Activity.tsx', { './Content': 'content' })
  view.render({ activity: { id: 'a', kind: 'practice', title: '复习', body: '应用题' },
    answer: { text: '尚未提交的思路' }, submit: value => calls.push(value), edit: () => {}, disabled: false, reviewRound: true, reviewStage: 'practice' })
  button(view, '稍后复习').props.onClick()
  assert.deepEqual(calls, [{ text: '尚未提交的思路', action: 'defer' }])
  view.render({ activity: { id: 'feedback', kind: 'feedback', title: '提示', body: '思考步骤' },
    answer: {}, submit: value => calls.push(value), edit: () => {}, disabled: false, reviewRound: true, reviewStage: 'help' })
  assert.equal(button(view, '完成本次复习'), undefined)
  button(view, '回到复习题').props.onClick()
  assert.equal(calls[1].action, 'continue')
})
test('新课程进入真实复习回合，旧课程保留原完成动作', async () => {
  for (const enabled of [true, false]) {
    const calls = [], course = { id: 'synthetic', revision: 1, status: 'complete', learning_tools: { enabled } }
    const view = fixture('pages/LearningAgentPage/Reviews.tsx', {
      './Content': () => null,
      '@/store/learningAgentStore': { useLearningAgentStore: () => ({ course, action: (...args) => calls.push(args), busy: false }) },
      '@/services/learningAgent': { learningAgent: { history: async () => ({ items: [{ id: 'r', body: '合成方法卡', due_at: '2026-10-30T00:00:00Z', status: 'due_later' }], next_offset: null }) } },
    })
    view.render(); await view.flush()
    button(view, enabled ? '开始复习' : '我已结合').props.onClick()
    assert.deepEqual(calls, [[enabled ? 'start_review' : 'review_complete', { review_id: 'r' }]])
  }
})
