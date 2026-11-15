const assert = require('node:assert/strict')
const test = require('node:test')
const middleware = require('zustand/middleware')
const makeLoader = require('./helpers/loadTypescript.cjs')

async function fixture(options = {}) {
  const removedPositions = []
  const removedDrafts = []
  const writes = []
  const load = makeLoader({
    '@/store/readingPosition': { flushReadingPositions() {}, readingPositions: { removeTask: async id => { removedPositions.push(id); if (id === options.positionFailure) throw new Error('模拟阅读位置失败') } } },
    '@/store/chatStore': { useChatStore: { getState: () => ({ removeDraft: id => removedDrafts.push(id) }) } },
    '@/store/chatStore/persistence': { flushChatPersistence: async () => {} },
    '@/services/note.ts': { delete_task: async () => { if (options.cancelFailure) throw new Error('取消未确认') }, generateNote: async () => ({ task_id: 'a', generation: 2 }) },
    'idb-keyval': { get: async () => null, set: async (name, value) => { if (options.writeFailure) throw new Error('模拟历史保存失败'); writes.push(JSON.parse(value)) }, del: async () => {} },
    'react-hot-toast': { __esModule: true, default: Object.assign(() => {}, { success() {}, error() {} }) },
    'zustand/middleware': { ...middleware, persist: (init, config) => middleware.persist(init, { ...config, skipHydration: true }) },
  })
  const { useTaskStore: store } = load('store/taskStore/index.ts')
  await store.persist.rehydrate()
  const task = id => ({ id, generation: 1, status: 'SUCCESS', markdown: [{ ver_id: `${id}-1`, content: '旧版本' }, { ver_id: `${id}-2`, content: '新版本' }], audioMeta: { title: id }, formData: { video_url: `https://example.test/${id}` } })
  store.setState({ tasks: ['a', 'b', 'other'].map(task), assignments: { a: 'g', b: 'g', other: 'g' }, groups: [{ id: 'g', kind: 'manual', name: '组' }], groupOrder: { g: ['a', 'b', 'other'] }, currentTaskId: 'a' })
  return { store, removedPositions, removedDrafts, writes, load }
}

test('批量只移除确认目标全部版本，保留其他正文、归属和顺序并等待保存', async () => {
  const { store, removedPositions, removedDrafts, writes } = await fixture()
  const other = store.getState().tasks.find(task => task.id === 'other')
  const rows = await store.getState().removeTasksLocal([{ task_id: 'a', generation: 1 }, { task_id: 'b', generation: 1 }])
  assert.equal(rows.every(row => row.status === 'success'), true)
  assert.deepEqual(store.getState().tasks, [other])
  assert.deepEqual(store.getState().assignments, { other: 'g' })
  assert.deepEqual(store.getState().groupOrder.g, ['other'])
  assert.equal(store.getState().currentTaskId, null)
  assert.deepEqual(removedPositions, ['a', 'b'])
  assert.deepEqual(removedDrafts, ['a', 'b'])
  assert.deepEqual(writes.at(-1).state.tasks, [other])
})

test('附属清理失败项保留，其他目标继续完成并反馈', async () => {
  const { store } = await fixture({ positionFailure: 'a' })
  const rows = await store.getState().removeTasksLocal([{ task_id: 'a', generation: 1 }, { task_id: 'b', generation: 1 }])
  assert.equal(rows[0].status, 'failed')
  assert.match(rows[0].message, /历史暂保留/)
  assert.equal(rows[1].status, 'success')
  assert.deepEqual(store.getState().tasks.map(task => task.id), ['a', 'other'])
})

test('代次变化不清理新记录，失败控制快照也不改本地新代次', async () => {
  const { store, removedPositions } = await fixture()
  const rows = await store.getState().removeTasksLocal([{ task_id: 'a', generation: 0 }])
  assert.equal(rows[0].status, 'failed')
  assert.deepEqual(removedPositions, [])
  store.getState().applyControlResults([{ task_id: 'a', generation: 2, status: 'failed', message: '代次变化', queue: { cancelled: true } }])
  assert.equal(store.getState().tasks[0].generation, 1)
  assert.equal(store.getState().tasks[0].status, 'SUCCESS')
})

test('后台取消失败不移除前端，也不提前清阅读位置', async () => {
  const { store, removedPositions } = await fixture({ cancelFailure: true })
  await assert.rejects(store.getState().removeTask('a', true))
  assert.equal(store.getState().tasks.length, 3)
  assert.deepEqual(removedPositions, [])
})

test('历史写入失败必须报失败，重试可完成已移除内存记录的持久化', async () => {
  const options = {}
  const { store, writes, load } = await fixture(options)
  await store.getState().removeTasksLocal([])
  options.writeFailure = true
  const failed = await store.getState().removeTasksLocal([{ task_id: 'a', generation: 1 }])
  assert.equal(failed[0].status, 'failed')
  assert.match(failed[0].message, /历史保存失败/)
  options.writeFailure = false
  await load('store/taskStore/persistence.ts').retryTaskPersistence()
  const success = await store.getState().removeTasksLocal([{ task_id: 'a', generation: 1 }])
  assert.equal(success[0].status, 'success')
  assert.equal(writes.at(-1).state.tasks.some(task => task.id === 'a'), false)
})
