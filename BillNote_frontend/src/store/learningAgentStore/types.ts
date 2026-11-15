import type { RuntimeProfile } from '@/services/model'
import type { KnowledgeNote, KnowledgeHeading } from '@/services/noteRepository'
/** 课程状态仅保存公开投影；脱敏调用详情按需读取。 */
export interface Source {
  id: string
  title: string
  revision: string
}
export interface LearningCandidate {
  groupId: string
  groupName: string
  courses: { id: string; title: string }[]
}
export interface Answer {
  selected?: string
  text?: string
  action?: string
  confirm_review?: boolean
  help_direction?: string
  confirm_notes?: boolean
  proposal_revision?: string
  documents?: { module_id: string; markdown: string }[]
  notes_operation_id?: string
  receipt_id?: string
  dispute_id?: string
  decision?: 'verify' | 'omit' | 'later'
  selected_modules?: string[]
  task_id?: string
  feedback?: string
}
export interface KnowledgeOutline {
  module_id: string
  note_id: string
  title: string
  chapters: { unit_id: string; title: string; knowledge_ids: string[]; source_ids: string[];
    sections?: { knowledge_id: string; title: string }[] }[]
}
export interface KnowledgeProposal {
  module_id: string
  note_id: string
  expected_head: string | null
  revision: string
  markdown: string
  base_markdown: string
  structure: KnowledgeNote['structure']
  base_structure: { headings: KnowledgeHeading[] }
  bindings: { knowledge_id: string; anchor: string }[]
  source_refs: string[]
  changes: string[]
  examples: { anchor: string; goal: string; source_refs: string[] }[]
  personal_errors: { knowledge_id: string; attempt_id: string }[]
  unit_ids: string[]
  status: 'pending' | 'applied'
}
export interface KnowledgeSummaryDraft {
  course_id: string
  unit_id: string | null
  revision: string
  documents: KnowledgeProposal[]
  published: KnowledgeNote[]
  outline: KnowledgeOutline[]
  disputes: { id: string; question: string; basis: string; source_refs: string[];
    knowledge_ids: string[]; status: string }[]
  recovery?: Record<string, unknown> | null
  edit_recoveries?: { module_id: string; command: { operation_id: string; expected_revision: string; markdown: string; note_head?: string } }[]
  sources?: Source[]
  reference_targets?: { note_id: string; anchors: string[] }[]
  reference_issues?: { module_id: string; note_id: string; anchor: string; line: number; type: string }[]
  blocked_modules?: string[]
  tasks?: { id: string; unit_id: string; title: string; active: boolean; repairable?: boolean; status: 'queued' | 'working' | 'deferred' | 'proposed' }[]
  feedback_draft?: { text: string; proposal_revision: string; operation_id: string; status: 'draft' | 'submitted' } | null
  feedback_recovery?: { operation_id: string; proposal_revision: string; previous_operation: string | null; text: string } | null
}
export interface NotesReaderDraft {
  courseId: string
  revision: string
  documents: { module_id: string; revision: string; markdown: string }[]
  dirty: boolean
  feedback?: string
}
export interface NotesWrite {
  courseId: string
  command: Record<string, unknown>
  runId?: string
}
export interface Activity {
  id: string
  kind: string
  title: string
  body: string
  options?: { id: string; label: string; description?: string }[]
  references?: string[]
  hint?: string
  answer_prompt?: string
  review_available?: boolean
  selection_feedback?: { selected: string; correct: string; is_correct: boolean }
  next_unit_title?: string | null
  summary_confirmed?: boolean
}
export interface CourseEvent {
  kind: string
  at: string
  revision: number
}
export interface Unit {
  title: string
  theme: string
  objective: string
  source_ids: string[]
}
export type ModelRole = 'guide' | 'analyse' | 'route' | 'teach'
export interface CourseModelPlan {
  version: number
  roles: Record<
    ModelRole,
    {
      model: string
      provider_id: string
      provider_name: string
      binding: { model_id: number; revision: string }
      capabilities: Record<string, number | boolean | string>
      inherited: boolean
      runtime_profile: RuntimeProfile
    }
  >
}
export interface Course {
  knowledge_summary?: KnowledgeSummaryDraft | null
  unit_completed?: boolean
  unit_boundary?: boolean
  next_unit_title?: string | null
  tools_revision?: string
  related_memories?: { id: string; title: string; emphasized: boolean }[]
  review_suggestions?: {
    id: string
    title: string
    memory_ids: string[]
    due_at: string
    status: string
    due: boolean
    resume_available: boolean
  }[]
  learning_tools?: LearningTools
  evidence?: EvidenceItem[]
  resource_budget?: ResourceStatus
  knowledge_environment?: VersionEnvironment
  review_stage?: 'practice' | 'help' | 'answer'
  resource_uncertain?: boolean
  review_round?: boolean
  framework?: {
    documents: KnowledgeOutline[]
    revision: number
    awaiting_confirmation: boolean
    source_count: number
    covered_concepts: number
    coverage_note: string
    units: {
      number: number
      title: string
      objective: string
      source_ids: string[]
      prerequisite_units: number[]
      teaching_supplements: string[]
    }[]
  } | null
  id: string
  name: string
  protocol: number
  revision: number
  phase: string
  status: string
  created_at?: string
  updated_at?: string
  model_mode: string
  failure?: string
  transport_status?: string
  active_run_id?: string
  readonly?: boolean
  readonly_reason?: string
  saved_result_available?: boolean
  preparation?: { analysed: number; total: number }
  source_tasks?: {
    source_id: string
    title: string
    status: 'pending' | 'running' | 'ready' | 'failed' | 'uncertain'
    reason?: string
  }[]
  unit_index: number
  units: Unit[]
  activity?: Activity | null
  events: CourseEvent[]
  sources?: Source[]
  source_count?: number
  guide_history?: { activity: Activity; answer?: Answer }[]
  observability_missing?: boolean
  model_plan?: CourseModelPlan | null
  model_plan_pending?: boolean
  model_switch_available?: boolean
}
export interface ModelSettings {
  note_tools?: { ready: boolean; error: string | null }
  learning_tools?: LearningTools & { configuration_revision: string }
  search_providers?: { id: string; name: string; key_configured: boolean }[]
  model_ready?: boolean
  model_error?: string | null
  trace_endpoint?: string
  trace_agent_id?: string
  trace_environment?: string
  mode: 'mock' | 'real'
  base_url: string
  model: string
  key_configured: boolean
  tracing_enabled: boolean
  trace_project: string
  trace_key_configured: boolean
  configuration_revision: string
  storage_available: boolean
  capabilities: Record<string, number | boolean | string>
  model_managed?: boolean
  learning_plan?: CourseModelPlan | null
  learning_plan_revision?: string | null
}
export interface Health {
  service: string
  protocol: number
  instance: string
  mode: string
  active_courses: number
}
export interface CourseSummary {
  id: string
  name?: string
  phase?: string
  status?: string
  transport_status?: string
  created_at?: string
  updated_at?: string
}
export interface Progress {
  kind?: string
  phase?: string
  completed?: number
  total?: number
}

