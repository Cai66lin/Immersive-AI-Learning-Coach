// 生成历史“分组”的纯逻辑：
// - 自动组：同一 BV（链接除 ?p= 外完全相同，即多P合集）的任务自动归为一组，
//   组名取任务标题的公共前缀，任务名去前缀后保留 P 号；
// - 手动组：用户新建并自行放入任务；
// - 未分组：既不属于任何自动组、也没有手动归属的任务。

import type { GroupMeta, Task } from '@/store/taskStore'
import { UNGROUPED_ID } from '@/store/taskStore/groupConstants'
import { orderedIds, type GroupOrder } from './taskOrder'

export type GroupKind = 'auto' | 'manual' | 'ungrouped'

export interface GroupedTask {
  task: Task
  /** 展示用任务名（自动组内已去前缀） */
  label: string
}

export interface TaskGroup {
  id: string
  kind: GroupKind
  name: string
  members: GroupedTask[]
  /** 自动组的 BV 键 */
  bv?: string
}

/** 从链接里解析 BV 号 */
export function bvOfUrl(url: string): string | undefined {
  if (!url) return undefined
  const m = /BV([0-9A-Za-z]+)/.exec(url)
  return m ? `BV${m[1]}` : undefined
}

/** 从链接里解析分P序号 p（?p=N 或 /pN） */
export function pageOfUrl(url: string): number | undefined {
  if (!url) return undefined
  const q = /[?&]p=(\d+)/.exec(url)
  if (q) return Number(q[1])
  const tail = /\/p(\d+)/.exec(url)
  if (tail) return Number(tail[1])
  return undefined
}

/** 返回所有标题的最长公共字符前缀（可为空串）。用于自动组内任务行去前缀，尽量多去重。 */
export function longestCommonPrefix(titles: string[]): string {
  if (titles.length === 0) return ''
  const min = Math.min(...titles.map(t => t.length))
  let p = 0
  outer: for (; p < min; p++) {
    const ch = titles[0][p]
    for (let i = 1; i < titles.length; i++) {
      if (titles[i][p] !== ch) break outer
    }
  }
  return titles[0].slice(0, p)
}

/**
 * 求“合集公共前缀”，尽量让它是完整句段，并止于分P标记（P号）之前。
 * titles 需非空。返回空前缀表示没有可去前缀的公共命名。
 */
export function commonTitlePrefix(titles: string[]): string {
  if (titles.length === 0) return ''
  let prefix = longestCommonPrefix(titles)

  // 最长公共前缀常会停在不同分 P 序号之前，例如「课程名 P」；
  // 只清理这个公共前缀末尾的 P 号尾巴，不再要求每条差异内容必须是纯 P 数字。
  // 否则「课程名 P82 本集主题」这类标题会被错误缩成空串，并回退成某条任务全称。
  prefix = prefix
    .replace(/[Pp]\d*$/, '')
    .trim()
    .replace(/[：:。，,.！!？?\s]+$/, '')
    .trim()
  return prefix
}

/** 默认自动组名：只使用公共前缀，不用任意一条任务全称兜底 */
export function defaultGroupNameFor(titles: string[]): string {
  if (titles.length === 0) return '未命名合集'
  const prefix = commonTitlePrefix(titles)
  return prefix || '未命名合集'
}

/**
 * 计算展示名（自动组内使用）：去掉公共前缀后返回差异片段，
 * 例如「合集 第1话」→「1话」；无差异（标题即前缀）时回退到链接 p 参数 P{n}。
 */
export function taskLabel(task: Task, prefix: string): string {
  const title = (task.audioMeta?.title || '').trim()
  const page = pageOfUrl(task.formData?.video_url || '')

  if (prefix && title.startsWith(prefix)) {
    const rest = title.slice(prefix.length).trim()
    if (rest) return rest // 差异片段（不要求是纯 P 号）
    if (page) return `P${page}` // 标题与公共前缀相同（无差异）时回退到 P 号
  }
  if (title) return title
  return page ? `P${page}` : '未命名笔记'
}

/**
 * 计算单个任务在生成历史列表里显示的名字（供导出文件名复用，与 buildGroups 展示一致）：
 * - 已被手动归组 / 显式“未分组”的任务 → 完整标题（列表里这两种显示完整标题）；
 * - 否则若属于会自动成组的合集（同 BV 且组内有分P）→ 去公共前缀的名字（P 号/差异片段）；
 * - 否则完整标题；标题为空时回退到 P 号或“未命名笔记”。
 */
