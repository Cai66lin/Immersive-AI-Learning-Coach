import { useCallback, useState } from 'react'
import { createRoot } from 'react-dom/client'
import toast, { Toaster } from 'react-hot-toast'
import MarkdownViewer from '../src/pages/HomePage/components/MarkdownViewer'
import History from '../src/pages/HomePage/components/History'
import { useNoteNavigation, type HistoryNavigationContext } from '../src/pages/HomePage/hooks/useNoteNavigation'
import { useTaskStore, type Task } from '../src/store/taskStore'
import { useChatStore } from '../src/store/chatStore'
import { readingPositions, flushReadingPositions } from '../src/store/readingPosition'
import { flushChatPersistence } from '../src/store/chatStore/persistence'
import '../src/index.css'

const content = (name: string) => Array.from({ length: 40 }, (_, i) => `## ${name}章节${i + 1}\n\n${`${name}第${i + 1}段，这是用于验证阅读定位和窗口宽度变化的独立虚构文字。`.repeat(12)}\n`).join('\n')
function sample(id: string, title: string): Task {
  return {
    id, status: 'SUCCESS', createdAt: '2026-10-08', generation: 1,
    markdown: ['v1', 'v2'].map((ver_id, i) => ({ ver_id, content: content(`${id}${ver_id}`), style: 'detailed', model_name: '测试模型', created_at: `2026-10-0${i + 7}`, generation: 1 })),
    audioMeta: { title, cover_url: '', duration: 400, file_path: '', platform: 'local', raw_info: null, video_id: id },
    transcript: { full_text: '测试原文', language: 'zh', raw: null, segments: Array.from({ length: 50 }, (_, i) => ({ start: i * 8, end: (i + 1) * 8, text: `${id}原文第${i}段。`.repeat(10) })) },
    formData: { video_url: 'https://example.test/video', platform: 'local', quality: 'fast', model_name: '测试模型', provider_id: '测试供应商', link: false, screenshot: false },
  }
}
await useTaskStore.persist.rehydrate()
if (!useTaskStore.getState().tasks.some(task => task.id === 'a')) {
  useTaskStore.setState({ tasks: [sample('a', '第一篇'), sample('b', '匹配第二篇'), sample('c', '匹配第三篇')], currentTaskId: 'a', groups: [{ id: 'g', kind: 'manual', name: '隔离验收分组' }], assignments: { a: 'g', b: 'g', c: 'g' }, groupOrder: { g: ['a', 'b', 'c'] } })
}

/** 仅暴露本页的虚构数据，浏览器测试使用新上下文，不打开桌面安装实例。 */
Object.assign(window, { navigationHarness: { task: useTaskStore, chat: useChatStore, reading: readingPositions,
  flush: () => { flushReadingPositions(); flushChatPersistence() },
  dismissNotifications: () => toast.remove(),
} })

function Harness() {
  const [context, setContext] = useState<HistoryNavigationContext>({ search: '', blocked: false })
  const onContext = useCallback((next: HistoryNavigationContext) => setContext(previous => previous.search === next.search && previous.blocked === next.blocked ? previous : next), [])
  const navigation = useNoteNavigation(context)
  return <div className="flex h-screen min-h-0 w-full overflow-hidden">
    <aside className="h-full w-[280px] shrink-0 border-r"><History onNavigationContextChange={onContext} /></aside>
    <main className="h-full min-w-0 flex-1 p-3"><MarkdownViewer status="success" navigation={navigation} /></main>
    <Toaster />
  </div>
}
createRoot(document.getElementById('root')!).render(<Harness />)
