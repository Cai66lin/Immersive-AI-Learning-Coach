import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { Button } from '@/components/ui/button'
import { noteEditing } from '@/store/noteRepository/editing'
import { useNoteRepository } from '@/store/noteRepository'
import { arrangeKnowledge, knowledgeSections, knowledgeReferenceWarnings } from '@/utils/knowledgeMarkdown'
import { noteRepository, RepositoryRequestError } from '@/services/noteRepository'


export default function MarkdownEditor({ noteId, head, markdown, knowledge = false, onSaved, onClose }: {
  noteId: string; head: string; markdown: string; knowledge?: boolean
  onSaved: (revision: string) => void; onClose: () => void
}) {
  const draft = useSyncExternalStore(noteEditing.subscribe, () => noteEditing.snapshot(noteId))
  const [message, setMessage] = useState(''), [selected, select] = useState('')
  const [comparison, compare] = useState<{ head: string; markdown: string } | null>(null)
  const [referencesChecked, checkReferences] = useState(false)
  const lifecycle = useRef({ mounted: true, epoch: 0 })
  useEffect(() => {
    let mounted = true
    const active = lifecycle.current
    active.mounted = true
    void noteEditing.open(noteId, head, markdown).catch(() => { if (mounted) setMessage('草稿读取失败，请重试') })
    return () => { mounted = false; active.mounted = false; active.epoch++; void noteEditing.saveDraft(noteId).catch(() => {}) }
  }, [noteId, head, markdown])
  useEffect(() => {
    if (!draft?.dirty || draft.saving) return
    const timer = setTimeout(() => { void noteEditing.saveDraft(noteId).catch(() => {}) }, 400)
    return () => clearTimeout(timer)
  }, [noteId, draft])
  if (!draft) return <p role="status">{message || '正在读取正文草稿…'}</p>
  const warnings = knowledge ? knowledgeReferenceWarnings(draft.markdown) : []
  const save = async () => {
    if (knowledge && !draft.preview && !draft.command) { setMessage('请先核对编号与目录，审阅关联文档后保存'); return }
    try {
      const revision = await noteEditing.publish(noteId)
      await useNoteRepository.getState().refresh()
      await useNoteRepository.getState().load(noteId)
      onSaved(revision)
    } catch { setMessage('正文尚未保存，请保留输入并重试') }
  }
  const close = async () => {
    try { await noteEditing.saveDraft(noteId); onClose() }
    catch { setMessage('草稿尚未保存，请重试') }
  }
  const arrange = (action: 'up' | 'down' | 'indent' | 'outdent') => {
    try { noteEditing.change(noteId, arrangeKnowledge(draft.markdown, selected, action)); checkReferences(false); setMessage('目录和编号已更新，保存后生效') }
    catch (error) { setMessage(error instanceof Error ? error.message : '请检查目录结构') }
  }
  return <section className="flex min-h-0 flex-1 flex-col gap-3 p-4" aria-label="编辑笔记正文">
    <div className="flex flex-wrap items-center gap-2">
      <Button disabled={draft.saving || !!warnings.length && !referencesChecked} onClick={() => void save()}>保存正文</Button>
      <Button variant="outline" disabled={draft.saving} onClick={() => void close()}>返回阅读</Button>
      <span role="status" className="text-sm">{draft.saving ? '正在保存…' : draft.dirty ? '草稿待保存' : '草稿已保存'}</span>
    </div>
    {knowledge && <div className="flex flex-wrap gap-2">
      <Button variant="outline" disabled={draft.saving} onClick={async () => {
        const before = draft.markdown
        const epoch = lifecycle.current.epoch
        try {
          const preview = await noteRepository.knowledgePreview(noteId, draft.baseHead, before)
          if (!lifecycle.current.mounted || lifecycle.current.epoch !== epoch || noteEditing.snapshot(noteId)?.markdown !== before) return
          noteEditing.applyPreview(noteId, preview); checkReferences(false); setMessage('编号和目录已核对，请审阅后保存正文')
        } catch (error) { if (!lifecycle.current.mounted || lifecycle.current.epoch !== epoch) return; setMessage(error instanceof RepositoryRequestError && error.details?.length ?
          error.details.map(row => `${row.line ? `第${row.line}行：` : ''}${row.expected || '请核对知识关系'}`).join('；') : '结构待核对，请保留当前草稿') }
      }}>核对编号与目录</Button>
      <label>知识目录 <select value={selected} onChange={event => select(event.target.value)} className="rounded border p-2">
        <option value="">选择小节</option>
        {knowledgeSections(draft.markdown).filter(row => row.anchor && row.level === 3).map(row =>
          <option key={row.anchor} value={row.anchor}>{`${'　'.repeat(row.depth - 2)}${row.number} ${row.title}`}</option>)}
      </select></label>
      {(['up', 'down', 'indent', 'outdent'] as const).map((action, index) => <Button key={action} variant="outline"
        disabled={!selected || draft.saving} onClick={() => arrange(action)}>{['上移', '下移', '降一级', '升一级'][index]}</Button>)}
    </div>}
    <textarea aria-label="Markdown正文" value={draft.markdown} disabled={draft.saving}
      onChange={event => { noteEditing.change(noteId, event.target.value); checkReferences(false) }} spellCheck={false}
      className="min-h-72 flex-1 resize-y rounded border p-3 font-mono text-sm" />
    {!!draft.preview?.related?.length && <section aria-label="关联文档变更"><h2>一起保存的关联文档</h2>
      {draft.preview.related.map(row => <details key={row.note_id}><summary>{row.note_id}</summary>
        <pre className="max-h-64 overflow-auto whitespace-pre-wrap">{row.markdown}</pre></details>)}</section>}
    {!!warnings.length && <section aria-label="结构引用核对"><ul>{warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>
      <label><input type="checkbox" checked={referencesChecked} onChange={event => checkReferences(event.target.checked)} />已核对上述引用位置</label></section>}
    {(message || draft.error) && <p role="alert">{draft.error === 'revision_changed'
      ? '正文已有新修订。请对照当前版本，再保留本次输入继续编辑。' : message || '保存未完成，请重试。'}</p>}
    {draft.error === 'revision_changed' && !comparison && <Button variant="outline" onClick={async () => {
      try {
        await useNoteRepository.getState().refresh()
        const current = await useNoteRepository.getState().load(noteId)
        const revision = current?.revisions.find(row => row.id === current.head)
        if (!current?.head || !revision) throw new Error('revision_missing')
        compare({ head: current.head, markdown: revision.payload.markdown })
      } catch { setMessage('当前正文读取未完成，请保留输入并重试') }
    }}>对照当前已保存正文</Button>}
    {comparison && <section aria-label="当前修订对照"><h2>当前已保存正文</h2>
      <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded border p-3">{comparison.markdown}</pre>
      <Button variant="outline" onClick={async () => {
        try {
          await noteEditing.rebase(noteId, comparison.head); compare(null); setMessage('本次输入已保留，请合并需要的内容后保存')
        } catch { setMessage('基线更新未完成，请保留输入并重试') }
      }}>已对照，保留输入继续编辑</Button></section>}
  </section>
}
