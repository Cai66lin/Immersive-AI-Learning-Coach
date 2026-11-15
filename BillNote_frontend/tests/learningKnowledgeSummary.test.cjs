const test = require('node:test'), assert = require('node:assert/strict')
const fixture = require('./helpers/learningTeaching.cjs'), { nodes, text, button } = fixture
const markdown = '# 等待\n\n## 1 等待\n\n<a id="k-wait"></a>\n### 1.1 读取等待\n读取间隔与总时长分开。\n'
const draft = () => ({ course_id: 'course', unit_id: 'unit', revision: 'draft-one', published: [], outline: [], disputes: [],
  documents: [{ module_id: 'module', note_id: 'note', revision: 'proposal-one', expected_head: null, markdown,
    structure: { title: '等待', links: [] }, base_markdown: '', base_structure: { headings: [] },
    changes: ['在1.1新增读取等待的条件'], examples: [], source_refs: ['source'], personal_errors: [], unit_ids: ['unit'] }],
  sources: [{ id: 'source', title: '原课程资料' }] })
function summaryView(options = {}) {
  let answer = options.answer || {}; const submitted = [], stored = []
  const state = { editNotesDraft: value => stored.push(value), refresh: async () => {}, rebaseNotesDraft() {} }
  const view = fixture('pages/LearningAgentPage/KnowledgeSummary.tsx', { './Content': { default: 'markdown' },
    '@/store/learningAgentStore': { useLearningAgentStore: Object.assign(() => state, { getState: () => state }) } })
  const props = () => ({ draft: options.draft || draft(), answer, disabled: false, ...options,
    edit(value) { answer = value; view.render(props()) }, submit(value) { submitted.push(value) } })
  view.render(props()); return { view, submitted, stored, answer: () => answer }
}

test('正文指向未来目录时指出行号，编辑修复后保留输入并恢复确认', () => {
  const value = draft()
  value.documents[0].markdown += '\n[后续机制](bilinote://note/future#k-future)\n'
  value.reference_targets = []
  const f = summaryView({ draft: value })
  assert.equal(button(f.view, '确认所选更新').props.disabled, true)
  assert.match(text(f.view.tree()), /引用目标尚无可用正文/)
  nodes(f.view.tree()).find(row => row.type === 'textarea').props.onChange({ target: { value: markdown + '本人保留的说明' } })
  assert.equal(button(f.view, '确认所选更新').props.disabled, false)
  assert.match(f.stored[0].documents[0].markdown, /本人保留的说明/)
})

test('同批知识依赖须选齐，独立文档可先确认，错误锚点仍被指出', () => {
  const value = draft()
  const other = { ...value.documents[0], module_id: 'other', note_id: 'other-note',
    markdown: markdown.replace('k-wait', 'k-other'), structure: { title: '相关知识', links: [] } }
  value.documents.push(other)
  value.documents[0].markdown += '\n[相关](bilinote://note/other-note#k-other)\n'
  assert.equal(button(summaryView({ draft: value }).view, '确认所选更新').props.disabled, false)
  const excluded = summaryView({ draft: value, answer: { selected_modules: ['module'] } })
  assert.equal(button(excluded.view, '确认所选更新').props.disabled, true)
  assert.match(text(excluded.view.tree()), /同时选择/)
  assert.equal(button(summaryView({ draft: value, answer: { selected_modules: ['other'] } }).view, '确认所选更新').props.disabled, false)
  value.documents[0].markdown = value.documents[0].markdown.replace('#k-other)', '#k-absent)')
  assert.match(text(summaryView({ draft: value }).view.tree()), /引用章节不存在/)
})
test('课程小结显示未完成保存的原输入，并提供原位完成入口', () => {
  const value = draft(); value.edit_recoveries = [{ module_id: 'module', command: { markdown: markdown + '本人独有输入' } }]
  const f = summaryView({ draft: value })
  assert.match(nodes(f.view.tree()).find(row => row.type === 'textarea').props.value, /本人独有输入/)
  assert.ok(button(f.view, '完成草稿保存'))
  assert.equal(button(f.view, '确认所选更新').props.disabled, true)
})

test('疑点状态与相关正文发布门禁一致，核对完成后进入正文审阅', () => {
  const value = draft()
  value.disputes = [{ id: 'issue', question: '适用条件？', basis: '待核原始正文', status: 'verification_requested' }]
  value.blocked_modules = ['module']
  const blocked = summaryView({ draft: value })
  assert.equal(button(blocked.view, '确认所选更新').props.disabled, true)
  assert.match(text(blocked.view.tree()), /正在核对官方来源/)
  assert.equal(button(blocked.view, '核对官方来源'), undefined)
  value.disputes[0].status = 'awaiting_confirmation'
  value.blocked_modules = []
  const confirmed = summaryView({ draft: value })
  assert.match(text(confirmed.view.tree()), /核对已完成/)
  assert.equal(button(confirmed.view, '确认所选更新').props.disabled, false)
})

