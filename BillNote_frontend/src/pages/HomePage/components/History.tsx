import { useMemo, useState } from 'react'
import NoteGroups from '@/pages/HomePage/components/NoteGroups.tsx'
import { useTaskStore } from '@/store/taskStore'
import { Loader2 } from 'lucide-react'
import { ScrollArea } from '@/components/ui/scroll-area.tsx'
import { toast } from 'react-hot-toast'
import { Modal, Radio } from 'antd'
import { invoke } from '@tauri-apps/api/core'
import { open as openDirDialog } from '@tauri-apps/plugin-dialog'
import {
  MarkdownExportOutcome,
  PreparedDoc,
  getApiBaseURL,
  pickLatestMarkdown,
  prepareDocsToExport,
  sanitizeFileName,
  uniqueMdName,
} from '@/pages/HomePage/utils/markdownExport.ts'
import { resolveTaskDisplayTitle } from '@/pages/HomePage/utils/taskGroups'
import { useHistoryTaskActions } from '../hooks/useHistoryTaskActions'
import type { LearningCandidate } from '@/store/learningAgentStore/types'
import { isProjectDesktop } from '@/utils/apiBase'
import TaskTrashPanel from './TaskTrashPanel'
import { useNoteRepository } from '@/store/noteRepository'
import { projectNote } from '@/store/noteRepository/projection'
import type { NoteResourceMap } from '@/services/noteRepository'

const isDesktop = import.meta.env.VITE_PLATFORM === 'tauri'

/** Rust 命令 list_markdown_files 的返回结构 */
interface ExistingMd {
  name: string
  size: number
  modified: number
}

/** 待导出一份笔记 */
interface ExportItem {
  title: string
  markdown: string
  resourceMaps?: NoteResourceMap[]
}

/** 批量导出时与目标目录发生重名的冲突项 */
interface Conflict {
  name: string // 本次将导出的文件名，如 xx.md
  existing: ExistingMd
}

type ConflictAction = 'overwrite' | 'skip' | 'keep_both'

const ACTION_OPTIONS = [
  { label: '覆盖已有', value: 'overwrite' },
  { label: '跳过本次', value: 'skip' },
  { label: '保留两版', value: 'keep_both' },
]

