import { apiUrl } from '@/utils/apiBase'
import type { NoteResourceMap } from '@/services/noteRepository'

/** 精确版本映射；源缺图不回源，不按文件名或相似路径猜测资源。 */
export function mappedNoteResource(original: string, maps?: NoteResourceMap[]): string | null {
  const mapping = maps?.find(row => row.original === original)
  if (!mapping) return original
  if (mapping.state === 'source_missing') return null
  if (mapping.state !== 'ready' || !/^[a-f0-9]{64}$/.test(mapping.resource_id ?? ''))
    throw new Error('笔记资源对应关系异常，请检查资料包。')
  return apiUrl('/note-repository/resources/' + mapping.resource_id)
}
