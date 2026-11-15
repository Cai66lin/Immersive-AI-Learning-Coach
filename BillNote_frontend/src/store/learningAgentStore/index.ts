import { create } from 'zustand'
import { AgentRequestError, learningAgent as api, watchRun } from '@/services/learningAgent'
import { errorText, mergeCourse } from './presentation'
import type {
  Answer,
  Course,
  CourseSummary,
  Health,
  ModelSettings,
  Progress,
  Source,
  MonitoringSnapshot,
  MonitoringAction,
  NotesReaderDraft,
  KnowledgeSummaryDraft,
  NotesWrite,
} from './types'

interface ContinueIntent {
  courseId: string
  eventId: string
  monitorRunId: string | null
  activeRunId: string | null
  requestId: string
  budget: boolean
  navigation: number
  closeGeneration: number
  toolsRevision?: string
}
interface State {
  health: Health | null
  settings: ModelSettings | null
  catalogue: Source[]
  courses: CourseSummary[]
  course: Course | null
  busy: boolean
  leaving: boolean
  connected: boolean
  error: string
  errorReadOnly: boolean
  progress: Progress | null
  monitoring: MonitoringSnapshot | null
  monitoringBusy: boolean
  monitoringError: string
  monitorPanelOpen: boolean
  setMonitorPanelOpen: (open: boolean) => void
  pollMonitoring: (signal?: AbortSignal) => Promise<void>
  decideMonitoring: (action: MonitoringAction) => Promise<boolean>
  partialReference: { course_id: string; attempt_id: string | null; snapshot_ref: string } | null
  choosePartialReference: (snapshotRef: string | null) => boolean
  answer: Answer
  staleDraft: { course_id: string; activity_id: string; answer: Answer } | null
  discardStaleDraft: () => void
  continuationIntent: ContinueIntent | null
  draftState: 'saved' | 'dirty' | 'saving' | 'failed'
  runId: string | null
  pendingMemoryWrite: import('./types').MemoryChange | null
  memoryDraft: import('./types').MemoryDraft | null
  editMemoryDraft: (value: import('./types').MemoryDraft | null) => void
  notesDraft: NotesReaderDraft | null
  notesError: string
  notesFeedbackConflict: { courseId: string; operationId: string } | null
  recoverNotesFeedback: (courseId: string, revision: string, previousOperation: string | null) => Promise<boolean>
  pendingNotesWrite: NotesWrite | null
  editNotesDraft: (value: NotesReaderDraft) => void
  saveNotesDraft: () => Promise<boolean>
  submitNotes: (courseId?: string, answer?: Answer) => Promise<KnowledgeSummaryDraft | null>
  restoreNotesWrite: (document: KnowledgeSummaryDraft) => void
  rebaseNotesDraft: (courseId: string, moduleId: string, revision: string, markdown: string, head: string) => Promise<boolean>
  boot: () => Promise<void>
  open: (id: string) => Promise<void>
  refresh: () => Promise<void>
  createCourse: (sourceIds: string[], consent: boolean) => Promise<void>
  action: (
    kind: string,
    extra?: Record<string, unknown>,
    beforeSend?: () => boolean
  ) => Promise<void>
  applyModelPlan: (revision: string) => Promise<void>
  edit: (answer: Answer) => void
  save: () => Promise<boolean>
  leave: () => Promise<boolean>
  configure: (kind: 'observation' | 'tools', value: unknown) => Promise<boolean>
  changeMemory: (
    value: import('./types').MemoryChange
  ) => Promise<import('./types').MemoryRecord | null>
}
let controller: AbortController | null = null
let generation = 0
let draftTimer: ReturnType<typeof setTimeout> | undefined
let saving: Promise<boolean> | null = null
let notesSaving: Promise<boolean> | null = null
let notesSubmission: Promise<KnowledgeSummaryDraft | null> | null = null
let notesTimer: ReturnType<typeof setTimeout> | undefined
const notesDraftWrites = new Map<string, { operation_id: string; expected_revision: string; markdown: string; note_head?: string }>()
const notesFeedbackWrites = new Map<string, { operation_id: string; proposal_revision: string; previous_operation: string | null; text: string }>()
let completion: Promise<void> | null = null
let closing = false
let closeGeneration = 0
let commandCompletion: Promise<void> | null = null
export const setLearningAgentClosing = (value: boolean) => {
  closing = value
  closeGeneration++
  if (value) useLearningAgentStore.setState({ continuationIntent: null })
}
const beginCommand = () => {
  let finish!: () => void
  const pending = new Promise<void>(resolve => {
    finish = resolve
  })
  commandCompletion = pending
  return () => {
    if (commandCompletion === pending) commandCompletion = null
    finish()
  }
}
const category = (error: unknown) =>
  error instanceof AgentRequestError ? error.category : 'agent_request_failed'

