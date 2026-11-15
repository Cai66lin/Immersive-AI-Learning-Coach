const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')

const note = (id = 'note-1', head = 'revision-1') => ({ id, head, sequence: 1, metadata: {}, run: null })
const page = (notes = [note()], extra = {}) => ({ notes, removed: [], groups: [], memberships: [], cursor: 1, sequence: 1, more: false, ...extra })
function fixture(api = {}, mode = 'repository-v1') {
  const calls = []
  const backend = {
    status: async () => { calls.push('status'); return { enabled: true, authority: 'backend', format: 'bilinote-note-repository-v1' } },
    list: async () => { calls.push('list'); return page() },
    detail: async id => { calls.push('detail'); return { id, head: 'revision-1', revisions: [] } },
    attachments: async () => ({ reading: [], drafts: [], messages: [], conversations: [] }), ...api,
  }
  class ErrorType extends Error { constructor(category) { super(category); this.category = category } }
  const load = makeLoader({ '@/services/noteRepository': { noteRepository: backend, RepositoryRequestError: ErrorType } }, { VITE_BILINOTE_NOTE_STORAGE: mode })
  const module = load('store/noteRepository/index.ts')
  return { store: module.useNoteRepository, freeze: module.freezeRepositoryReads, settle: module.settleRepositoryReads, calls, ErrorType }
}

test('显式新格式只请求服务端，不在模块加载或旧格式中自动读取资料', async () => {
  const current = fixture()
  assert.deepEqual(current.calls, [])
  await current.store.getState().refresh()
  assert.deepEqual(current.calls, ['status', 'list'])
  const legacy = fixture({}, 'legacy')
  assert.equal(await legacy.store.getState().refresh(), false)
  assert.deepEqual(legacy.calls, [])
})
test('服务端权威不匹配时停止，不回退旧浏览器历史', async () => {
  const { store, calls } = fixture({ status: async () => ({ enabled: false }) })
  assert.equal(await store.getState().refresh(), false)
  assert.equal(store.getState().phase, 'error')
  assert.equal(store.getState().error, 'authority_mismatch')
  assert.deepEqual(calls, [])
})
test('并发刷新共用请求，全部分页取得后才整体发布缓存', async () => {
  let resolve, count = 0
  const { store } = fixture({ list: async after => {
    count++
    if (after === 0) return page([note()], { more: true })
    await new Promise(yes => { resolve = yes })
    return page([note('note-2')], { cursor: 2, sequence: 2 })
  } })
  const first = store.getState().refresh()
  const second = store.getState().refresh()
  while (!resolve) await new Promise(yes => setImmediate(yes))
  assert.deepEqual(store.getState().notes, {})
  resolve()
  assert.equal(await first, true)
  assert.equal(await second, true)
  assert.equal(count, 2)
  assert.equal(Object.keys(store.getState().notes).length, 2)
})
test('第二页失败保留原完整缓存，不暴露半批历史', async () => {
  const { store } = fixture({ list: async after => {
    if (after === 0) return page([note('note-new')], { more: true })
    throw new Error('synthetic')
  } })
  store.setState({ notes: { old: note('old') } })
  assert.equal(await store.getState().refresh(), false)
  assert.deepEqual(Object.keys(store.getState().notes), ['old'])
})
test('回收删除水位清理缓存，迟到详情不能复活笔记', async () => {
  let finish, removed = false
  const { store } = fixture({
    list: async () => removed ? page([], { removed: [{ id: 'note-1', sequence: 2, state: 'trashed' }], cursor: 2, sequence: 2 }) : page(),
    detail: async () => new Promise(yes => { finish = yes }),
  })
  await store.getState().refresh()
  const pending = store.getState().load('note-1')
  removed = true
  await store.getState().refresh()
  finish({ id: 'note-1', head: 'revision-1', revisions: [] })
  assert.equal(await pending, null)
  assert.deepEqual(store.getState().notes, {})
  assert.deepEqual(store.getState().details, {})
})
test('保存尚未收到服务端收据时不宣称已保存，同键重复提交被挡住', async () => {
  let complete, count = 0
  const { store } = fixture()
  await store.getState().refresh()
  const write = () => { count++; return new Promise(yes => { complete = yes }) }
  const first = store.getState().save('reading:note-1', write)
  assert.equal(store.getState().settled(), false)
  assert.equal(await store.getState().save('reading:note-1', write), false)
  complete({ saved: true })
  assert.equal(await first, true)
  assert.equal(count, 1)
  assert.equal(store.getState().settled(), true)
})

test('同一当前头的新来源快照使旧详情失效，迟到旧来源响应不覆盖新状态', async () => {
  let snapshot = 'trial', finish
  const current = () => ({ ...note(), provenance: { snapshot_id: snapshot } })
  const { store } = fixture({ list: async () => page([current()]),
    detail: async () => new Promise(resolve => { finish = resolve }) })
  await store.getState().refresh()
  const pending = store.getState().load('note-1')
  snapshot = 'final'
  store.setState({ details: { 'note-1': { ...note(), provenance: { snapshot_id: 'trial' }, revisions: [] } } })
  await store.getState().refresh()
  assert.deepEqual(store.getState().details, {})
  finish({ ...note(), provenance: { snapshot_id: 'trial' }, revisions: [] })
  assert.equal(await pending, null)
  assert.equal(store.getState().notes['note-1'].provenance.snapshot_id, 'final')
})
test('断线保存保留明确失败状态，不自动重试或解开退出门禁', async () => {
  const { store } = fixture()
  await store.getState().refresh()
  let count = 0
  const result = await store.getState().save('draft:note-1', async () => { count++; throw new Error('断线') })
  assert.equal(result, false)
  assert.equal(count, 1)
  assert.equal(store.getState().settled(), false)
  assert.equal(store.getState().failedWrites['draft:note-1'], 'storage_unavailable')
})
test('没有真实前进的分页游标会停止而不无限循环', async () => {
  const { store } = fixture({ list: async () => page([], { cursor: 0, more: true }) })
  assert.equal(await store.getState().refresh(), false)
  assert.equal(store.getState().error, 'invalid_cursor')
})

test('退出冻结后不新增刷新请求，迟到分页不发布界面或触发新保存', async () => {
  let finish, count = 0
  const f = fixture({ list: async () => { count++; return new Promise(resolve => { finish = resolve }) } })
  const pending = f.store.getState().refresh()
  while (!finish) await new Promise(resolve => setImmediate(resolve))
  f.freeze(true)
  assert.equal(await f.store.getState().refresh(), false)
  finish(page())
  assert.equal(await pending, false)
  await f.settle()
  assert.deepEqual(f.store.getState().notes, {})
  assert.equal(count, 1)
  f.freeze(false)
})
