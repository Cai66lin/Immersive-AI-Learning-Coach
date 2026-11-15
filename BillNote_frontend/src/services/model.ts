import request from '@/utils/request.ts'

// opts.silent: 让本次请求失败时不弹全局红 toast（调用方自行 catch 处理，
// 比如 onboarding 撞名重试这种预期内失败）
interface CallOpts {
  silent?: boolean
}
const cfg = (o?: CallOpts) => (o?.silent ? { suppressToast: true } : undefined)
export interface ProviderRow {
  id: string
  name: string
  logo: string
  type: string
  api_key: string
  base_url: string
  enabled: number
  key_configured?: boolean
}
export interface StoredModel {
  id: string | number
  provider_id: string
  model_name: string
  created_at?: string
}
export interface RemoteModel {
  id: string
  created: number
  object: string
  owned_by: string
  permission: string
  root: string
}

export const getProviderList = async (opts?: CallOpts) => {
  return await request.get<unknown, ProviderRow[]>('/get_all_providers', cfg(opts))
}
export const getProviderById = async (id: string) => {
  return await request.get<unknown, ProviderRow>(`/get_provider_by_id/${id}`)
}
export const updateProviderById = async (
  data: Partial<ProviderRow> & { id: string; confirm_address_reuse?: boolean },
  opts?: CallOpts
) => {
  return await request.post('/update_provider', data, cfg(opts))
}

export const addProvider = async (data: Partial<ProviderRow>, opts?: CallOpts) => {
  return await request.post<unknown, string>('/add_provider', data, cfg(opts))
}

export interface ModelProbeResult {
  passed: boolean
  response: 'passed' | 'failed' | 'unverified'
  tools: 'passed' | 'failed' | 'unverified'
  reason: string
  http_status: number | null
  requests: number
  elapsed_ms: number
}
export const testConnection = async (
  data: {
    id?: string
    model: string
    base_url?: string
    api_key?: string
    confirm_address_reuse?: boolean
    acknowledged?: true
  },
  opts?: CallOpts
) => {
  // 兼容旧调用方的类型；未明确确认时由后端拒绝，绝不补成收费授权。
  return await request.post<unknown, ModelProbeResult>('/connect_test', data, cfg(opts))
}

export const fetchModels = async (providerId: string) => {
  return await request.get<
    unknown,
    {
      models: RemoteModel[] | { data: RemoteModel[] }
      source?: string
      remote_succeeded?: boolean
      error?: string
      warning?: string
    }
  >('/model_list/' + providerId)
}

export const fetchEnableModelById = async (id: string) => {
  return await request.get<unknown, StoredModel[]>('/model_enable/' + id)
}

export async function addModel(data: { provider_id: string; model_name: string }, opts?: CallOpts) {
  return request.post('/models', data, cfg(opts))
}

export const fetchEnableModels = async () => {
  return await request.get<unknown, StoredModel[]>('/model_list')
}

export const deleteModelById = async (modelId: number) => {
  return await request.get(`/models/delete/${modelId}`)
}

export interface SharedModel {
  id: number
  provider_id: string
  model_name: string
  revision: string
  capabilities: Record<string, number | boolean | string>
}
export interface SharedModels {
  runtime_defaults?: RuntimeDefaults
  models: SharedModel[]
  providers: { id: string; name: string; key_configured: boolean; enabled: number }[]
  defaults: Partial<Record<'generation' | 'chat' | 'learning', number>>
  learning_routes?: Partial<Record<'guide' | 'analyse' | 'route' | 'teach', number>>
}
export const getSharedModels = (): Promise<SharedModels> => request.get('/model-settings')
export const selectSharedModel = (
  business: 'generation' | 'chat' | 'learning',
  model_id: number
): Promise<SharedModels> => request.post('/model-settings/selection', { business, model_id })
export const saveModelCapabilities = (
  id: number,
  capabilities: Record<string, number | boolean>,
  reset: { reset_fields?: string[]; reset_all?: boolean } = {}
): Promise<SharedModel> =>
  request.put(`/model-settings/models/${id}/capabilities`, { capabilities, ...reset })
export const saveLearningRoutes = (
  routes: Partial<Record<'guide' | 'analyse' | 'route' | 'teach', number | null>>
): Promise<SharedModels> => request.put('/model-settings/learning-routes', { routes })

export interface RuntimeDefaults {
  context_tokens: number
  request_output_tokens: number
  read_timeout_seconds: number
  thinking: boolean | null
}
export interface RuntimeProfile {
  version: number
  runtime: RuntimeDefaults
  limits: { context_tokens: number | null; max_output_tokens: number | null; vision: boolean | null; tools: boolean | null; thinking: boolean | null }
  sources: { runtime: Record<string, string>; limits: Record<string, string> }
  metadata: { fetched_at: number | null }
}
export interface ModelRuntime {
  model_id: number
  runtime_profile: RuntimeProfile
  metadata: { state: string; refresh_due: boolean; fetched_at?: number | null; reason?: string }
}
export const getModelRuntime = (id: number): Promise<ModelRuntime> => request.get(`/model-settings/models/${id}/runtime`, cfg({ silent: true }))
export const refreshModelMetadata = (id: number, force = false): Promise<ModelRuntime> =>
  request.post(`/model-settings/models/${id}/capability-metadata`, { force }, cfg({ silent: true }))
export const saveRuntimeDefaults = (runtime_defaults: RuntimeDefaults): Promise<SharedModels> =>
  request.put('/model-settings/runtime-defaults', { runtime_defaults })
