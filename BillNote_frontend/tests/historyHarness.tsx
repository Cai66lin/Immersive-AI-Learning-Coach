import React, { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Toaster } from 'react-hot-toast'
import { ScrollArea } from '../src/components/ui/scroll-area'
import NoteGroups from '../src/pages/HomePage/components/NoteGroups'
import { useTaskStore, type Task } from '../src/store/taskStore'
import '../src/index.css'

/** 独立浏览器源中的虚构验收数据，不连接真实任务删除或生成入口。 */
function sample(id: string, title: string, url = 'https://example.test/video'): Task {
  return {
    id,
    status: 'SUCCESS',
    markdown: '# 测试正文',
    createdAt: '2026-10-03',
    audioMeta: {
      title,
      cover_url: '',
      duration: 0,
      file_path: '',
      platform: 'local',
      raw_info: null,
      video_id: id,
    },
    transcript: { full_text: '', language: '', raw: null, segments: [] },
    formData: {
      video_url: url,
      platform: 'local',
      link: false,
      screenshot: false,
      quality: 'fast',
      model_name: '',
      provider_id: '',
    },
  }
}
await useTaskStore.persist.rehydrate()
const adaptiveTitles = new URLSearchParams(window.location.search).has('adaptiveTitles')
function reset() {
  useTaskStore.setState({
    tasks: [
      sample(
        'm2',
        adaptiveTitles
          ? '这是用于自适应验收的长中文笔记名称，窄栏省略而宽栏应该完整显示'
          : '手动笔记二'
      ),
      sample(
        'm1',
        adaptiveTitles
          ? 'AdaptiveWidthLongEnglishTitleWithoutSpacesForHistoryPreview'
          : '手动笔记一'
      ),
      ...Array.from({ length: 25 }, (_, i) =>
        sample(
          `a${i + 1}`,
          `这是验收课程的完整公共前缀 P${i + 1}`,
          `https://bilibili.com/video/BV123?p=${i + 1}`
        )
      ),
      sample('u1', '未分组笔记一'),
      sample('u2', '未分组笔记二'),
    ],
    groups: [
      { id: 'manual', kind: 'manual', name: '目标分组' },
      { id: 'empty', kind: 'manual', name: '空分组' },
    ],
    assignments: { m1: 'manual', m2: 'manual' },
    groupOrder: {},
    currentTaskId: null,
  })
}
if (!useTaskStore.getState().tasks.length) reset()

function Harness() {
  const [historyWidth, setHistoryWidth] = useState(440)
  const [selectedIds, setSelected] = useState<Set<string>>(new Set())
  const [preview, setPreview] = useState('未选择')
  const tasks = useTaskStore(state => state.tasks)
  const toggle = (ids: string[]) =>
    setSelected(prev => {
      const next = new Set(prev)
      const remove = ids.every(id => next.has(id))
      ids.forEach(id => (remove ? next.delete(id) : next.add(id)))
      return next
    })
  return (
    <main className="flex h-screen min-h-0 flex-col bg-neutral-50 p-3">
      <div className="mb-2 flex flex-wrap gap-4 text-sm">
        <button onClick={reset}>重置虚构数据</button>
        <span>预览：{preview}</span>
        <span data-test-selection>选择：{[...selectedIds].join(',')}</span>
        {adaptiveTitles && (
          <div className="flex items-center gap-2">
            <span>验收栏宽：</span>
            {[260, 440, 720, 1100].map(width => (
              <button key={width} onClick={() => setHistoryWidth(width)}>
                {width}px
              </button>
            ))}
          </div>
        )}
      </div>
      <ScrollArea
        className="min-h-0 max-w-full flex-1 border bg-white p-2"
        style={{ width: historyWidth }}
      >
        <NoteGroups
          onSelect={setPreview}
          selectedId={preview}
          selectedIds={selectedIds}
          onToggleTask={id => toggle([id])}
          onToggleTasks={toggle}
          onClearSelection={() => setSelected(new Set())}
          onReplaceSelection={ids =>
            setSelected(prev => {
              const next = new Set(ids)
              return prev.size === next.size && [...next].every(id => prev.has(id)) ? prev : next
            })
          }
          onExportSelected={() => setPreview('测试导出入口')}
          selectedCount={selectedIds.size}
          exportableCount={selectedIds.size}
          failedTotal={0}
          onDeleteFailed={() => {}}
        />
      </ScrollArea>
      <output className="text-xs" data-test-order>
        {JSON.stringify(useTaskStore(state => state.groupOrder))}
      </output>
      <span className="text-xs">虚构任务 {tasks.length} 条，不操作真实数据</span>
      <Toaster />
    </main>
  )
}
createRoot(document.getElementById('root')!).render(<Harness />)
