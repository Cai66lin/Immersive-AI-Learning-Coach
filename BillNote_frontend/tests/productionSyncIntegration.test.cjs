const assert = require('node:assert/strict')
const test = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const makeLoader = require('./helpers/loadTypescript.cjs')

test(
  '生产冻结副本：真实hook与store同步180份全文并独立核验288条历史',
  { timeout: 20000 },
  async () => {
    const { loadProductionReplay, routeProductionReplay, copyRoot } =
      await import('./helpers/productionReplay.mjs')
    const dataset = loadProductionReplay()
    const previous = {
      window: global.window,
      document: global.document,
      warn: console.warn,
      error: console.error,
    }
    global.window = new EventTarget()
    global.document = Object.assign(new EventTarget(), { hidden: false })
    let cleanup, disk, unsubscribe
    const counts = {
      snapshots: 0,
      results: 0,
      active: 0,
      maxActive: 0,
      notifications: 0,
      writes: 0,
      warnings: 0,
    }
    console.warn = console.error = () => {
      counts.warnings++
    }
    const respond = async (method, pathname, body) => {
      counts.active++
      counts.maxActive = Math.max(counts.maxActive, counts.active)
      try {
        await new Promise(resolve => setImmediate(resolve))
        return routeProductionReplay(dataset, method, pathname, body).data
      } finally {
        counts.active--
      }
    }
    try {
      const middleware = require('zustand/middleware')
      const loader = makeLoader({
        react: {
          useEffect: callback => {
            cleanup = callback()
          },
        },
        'react-hot-toast': Object.assign(() => {}, { success: () => {} }),
        'zustand/middleware': {
          ...middleware,
          persist: (init, options) => middleware.persist(init, { ...options, skipHydration: true }),
        },
        'idb-keyval': {
          get: async () => disk ?? null,
          set: async (_key, text) => {
            counts.writes++
            disk = text
          },
          del: async () => {},
        },
        '@/services/note.ts': {
          getTaskStateSnapshots: async rows => {
            counts.snapshots++
            return respond('POST', '/__startup/api/tasks/state_snapshot', { tasks: rows })
          },
          get_task_status: async id => {
            counts.results++
            return respond('GET', '/__startup/api/task_status/' + id)
          },
          delete_task: async () => {
            throw new Error('禁止业务写操作')
          },
          generateNote: async () => {
            throw new Error('禁止业务写操作')
          },
        },
        '@/store/readingPosition': {
          flushReadingPositions: async () => {},
          readingPositions: { removeTask: async () => {} },
        },
        '@/store/chatStore': { useChatStore: { getState: () => ({ removeDraft: () => {} }) } },
        '@/store/chatStore/persistence': { flushChatPersistence: () => {} },
      })
      const store = loader('store/taskStore/index.ts').useTaskStore
      const persistence = loader('store/taskStore/persistence.ts')
      await store.persist.rehydrate()
      store.setState(structuredClone(dataset.seed))
      await persistence.flushTaskPersistence()
      counts.writes = 0
      unsubscribe = store.subscribe((state, before) => {
        if (state.tasks !== before.tasks) counts.notifications++
      })
      const start = performance.now()
      loader('hooks/useTaskPolling.ts').useTaskPolling()
      const expected = new Map(dataset.targets.map(target => [target.id, target.token]))
      while (
        store
          .getState()
          .tasks.filter(task => expected.has(task.id) && task.resultToken === expected.get(task.id))
          .length !== 180
      ) {
        assert.ok(performance.now() - start < 15000, '真实副本同步未在本次测试期限内完成')
        await new Promise(resolve => setImmediate(resolve))
      }
      await persistence.flushTaskPersistence()
      const firstResults = counts.results
      await loader('services/taskSyncCoordinator.ts').reconcileTasksForClose()
      await persistence.flushTaskPersistence()
      const checked = routeProductionReplay(dataset, 'POST', '/__startup/verify', {
        memory: store.getState(),
        persisted: JSON.parse(disk).state,
      })
      const report = {
        passed:
          checked.passed &&
          firstResults === 180 &&
          counts.results === 180 &&
          counts.maxActive === 1 &&
          counts.notifications < 90 &&
          counts.writes <= counts.notifications,
        tasks: 288,
        targets: 180,
        firstResults,
        ...counts,
        elapsedMs: Math.round(performance.now() - start),
        verification: checked,
        boundary: '真实数据及同步源码；接口与存储替身，不是浏览器或桌面性能验收',
      }
      fs.writeFileSync(path.join(copyRoot, 'node-integration.json'), JSON.stringify(report), {
        flag: 'wx',
        encoding: 'utf8',
      })
      console.log(JSON.stringify(report))
      assert.ok(report.passed, '真实副本同步或独立末态核验失败，请仅查看固定统计')
    } finally {
      cleanup?.()
      unsubscribe?.()
      global.window = previous.window
      global.document = previous.document
      console.warn = previous.warn
      console.error = previous.error
    }
  }
)