export type ResourceLimits = Partial<
  Record<
    | 'search_requests'
    | 'fetch_requests'
    | 'model_requests'
    | 'model_input_tokens'
    | 'model_output_tokens'
    | 'transcript_seconds'
    | 'transcript_requests',
    number
  >
>
export interface LearningTools {
  version: 2
  enabled: boolean
  web: boolean
  transcript: boolean
  memory: boolean
  download: boolean
  audio: boolean
  images: boolean
  search_provider_id: string | null
  search_provider_revision?: string | null
  transcriber: { transcriber_type: string; whisper_model_size?: string } | null
  monitoring: {
    repeat_limit: number
    stall_seconds: number
    long_seconds: number
    recheck_seconds: number
  }
  money_budget: { enabled: boolean; amount: string | null; currency: string; warning_ratio: number }
  rates: LearningRate[]
}
interface LearningRateFields {
  source: string
  at: string
  currency: string
  input?: string
  cache_read?: string
  cache_write?: string
  output?: string
  cache_write_applicable?: boolean
  per_request?: string
  per_second?: string
  engine?: string
}
export type LearningRate = LearningRateFields &
  (
    | { service?: 'model'; endpoint: string; model: string }
    | { service: 'search' | 'fetch' | 'transcript'; endpoint?: string; model?: string }
  )
