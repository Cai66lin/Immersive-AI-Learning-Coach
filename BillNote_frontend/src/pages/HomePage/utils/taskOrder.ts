import type { TaskGroup } from './taskGroups'

export type GroupOrder = Record<string, string[]>
export interface DropPosition {
  groupId: string
  anchorId?: string
  side?: 'before' | 'after'
}

/** 仅保留本组存活成员，去重后补齐新成员；缺省组仍使用默认序列。 */
export function orderedIds(ids: string[], saved?: string[]): string[] {
  const valid = new Set(ids)
  const result = [...new Set((Array.isArray(saved) ? saved : []).filter(id => valid.has(id)))]
  const included = new Set(result)
  return [...result, ...ids.filter(id => !included.has(id))]
}

export function reconcileGroupOrder(groups: TaskGroup[], order: GroupOrder = {}): GroupOrder {
  const next: GroupOrder = {}
  for (const group of groups) {
    if (Object.prototype.hasOwnProperty.call(order, group.id)) {
      next[group.id] = orderedIds(
        group.members.map(member => member.task.id),
        order[group.id]
      )
    }
  }
  return next
}

/** 基于完整序列插入移动块，搜索过滤不参与计算，不移动的隐藏成员顺序不变。 */
export function moveTaskBlock(
  groups: TaskGroup[],
  order: GroupOrder,
  requestedIds: string[],
  target: DropPosition
): { order: GroupOrder; ids: string[] } | null {
  const sequences = new Map(
    groups.map(group => [
      group.id,
      orderedIds(
        group.members.map(member => member.task.id),
        order[group.id]
      ),
    ])
  )
  const valid = new Set([...sequences.values()].flat())
  const ids = [...new Set(requestedIds)].filter(id => valid.has(id))
  if (!ids.length || (target.anchorId && ids.includes(target.anchorId))) return null
  const moving = new Set(ids)
  const destination = sequences.get(target.groupId) || []
  if (target.anchorId && !destination.includes(target.anchorId)) return null
  const remaining = destination.filter(id => !moving.has(id))
  const index = target.anchorId
    ? remaining.indexOf(target.anchorId) + (target.side === 'after' ? 1 : 0)
    : remaining.length
  const nextDestination = [...remaining.slice(0, index), ...ids, ...remaining.slice(index)]
  const next = reconcileGroupOrder(groups, order)
  let changed = false
  for (const [groupId, sequence] of sequences) {
    const result =
      groupId === target.groupId ? nextDestination : sequence.filter(id => !moving.has(id))
    if (result.join('\0') !== sequence.join('\0')) {
      changed = true
      next[groupId] = result
    }
  }
  if (!sequences.has(target.groupId)) changed = true
  if (!changed) return null
  next[target.groupId] = nextDestination
  return { order: next, ids }
}
