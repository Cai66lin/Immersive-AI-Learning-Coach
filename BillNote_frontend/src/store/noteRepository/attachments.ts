import { noteRepository, RepositoryRequestError, type Saved } from '@/services/noteRepository'

type Family = 'reading' | 'drafts'
interface Pending {
  operation_id: string
  revision_id: string
  kind: string
  value: unknown
  expected_version: number
}

/** 保留失败的确切请求身份；明确重试时先核对同一写入，再保存较新的草稿。 */
export function createServerAttachments(client = noteRepository) {
  const versions = new Map<string, number>()
  const pending = new Map<string, Pending>()
  const epochs = new Map<string, number>()
  const scope = (family: Family, noteId: string) => JSON.stringify([family, noteId])
  const identity = (family: Family, noteId: string, revisionId: string, kind: string) =>
    JSON.stringify([family, noteId, revisionId, kind])
  const read = async (family: Family, noteId: string, revisionId: string, kind: string) => {
    if (!revisionId) throw new RepositoryRequestError('revision_unavailable')
    const token = scope(family, noteId), epoch = epochs.get(token) ?? 0
    const result = await client.attachments(noteId)
    if ((epochs.get(token) ?? 0) !== epoch) throw new RepositoryRequestError('attachment_identity_changed')
    const value = result[family].find(row => row.revision_id === revisionId && row.kind === kind)
    versions.set(identity(family, noteId, revisionId, kind), value?.version ?? 0)
    return value?.value
  }
  const write = async (family: Family, noteId: string, revisionId: string, kind: string, value: unknown): Promise<Saved> => {
    const key = identity(family, noteId, revisionId, kind)
    if (!versions.has(key)) await read(family, noteId, revisionId, kind)
    const commit = async (request: Pending) => {
      const result = await client.attachment(noteId, family, request)
      if (!result.saved || !Number.isSafeInteger(result.version)) throw new RepositoryRequestError('save_not_confirmed')
      versions.set(key, result.version!)
      pending.delete(key)
      return result
    }
    const previous = pending.get(key)
    if (previous) {
      const result = await commit(previous)
      if (JSON.stringify(previous.value) === JSON.stringify(value)) return result
    }
    const request = { operation_id: crypto.randomUUID(), revision_id: revisionId, kind, value, expected_version: versions.get(key)! }
    pending.set(key, request)
    return commit(request)
  }
  const invalidate = (family: Family, noteId: string) => {
    const token = scope(family, noteId)
    epochs.set(token, (epochs.get(token) ?? 0) + 1)
    for (const id of versions.keys()) {
      const parsed = JSON.parse(id) as string[]
      if (parsed[0] === family && parsed[1] === noteId && !pending.has(id)) versions.delete(id)
    }
  }
  return { read, write, invalidate, hasPending: () => pending.size > 0 }
}

export const serverAttachments = createServerAttachments()
