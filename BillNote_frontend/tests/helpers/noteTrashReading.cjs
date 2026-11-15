/** 连接实际阅读Hook、阅读队列、仓库Store和回收适配器；接口仅为内存合成服务。 */
const makeLoader = require('./loadTypescript.cjs')
const { webcrypto } = require('node:crypto')
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b }); return { promise, resolve, reject } }
const tick = async () => { for (let i = 0; i < 40; i++) await Promise.resolve() }

function fixture(options = {}) {
  const original = Object.fromEntries(['window', 'document', 'fetch', 'ResizeObserver', 'requestAnimationFrame', 'cancelAnimationFrame'].map(key => [key, global[key]]))
  const oldError = console.error
  const calls = [], errors = [], timers = new Map(), effects = [], subscriptions = new Set()
  let timerId = 0, sequence = 1, cleanup, load, readGate
  const notes = { a: { id: 'a', head: 'ra', archived: false }, b: { id: 'b', head: 'rb', archived: false } }
  const readings = new Map(['a', 'b'].map(id => [id, { note_id: id, revision_id: 'r' + id, kind: 'markdown', value: { schema: 1, progress: .1, atEnd: false }, version: 1 }]))
  const receipts = new Map(), items = []
  const snapshot = note => ({ id: note.id, head: note.head, created: 1, updated: 1, trashed: null, sequence,
    metadata: { audio_meta: { title: '合成笔记' }, source: {}, completion: {}, model: {}, form: {} }, run: null })
  const listing = () => ({ items: structuredClone(items.filter(item => !['restored', 'cancelled'].includes(item.state))), logical_bytes: 2, quota_bytes: 100 })
  const reply = (status, value) => ({ status, ok: status >= 200 && status < 300, json: async () => structuredClone(value) })
  const listeners = () => { const map = new Map(); return { addEventListener: (name, fn) => map.set(name, fn), removeEventListener: name => map.delete(name), emit: name => map.get(name)?.({}), dispatchEvent: () => true } }
  global.window = listeners(); global.document = { ...listeners(), hidden: false }
  global.ResizeObserver = class { observe() {} disconnect() {} }
  global.requestAnimationFrame = callback => { callback(); return 1 }; global.cancelAnimationFrame = () => {}
  global.crypto ||= webcrypto
  console.error = (...args) => errors.push(args)
  const viewport = { ...listeners(), dataset: {}, parentElement: listeners(), clientWidth: 600,
    scrollTop: 150, scrollHeight: 2000, clientHeight: 500, querySelector: () => null,
    getBoundingClientRect: () => ({ top: 0, height: 500 }) }
  global.fetch = async (url, init = {}) => {
    const path = new URL(url).pathname.replace(/^\/api/, ''), method = init.method || 'GET'
    const body = init.body ? JSON.parse(init.body) : null
    calls.push([method, path, structuredClone(body)])
    if (method === 'GET' && path === '/note-repository/status') return reply(200, { enabled: true, format: 'bilinote-note-repository-v1', authority: 'backend', sequence })
    if (method === 'GET' && path === '/note-repository/notes' && options.refreshUnavailable && items.length)
      throw new TypeError('合成列表读取失败')
    if (method === 'GET' && path === '/note-repository/notes') return reply(200, {
      notes: Object.values(notes).filter(note => !note.archived).map(snapshot),
      removed: Object.values(notes).filter(note => note.archived).map(note => ({ id: note.id, sequence, state: 'trashed' })),
      cursor: sequence, sequence, more: false, groups: [{ id: 'g', name: '合成分组' }], memberships: Object.values(notes).map(note => ({ note_id: note.id, group_id: 'g', position: 0 })),
    })
    if (method === 'GET' && path === '/note-repository/trash') {
      if (options.lookupUnavailable && items.length) throw new TypeError('合成连接失败')
      return reply(200, listing())
    }
    const attachment = path.match(/^\/note-repository\/notes\/([^/]+)\/attachments(?:\/(reading|drafts))?$/)
    if (attachment) {
      const id = attachment[1]
      if (notes[id].archived) return reply(404, { code: 'note_unavailable' })
      if (method === 'GET') {
        const value = { reading: [structuredClone(readings.get(id))], drafts: [], conversations: [], messages: [] }
        if (readGate) { const gate = readGate; readGate = null; await gate.promise; if (gate.failure) return reply(404, { code: 'note_unavailable' }) }
        return reply(200, value)
      }
      if (items.some(item => item.note_id === id && ['waiting', 'capacity'].includes(item.state))) return reply(409, { code: 'note_recycling' })
      if (options.writeGate) await options.writeGate.promise
      if (options.failWrite === id) return reply(503, { code: 'synthetic_write_failed' })
      if (receipts.has(body.operation_id)) return reply(200, receipts.get(body.operation_id))
      if (body.expected_version !== readings.get(id).version) return reply(409, { code: 'attachment_changed' })
      readings.set(id, { note_id: id, revision_id: body.revision_id, kind: body.kind, value: structuredClone(body.value), version: body.expected_version + 1 })
      const value = { saved: true, version: body.expected_version + 1, sequence: ++sequence }
      receipts.set(body.operation_id, value)
      return reply(200, value)
    }
    if (method === 'POST' && path === '/note-repository/notes/a/trash') {
      if (options.archiveGate) await options.archiveGate.promise
      if (options.archiveReject) return reply(409, { code: 'note_identity_changed' })
      const state = options.archiveState || 'archived'
      const item = { id: body.item_id, note_id: 'a', state, snapshot: { head: 'ra', generation: 0, membership: { group_id: 'g' } }, created: 1, expires: 9999999999 }
      items.push(item); notes.a.archived = state === 'archived'; sequence++
      if (options.archiveUnknown) throw new TypeError('合成响应丢失')
      return reply(200, item)
    }
    if (method === 'POST' && path.endsWith('/restore')) {
      notes.a.archived = false; items.at(-1).state = 'restored'; sequence++
      return reply(200, items.at(-1))
    }
    if (method === 'POST' && path === '/note-repository/trash/maintain') {
      if (options.settleWaiting) { notes.a.archived = true; items.at(-1).state = 'archived'; sequence++ }
      return reply(200, listing())
    }
    if (method === 'POST' && path.endsWith('/capacity')) {
      items.at(-1).state = body.permanent ? 'purged' : 'cancelled'; notes.a.archived = body.permanent; sequence++
      return reply(200, items.at(-1))
    }
    if (method === 'POST' && path.endsWith('/purge')) { notes.a.archived = true; items.at(-1).state = 'purged'; return reply(200, { deleted: true }) }
    throw new Error('未登记的合成接口：' + method + ' ' + path)
  }
  const create = initialize => {
    let value
    const get = () => value, set = patch => { const previous = value; value = { ...value, ...(typeof patch === 'function' ? patch(value) : patch) }; for (const fn of subscriptions) fn(value, previous) }
    value = initialize(set, get)
    return Object.assign(select => select ? select(value) : value, { getState: get, setState: set, subscribe: fn => { subscriptions.add(fn); return () => subscriptions.delete(fn) } })
  }
  let taskState = { tasks: ['a', 'b'].map(id => ({ id, generation: 0, status: 'SUCCESS', markdown: [{ ver_id: 'r' + id, content: '合成正文' }], formData: {}, audioMeta: {} })), groups: [], assignments: {}, groupOrder: {}, currentTaskId: 'a' }
  const taskStore = { getState: () => taskState, setState: patch => { taskState = { ...taskState, ...patch } } }
  const chat = { chatHistory: {}, drafts: {}, blockForTrash() {}, removeForTrash() {} }
  const repositoryProxy = { getState: () => load('store/noteRepository/index.ts').useNoteRepository.getState() }
  load = makeLoader({
    react: { useCallback: fn => fn, useState: () => [viewport, () => {}], useLayoutEffect: fn => effects.push(fn) },
    zustand: { create }, 'idb-keyval': { createStore: () => ({}), get: async () => undefined, set: async () => {}, keys: async () => [], delMany: async () => {}, del: async () => {} },
    '@/utils/apiBase': { isProjectDesktop: true, apiUrl: path => 'http://127.0.0.1:8484/api' + path },
    '@/store/noteRepository/groups': { serverGroups: { flush: async () => {} } },
    './index': { useTaskStore: taskStore, useNoteRepository: repositoryProxy, UNGROUPED_ID: '__ungrouped__' },
    '../chatStore': { useChatStore: { getState: () => chat } },
    '../chatStore/persistence': { flushChatPersistence: async () => {} },
    './persistence': { flushTaskPersistence: async () => { if (!repositoryProxy.getState().settled()) throw new Error('合成仓库仍有未保存') } },
    '@/pages/HomePage/utils/taskControl': { lockTaskActions: () => () => {} },
    '@/pages/HomePage/utils/taskGroups': { buildGroups: () => [] },
    '@/services/taskTrash': { listTaskTrash: () => load('store/noteRepository/trash.ts').listRepositoryTrash() },
    'react-hot-toast': { error: message => errors.push(message) },
  }, { VITE_BILINOTE_NOTE_STORAGE: 'repository-v1' })
  const repository = load('store/noteRepository/index.ts').useNoteRepository
  const reading = load('store/readingPosition/index.ts')
  const logic = load('store/taskStore/taskTrash.ts')
  const adapter = load('store/noteRepository/trash.ts')
  repository.subscribe(state => {
    if (state.phase !== 'ready') return
    const removed = taskState.tasks.some(note => note.id === 'a') && !state.notes.a
    taskState = { ...taskState, tasks: Object.keys(state.notes).map(id => ({ id, generation: 0, status: 'SUCCESS', markdown: [], formData: {}, audioMeta: {} })) }
    if (removed && cleanup) { viewport.scrollTop = 900; const run = cleanup; cleanup = null; run() }
  })
  return { options, calls, errors, notes, readings, items, receipts, repository, reading, logic, adapter, viewport,
    status: load('store/persistenceStatus.ts'),
    async mount() {
      await repository.getState().refresh()
      const hook = load('pages/HomePage/hooks/useReadingPosition.ts').useReadingPosition({ taskId: 'a', version: 'ra', kind: 'markdown', content: '合成正文' })
      viewport.dataset.readingIdentity = hook.viewportProps['data-reading-identity']
      cleanup = effects.pop()(); await tick()
      viewport.scrollTop = 300; viewport.emit('wheel'); viewport.emit('scroll')
    },
    holdRead(failure = false) { const gate = deferred(); gate.failure = failure; readGate = gate; return gate },
    async close() {
      if (cleanup) { const run = cleanup; cleanup = null; run() }
      await tick()
      for (const [key, value] of Object.entries(original)) { if (value === undefined) delete global[key]; else global[key] = value }
      console.error = oldError
    },
    tick,
  }
}
module.exports = { fixture, deferred, tick }
