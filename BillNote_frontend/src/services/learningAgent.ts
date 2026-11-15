import type {
  Course,
  CourseSummary,
  Health,
  ModelSettings,
  Progress,
  Source,
  MemoryChange,
  MemoryRecord,
  MonitorView,
  MonitoringAction,
  MonitoringSnapshot,
  KnowledgeSummaryDraft,
} from '@/store/learningAgentStore/types'
import { apiUrl } from '@/utils/apiBase'

const root = apiUrl('learning-agent')
export class AgentRequestError extends Error {
  constructor(public category: string) {
    super(category)
  }
}
export async function request<T>(
  path: string,
  method = 'GET',
  body?: unknown,
  signal?: AbortSignal
): Promise<T> {
  const response = await fetch(root + path, {
    method,
    signal,
    cache: 'no-store',
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const value = await response.json().catch(() => ({}))
  if (!response.ok)
    throw new AgentRequestError(
      typeof value.error === 'string' ? value.error : 'agent_request_failed'
    )
  return value as T
}
export const learningAgent = {
  health: () => request<Health>('/health'),
  settings: () => request<ModelSettings>('/settings'),
  configure: (kind: 'observation' | 'tools', value: unknown) =>
    request<ModelSettings>(`/settings/${kind}`, 'POST', value),
  catalogue: () => request<{ items: Source[] }>('/catalogue'),
  courses: (offset = 0) =>
    request<{ items: CourseSummary[]; next_offset: number | null }>(`/courses?offset=${offset}`),
  course: (id: string) => request<Course>(`/courses/${encodeURIComponent(id)}`),
  knowledgeNotes: (id: string, signal?: AbortSignal) =>
    request<KnowledgeSummaryDraft>(`/courses/${encodeURIComponent(id)}/knowledge-notes`, 'GET', undefined, signal),
  saveKnowledgeFeedback: (id: string, value: { operation_id: string; proposal_revision: string; previous_operation: string | null; text: string }) =>
    request<{ saved: boolean; operation_id: string }>(`/courses/${encodeURIComponent(id)}/knowledge-notes`, 'PUT', value),
  saveKnowledgeDraft: (id: string, module: string, value: { operation_id: string; expected_revision: string; markdown: string; note_head?: string }) =>
    request<{ saved: boolean; revision: string }>(`/courses/${encodeURIComponent(id)}/knowledge-notes/${encodeURIComponent(module)}`, 'PUT', value),
  notesOperation: (id: string, operation: string) => request<{ status: 'not_found' | 'pending' | 'complete' | 'rejected'; reason?: string; run_id?: string; dispatched?: boolean }>(
    `/courses/${encodeURIComponent(id)}/knowledge-notes/operations/${encodeURIComponent(operation)}`),
  publishNotes: (id: string, command: Record<string, unknown>) =>
    request<{ course_id: string; run_id?: string; saved?: boolean }>(`/courses/${encodeURIComponent(id)}/actions`, 'POST', command),
  monitoring: (id: string, signal?: AbortSignal) =>
    request<MonitoringSnapshot>(
      `/courses/${encodeURIComponent(id)}/monitoring`,
      'GET',
      undefined,
      signal
    ),
  monitoringDetails: (id: string, signal?: AbortSignal) =>
    request<MonitoringSnapshot & { details: MonitorView['details'] }>(
      `/courses/${encodeURIComponent(id)}/monitoring/details`,
      'GET',
      undefined,
      signal
    ).then(value => ({ ...value.monitoring, details: value.details })),
  monitoringDecision: (
    id: string,
    value: {
      event_id: string
      expected_revision: number
      request_id: string
      action: MonitoringAction
      run_id?: string
    }
  ) =>
    request<MonitoringSnapshot>(
      `/courses/${encodeURIComponent(id)}/monitoring/decision`,
      'POST',
      value
    ),
  create: (value: unknown) =>
    request<{ course_id: string; run_id?: string }>('/courses', 'POST', value),
  action: (id: string, value: unknown) =>
    request<{ course_id: string; run_id?: string; status?: string }>(
      `/courses/${encodeURIComponent(id)}/actions`,
      'POST',
      value
    ),
  draft: (id: string, activity: string) =>
    request<{ answer: import('@/store/learningAgentStore/types').Answer }>(
      `/courses/${encodeURIComponent(id)}/draft?activity_id=${encodeURIComponent(activity)}`
    ),
  saveDraft: (id: string, value: unknown) =>
    request<{ saved: boolean }>(`/courses/${encodeURIComponent(id)}/draft`, 'PUT', value),
  history: (id: string, kind: string, offset = 0) =>
    request<{ items: unknown[]; next_offset: number | null }>(
      `/courses/${encodeURIComponent(id)}/history?kind=${kind}&offset=${offset}`
    ),
  source: (id: string, source: string, offset = 0) =>
    request<{ text: string; next_offset: number | null }>(
      `/courses/${encodeURIComponent(id)}/source?source_id=${encodeURIComponent(source)}&offset=${offset}`
    ),
  memories: (offset = 0) =>
    request<{ items: MemoryRecord[]; next_offset: number | null }>(`/memories?offset=${offset}`),
  changeMemory: (value: MemoryChange) => request<MemoryRecord>('/memories', 'POST', value),
  transcriber: () =>
    request<{ transcriber_type: string; whisper_model_size: string }>('/transcriber'),
  evidence: (id: string, evidence: string, offset = 0) =>
    request<{ content: string; next_offset: number | null; kind: string; url?: string }>(
      `/courses/${encodeURIComponent(id)}/evidence/${encodeURIComponent(evidence)}?offset=${offset}`
    ),
}

/** UTF-8流按事件边界拼接；网络失败绝不自动重发动作。 */
export async function watchRun(
  id: string,
  run: string,
  signal: AbortSignal,
  listener: (type: string, value: Course | Progress | { error: string }) => void
) {
  const response = await fetch(
    `${root}/courses/${encodeURIComponent(id)}/events?run_id=${encodeURIComponent(run)}`,
    { cache: 'no-store', signal }
  )
  if (!response.ok || !response.body) throw new AgentRequestError('event_stream_failed')
  const reader = response.body.getReader(),
    decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      buffer += decoder.decode(value, { stream: !done }).replace(/\r\n/g, '\n')
      let position: number
      while ((position = buffer.indexOf('\n\n')) >= 0) {
        const frame = buffer.slice(0, position)
        buffer = buffer.slice(position + 2)
        const lines = frame.split('\n'),
          type =
            lines
              .find(line => line.startsWith('event:'))
              ?.slice(6)
              .trim() || 'message'
        const body = lines
          .filter(line => line.startsWith('data:'))
          .map(line => line.slice(5).trimStart())
          .join('\n')
        if (body) listener(type, JSON.parse(body))
      }
      if (done) break
    }
  } finally {
    reader.releaseLock()
  }
}