export interface ResourceStatus {
  version: 2
  revision: number
  used: ResourceLimits
  uncertain: boolean
  unknown_usage?: boolean
  pending?: {
    id: string
    receipt: string
    resources: string[]
    uncertain: boolean
    retry_available: boolean
    confirmed?: boolean
    confirmation_id?: string
  }[]
  money: {
    enabled: boolean
    amount?: string | null
    known_amount?: string | null
    currency: string
    limit?: string | null
    warning_ratio: number
    warning: boolean
    waiting: boolean
    unknown_count: number
    event_id?: string | null
    continue_until_boundary?: boolean
  }
}
export interface MonitorView {
  version: 2
  revision: number
  run_id: string | null
  active_run_id?: string | null
  attempt_id: string | null
  operation: string | null
  status: string
  started_at: string | null
  last_progress_at: string | null
  elapsed_seconds: number
  progress: { content_chars: number; reasoning_chars: number; argument_chars: number }
  event: {
    id: string
    revision: number
    kind: string
    severity: string
    state: string
    reason: string
    evidence: { snapshot_ref?: string; [key: string]: unknown }
  } | null
  waiting: boolean
  interrupt_state: string
  unsaved: boolean
  save_error: string | null
  counts: { requests: number; finished: number; repeats: number }
  correction?: {
    target: string
    operation: string
    active: boolean
    elapsed_seconds: number
    error_count: number
  } | null
  pause_requested?: boolean
  details?: {
    request?: string
    partial?: { content: string; reasoning: string; arguments: string }
    [key: string]: unknown
  }
}
export interface MonitoringSnapshot {
  course_id: string
  course_revision: number
  course: Course
  monitoring: MonitorView
  budget: ResourceStatus
}
export type MonitoringAction =
  | 'continue_observe'
  | 'pause_after_current'
  | 'interrupt_now'
  | 'continue_budget'
export type LearningCapabilities = Pick<
  LearningTools,
  'web' | 'transcript' | 'memory' | 'download' | 'audio' | 'images'
>
export interface EvidenceItem {
  id: string
  kind: 'web' | 'transcript' | 'memory'
  title: string
  url?: string | null
  version?: string | null
  representation: string
  available: boolean
  scope?: MemoryScope | null
}
export interface MemoryRecord {
  summary_ref?: { course_id: string; note_id: string; revision: string; knowledge_id: string; anchor: string }
  id: string
  knowledge_key?: string
  revision: number
  kind: 'experience' | 'method' | 'knowledge' | 'inference'
  body: string
  origin_course_id: string
  status: string
  version?: string | null
  sources: unknown[]
  evidence: unknown[]
  pending_operation_id?: string
  scope?: MemoryScope
}
export type VersionEnvironment = Record<string, string>
export interface MemoryScope {
  kind: 'general' | 'versions' | 'pending'
  versions: VersionEnvironment
}
export interface MemoryDraft {
  id: string
  revision: number
  body: string
  scopeKind: MemoryScope['kind']
  versionsText: string
  record: MemoryRecord
  dirty: boolean
}
export interface MemoryChange {
  operation_id: string
  memory_id?: string
  expected_revision?: number
  body?: string
  delete?: boolean
  resume?: boolean
  scope?: MemoryScope
}
