import { create } from 'zustand'
import { devtools } from 'zustand/middleware'
import { isDesktopWorkspace } from '@/utils/apiBase'
import { modelIdentity } from '@/utils/modelIdentity'
import { getSharedModels, getModelRuntime, refreshModelMetadata, type ModelRuntime } from '@/services/model'
import {
  fetchModels,
  addModel,
  fetchEnableModels,
  fetchEnableModelById,
  deleteModelById
} from '@/services/model'

interface IModel {
  id: string
  created: number
  object: string
  owned_by: string
  permission: string
  root: string
}

interface IModelListItem {
  id: string
  provider_id: string
  provider_name?: string
  model_name: string
  created_at?: string
}

interface ModelStore {
  runtimeById: Record<string, ModelRuntime>
  runtimeErrors: Record<string, string>
  loadRuntime: (id: number, force?: boolean) => Promise<void>
  models: IModel[]
  modelList: IModelListItem[]
  loading: boolean
  selectedModel: string

  loadModels: (providerId: string) => Promise<void>
  loadModelsById: (providerId: string) => Promise<IModelListItem[]>
  loadEnabledModels: () => Promise<void>
  addNewModel: (providerId: string, modelId: string) => Promise<void>
  deleteModel: (modelId: number) => Promise<void>
  setSelectedModel: (modelId: string) => void
  clearModels: () => void
}

let enabledRequest = 0
let selectionEpoch = 0
let selectionInitialized = false
const runtimeRequests = new Map<number, Promise<void>>()

export const useModelStore = create<ModelStore>()(
  devtools((set) => ({
    runtimeById: {},
    runtimeErrors: {},
    loadRuntime: async (id, force = false) => {
      if (!isDesktopWorkspace || !Number.isInteger(id) || id < 1) return
      if (runtimeRequests.has(id)) return runtimeRequests.get(id)
      const pending = (async () => {
        try {
          const local = await getModelRuntime(id)
          set(state => ({ runtimeById: { ...state.runtimeById, [id]: local }, runtimeErrors: { ...state.runtimeErrors, [id]: '' } }))
          if (force || local.metadata.refresh_due) {
            const value = await refreshModelMetadata(id, force)
            set(state => ({ runtimeById: { ...state.runtimeById, [id]: value } }))
          }
        } catch {
          set(state => ({ runtimeErrors: { ...state.runtimeErrors, [id]: '能力资料读取失败，请重试。' } }))
        } finally { runtimeRequests.delete(id) }
      })()
      runtimeRequests.set(id, pending)
      return pending
    },
    models: [],
    modelList: [],
    loading: false,
    selectedModel: '',

    //  获取所有可用模型 (全局可用模型列表)
    loadEnabledModels: async () => {
      const request = ++enabledRequest
      const epoch = selectionEpoch
      try {
        set({ loading: true })
        if (isDesktopWorkspace) {
          const shared = await getSharedModels()
          if (request !== enabledRequest) return
          const list = shared.models.filter(row => shared.providers.some(provider => provider.id === row.provider_id && provider.enabled))
            .map(row => ({ ...row, id: String(row.id), provider_name: shared.providers.find(provider => provider.id === row.provider_id)?.name }))
          const selected = list.find(row => Number(row.id) === shared.defaults.generation)
          set(state => {
            // 仅首次装配采用服务端既有默认；普通目录读取不覆盖本会话明确选择。
            const initial = !selectionInitialized && epoch === selectionEpoch && !state.selectedModel
            const present = list.some(row => modelIdentity(row) === state.selectedModel)
            const reference = initial ? selected ? modelIdentity(selected) : '' :
              present || epoch !== selectionEpoch ? state.selectedModel : ''
            selectionInitialized = true
            return { modelList: list, selectedModel: reference }
          })
          return
        }
        const list = await fetchEnableModels()
        set({ modelList: list.map(row => ({ ...row, id: String(row.id) })) })
      } catch (error) {
        if (isDesktopWorkspace && request !== enabledRequest) return
        if (!isDesktopWorkspace) set({ modelList: [] })
        console.error('加载可用模型失败', error)
      } finally {
        if (!isDesktopWorkspace || request === enabledRequest) set({ loading: false })
      }
    },

    //  通过 provider 获取该供应商的模型列表
    loadModels: async (providerId: string) => {
      try {
        set({ loading: true })
        const res = await fetchModels(providerId)

        let models: IModel[] = []

        // 兼容 SyncPage 分页对象与普通数组两种格式
        if (Array.isArray(res.models)) {
          models = res.models
        } else if (res.models?.data && Array.isArray(res.models.data)) {
          models = res.models.data
        }

        set({ models })
      } catch (error) {
        set({ models: [] })
        console.error('加载模型列表失败', error)
      } finally {
        set({ loading: false })
      }
    },

    //  单独获取某个供应商下已启用模型
    loadModelsById: async (providerId: string) => {
      try {
        const models = await fetchEnableModelById(providerId)
        console.log('获取供应商模型成功:', models)
        return models.map(row => ({ ...row, id: String(row.id) }))
      } catch (error) {
        console.error('加载供应商模型失败', error)
        return []
      }
    },

    //  新增模型逻辑
    addNewModel: async (providerId: string, modelId: string) => {
      try {
        await addModel({ provider_id: providerId, model_name: modelId })
          console.log('新增模型成功:', modelId)
          set((state) => ({
            models: [
              ...state.models,
              {
                id: modelId,
                created: Date.now(),
                object: 'model',
                owned_by: '',
                permission: '',
                root: '',
              },
            ],
          }))
      } catch (error) {
        throw error
      }
    },

    //  删除模型
    deleteModel: async (modelId: number) => {
      try {
        await deleteModelById(modelId)
        //  删除后更新本地状态（可选）
        set((state) => ({
          models: state.models.filter((model) => model.id !== modelId.toString())
        }))
      } catch (error) {
        console.error('删除模型失败', error)
      }
    },

    //  切换选中模型
    setSelectedModel: (modelId: string) => {
      selectionEpoch++
      selectionInitialized = true
      set({ selectedModel: modelId })
    },

    //  清空
    clearModels: () => {
      if (isDesktopWorkspace) { enabledRequest++; selectionEpoch++; selectionInitialized = false }
      set({ models: [], selectedModel: '', modelList: [], ...(isDesktopWorkspace ? { loading: false } : {}) })
    },
  }))
)
