import type { Answer, KnowledgeSummaryDraft } from '@/store/learningAgentStore/types'
import { useLearningAgentStore } from '@/store/learningAgentStore'
import { knowledgeSections, knowledgeLink, markdownTargets } from '@/utils/knowledgeMarkdown'
import Content from './Content'
import { scrollKnowledgeTarget } from '@/store/learningAgentStore/presentation'
import { useEffect, useRef, useState } from 'react'
import MarkdownDiff from './MarkdownDiff'
import { noteRepository } from '@/services/noteRepository'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'


export function NoteTaskList({ draft, disabled, reload, beforeSubmit }: {
  draft: KnowledgeSummaryDraft; disabled: boolean; reload?: () => Promise<void>; beforeSubmit?: () => Promise<boolean>
}) {
  const [working, setWorking] = useState(false), [message, setMessage] = useState('')
  const [feedbackInput, setFeedback] = useState<{ courseId: string; text: string } | null>(null)
  const localFeedback = useLearningAgentStore.getState().notesDraft
  const feedbackConflict = useLearningAgentStore(state => state.notesFeedbackConflict)
  const feedback = feedbackInput?.courseId === draft.course_id ? feedbackInput.text :
    localFeedback?.courseId === draft.course_id && localFeedback.feedback !== undefined ? localFeedback.feedback :
      draft.feedback_recovery?.text || (draft.feedback_draft?.status === 'draft' ? draft.feedback_draft.text : '')
  const lifecycle = useRef({ mounted: true, epoch: 0, working: false })
  useEffect(() => {
    const active = lifecycle.current
    active.mounted = true
    active.working = false
    setWorking(false)
    setMessage('')
    return () => { active.mounted = false; active.epoch++ }
  }, [draft.course_id])
  const decide = async (id: string, action: string) => {
    if (lifecycle.current.working || disabled) return
    lifecycle.current.working = true
    const epoch = lifecycle.current.epoch
    setWorking(true)
    setMessage(action === 'organize_notes' ? '正在整理，请稍候…' : '正在保存当前草稿…')
    try {
      if (action === 'refresh_feedback') {
        await (reload ? reload() : useLearningAgentStore.getState().refresh())
        if (lifecycle.current.mounted && lifecycle.current.epoch === epoch) setMessage('待审内容已刷新，请核对后保存反馈')
        return
      }
      const allowed = !beforeSubmit || await beforeSubmit()
      if (!lifecycle.current.mounted || lifecycle.current.epoch !== epoch) return
      if (!allowed) { setMessage('请返回课程恢复后继续整理'); return }
      const recovering = action === 'recover_feedback'
      const result = recovering ? await useLearningAgentStore.getState().recoverNotesFeedback(draft.course_id,
        draft.revision, draft.feedback_draft?.operation_id || null) : await useLearningAgentStore.getState().submitNotes(draft.course_id, { action, task_id: id,
        ...(action === 'organize_notes' ? { proposal_revision: draft.revision,
          ...(feedback.trim() ? { feedback } : {}) } : {}) })
      if (lifecycle.current.mounted && lifecycle.current.epoch === epoch) {
        setMessage(result ? recovering ? '反馈已保存' : '整理任务已保存' : useLearningAgentStore.getState().notesError || '操作待核对')
        if (result && action === 'organize_notes') setFeedback({ courseId: draft.course_id, text: '' })
        if (result && !recovering) { await reload?.(); await useLearningAgentStore.getState().refresh() }
      }
    } catch { if (lifecycle.current.mounted && lifecycle.current.epoch === epoch) setMessage('操作待核对，请保留当前任务后重试') }
    finally {
      if (lifecycle.current.mounted && lifecycle.current.epoch === epoch) { lifecycle.current.working = false; setWorking(false) }
    }
  }
  const tasks = draft.tasks?.filter(task => task.status !== 'proposed' || task.repairable) || []
  const conflict = feedbackConflict?.courseId === draft.course_id
  if (!tasks.length && !message && !conflict) return null
  return <section aria-label="待整理知识笔记" className="la-note-tasks my-4 space-y-3 rounded border p-4">
    <h2>{!tasks.length ? '整理状态' : tasks.every(task => task.status === 'proposed') ? '补充整理' : '待整理知识笔记'}</h2>
    {(!!tasks.length || conflict) && <details><summary>填写整理反馈</summary><label className="block">具体问题
      <textarea aria-label="整理反馈" rows={3} className="la-note-feedback mt-1 w-full rounded border p-2" disabled={disabled || working}
        value={feedback} placeholder="需要核对或调整的具体内容" onChange={event => {
          const value = event.target.value
          setFeedback({ courseId: draft.course_id, text: value })
          const state = useLearningAgentStore.getState(), local = state.notesDraft
          state.editNotesDraft({ ...(local?.courseId === draft.course_id ? local : {
            courseId: draft.course_id, revision: draft.revision, documents: [] }), feedback: value, dirty: true })
        }} />
    </label></details>}
    {conflict && <aside role="alert" className="space-y-2">
      <p>反馈保存版本已变化，当前输入已保留。请先核对待审内容和已存反馈。</p>
      <details><summary>当前已存反馈</summary><p className="whitespace-pre-wrap">{draft.feedback_draft?.text || '尚无已存反馈'}</p></details>
      <div className="la-row">
        <button type="button" disabled={disabled || working} onClick={() => void decide('', 'refresh_feedback')}>刷新待审内容</button>
        <button type="button" disabled={disabled || working} onClick={() => void decide('', 'recover_feedback')}>按当前版本重新保存反馈</button>
      </div>
    </aside>}
    {tasks.map(task => <div key={task.id} className="la-row"><p>{task.title}</p>
      <button type="button" disabled={disabled || working} onClick={() => void decide(task.id,
        task.active ? 'defer_note_task' : 'organize_notes')}>
        {task.active ? '保存当前草稿，先继续学习' : '补整理'}</button>
    </div>)}
    {message && <p role="status">{message}</p>}
  </section>
}


