const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')({
  'idb-keyval': { get: async () => null, set: async () => {}, del: async () => {} },
})
const { createTaskWriteQueue, createTaskStorage } = load('store/taskStore/persistence.ts')
const tick = () => new Promise(resolve => setImmediate(resolve))

test('阻塞写入时仅保留最新待写状态，序列化在开始写入时才发生', async () => {
  const writes = []
  let finish
  const storage = createTaskStorage({
    read: async () => null,
    write: (_, text) => new Promise(resolve => { writes.push(JSON.parse(text)); finish = resolve }),
    remove: async () => {},
  })
  await storage.adapter.getItem('task-storage')
  storage.adapter.setItem('task-storage', { state: { tasks: ['初始'] }, version: 0 })
  await tick()
  for (let i = 0; i < 1000; i++) {
    storage.adapter.setItem('task-storage', { state: { tasks: [String(i)] }, version: 0 })
  }
  assert.equal(writes.length, 1)
  assert.equal(storage.queue.stats().pending, 1)
  finish()
  await tick()
  assert.equal(writes.length, 2)
  assert.deepEqual(writes[1].state.tasks, ['999'])
  finish()
  await storage.flush()
})

test('相同字段引用不保存，旧格式读回不迁移', async () => {
  const old = { state: { tasks: [{ id: '旧', markdown: '正文' }], groups: [] }, version: 0 }
  let writes = 0
  const storage = createTaskStorage({ read: async () => JSON.stringify(old), write: async () => { writes++ }, remove: async () => {} })
  const saved = await storage.adapter.getItem('task-storage')
  assert.deepEqual(saved, old)
  for (let i = 0; i < 100; i++) storage.adapter.setItem('task-storage', { state: { ...saved.state }, version: 0 })
  await storage.flush()
  assert.equal(writes, 0)
})

test('保存失败保留最新状态，后续更新不驱动重试，明确重试后才恢复', async () => {
  let fail = true
  const written = []
  const storage = createTaskStorage({ read: async () => null, write: async (_, text) => {
    if (fail) throw new Error('模拟存储空间不足')
    written.push(JSON.parse(text))
  }, remove: async () => {} })
  await storage.adapter.getItem('task-storage')
  storage.adapter.setItem('task-storage', { state: { tasks: ['一'] } })
  await assert.rejects(storage.flush(), /模拟存储空间不足/)
  storage.adapter.setItem('task-storage', { state: { tasks: ['二'] } })
  await assert.rejects(storage.flush())
  assert.equal(written.length, 0)
  fail = false
  await storage.retry()
  assert.deepEqual(written[0].state.tasks, ['二'])
})

test('读取异常不伪装为空，不覆盖磁盘历史', async () => {
  let writes = 0
  const storage = createTaskStorage({ read: async () => { throw new Error('模拟读取故障') }, write: async () => { writes++ }, remove: async () => {} })
  await assert.rejects(storage.adapter.getItem('task-storage'), /模拟读取故障/)
  storage.adapter.setItem('task-storage', { state: { tasks: [] } })
  await assert.rejects(storage.flush())
  assert.equal(writes, 0)
})

test('可解析但格式无效的历史不作为首次空历史覆盖', async () => {
  for (const raw of ['false', '0', '""', '[]', '{"state":[]}']) {
    let writes = 0
    const storage = createTaskStorage({ read: async () => raw, write: async () => { writes++ }, remove: async () => {} })
    await assert.rejects(storage.adapter.getItem('task-storage'), /格式异常/)
    storage.adapter.setItem('task-storage', { state: { tasks: [] } })
    await assert.rejects(storage.flush())
    assert.equal(writes, 0)
  }
})

test('确认等待目标水位，不被后来持续变化无限延长', async () => {
  const queue = createTaskWriteQueue()
  let finish
  queue.enqueue(() => new Promise(resolve => { finish = resolve }))
  await tick()
  const target = queue.flush()
  let finishNext
  queue.enqueue(() => new Promise(resolve => { finishNext = resolve }))
  finish()
  await target
  await tick()
  assert.equal(queue.stats().running, 1)
  finishNext()
  await queue.flush()
})

test('真实store重复暂停快照不更新、不写入，同代次结果读回不重复追加版本', async () => {
  let writes = 0
  const middleware = require('zustand/middleware')
  const isolated = require('./helpers/loadTypescript.cjs')({
    'zustand/middleware': { ...middleware, persist: (init, options) => middleware.persist(init, { ...options, skipHydration: true }) },
    'idb-keyval': { get: async () => null, set: async () => { writes++ }, del: async () => {} },
    '@/services/note.ts': { delete_task: async () => {}, generateNote: async () => {} },
    '@/store/readingPosition': { flushReadingPositions: async () => {}, readingPositions: { removeTask: async () => {} } },
    '@/store/chatStore': { useChatStore: { getState: () => ({ removeDraft: () => {} }) } },
    '@/store/chatStore/persistence': { flushChatPersistence: () => {} },
  })
  const store = isolated('store/taskStore/index.ts').useTaskStore
  const persistence = isolated('store/taskStore/persistence.ts')
  await store.persist.rehydrate()
  store.setState({ tasks: [{ id: '合成', generation: 1, resultRevision: 2, status: 'PAUSED',
    markdown: [{ generation: 1, resultRevision: 2, ver_id: '原版本', content: '正文' }],
    queue: { paused: true }, audioMeta: { title: '测试' }, formData: { video_url: 'https://example.test/' } }] })
  await persistence.flushTaskPersistence()
  const before = writes
  let notifications = 0
  const off = store.subscribe(() => { notifications++ })
  for (let i = 0; i < 500; i++) store.getState().updateTaskContent('合成', { status: 'PAUSED', queue: { paused: true } })
  await persistence.flushTaskPersistence()
  assert.equal(notifications, 0)
  assert.equal(writes, before)
  store.getState().updateTaskContent('合成', { status: 'SUCCESS', generation: 1, resultRevision: 2, markdown: '正文', resultToken: '标记' })
  await persistence.flushTaskPersistence()
  assert.equal(store.getState().tasks[0].resultToken, '标记')
  assert.equal(store.getState().tasks[0].markdown.length, 1)
  assert.equal(store.getState().tasks[0].markdown[0].ver_id, '原版本')
  off()
})
