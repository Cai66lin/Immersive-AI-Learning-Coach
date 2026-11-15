const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')()
const { orderedIds, reconcileGroupOrder, moveTaskBlock } = load('pages/HomePage/utils/taskOrder.ts')
const group = (id, ids) => ({ id, members: ids.map(id => ({ task: { id } })) })

test('无覆盖使用默认；重复、删除、错组成员被清理，新项在末尾', () => {
  assert.deepEqual(orderedIds(['a', 'b', 'c']), ['a', 'b', 'c'])
  assert.deepEqual(orderedIds(['a', 'b', 'c'], ['b', 'bad', 'b', 'a']), ['b', 'a', 'c'])
  assert.deepEqual(
    reconcileGroupOrder([group('x', ['a', 'b'])], { x: ['b', 'gone'], deleted: ['z'] }),
    { x: ['b', 'a'] }
  )
})

test('同组非连续多选成为连续块，内部次序不变', () => {
  const result = moveTaskBlock([group('x', ['a', 'b', 'c', 'd', 'e'])], {}, ['b', 'd'], {
    groupId: 'x',
    anchorId: 'e',
    side: 'after',
  })
  assert.deepEqual(result.order.x, ['a', 'c', 'e', 'b', 'd'])
})

test('搜索可见位置基于完整序列，隐藏未移动记录相对顺序保持', () => {
  const result = moveTaskBlock(
    [group('x', ['hidden1', 'a', 'hidden2', 'b', 'hidden3'])],
    {},
    ['b'],
    { groupId: 'x', anchorId: 'a', side: 'before' }
  )
  assert.deepEqual(result.order.x, ['hidden1', 'b', 'a', 'hidden2', 'hidden3'])
})

test('跨多来源组的移动块原子插入目标，源组不会残留', () => {
  const result = moveTaskBlock(
    [group('x', ['a', 'b']), group('y', ['c', 'd']), group('z', ['e'])],
    {},
    ['b', 'c'],
    { groupId: 'z', anchorId: 'e', side: 'before' }
  )
  assert.deepEqual(result.order, { x: ['a'], y: ['d'], z: ['b', 'c', 'e'] })
})

test('空未分组可接收，删除的移动成员被排除', () => {
  const result = moveTaskBlock([group('x', ['a', 'b'])], {}, ['gone', 'a', 'a'], {
    groupId: '__ungrouped__',
  })
  assert.deepEqual(result.ids, ['a'])
  assert.deepEqual(result.order.__ungrouped__, ['a'])
})

test('自身、失效锚点及无变化放置不提交', () => {
  const groups = [group('x', ['a', 'b'])]
  assert.equal(moveTaskBlock(groups, {}, ['a'], { groupId: 'x', anchorId: 'a' }), null)
  assert.equal(moveTaskBlock(groups, {}, ['a'], { groupId: 'x', anchorId: 'gone' }), null)
  assert.equal(moveTaskBlock(groups, {}, ['b'], { groupId: 'x' }), null)
})

test('store 成员变化、顺序恢复和重载旧数据兼容', async () => {
  const middleware = require('zustand/middleware')
  const loadStore = require('./helpers/loadTypescript.cjs')({
    '@/store/readingPosition': { flushReadingPositions: () => {}, readingPositions: { removeTask: async () => {} } },
    '@/services/note.ts': { delete_task: async () => {}, generateNote: async () => {} },
    'idb-keyval': { get: async () => null, set: async () => {}, del: async () => {} },
    'zustand/middleware': {
      ...middleware,
      persist: (init, options) => middleware.persist(init, { ...options, skipHydration: true }),
    },
  })
  const { useTaskStore: store } = loadStore('store/taskStore/index.ts')
  await loadStore('store/chatStore/index.ts').useChatStore.persist.rehydrate()
  await store.persist.rehydrate()
  const { buildGroups } = loadStore('pages/HomePage/utils/taskGroups.ts')
  const task = (id, page) => ({
    id,
    status: 'PENDING',
    audioMeta: { title: `课 P${page}` },
    formData: { video_url: `https://bilibili.com/video/BV123?p=${page}` },
  })
  store.setState({ tasks: [task('c', 3), task('b', 2), task('a', 1)], groups: [], assignments: {} })
  assert.equal(
    store.getState().moveTasks(['c'], { groupId: 'auto:BV123', anchorId: 'a', side: 'before' }),
    true
  )
  assert.deepEqual(
    buildGroups(store.getState())[0].members.map(m => m.task.id),
    ['c', 'a', 'b']
  )
  store
    .getState()
    .addPendingTask('d', 'bilibili', { video_url: 'https://bilibili.com/video/BV123?p=4' })
  assert.deepEqual(store.getState().groupOrder['auto:BV123'], ['c', 'a', 'b', 'd'])
  store.getState().updateTaskContent('b', { status: 'RUNNING' })
  assert.deepEqual(store.getState().groupOrder['auto:BV123'], ['c', 'a', 'b', 'd'])
  const saved = JSON.parse(JSON.stringify(store.getState()))
  store.setState(saved)
  assert.deepEqual(
    buildGroups(store.getState())[0].members.map(m => m.task.id),
    ['c', 'a', 'b', 'd']
  )
  const manual = store.getState().createGroup('测试组')
  store.getState().moveTasks(['a'], { groupId: manual })
  store.getState().assignTasks(['b'], manual)
  assert.deepEqual(store.getState().groupOrder[manual], ['a', 'b'])
  store.getState().removeAssignment('b')
  assert.deepEqual(store.getState().groupOrder[manual], ['a'])
  assert.equal(store.getState().groupOrder['auto:BV123'].at(-1), 'b')
  store.getState().deleteGroup(manual)
  assert.equal(store.getState().groupOrder[manual], undefined)
  store.getState().resetGroupOrder('auto:BV123')
  assert.deepEqual(
    buildGroups(store.getState())[0].members.map(m => m.task.id),
    ['a', 'b', 'c', 'd']
  )
  let notifications = 0
  const unsubscribe = store.subscribe(() => { notifications++ })
  assert.equal(store.getState().moveTasks(['a'], { groupId: 'deleted' }), false)
  assert.equal(store.getState().moveTasks(['a'], { groupId: 'auto:BV123', anchorId: 'a' }), false)
  assert.equal(notifications, 0)
  unsubscribe()
  await store.getState().removeTask('c', true)
  assert.ok(!buildGroups(store.getState())[0].members.some(m => m.task.id === 'c'))
  await store.getState().clearTasks()
  assert.deepEqual(store.getState().groupOrder, {})
})
