/** 正文草稿与发布意图共用既有附件；恢复时沿原操作身份核对。 */
import { noteRepository, RepositoryRequestError, type RevisionChange } from '@/services/noteRepository'
import { serverAttachments } from './attachments'

export interface NoteEdit {
  noteId: string
  baseHead: string
  markdown: string
  dirty: boolean
  saving: boolean
  error: string
  command?: RevisionChange
  rebaseHead?: string
  preview?: Pick<RevisionChange, 'related' | 'dependencies'>
}

export function createNoteEditing(client = noteRepository, attachments = serverAttachments) {
  const drafts = new Map<string, NoteEdit>()
  const listeners = new Set<() => void>()
  const jobs = new Map<string, Promise<unknown>>()
  const update = (noteId: string, value: Partial<NoteEdit>) => {
    const prior = drafts.get(noteId)
    if (prior) drafts.set(noteId, { ...prior, ...value })
    listeners.forEach(listener => listener())
  }
  const saveDraft = async (noteId: string): Promise<void> => {
    const prior = jobs.get('draft:' + noteId)
    if (prior) { await prior; return saveDraft(noteId) }
    const draft = drafts.get(noteId)
    if (!draft?.dirty) return
    const job = attachments.write('drafts', noteId, draft.baseHead, 'markdown', {
      markdown: draft.markdown, base_head: draft.baseHead, command: draft.command ?? null, rebase_head: draft.rebaseHead ?? null,
    }).then(() => {
      if (drafts.get(noteId) === draft) update(noteId, { dirty: false, error: '' })
    }).catch(error => {
      update(noteId, { error: error instanceof RepositoryRequestError ? error.category : 'draft_save_failed' })
      throw error
    }).finally(() => jobs.delete('draft:' + noteId))
    jobs.set('draft:' + noteId, job)
    await job
    if (drafts.get(noteId)?.dirty) await saveDraft(noteId)
  }
  const open = async (noteId: string, baseHead: string, markdown: string) => {
    if (drafts.has(noteId)) return drafts.get(noteId)!
    const records = await client.attachments(noteId)
    const unresolved = records.drafts.filter(row => row.kind === 'markdown' && row.value && typeof row.value === 'object' &&
      (('command' in row.value && row.value.command) || ('rebase_head' in row.value && row.value.rebase_head)) &&
      !('status' in row.value && row.value.status === 'applied'))
    if (unresolved.length > 1) throw new RepositoryRequestError('multiple_edit_intents')
    const targetHead = unresolved[0]?.revision_id ?? baseHead
    const saved = await attachments.read('drafts', noteId, targetHead, 'markdown') as
      { markdown?: unknown; base_head?: unknown; command?: RevisionChange | null; rebase_head?: string | null } | undefined
    if (drafts.has(noteId)) return drafts.get(noteId)!
    const value: NoteEdit = { noteId, baseHead: targetHead, markdown: saved?.base_head === targetHead && typeof saved.markdown === 'string'
      ? saved.markdown : markdown, command: saved?.base_head === targetHead ? saved.command ?? undefined : undefined,
      rebaseHead: saved?.rebase_head ?? undefined,
      dirty: false, saving: false, error: saved?.rebase_head ? 'revision_changed' : '' }
    drafts.set(noteId, value)
    listeners.forEach(listener => listener())
    return value
  }
  const publish = async (noteId: string, restoreRevision?: string): Promise<string> => {
    const previous = jobs.get('publish:' + noteId)
    if (previous) return previous as Promise<string>
    const draft = drafts.get(noteId)
    if (!draft) throw new RepositoryRequestError('draft_unavailable')
    const command = draft.command ?? { operation_id: crypto.randomUUID(), expected_head: draft.baseHead,
      ...(restoreRevision ? { restore_revision: restoreRevision, markdown: null } : { markdown: draft.markdown, ...draft.preview }) }
    update(noteId, { command, saving: true, dirty: true, error: '' })
    const job = (async () => {
      try {
        await saveDraft(noteId)
        const result = await client.revise(noteId, command)
        if (!result.saved || !result.revision_id) throw new RepositoryRequestError('save_not_confirmed')
        const detail = await client.detail(noteId)
        const revision = detail.revisions.find(row => row.id === result.revision_id)
        if (!revision) throw new RepositoryRequestError('save_not_confirmed')
        if (detail.head !== result.revision_id) throw new RepositoryRequestError('revision_changed')
        await attachments.write('drafts', noteId, draft.baseHead, 'markdown', {
          markdown: typeof command.markdown === 'string' ? command.markdown : revision.payload.markdown,
          base_head: draft.baseHead, command: null, status: 'applied', revision_id: result.revision_id,
        })
        const latest = drafts.get(noteId)!
        const newer = typeof command.markdown === 'string' && latest.markdown !== command.markdown
        update(noteId, { baseHead: result.revision_id, command: undefined,
          markdown: newer ? latest.markdown : revision.payload.markdown, preview: undefined, dirty: true, error: '' })
        await saveDraft(noteId)
        return result.revision_id
      } catch (error) {
        const category = error instanceof RepositoryRequestError ? error.category : 'revision_save_failed'
        update(noteId, { error: category })
        throw error
      } finally {
        update(noteId, { saving: false })
        jobs.delete('publish:' + noteId)
      }
    })()
    jobs.set('publish:' + noteId, job)
    return job
  }
  return {
    open, saveDraft, publish,
    snapshot: (noteId: string) => drafts.get(noteId),
    subscribe: (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener) } },
    change: (noteId: string, markdown: string) => update(noteId, { markdown, dirty: true, error: '', preview: undefined }),
    applyPreview: (noteId: string, value: { markdown: string; related: NonNullable<RevisionChange['related']>; dependencies: Record<string, string> }) =>
      update(noteId, { markdown: value.markdown, preview: { related: value.related, dependencies: value.dependencies }, dirty: true, error: '' }),
    rebase: async (noteId: string, baseHead: string) => {
      const draft = drafts.get(noteId)
      if (!draft || draft.saving || draft.error !== 'revision_changed') throw new RepositoryRequestError('edit_conflict_required')
      update(noteId, { saving: true, rebaseHead: baseHead })
      const job = (async () => {
        try {
          await attachments.write('drafts', noteId, draft.baseHead, 'markdown', {
            markdown: draft.markdown, base_head: draft.baseHead, command: null, rebase_head: baseHead,
          })
          await attachments.write('drafts', noteId, baseHead, 'markdown', {
            markdown: draft.markdown, base_head: baseHead, command: null,
          })
          await attachments.write('drafts', noteId, draft.baseHead, 'markdown', {
            markdown: draft.markdown, base_head: draft.baseHead, command: null, status: 'applied',
          })
          update(noteId, { baseHead, command: undefined, rebaseHead: undefined, dirty: false, error: '' })
        } finally {
          update(noteId, { saving: false })
          jobs.delete('rebase:' + noteId)
        }
      })()
      jobs.set('rebase:' + noteId, job)
      await job
    },
    settle: async () => {
      await Promise.all([...jobs.values()])
      for (const noteId of drafts.keys()) await saveDraft(noteId)
    },
  }
}

export const noteEditing = createNoteEditing()
