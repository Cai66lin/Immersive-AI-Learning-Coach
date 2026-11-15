const test = require('node:test')
const assert = require('node:assert/strict')
const fixture = require('./helpers/modelManagement.cjs')
const { nodes, text } = fixture
const course = { phase: 'await_framework', framework: { revision: 3, source_count: 2, covered_concepts: 4,
  coverage_note: '覆盖不保证语义绝无遗漏', units: [{ number: 1, title: '输入与输出', objective: '先会用',
    source_ids: ['a'], prerequisite_units: [], teaching_supplements: ['必要基础'] }] } }

test('确认框架只显式发送确认动作，不在渲染中开始授课', () => {
  const calls = [], f = fixture('pages/LearningAgentPage/CourseFramework.tsx')
  const props = { course, answer: {}, edit() {}, action: async (...args) => calls.push(args), disabled: false }
  let tree = f.render(props)
  assert.equal(calls.length, 0)
  assert.match(text(tree), /必要基础/)
  nodes(tree).find(node => node.type === 'button' && text(node).includes('确认框架')).props.onClick()
  assert.deepEqual(calls, [['confirm_framework', { framework_revision: 3 }]])
})
test('调整复用同一课程框架版本，输入保留在既有草稿通道', () => {
  const calls = [], edits = [], f = fixture('pages/LearningAgentPage/CourseFramework.tsx')
  const tree = f.render({ course, answer: { text: '先补基础' }, edit: value => edits.push(value),
    action: async (...args) => calls.push(args), disabled: false })
  nodes(tree).find(node => node.type === 'textarea').props.onChange({ target: { value: '拆为两个单元' } })
  assert.deepEqual(edits, [{ text: '拆为两个单元' }])
  nodes(tree).find(node => node.type === 'button' && text(node).includes('重新确认')).props.onClick()
  assert.deepEqual(calls, [['revise_framework', { framework_revision: 3, instruction: '先补基础' }]])
})
test('暂停、只读或保存中由父层禁用确认与调整', () => {
  const f = fixture('pages/LearningAgentPage/CourseFramework.tsx')
  const tree = f.render({ course, answer: { text: '调整' }, edit() {}, action() {}, disabled: true })
  assert.ok(nodes(tree).filter(node => node.type === 'button').every(node => node.props.disabled))
})