test('完整MD与来源集中确认，不产生固定字段或伪造个人错点', () => {
  const f = summaryView(); button(f.view, '确认所选更新').props.onClick()
  assert.equal(f.submitted[0].action, 'confirm_notes')
  assert.equal(f.submitted[0].documents[0].markdown, markdown)
  assert.equal(f.submitted[0].proposal_revision, 'draft-one')
  assert.doesNotMatch(text(f.view.tree()), /曾经|简要层|详细层/)
})
test('编辑保存整篇草稿，稍后审阅保留文本和其他模块', () => {
  const f = summaryView()
  nodes(f.view.tree()).find(row => row.type === 'textarea').props.onChange({ target: { value: markdown + '本人补充' } })
  assert.equal(f.stored[0].documents[0].markdown, markdown + '本人补充')
  button(f.view, '稍后审阅').props.onClick()
  assert.equal(f.submitted[0].action, 'defer_notes')
  assert.equal(f.submitted[0].documents[0].markdown, markdown + '本人补充')
})
test('原操作尚未收尾与只读状态保持输入门禁', () => {
  const frozen = summaryView({ answer: { notes_operation_id: 'original-id' } })
  assert.ok(nodes(frozen.view.tree()).filter(row => row.type === 'textarea').every(row => row.props.disabled))
  assert.equal(button(frozen.view, '确认所选更新').props.disabled, true)
  assert.equal(button(summaryView({ readonly: true }).view, '确认所选更新'), undefined)
})
test('疑点单列给本人选择，可靠正文可独立确认', () => {
  const value = draft(); value.disputes = [{ id: 'issue', question: '版本是否适用', basis: '原文缺版本', status: 'awaiting_choice' }]
  const f = summaryView({ draft: value }); button(f.view, '核对官方来源').props.onClick()
  assert.deepEqual(f.submitted[0], { action: 'decide_dispute', dispute_id: 'issue', decision: 'verify' })
  assert.equal(button(f.view, '确认所选更新').props.disabled, false)
})
test('活动页将小结草稿交给集中确认组件，下一单元由程序活动提供', () => {
  const view = fixture('pages/LearningAgentPage/Activity.tsx', { './Content': { default: 'markdown' } })
  view.render({ activity: { id: 'a', kind: 'unit_complete', title: '旧小结', body: '旧正文的路线描述' },
    summary: draft(), answer: {}, edit() {}, submit() {}, disabled: false })
  assert.equal(view.tree().type.name, 'KnowledgeSummary')
  assert.deepEqual(view.tree().props.draft, draft())
  const answers = []
  view.render({ activity: { id: 'boundary', kind: 'unit_boundary', title: '已保存', body: '成果已保存。', next_unit_title: '实际下一单元' },
    answer: {}, edit() {}, submit: answer => answers.push(answer), disabled: false })
  assert.ok(text(view.tree()).includes('实际下一单元'))
  button(view, '进入下一单元').props.onClick()
  assert.equal(answers[0].action, 'next_unit')
})

test('换个讲法保持未完成回答，独立携带可选方向', () => {
  const answers = []
  const view = fixture('pages/LearningAgentPage/Activity.tsx', { './Content': { default: 'markdown' } })
  const props = { activity: { id: 'practice', kind: 'practice', title: '练习', body: '说明思路' },
    answer: { text: '写到一半的回答' }, edit() {}, submit: value => answers.push(value), disabled: false }
  view.render(props)
  button(view, '换个讲法').props.onClick()
  assert.equal(answers[0].text, '写到一半的回答')
  assert.equal(answers[0].action, 'help')
  assert.ok(answers[0].help_direction)
  view.render({ ...props, answer: { ...props.answer, help_direction: '请用时间轴解释' } })
  button(view, '换个讲法').props.onClick()
  assert.equal(answers[1].help_direction, '请用时间轴解释')
  button(view, '太难了').props.onClick()
  assert.equal(answers[2].action, 'difficulty')
  assert.equal(answers[2].text, '写到一半的回答')
})

test('未选择答案时可跳过本题，普通提交仍需有效选择', () => {
  const answers = []
  const view = fixture('pages/LearningAgentPage/Activity.tsx', { './Content': { default: 'markdown' } })
  view.render({ activity: { id: 'choice', kind: 'choice', title: '辨识', body: '选择一项',
    options: [{ id: 'stable-b', label: 'A. 第二项内容' }, { id: 'stable-a', label: 'B. 第一项内容' }] },
    answer: {}, edit() {}, submit: value => answers.push(value), disabled: false })
  assert.equal(button(view, '提交，听听教练的反馈').props.disabled, true)
  button(view, '跳过本题').props.onClick()
  assert.equal(answers[0].action, 'skip')
  assert.equal(answers[0].selected, undefined)
})

test('讲解页提供可选文字入口，反馈中的选择编号来自程序结果', () => {
  const view = fixture('pages/LearningAgentPage/Activity.tsx', { './Content': { default: 'markdown' } })
  view.render({ activity: { id: 'lesson', kind: 'lesson', title: '讲解', body: '可补充你的想法' },
    answer: {}, edit() {}, submit() {}, disabled: false })
  assert.ok(text(view.tree()).includes('补充回答或提问'))
  assert.ok(nodes(view.tree()).some(row => row.type === 'textarea'))
  view.render({ activity: { id: 'feedback', kind: 'feedback', title: '反馈', body: '按内容说明原因',
    selection_feedback: { selected: 'C. 读取间隔', correct: 'C. 读取间隔', is_correct: true } },
    answer: {}, edit() {}, submit() {}, disabled: false })
  assert.ok(text(view.tree()).includes('C. 读取间隔'))
  assert.ok(text(view.tree()).includes('判断正确'))
})
