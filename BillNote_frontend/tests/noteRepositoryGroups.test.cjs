const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')

function fixture() {
  const calls = [], receipts = new Map()
  let sequence = 1, storedGroups = [], storedMemberships = []
  const api = {
    status: async () => ({ enabled: true, format: 'bilinote-note-repository-v1', authority: 'backend' }),
    list: async () => ({ notes: ['note-1', 'note-2'].map(id => ({ id, head: null, metadata: {} })), removed: [],
      groups: storedGroups, memberships: storedMemberships, sequence, cursor: sequence, more: false }),
    groups: async value => {
      calls.push(structuredClone(value))
      if (receipts.has(value.operation_id)) return receipts.get(value.operation_id)
      assert.equal(value.expected_sequence, sequence)
      storedGroups = value.groups
      storedMemberships = value.memberships
      const result = { saved: true, sequence: ++sequence }
      receipts.set(value.operation_id, result)
      return result
    },
  }
  class ErrorType extends Error { constructor(category) { super(category); this.category = category } }
  const load = makeLoader({ '@/services/noteRepository': { noteRepository: api, RepositoryRequestError: ErrorType } }, { VITE_BILINOTE_NOTE_STORAGE: 'repository-v1' })
  const store = load('store/noteRepository/index.ts').useNoteRepository
  const groups = load('store/noteRepository/groups.ts').serverGroups
  const view = { tasks: ['note-1', 'note-2'].map((id, index) => ({ id, repository: {}, formData: { video_url: `https://synthetic/BV123?p=${index + 1}` }, audioMeta: { title: `合成课程 P${index + 1}` } })),
    groups: [], assignments: {}, groupOrder: {} }
  return { calls, api, store, groups, view, load }
}

test('分组保存保留自动归组与明确未分组的不同语义，不发送正文', async () => {
  const value = fixture()
  await value.store.getState().refresh()
  value.view.assignments['note-2'] = '__ungrouped__'
  value.groups.enqueue(value.view)
  await value.groups.flush()
  assert.equal(value.calls.length, 1)
  assert.equal(value.calls[0].memberships.find(row => row.note_id === 'note-1').automatic, 1)
  assert.equal(value.calls[0].memberships.find(row => row.note_id === 'note-2').automatic, 0)
  assert.equal('tasks' in value.calls[0], false)
  assert.equal(value.groups.pending(), false)
})
test('响应丢失保留精确分组意图，明确重试复用同操作ID，不重复版本', async () => {
  const value = fixture()
  await value.store.getState().refresh()
  const original = value.api.groups
  value.api.groups = async request => { const result = await original(request); if (value.calls.length === 1) throw new Error('合成响应丢失'); return result }
  value.groups.enqueue(value.view)
  await assert.rejects(value.groups.flush())
  assert.equal(value.calls.length, 1)
  assert.equal(value.groups.pending(), true)
  await value.groups.retry()
  assert.equal(value.calls[0].operation_id, value.calls[1].operation_id)
  assert.equal(value.store.getState().sequence, 2)
})
test('分组元数据和具体排序投影可重开，自动组不被强制改手动组', () => {
  const value = fixture()
  const result = value.load('store/noteRepository/projection.ts').projectGroups([
    { id: 'auto:BV123', name: '合成组', metadata: { kind: 'auto', bv: 'BV123', fallbackName: '合成组' } },
  ], [{ note_id: 'note-2', group_id: 'auto:BV123', position: 1, automatic: 1 },
    { note_id: 'note-1', group_id: 'auto:BV123', position: 0, automatic: 1 }])
  assert.equal(result.groups[0].kind, 'auto')
  assert.equal(result.groups[0].name, '合成组')
  assert.deepEqual(result.assignments, {})
  assert.deepEqual(result.groupOrder['auto:BV123'], ['note-1', 'note-2'])
})

test('手动组的已有名称不因kind存在而丢失，投影不改身份或原元数据', () => {
  const value = fixture()
  const source = [{ id: 'manual-1', name: '实际合成组名', metadata: { kind: 'manual', name: '旧展示名' } }]
  const before = structuredClone(source)
  const result = value.load('store/noteRepository/projection.ts').projectGroups(source, [
    { note_id: 'note-1', group_id: 'manual-1', position: 0, automatic: 0 },
  ])
  assert.equal(result.groups[0].id, 'manual-1')
  assert.equal(result.groups[0].kind, 'manual')
  assert.equal(result.groups[0].name, '实际合成组名')
  assert.equal(result.assignments['note-1'], 'manual-1')
  assert.deepEqual(source, before)
  assert.deepEqual(value.calls, [])
})
