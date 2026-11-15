import { getAdapter } from 'axios'
import { get } from 'idb-keyval'
import request from '../../src/utils/request'
import { useTaskStore } from '../../src/store/taskStore'
import { flushTaskPersistence } from '../../src/store/taskStore/persistence'

type HistoryState = Pick<
  ReturnType<typeof useTaskStore.getState>,
  'tasks' | 'currentTaskId' | 'groups' | 'assignments' | 'groupOrder'
>
interface ReplayInput {
  state: HistoryState
  targets: Array<{ id: string; token: string }>
}
interface Verification {
  passed: boolean
  memoryMatchesPersistence: boolean
  [key: string]: unknown
}

/** 真正走浏览器HTTP，但唯一目标是测试配置的本机冻结回放接口。 */
export async function createProductionSyncHarness() {
  if (
    location.hostname !== '127.0.0.1' ||
    location.port !== '3016' ||
    '__TAURI_INTERNALS__' in window ||
    request.defaults.baseURL !== '/__startup/api'
  )
    throw new Error('生产副本只能通过专用本机测试配置装载')
  const response = await fetch('/__startup/seed', { cache: 'no-store' })
  if (!response.ok) throw new Error('本地生产副本未准备好')
  const input: ReplayInput = await response.json()
  if (input.state.tasks.length !== 288 || input.targets.length !== 180)
    throw new Error('冻结输入数量不符')
  const tokens = new Map(input.targets.map(target => [target.id, target.token]))
  if (
    tokens.size !== 180 ||
    input.state.tasks.some(task => tokens.has(task.id) && task.resultToken !== undefined)
  ) {
    throw new Error('测试副本结果标记未按约定清除')
  }
  const counters = {
    snapshots: 0,
    results: 0,
    failedRequests: 0,
    activeRequests: 0,
    maxActiveRequests: 0,
    blockedRequests: 0,
    notifications: 0,
    writesStarted: 0,
    writesCompleted: 0,
    writesFailed: 0,
    elapsedMs: 0,
  }
  let measuring = false
  let started = 0
  let verification: Verification | null = null
  const originalAdapter = request.defaults.adapter
  const transport = getAdapter(originalAdapter)
  const adapter: typeof transport = async config => {
    const snapshot = config.method === 'post' && config.url === '/tasks/state_snapshot'
    const id = config.url?.startsWith('/task_status/')
      ? config.url.slice('/task_status/'.length)
      : ''
    const result = config.method === 'get' && tokens.has(id)
    if (!snapshot && !result) {
      counters.blockedRequests++
      throw new Error('只允许当前冻结任务的只读同步接口')
    }
    if (!started) started = performance.now()
    counters[snapshot ? 'snapshots' : 'results']++
    counters.activeRequests++
    counters.maxActiveRequests = Math.max(counters.maxActiveRequests, counters.activeRequests)
    try {
      return await transport(config)
    } catch (error) {
      counters.failedRequests++
      throw error
    } finally {
      counters.activeRequests--
      counters.elapsedMs = Math.round(performance.now() - started)
    }
  }
  request.defaults.adapter = adapter
  const originalPut = IDBObjectStore.prototype.put
  const countedPut: typeof originalPut = function (this: IDBObjectStore, value, key) {
    const result =
      arguments.length > 1 ? originalPut.call(this, value, key) : originalPut.call(this, value)
    if (measuring && key === 'task-storage') {
      counters.writesStarted++
      this.transaction.addEventListener(
        'complete',
        () => {
          counters.writesCompleted++
        },
        { once: true }
      )
      this.transaction.addEventListener(
        'abort',
        () => {
          counters.writesFailed++
        },
        { once: true }
      )
    }
    return result
  }
  IDBObjectStore.prototype.put = countedPut
  const off = useTaskStore.subscribe((state, previous) => {
    if (measuring && state.tasks !== previous.tasks) counters.notifications++
  })
  window.addEventListener(
    'pagehide',
    () => {
      off()
      if (request.defaults.adapter === adapter) request.defaults.adapter = originalAdapter
      if (IDBObjectStore.prototype.put === countedPut) IDBObjectStore.prototype.put = originalPut
    },
    { once: true }
  )
  return {
    async seed() {
      useTaskStore.setState(input.state)
      await flushTaskPersistence()
      measuring = true
    },
    report() {
      const tasks = useTaskStore.getState().tasks
      const updated = tasks.filter(
        task => tokens.has(task.id) && task.resultToken === tokens.get(task.id)
      ).length
      return {
        ...counters,
        tasks: tasks.length,
        targetCount: tokens.size,
        updated,
        retainedOld: tokens.size - updated,
        source: '生产冻结副本',
        verification,
      }
    },
    async verify() {
      await flushTaskPersistence()
      const raw = await get<string>('task-storage')
      const checked = await fetch('/__startup/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          memory: useTaskStore.getState(),
          persisted: raw ? JSON.parse(raw).state : null,
        }),
      })
      if (!checked.ok) throw new Error('生产副本末态核验未完成')
      verification = await checked.json()
      return verification
    },
  }
}
