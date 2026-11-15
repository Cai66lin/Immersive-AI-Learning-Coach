/** 实际学习Store和关闭组件共用模拟网关，后端门禁严格拒绝新运行。 */
const makeLoader = require('./loadTypescript.cjs')
const { component, text } = require('./noteTransferSettings.cjs')
const { deferred } = require('./desktopNoteExperience.cjs')

function fixture(options = {}) {
  const calls = [], finished = [], events = new Map()
  let backendClosing = false
  let course = { id: 'synthetic-course', revision: 4, status: options.status || 'uncertain',
    phase: 'analyse', activity: { id: 'synthetic-activity', kind: 'choice' }, units: [], events: [],
    failure: 'request_uncertain' }
  const receipt = { status: 'uncertain', input: '合成已保存输入' }
  const create = initialize => {
    let state
    const get = () => state, set = patch => { state = { ...state, ...(typeof patch === 'function' ? patch(state) : patch) } }
    state = initialize(set, get)
    return Object.assign(select => select(state), { getState: get, setState: set })
  }
  class RequestError extends Error { constructor(category) { super(category); this.category = category } }
  const api = {
    changeMemory: async value => { calls.push('memory:' + value.operation_id); if (options.memoryGate) await options.memoryGate.promise; if (options.memoryFailure) throw new RequestError('save_failed'); return { id: value.memory_id, status: 'ready' } },
    configure: async () => { calls.push('configure'); if (options.configGate) await options.configGate.promise; if (options.configFailure) throw new RequestError('save_failed'); return {} },
    course: async () => ({ ...course, ...(options.pauseBusy ? { transport_status: 'busy' } : {}) }), draft: async () => ({ answer: {} }),
    create: async value => {
      calls.push('create')
      if (backendClosing) throw new RequestError('desktop_closing')
      if (options.commandGate) await options.commandGate.promise
      course = { ...course, id: value.course_id, revision: 1, status: 'waiting' }
      return { run_id: 'synthetic-create-run' }
    },
    saveDraft: async () => { calls.push('draft-save'); if (options.draftGate) await options.draftGate.promise
      if (options.draftFailure) throw new RequestError('save_failed') },
    action: async (id, value) => {
      calls.push('action:' + value.kind)
      if (backendClosing) throw new RequestError('desktop_closing')
      if (value.kind === 'pause' && options.pauseFailure) throw new RequestError('agent_request_failed')
      if (value.kind !== 'pause' && options.commandGate) await options.commandGate.promise
      course = { ...course, revision: course.revision + 1,
        status: value.kind === 'pause' ? 'paused' : 'waiting' }
      return { run_id: value.kind === 'pause' && options.pauseNoRun ? null : 'synthetic-run' }
    },
  }
  const load = makeLoader({ zustand: { create }, '@/services/learningAgent': {
    learningAgent: api, AgentRequestError: RequestError,
    watchRun: async () => { calls.push('watch'); if (options.runGate) await options.runGate.promise },
  } })
  const learning = load('store/learningAgentStore/index.ts')
  learning.useLearningAgentStore.setState({ course: { ...course } })
  const view = component('components/DesktopCloseGuard.tsx', {
    antd: { Modal: 'modal', Button: 'button' },
    '@tauri-apps/api/core': { invoke: async (name, args) => {
      calls.push(name)
      if (name === 'desktop_prepare_close') backendClosing = true
      if (name === 'desktop_finish_close') finished.push(args.attempt)
      return true
    } },
    '@tauri-apps/api/event': { listen: async (name, handler) => { events.set(name, handler); return () => events.delete(name) } },
    '@/store/persistenceStatus': { setClosingPreparation: () => {}, persistenceErrorMessage: error => error.message },
    '@/store/taskStore/persistence': { flushTaskPersistence: async () => calls.push('history-save') },
    '@/store/readingPosition': { flushReadingPositions: async () => calls.push('reading-save') },
    '@/store/chatStore/persistence': { flushChatPersistence: async () => calls.push('chat-save') },
    '@/services/taskSyncCoordinator': { reconcileTasksForClose: async () => calls.push('reconcile') },
    '@/store/learningAgentStore': learning, '@/utils/apiBase': { isProjectDesktop: !options.legacy },
    '@/store/taskStore/taskTrash': { flushTaskTrash: async () => {}, setTaskTrashClosing: () => {} },
    '@/store/noteRepository': { isNoteRepository: false },
    '@/store/noteRepository/close': { freezeRepositoryReads: () => {}, settleRepositoryPreparation: async () => {}, confirmRepositorySaved: async () => {} },
  }, { __TAURI_INTERNALS__: {}, dispatchEvent: () => {} })
  return { view, calls, finished, receipt, learning, text,
    mount: async () => { view.render(); await view.flush() },
    close: async id => { events.get('desktop-close-requested')({ payload: id }); await view.flush() },
    cancel: id => {
      backendClosing = false
      const previous = global.window
      global.window = { dispatchEvent: () => {} }
      try { events.get('desktop-close-cancelled')({ payload: id }) }
      finally { if (previous === undefined) delete global.window; else global.window = previous }
    },
    cleanup: () => { view.unmount(); learning.setLearningAgentClosing(false) },
  }
}

module.exports = { fixture, deferred }
