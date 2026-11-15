import type { Task } from '@/store/taskStore'
import type { RepositoryNote } from '@/services/noteRepository'
import { pageOfUrl, type TaskGroup } from '@/pages/HomePage/utils/taskGroups'

export interface ExportNote {
  id: string
  title: string
  fullTitle?: string
  searchText?: string
  hint?: string
}

export interface ExportGroup {
  id: string
  name: string
  ids: string[]
}

export interface ExportSelectionGroup extends ExportGroup {
  members: ExportNote[]
}

const text = (value: unknown) => typeof value === 'string' ? value.trim() : ''

/** 只使用已有列表元数据；与组件采用不同模块名，避免Windows解析到错误文件。 */
export function exportNoteRows(notes: Record<string, RepositoryNote>, tasks: Task[], groups: TaskGroup[]): ExportNote[] {
  const taskById = new Map(tasks.map(task => [task.id, task]))
  const labels = new Map(groups.flatMap(group => group.members.map(member => [member.task.id, member.label] as const)))
  return Object.entries(notes).map(([key, note]) => {
    const id = note.id || key
    const task = taskById.get(id)
    const fullTitle = text(note.metadata?.audio_meta?.title) || text(task?.audioMeta?.title) || text(note.provenance?.payload?.title)
    const url = text(note.metadata?.form?.video_url) || text(task?.formData?.video_url) || text(note.run?.request?.video_url)
    const page = pageOfUrl(url)
    const label = text(labels.get(id))
    const title = fullTitle
      ? label && label !== '未命名笔记' && text(task?.audioMeta?.title) === fullTitle ? label : fullTitle
      : page ? `P${page}` : '未命名笔记'
    const hint = [!fullTitle ? `编号 ${id.slice(-8)}` : '', !note.head ? '尚无已保存成果' : ''].filter(Boolean).join(' · ')
    return { id, title, fullTitle: fullTitle || title,
      searchText: [fullTitle, title, url, page ? `P${page}` : '', id].filter(Boolean).join(' '), hint }
  })
}

/** 使用现有分组和组内顺序；尚未同步分组的条目单独说明，不猜归属。 */
export function exportSelectionGroups(notes: ExportNote[], groups: ExportGroup[]): ExportSelectionGroup[] {
  const byId = new Map(notes.map(note => [note.id, note]))
  const assigned = new Set<string>()
  const result = groups.map(group => {
    const ids = [...new Set(group.ids)].filter(id => byId.has(id))
    ids.forEach(id => assigned.add(id))
    return { id: group.id, name: text(group.name) || '未命名分组', ids,
      members: ids.map(id => byId.get(id)!) }
  })
  const remaining = notes.filter(note => !assigned.has(note.id))
  if (remaining.length) result.push({ id: '__export_unsynced__', name: '分组信息待同步',
    ids: remaining.map(note => note.id), members: remaining })
  return result
}

export function filterExportGroups(groups: ExportSelectionGroup[], query: string, selected: Set<string>, onlySelected: boolean) {
  const needle = query.trim().toLocaleLowerCase()
  return groups.map(group => {
    const groupMatches = !!needle && group.name.toLocaleLowerCase().includes(needle)
    const members = group.members.filter(note => (!onlySelected || selected.has(note.id)) &&
      (!needle || groupMatches || (note.searchText || `${note.title} ${note.fullTitle || ''} ${note.id}`).toLocaleLowerCase().includes(needle)))
    return { ...group, members }
  }).filter(group => group.members.length > 0 || (!onlySelected && (!needle || group.name.toLocaleLowerCase().includes(needle))))
}

export function exportSelectionState(ids: string[], selected: Set<string>) {
  const unique = [...new Set(ids)]
  const count = unique.filter(id => selected.has(id)).length
  return { count, checked: unique.length > 0 && count === unique.length, mixed: count > 0 && count < unique.length }
}

/** 范围来自当前匹配ID；取消时不清除搜索隐藏项或其他分组的已选项。 */
export function toggleExportSelection(selected: string[], scope: string[], checked: boolean) {
  const next = new Set(selected)
  for (const id of scope) {
    if (checked) next.add(id)
    else next.delete(id)
  }
  return [...next]
}
