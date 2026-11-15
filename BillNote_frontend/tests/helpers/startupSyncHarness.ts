import type { AxiosAdapter } from 'axios'
import { get } from 'idb-keyval'
import request from '../../src/utils/request'
import { useTaskStore, type Task } from '../../src/store/taskStore'
import { flushTaskPersistence } from '../../src/store/taskStore/persistence'

/** 只供独立测试页使用；所有接口在内存中应答，未知操作直接拒绝。 */
export function createStartupSyncHarness(failResult = false) {
  if (
    location.hostname !== '127.0.0.1' ||
    location.port !== '3016' ||
    '__TAURI_INTERNALS__' in window
  ) {
    throw new Error('合成测试只能在独立的127.0.0.1:3016浏览器来源运行')
  }
  const ids = Array.from({ length: 180 }, (_, index) => `synthetic-${index + 1}`)
  const token = (id: string) => `${id}:2:2`
  const content = (id: string) =>
    `# 合成结果 ${id}\n${'仅用于同步链测试，不含真实笔记。\n'.repeat(128)}`
  const queue = {
    generation: 2,
    state: 'succeeded',
    control_state: 'active',
    paused: false,
    can_pause: false,
    can_resume: false,
  }
  const tasks: Task[] = ids.map(id => ({
    id,
    generation: 2,
    resultRevision: 1,
    resultToken: `${id}:2:1`,
    status: 'SUCCESS',
    createdAt: '2026-10-17',
    queue,
    markdown: [
      {
        ver_id: `${id}-v1`,
        generation: 2,
        resultRevision: 1,
        content: '# 合成旧正文',
        style: '',
        model_name: '合成模型',
        created_at: '2026-10-17',
      },
    ],
    transcript: { language: 'zh', full_text: '合成转录', raw: null, segments: [] },
    audioMeta: {
      title: `合成课程 ${id}`,
      cover_url: '',
      video_id: id,
      platform: 'local',
      file_path: '',
      raw_info: null,
      duration: 0,
    },
    formData: {
      video_url: `https://example.test/${id}`,
      platform: 'local',
      quality: 'fast',
      model_name: '合成模型',
      provider_id: '合成提供者',
    },
  }))
  const counters = {
    snapshots: 0,
    results: 0,
    failedResults: 0,
    activeRequests: 0,
    maxActiveRequests: 0,
    blockedRequests: 0,
    notifications: 0,
    writesStarted: 0,
    writesCompleted: 0,
    writesFailed: 0,
  }
  let measuring = false
  let verification: Record<string, boolean | number> | null = null
  const originalAdapter = request.defaults.adapter
  const adapter: AxiosAdapter = async config => {
    counters.activeRequests++
    counters.maxActiveRequests = Math.max(counters.maxActiveRequests, counters.activeRequests)
    try {
      await new Promise(resolve => setTimeout(resolve, 5))
      if (config.signal?.aborted) throw new Error('合成请求已取消')
      let data: unknown
      if (config.method === 'post' && config.url === '/tasks/state_snapshot') {
        counters.snapshots++
        const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data
        if (
          !Array.isArray(body.tasks) ||
          body.tasks.some((item: { task_id: string }) => !ids.includes(item.task_id))
        ) {
          throw new Error('只允许读取当前合成任务')
        }
        data = {
          results: body.tasks.map(({ task_id }: { task_id: string }) => ({
            task_id,
            status: 'SUCCESS',
            generation: 2,
            result_token: token(task_id),
            queue,
          })),
        }
      } else if (config.method === 'get' && config.url?.startsWith('/task_status/')) {
        const id = config.url.slice('/task_status/'.length)
        const task = tasks.find(item => item.id === id)
        if (!task) throw new Error('不允许读取非合成任务')
        counters.results++
        if (failResult && id === ids[40]) {
          counters.failedResults++
          throw new Error('合成单篇全文读取失败')
        }
        data = {
          status: 'SUCCESS',
          generation: 2,
          result_revision: 2,
          queue,
          result: {
            markdown: content(id),
            transcript: task.transcript,
            audio_meta: task.audioMeta,
          },
        }
      } else {
        counters.blockedRequests++
        throw new Error('合成测试拒绝未定义接口，未发送网络请求')
      }
      return {
        data: { code: 0, msg: '', data },
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
      }
    } finally {
      counters.activeRequests--
    }
  }
  request.defaults.adapter = adapter

  // 统计真实IndexedDB写入及事务结果，不读取或复制正文到报告。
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
      useTaskStore.setState({
        tasks,
        currentTaskId: ids[0],
        groups: [{ id: 'synthetic-group', kind: 'manual', name: '合成联调课程' }],
        assignments: Object.fromEntries(ids.map(id => [id, 'synthetic-group'])),
        groupOrder: { 'synthetic-group': ids },
      })
      await flushTaskPersistence()
      measuring = true
    },
    report() {
      const current = useTaskStore.getState().tasks
      return {
        ...counters,
        tasks: current.length,
        updated: current.filter(task => task.resultToken === token(task.id)).length,
        retainedOld: current.filter(task => task.resultToken === `${task.id}:2:1`).length,
        verification,
      }
    },
    async verify() {
      await flushTaskPersistence()
      const current = useTaskStore.getState()
      const raw = await get<string>('task-storage')
      const disk = raw ? JSON.parse(raw).state : null
      const isExpected = (task: Task) => {
        const failed = failResult && task.id === ids[40]
        return (
          task.resultToken === (failed ? `${task.id}:2:1` : token(task.id)) &&
          Array.isArray(task.markdown) &&
          task.markdown.length === 1 &&
          task.markdown[0].ver_id === `${task.id}-v1` &&
          task.markdown[0].content === (failed ? '# 合成旧正文' : content(task.id))
        )
      }
      verification = {
        memoryComplete: current.tasks.length === 180 && current.tasks.every(isExpected),
        diskComplete: disk?.tasks.length === 180 && disk.tasks.every(isExpected),
        groupsPreserved:
          current.groups.length === 1 &&
          current.groups[0].name === '合成联调课程' &&
          ids.every(id => current.assignments[id] === 'synthetic-group') &&
          JSON.stringify(current.groupOrder['synthetic-group']) === JSON.stringify(ids),
        selectionPreserved: current.currentTaskId === ids[0],
        writesSettled:
          counters.writesStarted === counters.writesCompleted && counters.writesFailed === 0,
      }
      return verification
    },
  }
}