export const useLearningAgentStore = create<State>((set, get) => {
  let commandInFlight = false
  let leaving: Promise<boolean> | null = null
  let navigation = 0
  let monitorRead: Promise<void> | null = null
  let monitorEpoch = 0
  let readFailure = false
  const report = (error: unknown, readOnly = false) => {
    if (readOnly && get().error && !get().errorReadOnly) return
    readFailure = readOnly
    set({ error: errorText(category(error)), errorReadOnly: readOnly })
  }
  const notesRecovery = (view?: KnowledgeSummaryDraft | null) => {
    if (!view) return {}
    const result: Partial<State> = {}
    if (view.recovery && !get().pendingNotesWrite)
      result.pendingNotesWrite = { courseId: view.course_id, command: view.recovery }
    if (view.edit_recoveries?.length) {
      for (const row of view.edit_recoveries)
        notesDraftWrites.set(JSON.stringify([view.course_id, row.module_id]), row.command)
      if (!get().notesDraft?.dirty)
        result.notesDraft = { courseId: view.course_id, revision: view.revision, dirty: true,
          documents: view.edit_recoveries.map(row => ({ module_id: row.module_id,
            revision: row.command.expected_revision, markdown: row.command.markdown })) }
    }
    if (view.feedback_recovery && get().notesFeedbackConflict?.courseId !== view.course_id) {
      notesFeedbackWrites.set(view.course_id, view.feedback_recovery)
      if (!get().notesDraft?.dirty) result.notesDraft = { ...(result.notesDraft || { courseId: view.course_id,
        revision: view.revision, documents: [], dirty: true }), feedback: view.feedback_recovery.text }
    }
    return result
  }
  const publishedDraft = (view: KnowledgeSummaryDraft, courseId: string,
    document: { module_id: string; markdown: string }) =>
    view.course_id === courseId && !view.documents.some(row => row.module_id === document.module_id) &&
    !view.edit_recoveries?.some(row => row.module_id === document.module_id) &&
    view.published.some(row => row.course_id === courseId && row.module_id === document.module_id &&
      (row as typeof row & { confirmed?: boolean }).confirmed === true && !!row.revision_id &&
      view.outline.some(item => item.module_id === row.module_id && item.note_id === row.note_id) &&
      row.markdown === document.markdown)
  const acceptCourse = (incoming: Course, source: 'snapshot' | 'stream' = 'snapshot') => {
    const current = get().course
    const activeRunId =
      source === 'stream' &&
      current?.id === incoming.id &&
      !Object.prototype.hasOwnProperty.call(incoming, 'active_run_id')
        ? current.active_run_id
        : incoming.active_run_id
    const changed = current?.id === incoming.id && current.activity?.id !== incoming.activity?.id
    if (current?.id === incoming.id && current.revision > incoming.revision) return {}
    if (changed && current.activity && get().draftState !== 'saved') {
      clearTimeout(draftTimer)
      return {
        ...notesRecovery(incoming.knowledge_summary),
        course: mergeCourse(current, { ...incoming, active_run_id: activeRunId }),
        staleDraft: get().staleDraft || {
          course_id: current.id,
          activity_id: current.activity!.id,
          answer: get().answer,
        },
        answer: {},
        draftState: 'saved' as const,
        error: '',
        errorReadOnly: false,
      }
    }
    return {
      ...notesRecovery(incoming.knowledge_summary),
      course: mergeCourse(current, { ...incoming, active_run_id: activeRunId }),
      ...(changed ? { answer: {}, draftState: 'saved' as const } : {}),
    }
  }
  const intentCurrent = (intent: ContinueIntent) => {
    const state = get(),
      value = state.monitoring
    return (
      !closing &&
      !state.leaving &&
      navigation === intent.navigation &&
      closeGeneration === intent.closeGeneration &&
      state.course?.id === intent.courseId &&
      state.course.tools_revision === intent.toolsRevision &&
      value?.course_id === intent.courseId &&
      value.monitoring.run_id === intent.monitorRunId &&
      (!value.monitoring.active_run_id || value.monitoring.active_run_id === intent.activeRunId) &&
      (intent.budget ? value.budget.money.event_id : value.monitoring.event?.id) === intent.eventId
    )
  }
  const continueWhenStopped = async () => {
    const intent = get().continuationIntent
    if (!intent) return true
    if (!intentCurrent(intent)) {
      set({ continuationIntent: null })
      return true
    }
    const value = get().monitoring!
    if (
      value.course.resource_uncertain ||
      value.budget.uncertain ||
      value.budget.pending?.some(row => row.uncertain) ||
      value.course.status === 'uncertain' ||
      (value.course.failure &&
        !['monitoring_waiting', 'money_budget_waiting'].includes(value.course.failure))
    ) {
      set({ continuationIntent: null })
      return true
    }
    if (value.course.transport_status === 'busy' || value.course.active_run_id) return true
    if (
      value.course.status !== 'paused' ||
      !['monitoring_waiting', 'money_budget_waiting'].includes(value.course.failure || '')
    ) {
      set({ continuationIntent: null })
      return true
    }
    if (
      value.course.readonly ||
      value.monitoring.waiting ||
      value.monitoring.unsaved ||
      value.monitoring.save_error ||
      get().staleDraft ||
      (value.budget.money.waiting && !value.budget.money.continue_until_boundary)
    )
      return true
    set({ continuationIntent: null })
    await get().action('continue', {}, () => intentCurrent(intent))
    if (get().course?.id === intent.courseId && get().error) {
      set({ monitoringError: get().error })
      return false
    }
    return true
  }
  const applyMonitoring = (value: MonitoringSnapshot) => {
    const current = get().course
    const previous = get().monitoring
    if (
      !current ||
      value.monitoring.version !== 2 ||
      value.budget.version !== 2 ||
      current.id !== value.course_id ||
      value.course.id !== value.course_id ||
      value.course_revision !== value.course.revision ||
      value.course_revision < current.revision ||
      (value.monitoring.active_run_id ?? null) !== (value.course.active_run_id ?? null) ||
      (current.active_run_id &&
        value.monitoring.active_run_id &&
        current.active_run_id !== value.monitoring.active_run_id) ||
      (previous?.course_id === value.course_id &&
        previous.monitoring.run_id === value.monitoring.run_id &&
        (previous.monitoring.revision > value.monitoring.revision ||
          previous.budget.revision > value.budget.revision))
    )
      return false
    set({
      ...acceptCourse({ ...value.course, resource_budget: value.budget }),
      monitoring: value,
      ...(get().partialReference &&
      (get().partialReference!.course_id !== value.course_id ||
        get().partialReference!.attempt_id !== value.monitoring.attempt_id ||
        !['incomplete', 'failed'].includes(value.monitoring.status) ||
        value.monitoring.unsaved ||
        value.monitoring.save_error)
        ? { partialReference: null }
        : {}),
      monitoringError: '',
      busy: value.course.transport_status === 'busy',
      ...(!value.course.active_run_id || value.course.active_run_id !== get().runId
        ? { progress: null }
        : {}),
    })
    return true
  }
  const listen = (id: string, run: string) => {
    controller?.abort()
    const current = ++generation
    controller = new AbortController()
    set({
      runId: run,
      busy: true,
      connected: true,
      ...(get().course?.id === id ? { course: { ...get().course!, active_run_id: run } } : {}),
    })
    completion = watchRun(id, run, controller.signal, (type, value) => {
      if (current !== generation || get().course?.id !== id) return
      if (type === 'view') {
        const incoming = value as Course
        set(acceptCourse(incoming, 'stream'))
      }
      if (type === 'progress') set({ progress: value as Progress })
      if (type === 'error') set({ error: errorText((value as { error: string }).error) })
    })
      .then(async () => {
        if (current !== generation) return
        const course = await api.course(id)
        if (current !== generation) return
        if (get().course?.id !== id) return
        const merged = mergeCourse(get().course, course)
        set({
          ...acceptCourse(course),
          busy: merged.transport_status === 'busy',
          runId: null,
          connected: false,
          progress: null,
        })
        if (course.activity && get().draftState === 'saved' && !get().staleDraft) {
          const answer = get().answer
          const draft = await api.draft(id, course.activity.id)
          if (
            current === generation &&
            get().course?.id === id &&
            get().course?.activity?.id === course.activity.id &&
            get().answer === answer &&
            get().draftState === 'saved' &&
            !get().staleDraft
          )
            set({ answer: draft.answer, draftState: 'saved' })
        }
      })
      .catch(error => {
        if (current !== generation) return
        set({ busy: false, connected: false, runId: null })
        if (!(error instanceof DOMException && error.name === 'AbortError')) report(error, true)
      })
  }
  return {
    health: null,
    settings: null,
    catalogue: [],
    courses: [],
    course: null,
    busy: false,
    leaving: false,
    connected: false,
    error: '',
    errorReadOnly: false,
    progress: null,
    monitoring: null,
    monitoringBusy: false,
    monitoringError: '',
    monitorPanelOpen: false,
    setMonitorPanelOpen: open => set({ monitorPanelOpen: open }),
    partialReference: null,
    staleDraft: null,
    continuationIntent: null,
    discardStaleDraft: () => set({ staleDraft: null }),
    choosePartialReference: snapshotRef => {
      if (snapshotRef === null) {
        set({ partialReference: null })
        return true
      }
      const value = get().monitoring
      if (
        !value ||
        get().course?.id !== value.course_id ||
        value.monitoring.unsaved ||
        value.monitoring.save_error ||
        !['incomplete', 'failed'].includes(value.monitoring.status) ||
        snapshotRef !==
          (value.monitoring.event?.evidence?.snapshot_ref || value.monitoring.attempt_id)
      )
        return false
      set({
        partialReference: {
          course_id: value.course_id,
          attempt_id: value.monitoring.attempt_id,
          snapshot_ref: snapshotRef,
        },
      })
      return true
    },
    pollMonitoring: signal => {
      if (monitorRead) return monitorRead
      const course = get().course
      if (
        !course ||
        closing ||
        get().leaving ||
        commandInFlight ||
        get().monitoringBusy ||
        signal?.aborted
      )
        return Promise.resolve()
      const epoch = monitorEpoch,
        currentNavigation = navigation,
        listenerGeneration = generation,
        listenerRun = get().runId,
        run = course.active_run_id
      monitorRead = (async () => {
        try {
          const value = await api.monitoring(course.id, signal)
          if (
            !signal?.aborted &&
            epoch === monitorEpoch &&
            currentNavigation === navigation &&
            listenerGeneration === generation &&
            get().runId === listenerRun &&
            !get().leaving &&
            !closing &&
            get().course?.id === course.id &&
            get().course?.active_run_id === run
          ) {
            if (applyMonitoring(value)) await continueWhenStopped()
            else {
              const intent = get().continuationIntent
              if (
                intent &&
                value.course_id === intent.courseId &&
                (value.monitoring.run_id !== intent.monitorRunId ||
                  (value.monitoring.active_run_id &&
                    value.monitoring.active_run_id !== intent.activeRunId))
              )
                set({ continuationIntent: null })
            }
          }
        } catch (error) {
          if (
            !signal?.aborted &&
            epoch === monitorEpoch &&
            currentNavigation === navigation &&
            listenerGeneration === generation &&
            get().runId === listenerRun &&
            get().course?.id === course.id &&
            get().course?.active_run_id === run
          )
            set({ monitoringError: errorText(category(error)) })
        } finally {
          monitorRead = null
        }
      })()
      return monitorRead
    },
    decideMonitoring: async action => {
      const snapshot = get().monitoring
      if (
        !snapshot ||
        commandInFlight ||
        get().monitoringBusy ||
        closing ||
        get().leaving ||
        get().course?.id !== snapshot.course_id
      )
        return false
      const budget = action === 'continue_budget'
      const event = snapshot.monitoring.event
      const eventId = budget ? snapshot.budget.money.event_id : event?.id
      if (!eventId) return false
      const currentNavigation = navigation,
        epoch = ++monitorEpoch
      const requestId = crypto.randomUUID()
      commandInFlight = true
      set({ monitoringBusy: true, monitoringError: '', continuationIntent: null })
      const finishCommand = beginCommand()
      let applied = false
      try {
        const value = await api.monitoringDecision(snapshot.course_id, {
          action,
          event_id: eventId,
          expected_revision: budget ? snapshot.budget.revision : event!.revision,
          request_id: requestId,
          ...(snapshot.monitoring.run_id ? { run_id: snapshot.monitoring.run_id } : {}),
        })
        if (
          epoch !== monitorEpoch ||
          currentNavigation !== navigation ||
          get().course?.id !== snapshot.course_id ||
          closing ||
          get().leaving
        )
          return false
        applied = applyMonitoring(value)
        if (!applied) set({ monitoringError: '运行状态已更新，请核对当前状态后重试。' })
        if (
          applied &&
          (action === 'continue_observe' || action === 'continue_budget') &&
          value.monitoring.run_id === snapshot.monitoring.run_id &&
          (budget || value.monitoring.event?.id === eventId)
        ) {
          const confirmedEvent = budget ? value.budget.money.event_id : value.monitoring.event?.id
          if (confirmedEvent)
            set({
              continuationIntent: {
                courseId: value.course_id,
                eventId: confirmedEvent,
                requestId,
                budget,
                monitorRunId: value.monitoring.run_id,
                activeRunId:
                  value.monitoring.active_run_id || snapshot.monitoring.active_run_id || null,
                toolsRevision: value.course.tools_revision,
                navigation: currentNavigation,
                closeGeneration,
              },
            })
        }
      } catch (error) {
        if (currentNavigation === navigation && get().course?.id === snapshot.course_id)
          set({ monitoringError: errorText(category(error)) })
        return false
      } finally {
        commandInFlight = false
        set({ monitoringBusy: false })
        finishCommand()
      }
      if (applied && !(await continueWhenStopped())) return false
      return applied
    },
    answer: {},
    draftState: 'saved',
    runId: null,
    pendingMemoryWrite: null,
    memoryDraft: null,
    editMemoryDraft: memoryDraft => set({ memoryDraft }),
    notesDraft: null,
    notesError: '',
    notesFeedbackConflict: null,
    pendingNotesWrite: null,
    restoreNotesWrite: view => set(notesRecovery(view)),
    editNotesDraft: value => {
      if (get().pendingNotesWrite) return
      const previous = get().notesDraft
      if (previous?.courseId === value.courseId && value.feedback === undefined)
        value = { ...value, feedback: previous.feedback }
      set({ notesDraft: value, notesError: '' })
      clearTimeout(notesTimer)
      if (value.dirty) notesTimer = setTimeout(() => { void get().saveNotesDraft() }, 650)
    },
    rebaseNotesDraft: async (courseId, moduleId, revision, markdown, head) => {
      if (get().pendingNotesWrite || notesSaving) return false
      const key = JSON.stringify([courseId, moduleId])
      if (notesDraftWrites.has(key)) return get().saveNotesDraft()
      notesDraftWrites.set(key, { operation_id: crypto.randomUUID(), expected_revision: revision, markdown, note_head: head })
      const previous = get().notesDraft
      const documents = previous?.courseId === courseId ? previous.documents.filter(row => row.module_id !== moduleId) : []
      set({ notesDraft: { ...(previous?.courseId === courseId ? previous : {}), courseId, revision: previous?.revision || '', dirty: true,
        documents: [...documents, { module_id: moduleId, revision, markdown }] }, notesError: '' })
      return get().saveNotesDraft()
    },
    recoverNotesFeedback: async (courseId, revision, previousOperation) => {
      const conflict = get().notesFeedbackConflict, command = notesFeedbackWrites.get(courseId)
      const currentNavigation = navigation, currentClose = closeGeneration
      if (closing || notesSaving || notesSubmission || conflict?.courseId !== courseId ||
          command?.operation_id !== conflict.operationId) return false
      try {
        const view = await api.knowledgeNotes(courseId)
        const draft = get().notesDraft
        if (closing || navigation !== currentNavigation || closeGeneration !== currentClose ||
            get().notesFeedbackConflict !== conflict || draft?.courseId !== courseId) return false
        if (view.course_id !== courseId || view.revision !== revision ||
            (view.feedback_draft?.operation_id || null) !== previousOperation || view.feedback_recovery) {
          set({ notesError: '反馈版本已变化，请刷新待审内容后核对。' })
          return false
        }
        notesFeedbackWrites.set(courseId, { operation_id: crypto.randomUUID(), proposal_revision: revision,
          previous_operation: previousOperation, text: draft.feedback || '' })
        set({ notesFeedbackConflict: null, notesError: '' })
        return get().saveNotesDraft()
      } catch (error) { set({ notesError: errorText(category(error)) }); return false }
    },
    saveNotesDraft: async () => {
      clearTimeout(notesTimer)
      if (notesSubmission) { set({ notesError: errorText('summary_save_pending') }); return false }
      if (notesSaving) {
        if (!(await notesSaving)) return false
        return get().saveNotesDraft()
      }
      if (get().notesFeedbackConflict?.courseId === get().notesDraft?.courseId && get().notesFeedbackConflict) return false
      if (!get().notesDraft?.dirty && !get().pendingNotesWrite) return true
      notesSaving = (async () => {
        try {
          const write = get().pendingNotesWrite
          if (write) {
            const status = await api.notesOperation(write.courseId, String(write.command.request_id))
            if (status.status !== 'complete') throw new AgentRequestError('summary_save_pending')
            const view = await api.knowledgeNotes(write.courseId), course = await api.course(write.courseId)
            const documents = write.command.documents
            if (get().pendingNotesWrite !== write || view.course_id !== write.courseId || course.id !== write.courseId ||
                course.transport_status === 'busy' || view.recovery ||
                (Array.isArray(documents) && !documents.every(document => publishedDraft(view, write.courseId, document))))
              throw new AgentRequestError('summary_save_pending')
            // 只核对原操作的已存结果；未完成操作由本人沿原ID重试。
            set({ pendingNotesWrite: null, notesError: '' })
          }
          const draft = get().notesDraft
          if (!draft?.dirty) return true
          let current = await api.knowledgeNotes(draft.courseId)
          if (current.course_id !== draft.courseId) throw new AgentRequestError('stale_summary')
          for (const document of draft.documents) {
            const key = JSON.stringify([draft.courseId, document.module_id])
            if (publishedDraft(current, draft.courseId, document) &&
                (!notesDraftWrites.has(key) || notesDraftWrites.get(key)!.markdown === document.markdown)) {
              notesDraftWrites.delete(key)
              continue
            }
            const saved = current.documents.find(row => row.module_id === document.module_id)
            if (!saved) throw new AgentRequestError('stale_summary')
            if (saved.markdown === document.markdown && !notesDraftWrites.has(key)) continue
            if (!notesDraftWrites.has(key)) notesDraftWrites.set(key, { operation_id: crypto.randomUUID(),
              expected_revision: document.revision, markdown: document.markdown })
            const command = notesDraftWrites.get(key)!
            let result
            try { result = await api.saveKnowledgeDraft(draft.courseId, document.module_id, command) }
            catch (error) {
              if (notesDraftWrites.get(key) === command && error instanceof AgentRequestError && (['stale_summary', 'invalid_input', 'operation_conflict'].includes(error.category) ||
                  /^knowledge_(?:markdown|structure|anchor|number|parent|heading|title|reference)_/.test(error.category)))
                notesDraftWrites.delete(key)
              throw error
            }
            if (!result.saved) throw new AgentRequestError('save_not_confirmed')
            if (notesDraftWrites.get(key) !== command) throw new AgentRequestError('operation_conflict')
            notesDraftWrites.delete(key)
            const latest = get().notesDraft
            if (latest?.courseId === draft.courseId) set({ notesDraft: { ...latest, documents: latest.documents.map(row =>
              row.module_id === document.module_id && row.revision === command.expected_revision ? { ...row, revision: result.revision } : row) } })
          }
          current = await api.knowledgeNotes(draft.courseId)
          if (current.course_id !== draft.courseId) throw new AgentRequestError('stale_summary')
          const savedFeedback = current.feedback_draft?.status === 'draft' ? current.feedback_draft.text : ''
          if (notesFeedbackWrites.has(draft.courseId) || draft.feedback !== undefined && draft.feedback !== savedFeedback) {
            if (!notesFeedbackWrites.has(draft.courseId)) notesFeedbackWrites.set(draft.courseId, {
              operation_id: crypto.randomUUID(), proposal_revision: current.revision,
              previous_operation: current.feedback_draft?.operation_id || null, text: draft.feedback || '' })
            const command = notesFeedbackWrites.get(draft.courseId)!
            let saved
            try { saved = await api.saveKnowledgeFeedback(draft.courseId, command) }
            catch (error) {
              if (notesFeedbackWrites.get(draft.courseId) === command && error instanceof AgentRequestError &&
                  ['stale_summary', 'invalid_input', 'operation_conflict'].includes(error.category))
                set({ notesFeedbackConflict: { courseId: draft.courseId, operationId: command.operation_id } })
              throw error
            }
            if (!saved.saved || saved.operation_id !== command.operation_id) throw new AgentRequestError('save_not_confirmed')
            notesFeedbackWrites.delete(draft.courseId)
            current = await api.knowledgeNotes(draft.courseId)
          }
          const latest = get().notesDraft
          if (latest?.courseId === draft.courseId) {
            const unchanged = current.course_id === draft.courseId &&
              (latest.feedback === undefined || latest.feedback === (current.feedback_draft?.status === 'draft' ? current.feedback_draft.text : '')) && latest.documents.every(row =>
              current.documents.some(saved => saved.module_id === row.module_id && saved.markdown === row.markdown) ||
              publishedDraft(current, draft.courseId, row))
            set({ notesDraft: { ...latest, revision: current.revision, dirty: !unchanged }, notesError: '',
              ...(get().course?.id === draft.courseId ? { course: { ...get().course!, knowledge_summary: current } } : {}) })
          }
          return true
        } catch (error) {
          set({ notesError: errorText(category(error)) })
          return false
        } finally { notesSaving = null }
      })()
      if (!(await notesSaving)) return false
      return get().notesDraft?.dirty ? get().saveNotesDraft() : true
    },
    submitNotes: async (courseId, answer) => {
      if (closing || get().leaving) return null
      if (notesSubmission) return notesSubmission
      if (commandInFlight) return null
      const old = get().pendingNotesWrite
      if (old && courseId && old.courseId !== courseId) return null
      if (!old && !(await get().saveNotesDraft())) return null
      if (notesSubmission) return notesSubmission
      const draft = get().notesDraft
      if (!old && !draft && !courseId) return null
      if (closing || get().leaving || commandInFlight) return null
      commandInFlight = true
      const finishCommand = beginCommand()
      const currentNavigation = navigation, currentClose = closeGeneration
      notesSubmission = (async () => {
        let write: NotesWrite | null = old
        try {
          if (!write) {
            const id = courseId || draft!.courseId
            const course = await api.course(id), view = await api.knowledgeNotes(id)
            if (closing || closeGeneration !== currentClose || navigation !== currentNavigation) return null
            if (answer?.action === 'defer_notes' && !view.recovery &&
                (!['summary', 'unit_complete'].includes(course.activity?.kind || '') || course.review_round)) return view
            if (!answer && !draft?.documents.length && !view.recovery) throw new AgentRequestError('invalid_input')
            if (answer?.action === 'organize_notes' && answer.proposal_revision && answer.proposal_revision !== view.revision)
              throw new AgentRequestError('stale_summary')
            const choice = ['organize_notes', 'defer_note_task'].includes(answer?.action || '') ?
              { kind: answer!.action, task_id: answer!.task_id,
                ...(answer!.action === 'organize_notes' ? { proposal_revision: answer!.proposal_revision,
                  ...(answer!.feedback ? { feedback: answer!.feedback } : {}) } : {}) } : answer?.action === 'decide_dispute' ? { kind: 'decide_note_dispute',
              dispute_id: answer.dispute_id, decision: answer.decision } :
              answer?.action === 'defer_notes' ? { kind: 'answer', activity_id: course.activity?.id,
                answer: { action: 'defer_notes', proposal_revision: view.revision, documents: [] } } : null
            write = { courseId: id, command: view.recovery ?? (choice ? { ...choice,
              request_id: crypto.randomUUID(), expected_revision: course.revision } : {
              kind: 'review_notes', request_id: crypto.randomUUID(), expected_revision: course.revision,
              proposal_revision: view.revision, documents: draft!.documents.map(row => ({ module_id: row.module_id, markdown: row.markdown })),
            }) }
            set({ pendingNotesWrite: write, notesError: '' })
          }
          const operation = String(write.command.request_id)
          const status = await api.notesOperation(write.courseId, operation)
          if (status.status === 'rejected') throw new AgentRequestError(status.reason || 'revision_changed')
          // 已提交决定只补齐原意图；本人再次点击才承接同一个操作。
          if (old && status.status === 'pending' && status.reason === 'summary_save_pending') write.runId = undefined
          if (status.run_id) write.runId = status.run_id
          if (status.status !== 'complete' && !status.dispatched && !write.runId) {
            const course = await api.course(write.courseId)
            if (closing || closeGeneration !== currentClose || navigation !== currentNavigation) return null
            if (course.transport_status !== 'busy') {
              const result = await api.publishNotes(write.courseId, write.command)
              write.runId = result.run_id
              set({ pendingNotesWrite: { ...write } })
            }
          }
          for (let attempt = 0; attempt < 40; attempt++) {
            const status = await api.notesOperation(write.courseId, operation)
            if (status.status === 'rejected') throw new AgentRequestError(status.reason || 'revision_changed')
            const current = await api.course(write.courseId)
            if (status.status === 'complete') {
              const course = current, view = await api.knowledgeNotes(write.courseId)
              if (course.transport_status === 'busy') { await new Promise(resolve => setTimeout(resolve, 250)); continue }
              set({ ...(get().course?.id === write.courseId && navigation === currentNavigation &&
                closeGeneration === currentClose && !closing ? acceptCourse(course) : {}),
                pendingNotesWrite: null, notesDraft: null, notesError: '' })
              return view
            }
            if (current.transport_status === 'error' || ['failed', 'uncertain'].includes(current.status))
              throw new AgentRequestError(current.failure || 'summary_save_pending')
            if (status.dispatched && !status.run_id && !write.runId) throw new AgentRequestError('summary_save_pending')
            await new Promise(resolve => setTimeout(resolve, 250))
          }
          throw new AgentRequestError('summary_save_pending')
        } catch (error) {
          if (error instanceof AgentRequestError && ['activity_running', 'stale_summary', 'source_denied',
              'invalid_input', 'revision_changed'].includes(error.category) && !write?.runId)
            set({ pendingNotesWrite: null })
          set({ notesError: errorText(category(error)) })
          return null
        } finally { notesSubmission = null; commandInFlight = false; finishCommand() }
      })()
      return notesSubmission
    },
    boot: async () => {
      try {
        const health = await api.health()
        if (health.service !== 'bilinote-learning-agent' || health.protocol !== 4)
          throw new AgentRequestError('service_identity_mismatch')
        set({ health })
        await Promise.allSettled([
          api
            .settings()
            .then(settings => set({ settings }))
            .catch(error => report(error, true)),
          api
            .catalogue()
            .then(catalogue => set({ catalogue: catalogue.items }))
            .catch(error => report(error, true)),
          api
            .courses()
            .then(courses => set({ courses: courses.items }))
            .catch(error => report(error, true)),
        ])
      } catch (error) {
        report(error, true)
      }
    },
    open: async id => {
      if (get().leaving) return
      const currentNavigation = ++navigation
      set({ continuationIntent: null })
      if (!(await get().save())) return
      if (currentNavigation !== navigation || get().leaving) return
      if (get().course?.id !== id && get().busy) {
        await get().action('pause')
        return
      }
      try {
        controller?.abort()
        generation++
        const current = generation,
          course = await api.course(id)
        if (current !== generation || currentNavigation !== navigation || get().leaving) return
        const draft = course.activity ? await api.draft(id, course.activity.id) : { answer: {} }
        if (current !== generation || currentNavigation !== navigation || get().leaving) return
        set({
          course,
          ...notesRecovery(course.knowledge_summary),
          monitoring: null,
          monitoringError: '',
          partialReference: get().course?.id === id ? get().partialReference : null,
          answer: draft.answer,
          draftState: 'saved',
          error: '',
          progress: null,
          busy: course.transport_status === 'busy',
        })
        if (course.active_run_id) listen(id, course.active_run_id)
      } catch (error) {
        if (currentNavigation === navigation && !get().leaving) report(error, true)
      }
    },
    refresh: async () => {
      if (get().leaving) return
      const id = get().course?.id
      if (id) await get().open(id)
      else await get().boot()
    },
    createCourse: async (sourceIds, consent) => {
      if (
        closing ||
        get().leaving ||
        commandInFlight ||
        get().busy ||
        !sourceIds.length ||
        !consent
      )
        return
      commandInFlight = true
      set({ continuationIntent: null })
      const finishCommand = beginCommand()
      const id = crypto.randomUUID()
      const currentNavigation = navigation,
        currentClose = closeGeneration,
        previousCourse = get().course
      try {
        if (!(await get().save())) return
        if (
          currentNavigation !== navigation ||
          currentClose !== closeGeneration ||
          closing ||
          get().leaving ||
          get().course?.id !== previousCourse?.id ||
          get().course?.revision !== previousCourse?.revision
        )
          return
        set({ busy: true, error: '' })
        const tools = get().settings?.learning_tools
        const result = await api.create({
          course_id: id,
          request_id: crypto.randomUUID(),
          source_ids: sourceIds,
          consent_catalogue: true,
          ...(tools?.enabled
            ? {
                learning_tools: {
                  confirmed: true,
                  configuration_revision: tools.configuration_revision,
                },
              }
            : {}),
        })
        const course = await api.course(id)
        set({
          course,
          answer: {},
          draftState: 'saved',
          monitoring: null,
          monitoringError: '',
          partialReference: null,
        })
        if (result.run_id) listen(id, result.run_id)
        else set({ busy: false })
      } catch (error) {
        set({ busy: false })
        report(error)
      } finally {
        commandInFlight = false
        finishCommand()
      }
    },
    applyModelPlan: async revision => {
      if (
        !revision ||
        !get().course?.model_switch_available ||
        get().busy ||
        (get().course?.readonly && get().course?.readonly_reason !== 'model_changed')
      )
        return
      await get().action('apply_model_plan', {
        expected_plan_revision: revision,
        confirm_model_plan: true,
      })
    },
    action: async (kind, extra = {}, beforeSend) => {
      const course = get().course
      const readonlyAllowed = (value: Course) =>
        !value.readonly ||
        kind === 'pause' ||
        (kind === 'apply_model_plan' &&
          value.readonly_reason === 'model_changed' &&
          value.model_switch_available) ||
        (kind === 'continue' &&
          value.readonly_reason === 'model_changed' &&
          value.saved_result_available === true)
      if (
        (closing && kind !== 'pause') ||
        (get().leaving && kind !== 'pause') ||
        commandInFlight ||
        !course ||
        (get().staleDraft && kind !== 'pause') ||
        !readonlyAllowed(course) ||
        (get().busy && kind !== 'pause')
      )
        return
      commandInFlight = true
      const currentNavigation = navigation,
        currentClose = closeGeneration,
        activity = course.activity?.id,
        run = course.active_run_id
      set({ continuationIntent: null })
      const finishCommand = beginCommand()
      try {
        if (kind !== 'pause' && !(await get().save())) return
        if (
          get().course?.id !== course.id ||
          get().course?.revision !== course.revision ||
          get().course?.activity?.id !== activity ||
          get().course?.active_run_id !== run ||
          !readonlyAllowed(get().course!) ||
          (kind !== 'pause' &&
            (currentNavigation !== navigation ||
              currentClose !== closeGeneration ||
              closing ||
              get().leaving ||
              get().busy ||
              get().staleDraft)) ||
          (beforeSend && !beforeSend())
        )
          return
        readFailure = false
        set({ error: '', busy: true })
        const reference = get().partialReference
        const snapshot = get().monitoring
        const attachReference =
          ['continue', 'confirm_retry', 'confirm_resource'].includes(kind) &&
          reference?.course_id === course.id &&
          snapshot?.course_id === course.id &&
          reference.attempt_id === snapshot.monitoring.attempt_id &&
          !snapshot.monitoring.unsaved &&
          !snapshot.monitoring.save_error &&
          ['incomplete', 'failed'].includes(snapshot.monitoring.status) &&
          reference.snapshot_ref ===
            (snapshot.monitoring.event?.evidence?.snapshot_ref || snapshot.monitoring.attempt_id)
        let answer = get().answer
        const notesAnswer = kind === 'answer' && ['confirm_notes', 'defer_notes'].includes(answer.action || '')
        const notes = notesAnswer ? await api.knowledgeNotes(course.id) : null
        if (notesAnswer && !notes?.recovery) {
          answer = { ...answer, proposal_revision: notes!.revision,
            ...(answer.action === 'confirm_notes' ? { notes_operation_id: answer.notes_operation_id || crypto.randomUUID() } : {}) }
          set({ answer, draftState: 'dirty' })
          if (!(await get().save())) return
        }
        const result = await api.action(course.id, notes?.recovery ?? {
          kind,
          expected_revision: course.revision,
          activity_id: course.activity?.id,
          request_id:
            kind === 'answer' && get().answer.action === 'confirm_notes'
              ? get().answer.notes_operation_id || crypto.randomUUID()
              : crypto.randomUUID(),
          answer,
          ...(attachReference ? { snapshot_ref: reference!.snapshot_ref } : {}),
          ...extra,
        })
        if (attachReference) set({ partialReference: null })
        if (result.run_id) listen(course.id, result.run_id)
        else if (notesAnswer) { set({ busy: false }); await get().refresh() }
        else if (kind === 'pause') {
          // 暂停可能只提交当前运行的中断；没有新run不能继续沿用busy等待新事件。
          while (get().course?.id === course.id && navigation === currentNavigation && closeGeneration === currentClose) {
            const saved = await api.course(course.id)
            if (get().course?.id !== course.id || navigation !== currentNavigation || closeGeneration !== currentClose) return
            const busy = saved.transport_status === 'busy'
            set({ ...acceptCourse(saved), busy, progress: busy ? { phase: 'pausing' } : null })
            if (!busy) break
            await new Promise(resolve => setTimeout(resolve, 250))
          }
        }
        else set({ progress: { phase: 'pausing' } })
      } catch (error) {
        set({ busy: false })
        report(error)
      } finally {
        commandInFlight = false
        finishCommand()
      }
    },
    edit: answer => {
      if (get().staleDraft) return
      set({ answer, draftState: 'dirty' })
      clearTimeout(draftTimer)
      draftTimer = setTimeout(() => {
        void get().save()
      }, 650)
    },
    save: async () => {
      clearTimeout(draftTimer)
      if (!(await get().saveNotesDraft())) return false
      if (get().staleDraft) return false
      if (saving) {
        if (!(await saving)) return false
        return get().save()
      }
      if (get().draftState === 'saved') return true
      const { course, answer } = get()
      if (!course?.activity) return true
      set({ draftState: 'saving' })
      saving = (async () => {
        try {
          await api.saveDraft(course.id, {
            expected_revision: course.revision,
            activity_id: course.activity!.id,
            answer,
          })
          if (
            get().course?.id !== course.id ||
            get().course?.activity?.id !== course.activity!.id ||
            get().staleDraft
          )
            return false
          set({
            draftState: get().answer === answer ? 'saved' : 'dirty',
            error: '',
            errorReadOnly: false,
          })
          return true
        } catch (error) {
          if (
            get().course?.id !== course.id ||
            get().course?.activity?.id !== course.activity!.id ||
            get().staleDraft
          )
            return false
          set({ draftState: 'failed' })
          report(error)
          return false
        } finally {
          saving = null
        }
      })()
      return saving
    },
    leave: () => {
      if (leaving) return leaving
      navigation++
      set({ leaving: true, continuationIntent: null })
      leaving = (async () => {
        try {
          if (!(await get().save())) return false
          if (get().course && !['complete', 'paused'].includes(get().course!.status)) {
            await get().action('pause')
            if (completion) await completion
          }
          if (get().error && !readFailure) return false
          if (get().course && !['complete', 'paused'].includes(get().course!.status)) return false
          if (closing || get().busy) return false
          controller?.abort()
          generation++
          set({
            course: null,
            answer: {},
            progress: null,
            monitoring: null,
            monitoringError: '',
            partialReference: null,
            staleDraft: null,
          })
          await get().boot()
          return true
        } finally {
          set({ leaving: false })
          leaving = null
        }
      })()
      return leaving
    },
    changeMemory: async value => {
      if (closing || commandInFlight) return null
      const pending = get().pendingMemoryWrite
      if (pending && JSON.stringify(pending) !== JSON.stringify(value)) return null
      commandInFlight = true
      const finishCommand = beginCommand()
      set({ pendingMemoryWrite: value })
      try {
        const result = await api.changeMemory(value)
        set({ error: '', pendingMemoryWrite: null })
        if (value.memory_id === get().memoryDraft?.id) set({ memoryDraft: null })
        return result
      } catch (error) {
        if (
          [
            'invalid_input',
            'stale_revision',
            'memory_unavailable',
            'memory_evidence_required',
            'operation_conflict',
            'memory_operation_missing',
          ].includes(category(error))
        )
          set({ pendingMemoryWrite: null })
        report(error)
        return null
      } finally {
        commandInFlight = false
        finishCommand()
      }
    },
    configure: async (kind, value) => {
      if (closing || commandInFlight || get().busy) return false
      commandInFlight = true
      const finishCommand = beginCommand()
      try {
        const settings = await api.configure(kind, value)
        set({ settings, error: '' })
        return true
      } catch (error) {
        report(error)
        return false
      } finally {
        commandInFlight = false
        finishCommand()
      }
    },
  }
})