function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / 1024 / 1024).toFixed(1)} MB`
}

function formatTime(ms: number): string {
  if (!ms) return '—'
  return new Date(ms).toLocaleString('zh-CN', { hour12: false })
}

const History = ({ onNavigationContextChange, onStartLearning }: {
  onNavigationContextChange?: (context: { search: string; blocked: boolean }) => void
  onStartLearning?: (candidate: LearningCandidate) => void
}) => {
  const currentTaskId = useTaskStore(state => state.currentTaskId)
  const setCurrentTask = useTaskStore(state => state.setCurrentTask)
  const tasks = useTaskStore(state => state.tasks)
  const assignments = useTaskStore(state => state.assignments)
  const [trashOpen, setTrashOpen] = useState(false)

  // 选择集合供批量移动与导出共用；导出时只取其中已完成的任务。
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const taskActions = useHistoryTaskActions(ids => setSelectedIds(previous => {
    const next = new Set(previous)
    ids.forEach(id => next.delete(id))
    return next
  }))
  const selectedCount = tasks.filter(t => selectedIds.has(t.id)).length
  const exportableCount = tasks.filter(
    t => selectedIds.has(t.id) && (t.repository ? !!t.repository.headRevisionId : t.status === 'SUCCESS')
  ).length

  // 失败任务（兼容旧数据里 FAILD 拼写与后端 FAILED）
  const failedTasks = useMemo(
    () =>
      tasks.filter(t => {
        const s = String(t.status)
        return s === 'FAILED' || s === 'FAILD'
      }),
    [tasks]
  )

  // 同名覆盖确认面板状态
  const [confirmState, setConfirmState] = useState<{
    dir: string
    conflicts: Conflict[]
    items: ExportItem[]
  } | null>(null)
  const [conflictActions, setConflictActions] = useState<Record<string, ConflictAction>>({})
  // 面板是否正在执行导出（防重复点击）
  const [confirmBusy, setConfirmBusy] = useState(false)
  // 导出过程状态（null=空闲）：用于 busy 锁 + 进度反馈
  const [exporting, setExporting] = useState<null | {
    stage: 'picking' | 'downloading' | 'writing'
    done: number
    total: number
    ok: number
    fail: number
    writeDone?: number
    writeTotal?: number
  }>(null)
  // 最近一次导出结果汇总（只列失败项；成功仅计数）
  const [exportResult, setExportResult] = useState<
    null | {
      total: number
      okCount: number
      failCount: number
      imgOk: number
      imgFail: number
      failures: Array<{
        name: string
        /** 写盘失败原因；为空表示 md 已写出（仅图片失败） */
        writeError?: string | null
        /** 该篇失败图片展示串（下载失败 URL / 写图失败 filename(原因)） */
        failedImages: string[]
      }>
    }
  >(null)

  const toggleTask = (id: string) => {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }
  const toggleTasks = (ids: string[]) => {
    const currentIds = new Set(tasks.map(task => task.id))
    const validIds = ids.filter(id => currentIds.has(id))
    if (validIds.length === 0) return
    setSelectedIds(prev => {
      const next = new Set(prev)
      const allSelected = validIds.every(id => next.has(id))
      for (const id of validIds) {
        if (allSelected) next.delete(id)
        else next.add(id)
      }
      return next
    })
  }

  /** 真正落盘：按计划逐项准备文档并调用 Rust 批量写盘（带阶段进度与结果明细，不静默） */
  const doExport = async (
    dir: string,
    plans: Array<{ item: ExportItem; finalName?: string }>
  ) => {
    if (plans.length === 0) {
      setExporting(null)
      toast('没有可导出的笔记')
      return
    }
    const baseURL = getApiBaseURL()
    setExporting({ stage: 'downloading', done: 0, total: 0, ok: 0, fail: 0 })
    let docs: PreparedDoc[]
    let failedCount = 0
    try {
      const res = await prepareDocsToExport(
        plans.map(p => p.item),
        baseURL,
        p => setExporting({ stage: 'downloading', ...p })
      )
      docs = res.docs
      failedCount = res.failedCount
    } catch (e) {
      console.error('导出：下载/准备图片失败：', e)
      setExporting(null)
      toast.error(`导出失败：${e instanceof Error ? e.message : String(e)}`)
      return
    }

    // 需要“保留两版”的项改名，其余保持默认文件名（覆盖）
    const finalDocs = docs.map((d, i) =>
      plans[i].finalName ? { ...d, md_name: plans[i].finalName as string } : d
    )

    // 逐份写盘：一次只传 1 份 md + 它自己的图片（小 IPC），避免把全部 base64 一次打进
    // Rust 导致 WebView2 IPC 卡死（此前 88 份大负载卡在“正在写入文件”）。
    // 同名图片（跨篇重复引用，内容必同）只在首次携带写入，之后仅保留 md 内 assets/ 引用。
    setExporting(s =>
      s ? { ...s, stage: 'writing' as const, writeDone: 0, writeTotal: finalDocs.length } : s
    )
    const writtenImgs = new Set<string>()
    const failures: Array<{
      name: string
      writeError?: string | null
      failedImages: string[]
    }> = []
    let okCount = 0
    let imgOk = 0
    // 失败图片计数：下载失败用去重集合数（跨篇不重复计），写图失败逐张累加
    let imgFail = failedCount

    for (let i = 0; i < finalDocs.length; i++) {
      const doc = finalDocs[i]
      // 只携带“本批尚未写过”的图片；同名图后续篇不再传（文件已写入 assets/）
      const writeImgs = doc.images.filter(img => {
        if (writtenImgs.has(img.filename)) return false
        writtenImgs.add(img.filename)
        return true
      })
      // 该篇下载失败的图片（绝对 URL，md 中保留原链接）
      const dlFails = doc.failedImages ?? []
      try {
        const out = await invoke<MarkdownExportOutcome>('save_markdown_export', {
          mdPath: `${dir}/${doc.md_name}`,
          markdown: doc.markdown,
          images: writeImgs,
        })
        const rustFails = out.failed ?? []
        const rustFailLabels = rustFails.map(f => `${f.filename}（${f.reason}）`)
        imgOk += out.saved_count
        imgFail += rustFails.length
        // 篇成功 = 写盘成功 且 无任何图片失败（含下载失败/写图失败）
        if (dlFails.length === 0 && rustFails.length === 0) {
          okCount += 1
        } else {
          failures.push({
            name: doc.md_name,
            writeError: null,
            failedImages: [...dlFails, ...rustFailLabels],
          })
        }
      } catch (e) {
        console.error('单份导出失败：', doc.md_name, e)
        failures.push({
          name: doc.md_name,
          writeError: e instanceof Error ? e.message : String(e),
          failedImages: dlFails,
        })
      }
      setExporting(s => (s ? { ...s, writeDone: i + 1 } : s))
    }
    const failCount = failures.length
    setExporting(null)
    setExportResult({
      total: finalDocs.length,
      okCount,
      failCount,
      imgOk,
      imgFail,
      failures,
    })

    if (failCount > 0) {
      toast.success(
        `导出完成：共 ${finalDocs.length} 篇 · 成功 ${okCount} · 失败 ${failCount}` +
          `（图片成功 ${imgOk} · 失败 ${imgFail}）`,
        { duration: 9000 }
      )
      const writeFailures = failures.filter(f => f.writeError)
      if (writeFailures.length > 0) {
        const names = writeFailures.map(f => f.name).join('、')
        toast.error(`写盘失败 ${writeFailures.length} 篇：${names}`, { duration: 8000 })
      }
    } else {
      toast.success(`导出完成：共 ${finalDocs.length} 篇全部成功（含 ${imgOk} 张图片）`, {
        duration: 8000,
      })
    }
  }

  /** 批量导出入口：勾选校验 → 选目录 → 探测同名 → 无冲突直接导出 / 有冲突弹确认（全程有反馈 + busy 锁） */
  const exportSelected = async () => {
    if (exporting) {
      toast('正在导出中，请稍候')
      return
    }
    if (!isDesktop) {
      toast('批量导出仅桌面端(Tauri)可用')
      return
    }
    const selected = tasks.filter(
      t => (t.repository ? !!t.repository.headRevisionId : t.status === 'SUCCESS') && selectedIds.has(t.id)
    )
    if (selected.length === 0) {
      toast.error('未勾选任务：请先在列表勾选要导出的「已完成」笔记')
      return
    }

    // 取每份要导出的正文（多版本取最新）；文件名与分组列表显示一致（自动合集团内去前缀）
    const loaded = await Promise.all(selected.map(async task => {
      if (!task.repository) return task
      const cache = useNoteRepository.getState()
      const detail = await cache.load(task.id)
      const note = useNoteRepository.getState().notes[task.id]
      if (!detail || !note || detail.head !== note.head) throw new Error('已提交版本发生变化，请重新核对导出')
      return projectNote(note, detail)
    })).catch(() => null)
    if (!loaded) { toast.error('笔记正文或当前修订无法核验，未导出'); return }
    const items: ExportItem[] = loaded
      .map(t => ({
        title: resolveTaskDisplayTitle(t, tasks, assignments),
        markdown: t.repository && Array.isArray(t.markdown) ? t.markdown.find(version => version.ver_id === t.repository?.headRevisionId)?.content ?? '' : pickLatestMarkdown(t.markdown),
        resourceMaps: Array.isArray(t.markdown) ? t.markdown.find(version => version.ver_id === t.repository?.headRevisionId)?.resourceMaps : undefined,
      }))
      .filter(item => item.markdown && item.markdown.trim().length > 0)
    if (items.length === 0) {
      toast.error('选中的笔记没有可导出的 Markdown 内容')
      return
    }

    setExporting({ stage: 'picking', done: 0, total: 0, ok: 0, fail: 0 })
    let targetDir: string | null = null
    try {
      targetDir = await openDirDialog({ directory: true })
    } catch (err) {
      console.error('打开目录选择失败：', err)
      setExporting(null)
      toast.error(`打开目录选择失败：${err instanceof Error ? err.message : String(err)}`)
      return
    }
    if (!targetDir) {
      setExporting(null)
      toast('已取消导出')
      return
    }

    try {
      // 探测目标目录已有 .md
      const existing = await invoke<ExistingMd[]>('list_markdown_files', {
        targetDir,
      })
      const byName = new Map(existing.map(e => [e.name.toLowerCase(), e]))

      const conflicts: Conflict[] = []
      for (const item of items) {
        const name = `${sanitizeFileName(item.title)}.md`
        const hit = byName.get(name.toLowerCase())
        if (hit) conflicts.push({ name, existing: hit })
      }

      if (conflicts.length === 0) {
        await doExport(targetDir, items.map(item => ({ item })))
        setSelectedIds(new Set())
        return
      }

      // 存在同名 → 弹确认面板（默认逐项“覆盖已有”）
      const initActions: Record<string, ConflictAction> = {}
      conflicts.forEach(c => {
        initActions[c.name] = 'overwrite'
      })
      setConflictActions(initActions)
      setExporting(null) // 等待用户决定；doExport 会重新进入进度态
      setConfirmState({ dir: targetDir, conflicts, items })
    } catch (err) {
      console.error('导出前探测目录失败：', err)
      setExporting(null)
      toast.error(`批量导出失败：${err instanceof Error ? err.message : String(err)}`)
    }
  }

  /** 确认面板“继续导出”：按每个冲突的动作组装导出计划 */
  const confirmExport = async () => {
    if (!confirmState || confirmBusy) return
    setConfirmBusy(true)
    try {
      const { dir, conflicts, items } = confirmState
      const conflictNames = new Set(conflicts.map(c => c.name))

      // 目录里所有现有文件名（含非冲突的 .md），供唯一化避让
      const existingAll = new Set<string>()
      conflicts.forEach(c => existingAll.add(c.existing.name))
      const listNames = await invoke<ExistingMd[]>('list_markdown_files', { targetDir: dir })
      listNames.forEach(e => existingAll.add(e.name))

      // 本次最终会用到的名字集合（避免自身互相撞名）
      const plannedNames = new Set<string>()
      const plans: Array<{ item: ExportItem; finalName?: string }> = []
      let skippedCount = 0
      let renamedCount = 0

      const pushPlan = (item: ExportItem, baseName: string | undefined) => {
        if (!baseName) {
          plans.push({ item })
          return
        }
        // 若 baseName 与现有/本次目标冲突则唯一化（正常只会命中 keep_both）
        const finalName = uniqueMdName(baseName, new Set([...existingAll, ...plannedNames]))
        plannedNames.add(finalName.toLowerCase())
        if (finalName !== baseName) renamedCount++
        plans.push({ item, finalName })
      }

      for (const item of items) {
        const name = `${sanitizeFileName(item.title)}.md`
        if (!conflictNames.has(name)) {
          pushPlan(item, undefined) // 无冲突，保持原名直接写
          continue
        }
        const action = conflictActions[name] ?? 'overwrite'
        if (action === 'skip') {
          skippedCount++
          continue
        }
        if (action === 'keep_both') {
          pushPlan(item, name) // 冲突名会在 uniqueMdName 里被改成副本
          continue
        }
        // overwrite：保持原名（Rust 端会覆盖同目录同名文件）
        pushPlan(item, undefined)
      }

      await doExport(dir, plans)

      if (skippedCount > 0 || renamedCount > 0) {
        const bits: string[] = []
        if (skippedCount > 0) bits.push(`跳过 ${skippedCount} 份（保留目录已有文件）`)
        if (renamedCount > 0) bits.push(`${renamedCount} 份另存为副本（避免覆盖）`)
        toast(bits.join('；'), { duration: 6000 })
      }
      setConfirmState(null)
      setSelectedIds(new Set())
    } catch (err) {
      console.error('批量导出失败：', err)
      toast.error(`批量导出失败：${err instanceof Error ? err.message : String(err)}`)
    } finally {
      setConfirmBusy(false)
    }
  }

  const setAllAction = (action: ConflictAction) => {
    if (!confirmState) return
    const next: Record<string, ConflictAction> = {}
    confirmState.conflicts.forEach(c => {
      next[c.name] = action
    })
    setConflictActions(next)
  }

  /** 导出阶段文案（供进度条展示） */
  const exportStageText = (e: NonNullable<typeof exporting>) => {
    if (e.stage === 'picking') return '请选择导出目录…'
    if (e.stage === 'downloading')
      return `正在下载图片 ${e.done}/${e.total}（成功 ${e.ok} · 失败 ${e.fail}）`
    return e.writeTotal ? `正在写入文件 ${e.writeDone ?? 0}/${e.writeTotal}` : '正在写入文件…'
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-col gap-3 overflow-hidden px-2.5 py-1.5">
      {isProjectDesktop && <TaskTrashPanel open={trashOpen} onClose={() => setTrashOpen(false)} />}

      {/* 导出进度反馈（避免“点了没反应”） */}
      {exporting && (
        <div className="flex flex-col gap-1.5 rounded-md border border-blue-200 bg-blue-50 px-3 py-2 text-sm text-blue-800">
          <div className="flex items-center gap-2">
            <Loader2 className="h-4 w-4 shrink-0 animate-spin" />
            <span className="min-w-0">{exportStageText(exporting)}</span>
          </div>
          {exporting.stage === 'downloading' && exporting.total > 0 && (
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-blue-200">
              <div
                className="h-full bg-blue-500 transition-all"
                style={{ width: `${Math.round((exporting.done / exporting.total) * 100)}%` }}
              />
            </div>
          )}
        </div>
      )}

      <ScrollArea className="min-h-0 w-full flex-1 [&>[data-slot=scroll-area-viewport]>div]:h-full">
        <NoteGroups
          onOpenTrash={isProjectDesktop ? () => setTrashOpen(true) : undefined}
          onNavigationContextChange={onNavigationContextChange}
          onStartLearning={onStartLearning}
          onSelect={setCurrentTask}
          selectedId={currentTaskId}
          selectedIds={selectedIds}
          onToggleTask={toggleTask}
          onToggleTasks={toggleTasks}
          onClearSelection={() => setSelectedIds(new Set())}
          onReplaceSelection={ids => setSelectedIds(previous => {
            const valid = new Set(tasks.map(task => task.id))
            const next = new Set(ids.filter(id => valid.has(id)))
            return previous.size === next.size && [...next].every(id => previous.has(id)) ? previous : next
          })}
          interactionBlocked={taskActions.blocked || confirmState !== null || exportResult !== null || exporting !== null}
          onTaskAction={(action, ids, visibleIds) => {
            const hidden = ids.filter(id => !visibleIds.includes(id)).length
            void taskActions.begin(action, ids, hidden, undefined, false, visibleIds)
          }}
          onExportSelected={exportSelected}
          selectedCount={selectedCount}
          exportableCount={exportableCount}
          failedTotal={failedTasks.length}
          exporting={exporting !== null}
        />
      </ScrollArea>

      {/* 同名文件覆盖确认 */}
      <Modal
        title="目标目录已存在同名文件"
        open={confirmState !== null}
        onOk={confirmExport}
        okText="继续导出"
        cancelText="取消"
        okButtonProps={{ disabled: confirmBusy }}
        onCancel={() => {
          if (!confirmBusy) setConfirmState(null)
        }}
        width={680}
      >
        {confirmState && (
          <div className="flex flex-col gap-3 py-1">
            <p className="text-sm text-neutral-600">
              将导出到：<span className="font-mono text-xs">{confirmState.dir}</span>
            </p>
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="text-neutral-500">批量设置：</span>
              <Radio.Group
                size="small"
                defaultValue="overwrite"
                onChange={e => setAllAction(e.target.value as ConflictAction)}
                options={[
                  { label: '全部覆盖已有', value: 'overwrite' },
                  { label: '全部保留两版', value: 'keep_both' },
                  { label: '全部跳过本次', value: 'skip' },
                ]}
              />
            </div>
            <div className="max-h-[300px] overflow-y-auto rounded-md border border-neutral-200">
              {confirmState.conflicts.map(c => (
                <div
                  key={c.name}
                  className="flex flex-col gap-1 border-b border-neutral-100 px-3 py-2 text-sm last:border-b-0"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-xs text-neutral-800">{c.name}</span>
                    <span className="shrink-0 text-xs text-neutral-400">
                      目录已有 {formatBytes(c.existing.size)} · {formatTime(c.existing.modified)}
                    </span>
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs text-neutral-500">
                      本次将导出同名新文件（来自所选笔记）
                    </span>
                    <Radio.Group
                      size="small"
                      value={conflictActions[c.name] ?? 'overwrite'}
                      onChange={e =>
                        setConflictActions(prev => ({
                          ...prev,
                          [c.name]: e.target.value as ConflictAction,
                        }))
                      }
                      options={ACTION_OPTIONS}
                    />
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </Modal>

      {taskActions.nodes}

      {/* 导出结果（先汇总，只列失败项；图片缺失也算失败） */}
      <Modal
        title="导出结果"
        open={exportResult !== null}
        footer={null}
        onCancel={() => setExportResult(null)}
        width={680}
      >
        {exportResult && (
          <div className="flex flex-col gap-3 py-1">
            {/* 汇总：篇数 */}
            <div className="flex flex-wrap items-center gap-x-6 gap-y-1 rounded-md border border-neutral-200 bg-neutral-50 px-3 py-2 text-sm">
              <span>共 {exportResult.total} 篇</span>
              <span className="text-green-600">成功 {exportResult.okCount} 篇</span>
              <span className={exportResult.failCount > 0 ? 'font-medium text-red-600' : ''}>
                失败 {exportResult.failCount} 篇
              </span>
            </div>
            {/* 汇总：图片成功(整段绿)/失败(红或灰) */}
            <div className="flex flex-wrap items-center gap-x-6 gap-y-1 rounded-md border border-neutral-200 bg-neutral-50 px-3 py-2 text-sm">
              <span className="flex items-center gap-6">
                <span>图片：</span>
                <span className="text-green-600">成功 {exportResult.imgOk} 张</span>
                <span
                  className={
                    exportResult.imgFail > 0 ? 'font-medium text-red-600' : 'text-neutral-400'
                  }
                >
                  失败 {exportResult.imgFail} 张
                </span>
              </span>
            </div>

            {exportResult.failures.length === 0 ? (
              <div className="rounded-md border border-green-200 bg-green-50 px-3 py-2 text-sm text-green-700">
                全部导出成功。
              </div>
            ) : (
              <div className="flex flex-col gap-2">
                <div className="text-sm text-neutral-600">
                  以下 {exportResult.failures.length} 篇未完整导出（含图片失败）：
                </div>
                <div className="max-h-[320px] overflow-y-auto rounded-md border border-neutral-200">
                  {exportResult.failures.map((f, idx) => (
                    <div
                      key={idx}
                      className="flex flex-col gap-1 border-b border-neutral-100 px-3 py-2 text-sm last:border-b-0"
                    >
                      <div className="flex items-center gap-2">
                        <span className="shrink-0 font-medium text-red-600">
                          {f.writeError ? '写盘失败' : '图片缺失'}
                        </span>
                        <span className="min-w-0 flex-1 truncate font-mono text-xs">{f.name}</span>
                      </div>
                      {f.writeError ? (
                        <div className="text-xs text-red-500">原因：{f.writeError}</div>
                      ) : (
                        <div className="text-xs text-neutral-500">
                          文件已写出，但以下图片导出失败（md 中保留原链接）：
                        </div>
                      )}
                      {f.failedImages.length > 0 && (
                        <div className="flex max-h-[130px] flex-col gap-0.5 overflow-y-auto pl-1">
                          {f.failedImages.map((img, i2) => (
                            <span
                              key={i2}
                              className="font-mono text-[11px] break-all text-red-500"
                            >
                              · {img}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </Modal>
    </div>
  )
}

export default History
