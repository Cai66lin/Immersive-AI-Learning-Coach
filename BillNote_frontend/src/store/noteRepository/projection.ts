import type { Task, Markdown, GroupMeta } from '@/store/taskStore'
import type { GroupOrder } from '@/pages/HomePage/utils/taskOrder'
import type { RepositoryDetail, RepositoryNote, RepositoryGroup, RepositoryMembership } from '@/services/noteRepository'

const string = (value: unknown) => typeof value === 'string' ? value : ''
const number = (value: unknown) => typeof value === 'number' && Number.isFinite(value) ? value : 0
const failures: Record<string, string> = { connection: '模型连接异常', timeout: '模型请求超时',
  provider_rejected: '供应商拒绝请求', rate_limited: '供应商限流', provider_error: '供应商服务异常',
  response_save: '模型响应保存未确认', unknown: '模型调用异常' }

/** 稳定修订直接作为前端版本身份，不从数组位置或当前生成代次推断。 */
export function projectNote(note: RepositoryNote, detail?: RepositoryDetail): Task {
  const head = detail?.revisions.find(row => row.id === note.head)
  const origin = detail?.provenance ?? note.provenance
  const sourceDetails = origin?.details
  const metadata = head?.payload ?? note.metadata
  const unknownVersion = !note.run || metadata?.source?.attribution === 'unknown'
  const knowledge = metadata?.source?.knowledge as { structure?: { title?: string } } | undefined
  const audio = Object.keys(metadata?.audio_meta ?? {}).length ? metadata.audio_meta : knowledge
    ? { title: knowledge.structure?.title ?? '知识笔记' } : unknownVersion ? sourceDetails?.audio_meta ?? { title: origin?.payload.title } : {}
  const form = Object.keys(metadata?.form ?? {}).length ? metadata.form : (unknownVersion ? sourceDetails?.form : undefined) ?? note.run?.request ?? {}
  const transcript = Object.keys(head?.payload.transcript ?? {}).length ? head!.payload.transcript : (unknownVersion ? sourceDetails?.transcript : undefined) ?? {}
  const state = note.run?.state ?? (note.head ? 'succeeded' : 'paused')
  const category = note.run?.failure?.category
  const failureLabel = typeof category === 'string' && Object.prototype.hasOwnProperty.call(failures, category) ? failures[category] : ''
  const statuses: Record<string, Task['status']> = { succeeded: 'SUCCESS', queued: 'PENDING', running: 'RUNNING',
    pausing: 'PAUSING', paused: 'PAUSED', failed: 'FAILED', cancelled: 'CANCELLED', interrupted: 'INTERRUPTED' }
  const markdown: Markdown[] = (detail?.revisions ?? []).slice().sort((a, b) => a.ordinal - b.ordinal).map(revision => ({
    ver_id: revision.id, content: revision.payload.markdown,
    resourceMaps: revision.resource_maps,
    style: string(revision.payload.form.style), model_name: string(revision.payload.model.model_name),
    created_at: revision.created ? new Date(revision.created * 1000).toISOString() : '',
  }))
  return {
    id: note.id, repository: { headRevisionId: note.head, runId: note.run?.id ?? null, loaded: !!detail, uncertain: !!note.run?.uncertain,
      ...(origin ? { source: { status: origin.payload.source_status, resumeReason: origin.payload.resume_reason, attribution: unknownVersion ? 'unknown' as const : 'recorded' as const } } : {}) },
    resultToken: note.head, generation: note.run?.generation ?? 0, resultRevision: head?.ordinal,
    status: !note.run && origin ? origin.payload.source_status as Task['status'] : state === 'queued' && note.queue?.paused ? 'PAUSED' : statuses[state] ?? 'PAUSED',
    queue: note.queue ?? undefined,
    repair: note.queue?.repair ?? null,
    message: note.run?.uncertain ? `${failureLabel ? failureLabel + '；' : ''}请求结果待确认，再次提交可能重复计费。` : origin && !note.run ? '历史成果可阅读；原生成任务暂无可用恢复记录。' : '',
    createdAt: note.created ? new Date(note.created * 1000).toISOString() : '', markdown,
    audioMeta: { title: string(audio.title), cover_url: string(audio.cover_url), duration: number(audio.duration),
      platform: string(audio.platform), video_id: string(audio.video_id), file_path: '', raw_info: audio.raw_info ?? {} },
    transcript: { full_text: string(transcript.full_text), language: string(transcript.language),
      segments: Array.isArray(transcript.segments) ? transcript.segments as Task['transcript']['segments'] : [], raw: transcript.raw },
    formData: { ...(form as Task['formData']), video_url: string(form.video_url), platform: string(form.platform),
      quality: string(form.quality), model_name: string(form.model_name), provider_id: string(form.provider_id) },
    completion: head?.payload.completion as Task['completion'],
  }
}

export function projectGroups(groups: RepositoryGroup[], memberships: RepositoryMembership[]) {
  const assignments: Record<string, string> = {}, groupOrder: GroupOrder = {}
  for (const member of [...memberships].sort((a, b) => a.position - b.position)) {
    const group = member.group_id ?? '__ungrouped__'
    if (!member.automatic) assignments[member.note_id] = group
    ;(groupOrder[group] ??= []).push(member.note_id)
  }
  return { groups: groups.map(group => ({ ...group.metadata, id: group.id,
    kind: group.metadata?.kind ?? 'manual', name: group.name || group.metadata?.name })) as GroupMeta[], assignments, groupOrder }
}