/** 退出保持当前展示，不清空课程；超时交原桌面确认，不能冒充已保存。 */
export async function prepareLearningAgentClose() {
  closing = true
  useLearningAgentStore.setState({ continuationIntent: null })
  const current = ++closeGeneration
  const stillClosing = () => {
    if (!closing || current !== closeGeneration) throw new Error('学习退出尝试已取消或换代')
  }
  // 已受理的动作先收敛，不能因commandInFlight吞掉本次必要暂停。
  while (commandCompletion) {
    await commandCompletion
    stillClosing()
  }
  const state = useLearningAgentStore.getState()
  if (!(await state.save())) throw new Error('学习草稿尚未保存')
  stillClosing()
  const course = state.course
  if (course && !['paused', 'complete'].includes(course.status)) {
    await state.action('pause')
    stillClosing()
    if (completion) await completion
  }
  stillClosing()
  const latest = useLearningAgentStore.getState()
  if (
    latest.busy ||
    latest.pendingMemoryWrite ||
    latest.pendingNotesWrite ||
    latest.notesDraft?.dirty ||
    latest.memoryDraft?.dirty ||
    (latest.error && !latest.errorReadOnly) ||
    latest.draftState !== 'saved' ||
    (latest.course && !['paused', 'complete'].includes(latest.course.status))
  )
    throw new Error('学习活动尚未确认暂停与保存，请重试或取消退出')
}
