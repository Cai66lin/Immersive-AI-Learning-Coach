import React from 'react'
import { createRoot } from 'react-dom/client'
import { Toaster } from 'react-hot-toast'
import History from '../src/pages/HomePage/components/History'
import TaskQueueControls from '../src/pages/HomePage/components/TaskQueueControls'
import { useTaskStore, type Task } from '../src/store/taskStore'
import { flushTaskPersistence } from '../src/store/taskStore/persistence'
import '../src/index.css'

/** 仅在独立浏览器源中保存虚构笔记，浏览器验收屏蔽全部实际后台接口。 */
function sample(id: string, status: Task['status']): Task {
  return { id, generation: 1, status, createdAt: '2026-10-14',
    markdown: [{ ver_id: `${id}-v1`, generation: 1, content: `# 虚构正文${id}`, model_name: '测试模型', style: '', created_at: '2026-10-14' }],
    audioMeta: { title: `虚构任务${id}完整名称，长文本自适应验收`, cover_url: '', duration: 0, file_path: '', platform: 'local', raw_info: null, video_id: id },
    transcript: { full_text: '', language: '', raw: null, segments: [] },
    queue: { generation: 1, state: status === 'SUCCESS' ? 'succeeded' : status === 'FAILED' ? 'failed' : 'queued', paused: false,
      can_pause: !['SUCCESS', 'FAILED'].includes(status), can_resume: false },
    formData: { video_url: `https://example.test/${id}`, platform: 'local', quality: 'fast', model_name: '测试模型', provider_id: '测试提供者' } }
}

await useTaskStore.persist.rehydrate()
function reset() {
  useTaskStore.setState({ tasks: [sample('a', 'SUCCESS'), sample('b', 'PENDING'), sample('c', 'FAILED'), sample('d', 'PENDING')],
    groups: [{ id: 'first', kind: 'manual', name: '第一组虚构验收' }, { id: 'second', kind: 'manual', name: '第二组虚构验收' }],
    assignments: { a: 'first', b: 'first', c: 'second', d: 'second' }, groupOrder: { first: ['a', 'b'], second: ['c', 'd'] }, currentTaskId: 'a' })
}
if (!useTaskStore.getState().tasks.length) reset()
Object.assign(window, { taskControlHarness: { store: useTaskStore, reset, flushTaskPersistence } })

function Harness() {
  return <main className="flex h-screen min-h-0 flex-col gap-3 bg-white p-3">
    <p>仅虚构任务与独立源，不操作已安装版数据</p>
    <TaskQueueControls />
    <div className="min-h-0 flex-1"><History /></div>
    <Toaster />
  </main>
}
createRoot(document.getElementById('root')!).render(<Harness />)
