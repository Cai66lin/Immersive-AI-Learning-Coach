import { useEffect, useMemo, useRef, useState } from 'react'
import { learningAgent as api } from '@/services/learningAgent'
import { useLearningAgentStore } from '@/store/learningAgentStore'
import { useNoteRepository } from '@/store/noteRepository'
import { noteEditing } from '@/store/noteRepository/editing'
import { useTaskStore } from '@/store/taskStore'
import type { Answer, Course, KnowledgeSummaryDraft } from '@/store/learningAgentStore/types'
import MarkdownViewer from '@/pages/HomePage/components/MarkdownViewer'
import { exportKnowledgeNotesToFolder } from '@/pages/HomePage/utils/markdownExport'
import KnowledgeSummary, { NoteTaskList } from './KnowledgeSummary'
import { CourseMonitorEntry } from './CourseMonitor'
import { scrollKnowledgeTarget } from '@/store/learningAgentStore/presentation'


export default function KnowledgeSummaryReader({ courseId, moduleId, noteId, anchor, onReturn }: {
  courseId: string; moduleId?: string; noteId?: string; anchor?: string; onReturn: () => void
}) {
  const state = useLearningAgentStore()
  const [view, setView] = useState<KnowledgeSummaryDraft | null>(null)
  const [course, setCourse] = useState<Course | null>(null)
  const [selected, select] = useState(moduleId ?? ''), [reviewing, review] = useState(false)
  const [answer, edit] = useState<Answer>({}), [busy, setBusy] = useState(false), [message, setMessage] = useState('')
  const lifecycle = useRef({ mounted: true, epoch: 0, reading: 0, working: false })
  const writable = (value: Course | null) => value?.id === courseId && !value.readonly &&
    !['paused', 'failed', 'uncertain'].includes(value.status)
  const canEdit = view?.course_id === courseId && writable(course)
  const beforeSubmit = async () => {
    const epoch = lifecycle.current.epoch
    const current = await api.course(courseId).catch(() => null)
    if (!lifecycle.current.mounted || lifecycle.current.epoch !== epoch) return false
    const sameCourse = current?.id === courseId ? current : null
    setCourse(sameCourse)
    return writable(sameCourse)
  }
  const load = useMemo(() => async () => {
    const token = ++lifecycle.current.reading
    const epoch = lifecycle.current.epoch
    try {
      const [result, current] = await Promise.all([api.knowledgeNotes(courseId), api.course(courseId).catch(() => null)])
      if (!lifecycle.current.mounted || lifecycle.current.epoch !== epoch || lifecycle.current.reading !== token) return
      if (result.course_id !== courseId) throw new Error('课程身份不一致')
      setView(result)
      setCourse(current?.id === courseId ? current : null)
      if (noteId) select(result.published.find(row => row.note_id === noteId)?.module_id || '')
      useLearningAgentStore.getState().restoreNotesWrite(result)
      const draft = useLearningAgentStore.getState().notesDraft
      if (draft?.courseId === courseId) edit(previous => ({ ...previous, documents: draft.documents.map(row => ({ module_id: row.module_id, markdown: row.markdown })) }))
      setMessage('')
    } catch { if (lifecycle.current.mounted && lifecycle.current.epoch === epoch && lifecycle.current.reading === token) setMessage('知识笔记读取未完成，请刷新重试') }
  }, [courseId, noteId])
  useEffect(() => {
    const active = lifecycle.current
    active.mounted = true
    active.working = false
    setBusy(false)
    setView(null); setCourse(null); review(false); edit({})
    void load()
    return () => { active.mounted = false; active.epoch++ }
  }, [load])
  useEffect(() => {
    if (state.notesDraft?.courseId === courseId && state.notesDraft.revision !== view?.revision && !state.notesDraft.dirty)
      void load()
  }, [state.notesDraft?.courseId, state.notesDraft?.revision, state.notesDraft?.dirty, courseId, view?.revision, load])
  const open = useMemo(() => async (module: string) => {
    if (lifecycle.current.working) return
    lifecycle.current.working = true
    setBusy(true)
    const token = lifecycle.current.epoch
    try {
      if (!(await useLearningAgentStore.getState().saveNotesDraft())) throw new Error('待审修改尚未保存，请先完成保存')
      await noteEditing.settle()
      const document = view?.published.find(row => row.module_id === module)
      if (!document) { if (lifecycle.current.mounted && lifecycle.current.epoch === token) select(module); return }
      await useNoteRepository.getState().refresh()
      const loaded = await useNoteRepository.getState().load(document.note_id)
      if (!loaded?.head) throw new Error('知识正文暂不可读，请刷新后重试')
      if (lifecycle.current.mounted && lifecycle.current.epoch === token) {
        useTaskStore.getState().setCurrentTask(document.note_id)
        select(module); review(false)
      }
    } catch (error) { if (lifecycle.current.mounted && lifecycle.current.epoch === token) setMessage(error instanceof Error ? error.message : '正文打开未完成') }
    finally { if (lifecycle.current.mounted && lifecycle.current.epoch === token) { lifecycle.current.working = false; setBusy(false) } }
  }, [view])
  useEffect(() => {
    if (!view || reviewing || !selected) return
    const document = view.published.find(row => row.module_id === selected)
    if (document && useTaskStore.getState().currentTaskId !== document.note_id) void open(selected)
  }, [view, selected, reviewing, open])
  useEffect(() => {
    if (!anchor || typeof document === 'undefined' || !/^[A-Za-z][A-Za-z0-9_-]{0,127}$/.test(anchor)) return
    const timer = setTimeout(() => { const target = document.getElementById(anchor); if (target) scrollKnowledgeTarget(target) }, 100)
    return () => clearTimeout(timer)
  }, [view, selected, anchor])
  const finish = async () => {
    if (busy) return
    setBusy(true)
    const token = lifecycle.current.epoch
    try {
      await noteEditing.settle()
      if (!(await useLearningAgentStore.getState().saveNotesDraft())) throw new Error('待审修改尚未保存，请先完成保存')
      if (lifecycle.current.mounted && lifecycle.current.epoch === token) onReturn()
    } catch (error) { if (lifecycle.current.mounted && lifecycle.current.epoch === token) setMessage(error instanceof Error ? error.message : '保存尚未完成') }
    finally { if (lifecycle.current.mounted && lifecycle.current.epoch === token) setBusy(false) }
  }
  const submit = async (value: Answer) => {
    if (busy || lifecycle.current.working || view?.course_id !== courseId) return
    lifecycle.current.working = true
    setBusy(true)
    const token = lifecycle.current.epoch
    try {
      if (['decide_dispute', 'defer_notes'].includes(value.action || '')) {
        if (!(await beforeSubmit())) return
        const saved = await useLearningAgentStore.getState().submitNotes(courseId, value)
        if (!saved) throw new Error(useLearningAgentStore.getState().notesError || '操作尚未完成，请核对原操作')
        if (!lifecycle.current.mounted || lifecycle.current.epoch !== token) return
        await load()
        if (value.action === 'defer_notes') onReturn()
        else setMessage('处理结果已保存，请审阅当前待更新内容')
      } else {
        const live = await api.knowledgeNotes(courseId)
        if (!lifecycle.current.mounted || lifecycle.current.epoch !== token || live.course_id !== courseId) return
        const pending = useLearningAgentStore.getState().pendingNotesWrite
        if (pending && pending.courseId !== courseId) return
        if (!pending && !(await beforeSubmit())) return
        if (!pending) useLearningAgentStore.getState().editNotesDraft({
          courseId, revision: live.revision, dirty: true, documents: (value.documents ?? []).map(row => ({ ...row,
            revision: live.documents.find(document => document.module_id === row.module_id)?.revision ?? '' })) })
        const saved = await useLearningAgentStore.getState().submitNotes()
        if (!saved) throw new Error(useLearningAgentStore.getState().notesError || '保存待完成，请保留页面重试')
        if (!lifecycle.current.mounted || lifecycle.current.epoch !== token) return
        setView(saved); review(false); edit({}); setMessage('知识笔记已保存')
        await useNoteRepository.getState().refresh()
      }
    } catch (error) { if (lifecycle.current.mounted && lifecycle.current.epoch === token) setMessage(error instanceof Error ? error.message : '操作未完成，请重试') }
    finally { if (lifecycle.current.mounted && lifecycle.current.epoch === token) { lifecycle.current.working = false; setBusy(false) } }
  }
  const exporting = async () => {
    if (busy) return
    setBusy(true)
    try {
      const result = await exportKnowledgeNotesToFolder(courseId)
      if (result) setMessage(`已导出 ${result.documents} 篇及 ${result.images} 张配图：${result.folder}`)
    } catch (error) { setMessage(error instanceof Error ? error.message : '导出未完成') }
    finally { if (lifecycle.current.mounted) setBusy(false) }
  }
  const current = view?.published.find(row => row.module_id === selected)
  return <div className="la-shell">
    <header className="la-header">
      <div className="la-brand">
        <button type="button" disabled={busy} onClick={() => void finish()}>返回课程</button>
        <h1 className="la-reader-title">课程知识笔记</h1>
      </div>
      <div className="la-header-actions">
        <CourseMonitorEntry />
        <button type="button" disabled={busy} onClick={() => void load()}>刷新</button>
        <button type="button" disabled={busy || !view?.published.length} onClick={() => void exporting()}>导出课程MD</button>
      </div>
    </header>
    <main className={`la-main la-page ${reviewing ? 'la-main-review' : ''}`}>
    {(message || state.notesError) && <p role="status">{message || state.notesError}</p>}
    {view && !canEdit && <p role="status">{course ? '请返回课程完成恢复后再编辑或提交。' : '课程状态待核对，请刷新重试。'}</p>}
    {view && !reviewing && <NoteTaskList draft={view} disabled={busy || !canEdit || !!state.pendingNotesWrite} beforeSubmit={beforeSubmit} reload={load} />}
    {!!view?.edit_recoveries?.length && <button type="button" disabled={busy} onClick={async () => {
      setBusy(true)
      try { if (await useLearningAgentStore.getState().saveNotesDraft()) await load() }
      finally { if (lifecycle.current.mounted) setBusy(false) }
    }}>完成草稿保存</button>}
    {state.pendingNotesWrite?.courseId === courseId && <button type="button" disabled={busy}
      onClick={() => void submit({ action: 'confirm_notes' })}>完成待保存更新</button>}
    {!!view?.documents.length && <button type="button" disabled={busy} onClick={() => review(true)}>
      审阅待更新的 {view.documents.length} 篇文章</button>}
    <div className={reviewing ? 'min-w-0' : 'grid min-h-0 gap-4 md:grid-cols-[16rem_1fr]'}>
      <nav aria-label="课程知识目录" hidden={reviewing}><ol>
        {view?.outline.map(document => <li key={document.module_id} className="my-4">
          <button type="button" disabled={busy} onClick={() => void open(document.module_id)}>{document.title}</button>
          {!view.published.some(row => row.module_id === document.module_id) && <small className="la-muted block">随学习形成正文</small>}
          <ol className="ml-4">{document.chapters.map((chapter, index) => <li key={chapter.unit_id}>
            {index + 1}. {chapter.title}<ul className="ml-4">{chapter.sections?.map(section =>
              <li key={section.knowledge_id}>{section.title}</li>)}</ul></li>)}</ol>
        </li>)}
      </ol></nav>
      <section className="min-w-0" onClickCapture={event => {
        if (reviewing) return
        const link = (event.target as Element).closest<HTMLAnchorElement>('a[href^="#"]')
        if (!link || !event.currentTarget.contains(link)) return
        const anchor = link.getAttribute('href')!.slice(1)
        const target = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('[id]')).find(row => row.id === anchor)
        if (target) { event.preventDefault(); event.stopPropagation(); scrollKnowledgeTarget(target) }
      }}>
        {reviewing && view ? <KnowledgeSummary draft={view} answer={answer} edit={value => { if (canEdit && !busy) edit(value) }}
          submit={value => void submit(value)} disabled={busy || !canEdit || !!state.pendingNotesWrite} beforeSubmit={beforeSubmit} reload={load} /> : current ?
          <div className="h-[75vh]"><MarkdownViewer status="success" /></div> : <p>从目录选择已形成的知识笔记。</p>}
      </section>
    </div>
  </main>
  </div>
}
