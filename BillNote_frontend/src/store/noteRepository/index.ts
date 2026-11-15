import { create } from 'zustand'
import { noteRepository, RepositoryRequestError, type RepositoryDetail, type RepositoryNote,
  type RepositoryGroup, type RepositoryMembership, type Attachments, type Saved } from '@/services/noteRepository'

/** 构建端显式选择，不能因后端离线而读取旧IndexedDB充当新库。 */
const storageMode = import.meta.env.VITE_BILINOTE_NOTE_STORAGE ?? 'legacy'
if (storageMode !== 'legacy' && storageMode !== 'repository-v1') throw new Error('笔记存储配置无效')
export const isNoteRepository = storageMode === 'repository-v1'

interface RepositoryState {
  phase: 'disabled' | 'loading' | 'ready' | 'error'
  error: string
  notes: Record<string, RepositoryNote>
  details: Record<string, RepositoryDetail>
  attachments: Record<string, Attachments>
  groups: RepositoryGroup[]
  memberships: RepositoryMembership[]
  cursor: number
  sequence: number
  pendingWrites: number
  failedWrites: Record<string, string>
  refresh: () => Promise<boolean>
  load: (noteId: string) => Promise<RepositoryDetail | null>
  loadAttachments: (noteId: string) => Promise<Attachments | null>
  save: (key: string, write: () => Promise<Saved>) => Promise<boolean>
  settled: () => boolean
}

const category = (error: unknown) => error instanceof RepositoryRequestError ? error.category : 'storage_unavailable'
let refreshing: Promise<boolean> | null = null
let readsFrozen = false
export const freezeRepositoryReads = (value: boolean) => { readsFrozen = value }
export const settleRepositoryReads = async () => { if (refreshing) await refreshing }
const detailEpochs = new Map<string, number>()
const attachmentEpochs = new Map<string, number>()
const writeKeys = new Set<string>()
const matchesSource = (note: RepositoryNote | undefined, detail: RepositoryDetail | undefined) =>
  !!note && !!detail && note.head === detail.head && note.provenance?.snapshot_id === detail.provenance?.snapshot_id

export const useNoteRepository = create<RepositoryState>((set, get) => ({
  phase: isNoteRepository ? 'loading' : 'disabled', error: '', notes: {}, details: {}, attachments: {},
  groups: [], memberships: [], cursor: 0, sequence: 0, pendingWrites: 0, failedWrites: {},
  refresh() {
    if (!isNoteRepository || readsFrozen) return Promise.resolve(false)
    if (refreshing) return refreshing
    refreshing = (async () => {
      try {
        const status = await noteRepository.status()
        if (readsFrozen) return false
        if (!status.enabled || status.format !== 'bilinote-note-repository-v1' || status.authority !== 'backend')
          throw new RepositoryRequestError('authority_mismatch')
        const notes = { ...get().notes }, details = { ...get().details }, attachments = { ...get().attachments }
        const changedSources = new Set<string>()
        let cursor = get().cursor
        while (true) {
          const page = await noteRepository.list(cursor)
          if (readsFrozen) return false
          if (!Number.isSafeInteger(page.cursor) || page.cursor < cursor || (page.more && page.cursor === cursor))
            throw new RepositoryRequestError('invalid_cursor')
          for (const note of page.notes) {
            if (notes[note.id]?.provenance?.snapshot_id !== note.provenance?.snapshot_id) {
              changedSources.add(note.id)
              delete attachments[note.id]
              attachmentEpochs.set(note.id, (attachmentEpochs.get(note.id) ?? 0) + 1)
            }
            notes[note.id] = note
            if (!matchesSource(note, details[note.id])) delete details[note.id]
          }
          for (const removed of page.removed) {
            delete notes[removed.id]
            delete details[removed.id]
            delete attachments[removed.id]
            detailEpochs.set(removed.id, (detailEpochs.get(removed.id) ?? 0) + 1)
            attachmentEpochs.set(removed.id, (attachmentEpochs.get(removed.id) ?? 0) + 1)
          }
          cursor = page.cursor
          if (!page.more) {
            set(state => ({ phase: 'ready', error: '', notes,
              details: { ...details, ...Object.fromEntries(Object.entries(state.details).filter(([id, value]) => matchesSource(notes[id], value))) },
              attachments: { ...attachments, ...Object.fromEntries(Object.entries(state.attachments).filter(([id]) => !!notes[id] && !changedSources.has(id))) },
              cursor: page.sequence, sequence: page.sequence, groups: page.groups, memberships: page.memberships }))
            break
          }
        }
        return true
      } catch (error) {
        if (!readsFrozen) set({ phase: 'error', error: category(error) })
        return false
      } finally { refreshing = null }
    })()
    return refreshing
  },
  async load(noteId) {
    if (readsFrozen || !isNoteRepository || get().phase !== 'ready' || !get().notes[noteId]) return null
    const epoch = (detailEpochs.get(noteId) ?? 0) + 1
    detailEpochs.set(noteId, epoch)
    try {
      const detail = await noteRepository.detail(noteId)
      if (readsFrozen || detailEpochs.get(noteId) !== epoch || !matchesSource(get().notes[noteId], detail)) return null
      set(state => ({ details: { ...state.details, [noteId]: detail } }))
      return detail
    } catch (error) { if (!readsFrozen) set({ error: category(error) }); return null }
  },
  async loadAttachments(noteId) {
    if (readsFrozen || !isNoteRepository || get().phase !== 'ready' || !get().notes[noteId]) return null
    const epoch = (attachmentEpochs.get(noteId) ?? 0) + 1
    attachmentEpochs.set(noteId, epoch)
    try {
      const attachments = await noteRepository.attachments(noteId)
      if (readsFrozen || attachmentEpochs.get(noteId) !== epoch || !get().notes[noteId]) return null
      set(state => ({ attachments: { ...state.attachments, [noteId]: attachments } }))
      return attachments
    } catch (error) { if (!readsFrozen) set({ error: category(error) }); return null }
  },
  async save(key, write) {
    if (!isNoteRepository || get().phase !== 'ready' || writeKeys.has(key)) return false
    writeKeys.add(key)
    set(state => ({ pendingWrites: state.pendingWrites + 1 }))
    try {
      const result = await write()
      if (result.saved !== true) throw new RepositoryRequestError('save_not_confirmed')
      set(state => {
        const failedWrites = { ...state.failedWrites }
        delete failedWrites[key]
        return { failedWrites }
      })
      return true
    } catch (error) {
      set(state => ({ failedWrites: { ...state.failedWrites, [key]: category(error) } }))
      return false
    } finally {
      writeKeys.delete(key)
      set(state => ({ pendingWrites: state.pendingWrites - 1 }))
    }
  },
  settled: () => get().pendingWrites === 0 && Object.keys(get().failedWrites).length === 0,
}))
