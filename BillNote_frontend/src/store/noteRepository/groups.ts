/** 分组草稿以同一权威的CAS和操作收据保存，失败保留精确请求，不覆盖后端新分组。 */
import type { Task, GroupMeta } from '@/store/taskStore'
import { noteRepository, RepositoryRequestError, type RepositoryGroup, type RepositoryMembership } from '@/services/noteRepository'
import { useNoteRepository } from './index'
import { buildGroups } from '@/pages/HomePage/utils/taskGroups'

interface View { tasks: Task[]; groups: GroupMeta[]; assignments: Record<string, string>; groupOrder: Record<string, string[]> }
interface Draft extends View { effective: Record<string, string> }
interface Request { groups: RepositoryGroup[]; memberships: RepositoryMembership[]; expected_sequence: number; operation_id: string }
let latest: Draft | undefined
let intent: Request | undefined
let work: Promise<void> | undefined
let failed = false
let basis = ''
const groupBasis = () => {
  const state = useNoteRepository.getState()
  return JSON.stringify([state.groups.slice().sort((a, b) => a.id.localeCompare(b.id)),
    state.memberships.slice().sort((a, b) => a.note_id.localeCompare(b.note_id))])
}

function request(view: Draft): Request {
  const state = useNoteRepository.getState()
  const ids = new Set(Object.keys(state.notes))
  if (view.tasks.some(task => task.repository && !ids.has(task.id))) throw new Error('分组来源尚未同步，未覆盖后端')
  const groups = view.groups.map(group => ({ id: group.id, name: group.name || group.fallbackName || group.bv || '未命名分组',
    metadata: { kind: group.kind, ...(group.name ? { name: group.name } : {}), ...(group.bv ? { bv: group.bv } : {}),
      ...(group.fallbackName ? { fallbackName: group.fallbackName } : {}) } }))
  const groupIds = new Set(groups.map(group => group.id))
  const memberships: RepositoryMembership[] = [...ids].map((id, index) => {
    const assigned = view.assignments[id]
    const effective = assigned ?? view.effective[id]
    const group = effective && effective !== '__ungrouped__' ? effective : null
    if (group && !groupIds.has(group)) throw new Error('分组元数据未保存，未猜测新归属')
    const order = view.groupOrder[effective ?? '__ungrouped__'] ?? []
    const position = order.indexOf(id)
    return { note_id: id, group_id: group, position: position < 0 ? index : position, automatic: assigned ? 0 : 1 }
  })
  basis = groupBasis()
  return { groups, memberships, expected_sequence: state.sequence, operation_id: crypto.randomUUID() }
}

async function run() {
  while (intent || latest) {
    if (!intent) {
      intent = request(latest!)
      latest = undefined
    }
    const current = intent
    const saved = await useNoteRepository.getState().save('groups', () => noteRepository.groups(current))
    if (!saved) { failed = true; throw new Error('分组保存待确认，请核对当前分组。') }
    intent = undefined
    if (!await useNoteRepository.getState().refresh()) {
      failed = true
      throw new Error('分组已保存，列表刷新失败，请刷新历史。')
    }
  }
}

const start = () => {
  if (!work && !failed) {
    work = run().catch(error => {
      failed = true
      useNoteRepository.setState(state => ({ failedWrites: { ...state.failedWrites, groups: state.failedWrites.groups ?? 'groups_not_confirmed' } }))
      throw error
    }).finally(() => { work = undefined })
    void work.catch(() => {})
  }
}
export const serverGroups = {
  pending: () => !!(latest || intent || work || failed),
  enqueue(view: View) {
    const effective: Record<string, string> = {}
    const groups = [...view.groups]
    for (const group of buildGroups(view)) {
      for (const member of group.members) effective[member.task.id] = group.id
      if (group.kind === 'auto' && !groups.some(value => value.id === group.id))
        groups.push({ id: group.id, kind: 'auto', bv: group.bv, fallbackName: group.name })
    }
    latest = structuredClone({ tasks: view.tasks.map(task => ({ id: task.id, repository: task.repository } as Task)),
      groups, assignments: view.assignments, groupOrder: view.groupOrder, effective })
    start()
  },
  async flush() {
    if (work) await work
    if (failed || intent || latest) throw new Error('分组尚未持久保存，请先核对或明确重试')
  },
  async retry() {
    // 若上次响应丢失，仍先提交原操作ID，由后端返回原收据；不擅自改CAS覆盖冲突。
    const category = useNoteRepository.getState().failedWrites.groups
    if (category === 'groups_changed') {
      if (!await useNoteRepository.getState().refresh()) throw new RepositoryRequestError('storage_unavailable')
      if (groupBasis() !== basis) throw new Error('分组已更新，请刷新后重新编辑。')
      if (intent) intent = { ...intent, expected_sequence: useNoteRepository.getState().sequence, operation_id: crypto.randomUUID() }
    } else if (useNoteRepository.getState().phase !== 'ready' && !await useNoteRepository.getState().refresh())
      throw new RepositoryRequestError('storage_unavailable')
    failed = false
    if (!intent && !latest) {
      if (!await useNoteRepository.getState().refresh()) throw new RepositoryRequestError('storage_unavailable')
      useNoteRepository.setState(state => { const failedWrites = { ...state.failedWrites }; delete failedWrites.groups; return { failedWrites } })
    }
    start()
    await this.flush()
  },
}
