import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { Toaster } from 'react-hot-toast'
import NoteForm from '../src/pages/HomePage/components/NoteForm'
import MediaHealthDetails from '../src/components/BackendHealth/MediaHealthDetails'
import ScreenshotCompletionNotice from '../src/pages/HomePage/components/ScreenshotCompletionNotice'
import request from '../src/utils/request'
import { useTaskStore } from '../src/store/taskStore'
import type { MediaHealth } from '../src/services/system'
import '../src/index.css'

// 所有接口在本页用虚构响应替换，不连接用户后端，不生成真实任务。
request.defaults.adapter = async config => {
  if (config.url !== '/model_list') throw new Error('隔离验收禁止其他网络请求')
  return { data: { code: 0, data: [{ provider_id: '测试供应商', model_name: '测试模型' }] },
    status: 200, statusText: 'OK', headers: {}, config }
}
await useTaskStore.persist.rehydrate()
useTaskStore.setState({ tasks: [], currentTaskId: null, groups: [], assignments: {}, groupOrder: {} })
const media: MediaHealth = { status: 'error', checking: false, verified_at: null,
  error: { kind: 'resources', message: '测试：FFmpeg 启动资源不足', tool: 'ffmpeg' },
  tools: { ffmpeg: { path: 'D:\\software\\ffmpeg\\bin\\ffmpeg.exe', status: 'error', verified_at: null },
    ffprobe: { path: 'D:\\software\\ffmpeg\\bin\\ffprobe.exe', status: 'ok', verified_at: null } } }

function Harness() {
  const [width, setWidth] = useState(280)
  const [healthy, setHealthy] = useState(false)
  return <main className="min-h-screen bg-neutral-50 p-3">
    <div className="mb-3 flex flex-wrap gap-3 text-sm">
      <span>独立虚构数据，不操作真实任务</span>
      {[280, 500].map(value => <button key={value} onClick={() => setWidth(value)}>栏宽 {value}px</button>)}
      <button onClick={() => setHealthy(value => !value)}>切换健康状态</button>
    </div>
    <div className="flex flex-wrap items-start gap-4">
      <section className="h-[820px] min-w-0 max-w-full border bg-white p-3" style={{ width }}><NoteForm /></section>
      <section className="w-[320px] max-w-full space-y-4 rounded border bg-white p-3">
        <MediaHealthDetails media={healthy ? { ...media, status: 'ok', error: null,
          tools: Object.fromEntries(Object.entries(media.tools).map(([key, tool]) => [key, { ...tool, status: 'ok' }])) } : media}
          queue={{ paused: !healthy, reason: healthy ? null : { kind: 'resources', message: '资源不足，队列暂停' }, counts: { queued: 6, running: 1 } }} />
        <ScreenshotCompletionNotice taskId="虚构任务" current completion={{ status: 'partial', total: 3,
          succeeded: 1, failed: 2, items: [{ timestamp: 29, reason: '测试：缓存原片未找到' },
            { timestamp: 82, reason: '测试：媒体环境异常' }] }}
          repair={{ state: 'failed', automatic_attempts: 2, manual: false, message: '自动补图达到上限' }} />
      </section>
    </div><Toaster />
  </main>
}
createRoot(document.getElementById('root')!).render(<MemoryRouter><Harness /></MemoryRouter>)
