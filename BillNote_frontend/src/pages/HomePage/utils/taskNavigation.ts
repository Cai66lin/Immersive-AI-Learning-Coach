import type { Markdown, Task } from '@/store/taskStore'
import type { TaskGroup } from './taskGroups'

/** 与预览共用最新版本规则，避免可读资格与实际打开的正文不一致。 */
export function latestVersion(markdown: Task['markdown']): Markdown | undefined {
  if (!Array.isArray(markdown)) return undefined
  return [...markdown].sort(
    (a, b) => (Date.parse(b.created_at || '') || 0) - (Date.parse(a.created_at || '') || 0)
  )[0]
}

export function isReadable(task: Task): boolean {
  if (task.repository) {
    const { loaded, headRevisionId } = task.repository
    if (!loaded || !headRevisionId || !Array.isArray(task.markdown)) return false
    const content = task.markdown.find(version => version.ver_id === headRevisionId)?.content
    return !!content?.trim() && !['loading', 'empty'].includes(content.trim())
  }
  const content =
    typeof task.markdown === 'string' ? task.markdown : latestVersion(task.markdown)?.content
  return (
    String(task.status) === 'SUCCESS' &&
    !!content?.trim() &&
    !['loading', 'empty'].includes(content.trim())
  )
}

export function taskMatchesSearch(task: Task, search: string): boolean {
  return (task.audioMeta?.title || '').toLowerCase().includes(search.trim().toLowerCase())
}

export function resolveNavigation(groups: TaskGroup[], currentId: string | null, search: string) {
  const group = groups.find(g => g.members.some(m => m.task.id === currentId))
  const members = group?.members || []
  const currentIndex = members.findIndex(m => m.task.id === currentId)
  const current = members[currentIndex]
  const eligible = members.filter(m => isReadable(m.task) && taskMatchesSearch(m.task, search))
  const position = eligible.findIndex(m => m.task.id === currentId)
  const allowed = !!current && isReadable(current.task)
  return {
    groupName: group?.name || '',
    total: eligible.length,
    position: position < 0 ? null : position + 1,
    previous: allowed
      ? members
          .slice(0, currentIndex)
          .reverse()
          .find(m => eligible.includes(m))
      : undefined,
    next: allowed ? members.slice(currentIndex + 1).find(m => eligible.includes(m)) : undefined,
  }
}

/** 快捷键只作用于阅读；输入、组合输入、其他修饰键及已处理事件不抢占。 */
export function navigationDirection(event: KeyboardEvent): 'previous' | 'next' | null {
  if (
    event.defaultPrevented ||
    event.isComposing ||
    event.repeat ||
    !event.altKey ||
    event.ctrlKey ||
    event.metaKey ||
    event.shiftKey
  )
    return null
  const target = event.target as HTMLElement | null
  if (
    target?.closest?.(
      'input,textarea,select,[contenteditable]:not([contenteditable="false"]),[role="textbox"],[role="combobox"]'
    )
  )
    return null
  return event.key === 'ArrowUp' ? 'previous' : event.key === 'ArrowDown' ? 'next' : null
}