export function resolveTaskDisplayTitle(
  task: Task,
  tasks: Task[],
  assignments: Record<string, string>
): string {
  const title = (task.audioMeta?.title || '').trim()
  const url = task.formData?.video_url || ''
  const a = assignments[task.id]
  const bv = bvOfUrl(url)
  if (a && a !== `auto:${bv}`) {
    // 手动组、未分组及跨 BV 自动组：列表显示完整标题
    return title || (pageOfUrl(url) ? `P${pageOfUrl(url)}` : '未命名笔记')
  }

  if (bv) {
    const sameBv = tasks.filter(t => bvOfUrl(t.formData?.video_url || '') === bv)
    const hasPage = sameBv.some(t => pageOfUrl(t.formData?.video_url || '') !== undefined)
    if (hasPage) {
      const allTitles = sameBv.map(t => (t.audioMeta?.title || '').trim()).filter(Boolean)
      return taskLabel(task, longestCommonPrefix(allTitles))
    }
  }
  if (title) return title
  return pageOfUrl(url) ? `P${pageOfUrl(url)}` : '未命名笔记'
}

interface BuildArgs {
  tasks: Task[]
  groups: GroupMeta[]
  assignments: Record<string, string>
  groupOrder?: GroupOrder
}

/** 把任务按 手动组 → 自动组 → 未分组 组装成展示结构 */
export function buildGroups({
  tasks,
  groups,
  assignments,
  groupOrder = {},
}: BuildArgs): TaskGroup[] {
  const manualAssigned = new Set<string>()
  const result: TaskGroup[] = []

  // 手动组
  for (const g of groups) {
    if (g.kind !== 'manual') continue
    const members: GroupedTask[] = tasks
      .filter(t => assignments[t.id] === g.id)
      .map(task => ({ task, label: (task.audioMeta?.title || '').trim() || '未命名笔记' }))
    members.forEach(m => manualAssigned.add(m.task.id))
    result.push({ id: g.id, kind: 'manual', name: g.name || '未命名分组', members })
  }

  // 自动组：按 BV 归集（该 BV 至少一个任务带 p 才视为合集）
  const byBv = new Map<string, Task[]>()
  for (const t of tasks) {
    const bv = bvOfUrl(t.formData?.video_url || '')
    if (!bv) continue
    const list = byBv.get(bv) || []
    list.push(t)
    byBv.set(bv, list)
  }

  // 显式移动到自动组的任务可能来自其他 BV；原合集成员都被删掉时也要保留该组。
  for (const groupId of Object.values(assignments)) {
    if (!groupId.startsWith('auto:')) continue
    const bv = groupId.slice(5)
    if (bv && !byBv.has(bv)) byBv.set(bv, [])
  }

  const autoMembers = new Set<string>()
  for (const [bv, list] of byBv) {
    const groupId = `auto:${bv}`
    const hasPage = list.some(t => pageOfUrl(t.formData?.video_url || '') !== undefined)
    const visible = tasks.filter(
      t =>
        assignments[t.id] === groupId ||
        (hasPage && !assignments[t.id] && bvOfUrl(t.formData?.video_url || '') === bv)
    )
    if (visible.length === 0) continue

    const meta = groups.find(g => g.id === groupId)
    const allTitles = list.map(t => (t.audioMeta?.title || '').trim()).filter(Boolean)
    const name =
      meta?.name ||
      (allTitles.length > 0 ? defaultGroupNameFor(allTitles) : meta?.fallbackName || bv)
    // 组名由 defaultGroupNameFor（收紧版）产生；任务行去前缀用“最长公共前缀”，尽量多去重
    const prefix = longestCommonPrefix(allTitles)
    const members: GroupedTask[] = visible
      .map(task => ({
        task,
        label: taskLabel(task, bvOfUrl(task.formData?.video_url || '') === bv ? prefix : ''),
      }))
      .sort((a, b) => {
        const aNative = bvOfUrl(a.task.formData?.video_url || '') === bv
        const bNative = bvOfUrl(b.task.formData?.video_url || '') === bv
        if (aNative !== bNative) return aNative ? -1 : 1
        if (!aNative) return 0
        const pa = pageOfUrl(a.task.formData?.video_url || '') || 0
        const pb = pageOfUrl(b.task.formData?.video_url || '') || 0
        return pa - pb
      })
    members.forEach(m => autoMembers.add(m.task.id))
    result.push({ id: groupId, kind: 'auto', name, members, bv })
  }

  // 未分组
  const ungrouped: GroupedTask[] = tasks
    .filter(t => !autoMembers.has(t.id) && !manualAssigned.has(t.id))
    .map(task => ({ task, label: (task.audioMeta?.title || '').trim() || '未命名笔记' }))
  if (ungrouped.length > 0) {
    result.push({ id: UNGROUPED_ID, kind: 'ungrouped', name: '未分组', members: ungrouped })
  }

  return result.map(group => {
    if (!Object.prototype.hasOwnProperty.call(groupOrder, group.id)) return group
    const members = new Map(group.members.map(member => [member.task.id, member]))
    return {
      ...group,
      members: orderedIds([...members.keys()], groupOrder[group.id]).map(id => members.get(id)!),
    }
  })
}
