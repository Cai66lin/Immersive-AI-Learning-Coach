const component = require('./modelManagement.cjs')
const { result, deferred } = require('./modelCapabilityMetadata.cjs')
function fixture() {
  const calls = [], gate = deferred()
  const shared = { runtime_defaults: { context_tokens: 65536, request_output_tokens: 8192, read_timeout_seconds: 300, thinking: null },
    models: [{ id: 1, provider_id: 'p', model_name: '未预设模型', capabilities: { request_output_tokens: 20000 } }], providers: [{ id: 'p', name: '合成供应商', enabled: 1 }], defaults: {} }
  const store = { runtimeById: { 1: result(1) }, runtimeErrors: {}, loadRuntime: async (...args) => calls.push(['read', ...args]) }
  const view = component('pages/SettingPage/ModelRuntimeSettings.tsx', { '@/store/modelStore': { useModelStore: select => select(store) },
    '@/services/model': { getSharedModels: async () => shared, saveRuntimeDefaults: async value => { calls.push(['defaults', value]); await gate.promise; return { ...shared, runtime_defaults: value } },
      saveModelCapabilities: async (id, values, reset) => { calls.push(['override', id, values, reset]); return shared.models[0] } } })
  return { view, calls, gate, shared, ...component }
}
module.exports = { fixture }
