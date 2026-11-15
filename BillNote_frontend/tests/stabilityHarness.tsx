import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Toaster } from 'react-hot-toast'
import History from '../src/pages/HomePage/components/History'
import DesktopCloseGuard from '../src/components/DesktopCloseGuard'
import PersistenceNotice from '../src/components/PersistenceNotice'
import { useTaskPolling } from '../src/hooks/useTaskPolling'
import { useTaskStore, type Task } from '../src/store/taskStore'
import { useChatStore } from '../src/store/chatStore'
import { flushChatPersistence } from '../src/store/chatStore/persistence'
import { flushTaskPersistence } from '../src/store/taskStore/persistence'
import { getPersistenceStatus } from '../src/store/persistenceStatus'
import { reconcileTasksForClose } from '../src/services/taskSyncCoordinator'
import { createStartupSyncHarness } from './helpers/startupSyncHarness'
import { createProductionSyncHarness } from './helpers/productionSyncHarness'
import '../src/index.css'

/** 测试来源独立：合成回归或获准的冻结副本，不连接当前安装实例。 */
const scenario = new URLSearchParams(location.search).get('scenario')
const productionReplay = scenario === 'production-replay'
const directSync = scenario === 'startup-sync' || productionReplay
const directHarness = productionReplay
  ? await createProductionSyncHarness()
  : directSync
    ? createStartupSyncHarness(new URLSearchParams(location.search).get('failure') === '1')
    : null
await useTaskStore.persist.rehydrate()
await useChatStore.persist.rehydrate()
const sample: Task = {
  id: 'a',
  generation: 1,
  status: 'PAUSED',
  createdAt: '2026-10-14',
  markdown: [
    {
      ver_id: 'a-v1',
      generation: 1,
      resultRevision: 1,
      content: '# 合成正文',
      style: '',
      model_name: '合成模型',
      created_at: '2026-10-14',
    },
  ],
  transcript: { language: '', full_text: '', raw: null, segments: [] },
  audioMeta: {
    title: '合成笔记，不是真实历史',
    cover_url: '',
    video_id: 'a',
    platform: 'local',
    file_path: '',
    raw_info: null,
    duration: 0,
  },
  formData: {
    video_url: 'https://example.test/a',
    platform: 'local',
    model_name: '合成模型',
    provider_id: '合成提供者',
    quality: 'fast',
  },
  queue: {
    generation: 1,
    state: 'queued',
    control_state: 'paused',
    paused: true,
    can_pause: true,
    can_resume: true,
  },
}
if (directHarness) await directHarness.seed()
else {
  useTaskStore.setState({
    tasks: [sample],
    currentTaskId: 'a',
    groups: [],
    assignments: {},
    groupOrder: {},
  })
  await flushTaskPersistence()
}
const originalSet = Storage.prototype.setItem
Object.assign(window, {
  stabilityHarness: {
    store: useTaskStore,
    status: getPersistenceStatus,
    failChat() {
      Storage.prototype.setItem = function (key, value) {
        if (key === 'bilinote-chat-storage') throw new Error('合成聊天保存失败')
        return originalSet.call(this, key, value)
      }
      useChatStore.getState().setDraft('a', '合成草稿')
      try {
        flushChatPersistence()
      } catch {
        /* 故意注入故障，由界面报告。 */
      }
    },
    restoreChat() {
      Storage.prototype.setItem = originalSet
    },
  },
})
function Harness() {
  const [started, setStarted] = useState(!directSync)
  const [clicks, setClicks] = useState(0)
  const [report, setReport] = useState(directHarness?.report())
  const [strictResult, setStrictResult] = useState('未复核')
  useTaskPolling(directSync ? 3000 : 120, started)
  useEffect(() => {
    if (!directHarness) return
    const timer = setInterval(() => setReport(directHarness.report()), 100)
    return () => clearInterval(timer)
  }, [])
  return (
    <main className="flex h-screen flex-col p-4">
      <p>
        {productionReplay
          ? '真实生产副本联调：本机冻结状态和全文回放，不连接安装版'
          : '首批隔离验收：仅合成笔记和模拟接口'}
      </p>
      {directHarness && (
        <section className="shrink-0 space-y-2 border p-2">
          <p>
            {productionReplay
              ? '288条真实历史／180个同步目标；图片不联网，本轮不计图片加载成本。列表仍实际渲染，自动化仅读取统计。'
              : '项目启动同步联调：180条合成任务；所有接口内存模拟；不连接安装版。'}
          </p>
          <div className="flex flex-wrap gap-3">
            <button disabled={started} onClick={() => setStarted(true)}>
              开始同步
            </button>
            <button onClick={() => setClicks(value => value + 1)}>响应测试（{clicks}）</button>
            <button
              onClick={() =>
                void directHarness.verify().then(
                  () => setReport(directHarness.report()),
                  () => setStrictResult('末态核验失败，请保留页面和副本')
                )
              }
            >
              核验内存和磁盘
            </button>
            <button
              onClick={() =>
                void reconcileTasksForClose().then(
                  () => setStrictResult('复核成功'),
                  () => setStrictResult('复核失败，保留重试机会')
                )
              }
            >
              再次严格复核
            </button>
            <span role="status">{strictResult}</span>
          </div>
          <pre aria-label="联调统计" className="max-h-64 overflow-auto text-xs">
            {JSON.stringify(report, null, 2)}
          </pre>
        </section>
      )}
      <PersistenceNotice />
      <DesktopCloseGuard />
      <div className="min-h-0 flex-1" aria-hidden={productionReplay || undefined}>
        <History />
      </div>
      <Toaster />
    </main>
  )
}
createRoot(document.getElementById('root')!).render(<Harness />)
