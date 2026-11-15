const test = require('node:test'), assert = require('node:assert/strict')
const fixture = require('./helpers/learningTeaching.cjs'), { nodes, text, deferred, button } = fixture
const row = { id: 'm', revision: 1, kind: 'method', body: '原个人方法', status: 'ready', sources: [], evidence: [] }
const memoryStore = changeMemory => {
  const state = { memoryDraft: null, changeMemory, editMemoryDraft: value => { state.memoryDraft = value } }
  return { useLearningAgentStore: { getState: () => state } }
}

test('切换页面后恢复记忆正文与适用版本草稿，保存使用原修订', async () => {
  const calls = [], store = memoryStore(async value => { calls.push(value); return { ...row, revision: 2 } })
  const mocks = { '@/services/learningAgent': { learningAgent: { memories: async () => ({ items: [row], next_offset: null }) } },
    '@/store/learningAgentStore': store }
  let view = fixture('pages/SettingPage/LearningMemory.tsx', mocks)
  view.render(); await view.flush(); button(view, '更正').props.onClick(); view.render()
  nodes(view.tree()).find(node => node.type === 'textarea').props.onChange({ target: { value: '保留的更正正文' } }); view.render()
  nodes(view.tree()).find(node => node.type === 'select').props.onChange({ target: { value: 'versions' } }); view.render()
  nodes(view.tree()).find(node => node.props?.['aria-label'] === '技术与版本').props.onChange({ target: { value: 'Python=3.12' } }); view.render()
  assert.equal(store.useLearningAgentStore.getState().memoryDraft.dirty, true)
  view.unmount()
  view = fixture('pages/SettingPage/LearningMemory.tsx', mocks)
  view.render(); await view.flush()
  assert.equal(nodes(view.tree()).find(node => node.type === 'textarea').props.value, '保留的更正正文')
  assert.equal(nodes(view.tree()).find(node => node.props?.['aria-label'] === '技术与版本').props.value, 'Python=3.12')
  button(view, '保存更正').props.onClick(); await view.flush()
  assert.deepEqual(calls[0].scope, { kind: 'versions', versions: { python: '3.12' } })
  assert.equal(calls[0].expected_revision, 1)
  assert.equal(store.useLearningAgentStore.getState().memoryDraft, null)
})

test('更正采用原修订并防止双击，保存后显示实际新正文', async () => {
  const pending = deferred(), calls = []
  let rows = [row]
  const view = fixture('pages/SettingPage/LearningMemory.tsx', {
    '@/services/learningAgent': { learningAgent: { memories: async () => ({ items: rows, next_offset: null }) } },
    '@/store/learningAgentStore': memoryStore(async value => {
      calls.push(value); const result = await pending.promise; rows = [result]; return result
    }),
  })
  view.render(); await view.flush(); button(view, '更正').props.onClick(); view.render()
  nodes(view.tree()).find(node => node.type === 'textarea').props.onChange({ target: { value: '更正后的方法' } }); view.render()
  button(view, '保存更正').props.onClick(); button(view, '保存更正').props.onClick()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].expected_revision, 1)
  pending.resolve({ ...row, revision: 2, body: '更正后的方法' }); await view.flush()
  assert.match(text(view.tree()), /更正后的方法/)
  assert.match(text(view.tree()), /记忆已保存/)
})

test('半完成索引恢复使用原操作身份', async () => {
  const calls = []
  let pendingMemoryWrite = null
  const view = fixture('pages/SettingPage/LearningMemory.tsx', {
    '@/services/learningAgent': { learningAgent: { memories: async () => ({ items: [{ ...row, status: 'indexing', pending_operation_id: 'original-operation' }], next_offset: null }) } },
    '@/store/learningAgentStore': { useLearningAgentStore: { getState: () => ({ pendingMemoryWrite, editMemoryDraft: () => {}, changeMemory: async value => { calls.push(value); pendingMemoryWrite = value; return null } }) } },
  })
  view.render(); await view.flush(); button(view, '完成这次保存').props.onClick(); await view.flush()
  assert.deepEqual(calls, [{ operation_id: 'original-operation', resume: true }])
  assert.match(text(view.tree()), /保存待确认/)
})

test('删除先确认并绑定所选记录修订', async () => {
  const calls = [], previous = global.window
  global.window = { confirm: () => true }
  try {
    const view = fixture('pages/SettingPage/LearningMemory.tsx', {
      '@/services/learningAgent': { learningAgent: { memories: async () => ({ items: [row], next_offset: null }) } },
      '@/store/learningAgentStore': memoryStore(async value => { calls.push(value); return null }),
    })
    view.render(); await view.flush(); button(view, '删除').props.onClick(); await view.flush()
    assert.equal(calls[0].memory_id, 'm'); assert.equal(calls[0].expected_revision, 1); assert.equal(calls[0].delete, true)
  } finally { global.window = previous }
})
