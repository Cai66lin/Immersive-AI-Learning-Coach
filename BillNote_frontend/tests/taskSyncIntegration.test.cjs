const assert = require('node:assert/strict')
const test = require('node:test')
const makeLoader = require('./helpers/loadTypescript.cjs')
const tick = () => new Promise(resolve => setImmediate(resolve))

async function fixture(count = 180, overrides = {}) {
  let cleanup
  let writes = 0
  let calls = 0
  const oldWindow = global.window
  const oldDocument = global.document
  global.window = new EventTarget()
  global.document = new EventTarget()
  global.document.hidden = false
  const middleware = require('zustand/middleware')
  const loader = makeLoader({
    react: { useEffect: callback => { cleanup = callback() } },
    'react-hot-toast': Object.assign(() => {}, { success: () => {} }),
    'zustand/middleware': { ...middleware, persist: (init, options) => middleware.persist(init, { ...options, skipHydration: true }) },
    'idb-keyval': { get: async () => null, set: async () => { writes++ }, del: async () => {} },
    '@/services/note.ts': {
      delete_task: async () => {}, generateNote: async () => {},
      getTaskStateSnapshots: async rows => {
        await overrides.beforeSnapshot?.()
        return { results: rows.map(row => ({ task_id: row.task_id, generation: 2, status: 'SUCCESS', result_token: '新标记' })) }
      },
      get_task_status: async id => {
        calls++
        await overrides.beforeResult?.(id)
        return { status: 'SUCCESS', generation: 2, result_revision: 4,
          result: { markdown: '完整新正文', transcript: { full_text: '合成转录' }, audio_meta: { title: '合成标题' } } }
      },
    },
    '@/store/readingPosition': { flushReadingPositions: async () => {}, readingPositions: { removeTask: async () => {} } },
    '@/store/chatStore': { useChatStore: { getState: () => ({ removeDraft: () => {} }) } },
    '@/store/chatStore/persistence': { flushChatPersistence: () => {} },
  })
  const store = loader('store/taskStore/index.ts').useTaskStore
  const persistence = loader('store/taskStore/persistence.ts')
  await store.persist.rehydrate()
  store.setState({ tasks: Array.from({ length: count }, (_, index) => ({
    id: `合成-${index}`, status: 'SUCCESS', generation: 2, resultRevision: 3,
    markdown: [{ ver_id: `版本-${index}`, generation: 2, resultRevision: 3, content: '旧正文' }],
    formData: { video_url: 'https://example.test/', model_name: '合成' }, audioMeta: { title: '合成' },
  })) })
  await persistence.flushTaskPersistence()
  writes = 0
  let notifications = 0
  let closed = false
  const off = store.subscribe(() => { notifications++ })
  return { store, persistence, loader, start: () => loader('hooks/useTaskPolling.ts').useTaskPolling(),
    counts: () => ({ writes, calls, notifications }),
    async waitUntil(predicate) {
      const deadline = Date.now() + 3000
      while (!predicate()) { assert.ok(Date.now() < deadline, '合成同步超过测试时限'); await tick() }
    },
    close() {
      if (closed) return
      closed = true
      cleanup?.(); off(); global.window = oldWindow; global.document = oldDocument
    },
  }
}

test('真实hook＋store：180份完整结果形成9次通知，格式、版本身份和选择保留', async () => {
  const instance = await fixture()
  try {
    instance.store.setState({ currentTaskId: '合成-17' })
    await instance.persistence.flushTaskPersistence()
    const before = instance.counts()
    instance.start()
    await instance.waitUntil(() => instance.store.getState().tasks.every(task => task.resultToken === '新标记'))
    await instance.persistence.flushTaskPersistence()
    const after = instance.counts()
    assert.equal(after.calls, 180)
    assert.equal(after.notifications - before.notifications, 9)
    assert.ok(after.writes - before.writes <= 9)
    assert.equal(instance.store.getState().currentTaskId, '合成-17')
    for (const [index, task] of instance.store.getState().tasks.entries()) {
      assert.equal(task.markdown.length, 1)
      assert.equal(task.markdown[0].ver_id, `版本-${index}`)
      assert.equal(task.markdown[0].content, '完整新正文')
    }
    const beforeClose = instance.counts()
    await instance.loader('services/taskSyncCoordinator.ts').reconcileTasksForClose()
    await instance.persistence.flushTaskPersistence()
    assert.equal(instance.counts().calls, beforeClose.calls)
    assert.equal(instance.counts().writes, beforeClose.writes)
  } finally { instance.close() }
})

test('请求在途删除任务，不被结果或末批重新插入', async () => {
  let release
  const gate = new Promise(resolve => { release = resolve })
  const instance = await fixture(1, { beforeResult: () => gate })
  try {
    instance.start()
    await instance.waitUntil(() => instance.counts().calls === 1)
    instance.store.setState({ tasks: [] })
    release()
    await instance.loader('services/taskSyncCoordinator.ts').reconcileTasksForClose()
    assert.deepEqual(instance.store.getState().tasks, [])
  } finally { release(); instance.close() }
})

test('请求在途控制变更，不得由旧轻量快照覆盖', async () => {
  let release
  const gate = new Promise(resolve => { release = resolve })
  const instance = await fixture(1, { beforeSnapshot: () => gate })
  try {
    instance.start()
    instance.store.setState(state => ({ tasks: state.tasks.map(task => ({ ...task, status: 'PAUSED' })) }))
    release()
    await instance.waitUntil(() => instance.counts().calls === 0)
    await tick()
    assert.equal(instance.store.getState().tasks[0].status, 'PAUSED')
    assert.equal(instance.store.getState().tasks[0].resultToken, undefined)
  } finally { release(); instance.close() }
})

test('一条全文失败仍提交其他结果，退出严格核对不能冒充全部成功', async () => {
  const originalWarn = console.warn
  console.warn = () => {}
  const instance = await fixture(3, { beforeResult: id => { if (id === '合成-2') throw new Error('合成网络故障') } })
  try {
    instance.start()
    await assert.rejects(instance.loader('services/taskSyncCoordinator.ts').reconcileTasksForClose(), /未完成全部核对/)
    assert.equal(instance.store.getState().tasks.filter(task => task.resultToken === '新标记').length, 2)
    assert.equal(instance.store.getState().tasks[2].resultToken, undefined)
    await instance.persistence.flushTaskPersistence()
  } finally { instance.close(); console.warn = originalWarn }
})

test('卸载前排空已收到末批，失效后响应不更新任务', async () => {
  let release
  const gate = new Promise(resolve => { release = resolve })
  const instance = await fixture(2, { beforeResult: id => id === '合成-1' ? gate : undefined })
  try {
    instance.start()
    await instance.waitUntil(() => instance.counts().calls === 2)
    assert.equal(instance.store.getState().tasks[0].resultToken, undefined)
    instance.close()
    assert.equal(instance.store.getState().tasks[0].resultToken, '新标记')
    release()
    await tick()
    assert.equal(instance.store.getState().tasks[1].resultToken, undefined)
    await instance.persistence.flushTaskPersistence()
  } finally { release(); instance.close() }
})

test('日常进行中任务的更新不等待500毫秒批次窗口', async () => {
  const instance = await fixture(1)
  try {
    instance.start()
    await instance.loader('services/taskSyncCoordinator.ts').reconcileTasksForClose()
    instance.store.getState().updateTaskContent('合成-0', { status: 'RUNNING' })
    await tick()
    assert.equal(instance.store.getState().tasks[0].status, 'SUCCESS')
    assert.equal(instance.counts().calls, 2)
  } finally { instance.close() }
})
