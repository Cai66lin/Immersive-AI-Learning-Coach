/** 仅本机的阅读选择；不保存正文、不进入资料包或旧历史适配器。 */
interface Selection { schema: 1; noteId: string; revisionId: string }
interface SessionStorage { getItem(key: string): string | null; setItem(key: string, value: string): void }
const key = 'bilinote.repository.last-reading.v1'
const validId = (value: unknown): value is string => typeof value === 'string' && /^[a-zA-Z0-9_:.-]{1,200}$/.test(value)

export function createReadingSession(storage: () => SessionStorage) {
  let pending: Selection | null = null
  const flush = () => {
    if (!pending) return
    try { storage().setItem(key, JSON.stringify(pending)); pending = null }
    catch { throw new Error('本机最后阅读位置尚未确认保存') }
  }
  return {
    read(): Selection | null {
      try {
        const raw = storage().getItem(key)
        if (!raw) return null
        const value = JSON.parse(raw)
        if (value?.schema !== 1 || !validId(value.noteId) || !validId(value.revisionId))
          throw new Error()
        return { schema: 1, noteId: value.noteId, revisionId: value.revisionId }
      } catch { throw new Error('上次阅读记录暂不可用，请从历史列表重新打开笔记') }
    },
    save(noteId: string, revisionId: string) {
      if (!validId(noteId) || !validId(revisionId)) return
      pending = { schema: 1, noteId, revisionId }
      flush()
    },
    flush,
  }
}

export const readingSession = createReadingSession(() => window.localStorage)
export async function restoreReadingChoice(session: ReturnType<typeof createReadingSession>, target: {
  exists: (id: string) => boolean
  load: (id: string) => Promise<{ revisions: { id: string }[] } | null>
  current: () => boolean
  select: (id: string) => void
}) {
  if (!target.current()) return false
  const saved = session.read()
  if (!saved) return false
  if (!target.exists(saved.noteId)) throw new Error('上次阅读的笔记已不可用，请选择其他笔记。')
  const detail = await target.load(saved.noteId)
  if (!target.current()) return false
  if (!target.exists(saved.noteId) || !detail?.revisions.some(row => row.id === saved.revisionId))
    throw new Error('上次阅读版本暂不可用，请从历史列表明确选择')
  target.select(saved.noteId)
  return true
}
export function lastRevisionFor(noteId: string) {
  try { const value = readingSession.read(); return value?.noteId === noteId ? value.revisionId : '' }
  catch { return '' }
}
