import { create } from 'zustand'
import { IProvider } from '@/types'
import {
  addProvider,
  getProviderById,
  getProviderList,
  updateProviderById,
} from '@/services/model.ts'

interface ProviderStore {
  provider: IProvider[]
  error: string
  setProvider: (provider: IProvider) => void
  setAllProviders: (providers: IProvider[]) => void
  getProviderById: (id: string) => IProvider | undefined
  getProviderList: () => IProvider[]
  fetchProviderList: () => Promise<void>
  loadProviderById: (id: string) => Promise<IProvider>
  addNewProvider: (provider: Partial<IProvider>) => Promise<string>
  updateProvider: (
    provider: Partial<IProvider> & { id: string; confirm_address_reuse?: boolean }
  ) => Promise<void>
}

export const useProviderStore = create<ProviderStore>((set, get) => ({
  provider: [],
  error: '',

  // 添加或更新一个 provider
  setProvider: newProvider =>
    set(state => {
      const exists = state.provider.find(p => p.id === newProvider.id)
      if (exists) {
        return {
          provider: state.provider.map(p => (p.id === newProvider.id ? newProvider : p)),
        }
      } else {
        return { provider: [...state.provider, newProvider] }
      }
    }),

  // 设置整个 provider 列表
  setAllProviders: providers => set({ provider: providers }),
  loadProviderById: async (id: string) => {
    const res = await getProviderById(id)

    const item = res
    return {
      id: item.id,
      name: item.name,
      logo: item.logo,
      apiKey: item.api_key,
      baseUrl: item.base_url,
      type: item.type,
      enabled: item.enabled,
      keyConfigured: item.key_configured ?? !!item.api_key,
    }
  },
  addNewProvider: async provider => {
    const payload = {
      ...provider,
      api_key: provider.apiKey,
      base_url: provider.baseUrl,
    }
    const item = await addProvider(payload)
    await get().fetchProviderList()
    return item
  },
  // 按 id 获取单个 provider
  getProviderById: id => get().provider.find(p => p.id === id),
  updateProvider: async provider => {
    const existing = get().provider.find(p => p.id === provider.id)
    const merged = { ...existing, ...provider }

    const data = {
      ...merged,
      api_key: provider.apiKey === '' ? undefined : merged.apiKey,
      base_url: merged.baseUrl,
    }
    // 拦截器已解包：成功时直接返回 data 部分
    await updateProviderById(data)
    await get().fetchProviderList()
  },
  getProviderList: () => get().provider,
  fetchProviderList: async () => {
    try {
      const res = await getProviderList()

      set({
        error: '',
        provider: res.map(
          (item: {
            id: string
            name: string
            logo: string
            api_key: string
            base_url: string
            type: string
            enabled: number
          }) => {
            return {
              id: item.id,
              name: item.name,
              logo: item.logo,
              apiKey: item.api_key,
              baseUrl: item.base_url,
              type: item.type,
              enabled: item.enabled,
              keyConfigured: !!item.api_key,
            }
          }
        ),
      })
    } catch {
      set({ error: '供应商目录读取失败，请重新打开设置。' })
    }
  },
}))