export default function KnowledgeSummary({ draft, answer, edit, submit, disabled, readonly = false, reload, beforeSubmit }: {
  draft: KnowledgeSummaryDraft; answer: Answer; edit: (value: Answer) => void
  submit: (value: Answer) => void; disabled: boolean; readonly?: boolean; reload?: () => Promise<void>; beforeSubmit?: () => Promise<boolean>
}) {
  const [message, setMessage] = useState(''), [rebasing, setRebasing] = useState(false)
  const [activeModule, setActiveModule] = useState(draft.documents[0]?.module_id || '')
  const [tab, setTab] = useState('body')
  const [documentsOpen, setDocumentsOpen] = useState(() => typeof window === 'undefined' || !window.matchMedia || !window.matchMedia('(max-width: 1100px)').matches)
  const [preview, setPreview] = useState<{ title: string; markdown: string; anchor: string; pending: boolean } | null>(null)
  const [previewWarning, setPreviewWarning] = useState('')
  const previewRoot = useRef<HTMLDivElement | null>(null)
  const previewOrigin = useRef<HTMLElement | null>(null)
  const previewRequest = useRef({ generation: 0 })
  useEffect(() => { const active = previewRequest.current; setPreview(null); return () => { active.generation++ } }, [draft.course_id, draft.revision])
  useEffect(() => {
    const root = previewRoot.current
    if (!root || !preview) return
    root.focus()
    const target = Array.from(root.querySelectorAll<HTMLElement>('[id]')).find(row => row.id === preview.anchor)
    setPreviewWarning(target || !preview.anchor ? '' : '章节位置已变化，请核对这条引用')
    if (target) scrollKnowledgeTarget(target, root)
  }, [preview])
  const activeId = draft.documents.some(row => row.module_id === activeModule) ? activeModule : draft.documents[0]?.module_id
  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return
    const media = window.matchMedia('(max-width: 1100px)')
    const change = () => setDocumentsOpen(!media.matches)
    change(); media.addEventListener('change', change)
    return () => media.removeEventListener('change', change)
  }, [])
  const selected = answer.selected_modules ?? draft.documents.map(row => row.module_id)
  const values = draft.documents.map(row => ({ module_id: row.module_id,
    markdown: answer.documents?.find(value => value.module_id === row.module_id)?.markdown ??
      draft.edit_recoveries?.find(value => value.module_id === row.module_id)?.command.markdown ?? row.markdown }))
  const targets = new Map((draft.reference_targets || []).map(row => [row.note_id, row.anchors]))
  for (const row of draft.published) targets.set(row.note_id, row.structure.anchors)
  for (const row of draft.documents.filter(row => selected.includes(row.module_id)))
    targets.set(row.note_id, knowledgeSections(values.find(value => value.module_id === row.module_id)!.markdown).map(section => section.anchor).filter(Boolean))
  const referenceIssues = values.flatMap(row => markdownTargets(row.markdown).flatMap(link => {
    const target = !link.image && knowledgeLink(link.target)
    if (!target) return []
    const anchors = targets.get(target.noteId)
    if (anchors?.includes(target.anchor)) return []
    const pending = draft.documents.some(document => document.note_id === target.noteId)
    return [{ moduleId: row.module_id, line: row.markdown.slice(0, link.linkStart).split('\n').length,
      message: anchors ? '引用章节不存在，请核对知识位置' : pending ? '请同时选择引用的关联文档' : '引用目标尚无可用正文，请修正链接或点击补整理' }]
  }))
  const change = (moduleId: string, markdown: string) => {
    if (answer.notes_operation_id) return
    const changed = values.map(row => row.module_id === moduleId ? { ...row, markdown } : row)
    edit({ ...answer, documents: changed, proposal_revision: draft.revision })
    useLearningAgentStore.getState().editNotesDraft({ courseId: draft.course_id, revision: draft.revision,
      documents: changed.map(row => ({ ...row, revision: draft.documents.find(document => document.module_id === row.module_id)!.revision })), dirty: true })
  }
  const choose = (moduleId: string, checked: boolean) => edit({ ...answer,
    selected_modules: checked ? [...selected, moduleId] : selected.filter(id => id !== moduleId) })
  const openNote = async (noteId: string, anchor: string) => {
    if (!preview && typeof window !== 'undefined') previewOrigin.current = window.document.activeElement as HTMLElement | null
    const request = ++previewRequest.current.generation
    const pending = draft.documents.find(row => row.note_id === noteId)
    if (pending) {
      setPreview({ title: pending.structure.title, markdown: values.find(row => row.module_id === pending.module_id)!.markdown, anchor, pending: true })
      return
    }
    try {
      const saved = await noteRepository.detail(noteId)
      const head = saved.revisions.find(row => row.id === saved.head)
      if (saved.trashed || !head) throw new Error('missing')
      if (request === previewRequest.current.generation) setPreview({ title: String(head.payload.source.title || '关联知识'), markdown: head.payload.markdown, anchor, pending: false })
    } catch { if (request === previewRequest.current.generation) setMessage('关联知识暂不可读，请核对引用目标') }
  }
  const blocked = disabled || readonly || !!answer.notes_operation_id || rebasing || !!draft.edit_recoveries?.length
  return <article className="la-activity la-review-workspace">
    <NoteTaskList draft={draft} disabled={blocked} reload={reload} beforeSubmit={beforeSubmit} />
    <p className="la-eyebrow">把知识整理成文章</p>
    <h1>审阅知识笔记更新</h1>
    {message && <p role="status">{message}</p>}
    {!!draft.edit_recoveries?.length && !readonly && <button type="button" disabled={disabled || rebasing}
      onClick={async () => {
        setRebasing(true)
        try {
          if (!(await useLearningAgentStore.getState().saveNotesDraft())) throw new Error('save_pending')
          if (reload) await reload(); else await useLearningAgentStore.getState().refresh()
        } catch { setMessage('原草稿保存尚未完成，请保留输入并重试') }
        finally { setRebasing(false) }
      }}>完成草稿保存</button>}
    <div className={`la-review-layout ${draft.documents.length > 1 ? '' : 'la-review-one-document'}`}>
    <details className="la-review-documents" open={documentsOpen} onToggle={event => setDocumentsOpen(event.currentTarget.open)}><summary>本次更新 · {draft.documents.length} 篇</summary>
      <nav aria-label="待审文档">{draft.documents.map(document => <div key={document.module_id} className="la-review-document">
        <input type="checkbox" aria-label={`选择${document.structure.title}`} checked={selected.includes(document.module_id)}
          disabled={blocked} onChange={event => choose(document.module_id, event.target.checked)} />
        <button type="button" aria-current={activeId === document.module_id ? 'page' : undefined}
          onClick={() => setActiveModule(document.module_id)}>{document.structure.title}</button>
      </div>)}</nav>
    </details>
    <div className="la-review-content">
    <div className="la-review-tabs" role="group" aria-label="审阅方式">
      {[['body', '正文'], ['structure', '结构'], ['edit', '编辑']].map(([value, label]) =>
        <button key={value} type="button" aria-pressed={tab === value} onClick={() => setTab(value)}>{label}</button>)}
    </div>
    {draft.documents.map(document => {
      const markdown = values.find(row => row.module_id === document.module_id)!.markdown
      const tree = knowledgeSections(markdown)
      const accepted = draft.published.find(row => row.note_id === document.note_id)
      const conflict = accepted && accepted.revision_id !== document.expected_head
      return <section key={document.module_id} hidden={activeId !== document.module_id} className="la-review-document-body">
        <h2>{document.structure.title}</h2>
        {!!referenceIssues.filter(issue => issue.moduleId === document.module_id).length && <aside aria-label="待修正的知识引用" role="status">
          <ul>{referenceIssues.filter(issue => issue.moduleId === document.module_id).map((issue, index) =>
            <li key={index}>第 {issue.line} 行：{issue.message}</li>)}</ul>
        </aside>}
        {conflict && <section aria-label="正文新修订对照"><h2>正文已有新修订</h2>
          <Content text={accepted.markdown} knowledge onNoteLink={(id, anchor) => void openNote(id, anchor)} />
          <button type="button" disabled={blocked} onClick={async () => {
            setRebasing(true)
            try {
              if (!(await useLearningAgentStore.getState().rebaseNotesDraft(draft.course_id, document.module_id,
                document.revision, markdown, accepted.revision_id))) throw new Error('save_pending')
              edit({ ...answer, documents: undefined, notes_operation_id: undefined })
              if (reload) await reload(); else await useLearningAgentStore.getState().refresh()
              setMessage('本次输入已保留，请合并需要的内容后确认')
            } catch { setMessage('基线更新未完成，请保留输入并重试') }
            finally { setRebasing(false) }
          }}>已对照，保留输入继续整合</button>
        </section>}
        <div hidden={tab !== 'structure'}>
        <div className="my-3 grid gap-4 md:grid-cols-2">
          <section><h2>已有章节</h2><ul>{document.base_structure.headings.filter(row => row.number).map(row =>
            <li key={row.anchor || row.number} style={{ marginInlineStart: `${Math.max(0, row.number.split('.').length - 1)}rem` }}>
              {row.number} {row.title}</li>)}</ul>
            {!document.base_markdown && <p className="la-muted">首次形成这篇知识笔记</p>}
          </section>
          <section><h2>合并后的章节</h2><ul>{tree.filter(row => row.number).map(row =>
            <li key={row.anchor || row.number} style={{ marginInlineStart: `${row.depth - 1}rem` }}>
              {row.number} {row.title}</li>)}</ul></section>
        </div>
        </div>
        <div hidden={tab !== 'body'}>{activeId === document.module_id && <MarkdownDiff before={document.base_markdown} after={markdown}
          identity={`${draft.course_id}:${document.module_id}:${document.revision}`} onNoteLink={(id, anchor) => void openNote(id, anchor)} />}</div>
        <div hidden={tab !== 'edit'}><label>完整MD
          <textarea className="my-2 min-h-80 w-full rounded border p-3 font-mono text-sm"
            aria-label={`${document.structure.title}完整MD`} value={markdown} disabled={blocked}
            onChange={event => change(document.module_id, event.target.value)} />
        </label></div>
        <div className="la-review-evidence"><details><summary>本次变更说明</summary>
          <Content text={document.changes.join('\n\n')} />
        </details>
        {!!document.examples.length && <details><summary>示例的位置与讲解目标</summary><ul>
          {document.examples.map((example, index) => <li key={index}>{example.anchor}：{example.goal}</li>)}</ul></details>}
        {!!document.structure.links.length && <details><summary>关联知识与引用</summary><ul>
          {document.structure.links.map(link => <li key={`${link.note_id}:${link.anchor}`}><button type="button"
            onClick={() => void openNote(link.note_id, link.anchor)}>{draft.outline.find(row => row.note_id === link.note_id)?.title || '查看关联知识'}</button></li>)}</ul></details>}
        <details><summary>来源与学习记录</summary>
          <ul>{document.source_refs.map(id => <li key={id}>{draft.sources?.find(row => row.id === id)?.title ?? id}</li>)}</ul>
          <p>合并自 {document.unit_ids.length} 个单元的已存资料与课堂证据。</p>
          {!!document.personal_errors.length && <p>本次强调对应 {document.personal_errors.length} 条已保存的实际错答证据。</p>}
        </details>
        </div>
      </section>
    })}
    </div></div>
    {preview && <Dialog open onOpenChange={open => { if (!open) { previewRequest.current.generation++; setPreview(null) } }}>
      <DialogContent showCloseButton={false} className="la-review-preview" onCloseAutoFocus={event => { event.preventDefault(); previewOrigin.current?.focus() }}>
      <div className="la-review-preview-heading"><div><DialogTitle>{preview.title}</DialogTitle>
        <DialogDescription>{preview.pending ? '待确认' : '已确认正文'}</DialogDescription></div>
        <button type="button" onClick={() => { previewRequest.current.generation++; setPreview(null) }}>返回审阅</button></div>
      {previewWarning && <p role="status">{previewWarning}</p>}
      <div ref={previewRoot} tabIndex={-1} data-markdown-pane>
        <Content text={preview.markdown} knowledge onNoteLink={(id, anchor) => void openNote(id, anchor)} />
      </div>
      </DialogContent></Dialog>}
    {!!draft.disputes.length && <aside className="my-4 rounded border p-4" aria-label="需要本人决定的疑点">
      <h2>疑点核对</h2>
      {draft.disputes.filter(row => !['omit', 'later', 'confirmed'].includes(row.status)).map(issue => <section key={issue.id} className="my-3">
        <h3>{issue.question}</h3><Content text={issue.basis} />
        <p role="status">{issue.status === 'awaiting_confirmation' ? '核对已完成，请结合正文审阅确认。' :
          issue.status === 'verification_requested' ? '正在核对官方来源…' : '请选择处理方式。'}</p>
        {!readonly && !['awaiting_confirmation', 'verification_requested'].includes(issue.status) && <fieldset disabled={blocked} className="flex flex-wrap gap-2">
          <legend className="la-sr">选择疑点处理方式</legend>
          {(['verify', 'omit', 'later'] as const).map((decision, index) => <button key={decision} type="button"
            onClick={() => submit({ action: 'decide_dispute', dispute_id: issue.id, decision })}>
            {['核对官方来源', '本次暂不收录', '稍后处理'][index]}</button>)}
        </fieldset>}
      </section>)}
    </aside>}
    {!readonly && <div className="la-actions la-review-actions"><span>已选择 {selected.length} 篇</span>
      <button type="button" className="la-primary" disabled={blocked || !selected.length ||
        draft.blocked_modules?.some(module => selected.includes(module)) || referenceIssues.some(issue => selected.includes(issue.moduleId))}
        onClick={() => submit({ ...answer, action: 'confirm_notes', confirm_notes: true,
          proposal_revision: draft.revision, documents: values.filter(row => selected.includes(row.module_id)) })}>
        确认所选更新
      </button>
      <button type="button" disabled={blocked || !draft.documents.length} onClick={() => submit({ ...answer,
        action: 'defer_notes', proposal_revision: draft.revision, documents: values })}>稍后审阅，继续学习</button>
    </div>}
  </article>
}
