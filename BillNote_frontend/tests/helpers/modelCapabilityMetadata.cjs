const loadTypescript = require('./loadTypescript.cjs')
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no }); return { promise, resolve, reject } }
const result = (id, output = 8192, due = true) => ({ model_id: id, runtime_profile: {
  runtime: { context_tokens: 65536, request_output_tokens: output, read_timeout_seconds: 300, thinking: null },
  limits: { context_tokens: null, max_output_tokens: null, vision: null, tools: null, thinking: null },
  sources: { runtime: {}, limits: {} }, metadata: { fetched_at: null } }, metadata: { state: 'unknown', refresh_due: due } })
function fixture(options = {}) {
  const calls = []
  const api = { getModelRuntime: async id => { calls.push(['local', id]); return options.local ? options.local(id) : result(id) },
    refreshModelMetadata: async (id, force) => { calls.push(['metadata', id, force]); return options.refresh ? options.refresh(id, force) : result(id, 8192, false) } }
  const load = loadTypescript({ '@/utils/apiBase': { isProjectDesktop: options.project !== false },
    'zustand/middleware': { devtools: value => value }, '@/services/model': api })
  return { store: load('store/modelStore/index.ts').useModelStore, calls }
}
module.exports = { fixture, result, deferred }
