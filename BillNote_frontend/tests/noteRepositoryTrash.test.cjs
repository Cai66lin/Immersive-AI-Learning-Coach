const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')

function fixture(t) {
  t.mock.method(global.crypto, 'randomUUID', () => 'trash-1')
  const calls = []
  let archived = false
  const item = { id: 'trash-1', note_id: 'note-1', state: 'archived', created: 1, expires: 2,
    snapshot: { generation: 3, head: 'revision-1', membership: null } }
  const store = { notes: { 'note-1': { head: 'revision-1', run: { generation: 3 } } }, refresh: async () => { calls.push(['refresh']); return true } }
  const load = makeLoader({ '@/store/noteRepository': {}, './index': { useNoteRepository: { getState: () => store } },
    '@/store/readingPosition': { readingPositions: { prepareTrash: async () => {}, confirmTrash: () => {}, releaseTrash: async () => {} } },
    '@/services/noteRepository': {
      repositoryRequest: async path => { calls.push(['GET', path]); return { items: archived ? [item] : [], logical_bytes: 9, quota_bytes: 10 } },
      repositoryJson: async (path, method, body) => { calls.push([method, path, body]); archived = true; return path.endsWith('/restore') ? { ...item, state: 'restored' } : item },
    } })
  return { api: load('store/noteRepository/trash.ts'), calls, item, store }
}
test('新回收只发送准确修订和运行身份，不复制正文或浏览器快照', async t => {
  const value = fixture(t)
  const result = await value.api.recycleRepositoryNote('note-1', 3)
  const request = value.calls.find(row => row[0] === 'POST')
  assert.deepEqual(request[2], { item_id: 'trash-1', expected_head: 'revision-1', expected_generation: 3 })
  assert.equal(result.state, 'archived')
  assert.equal(result.removed_bytes, 0)
})
test('回收前身份变化直接停止，不发送写请求', async t => {
  const value = fixture(t)
  await assert.rejects(value.api.recycleRepositoryNote('note-1', 4))
  assert.deepEqual(value.calls, [])
})
test('恢复只发送明确归属，永久清空重试使用稳定操作ID', async t => {
  const value = fixture(t)
  await value.api.restoreRepositoryTrash({ id: 'trash-1', task_id: 'note-1' }, '__ungrouped__')
  assert.deepEqual(value.calls[0][2], { group_confirmed: true, target_group: null })
  value.calls.length = 0
  await value.api.purgeRepositoryTrash({ id: 'trash-1', task_id: 'note-1' })
  await value.api.purgeRepositoryTrash({ id: 'trash-1', task_id: 'note-1' })
  const requests = value.calls.filter(row => row[0] === 'POST')
  assert.equal(requests[0][2].operation_id, requests[1][2].operation_id)
})
