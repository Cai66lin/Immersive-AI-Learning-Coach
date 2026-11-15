import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import {
  getSharedModels,
  saveLearningRoutes,
  selectSharedModel,
  type SharedModels,
} from '@/services/model'
import { useModelStore } from '@/store/modelStore'

const roles = {
  guide: '目标引导',
  analyse: '资料分析',
  route: '路线规划',
  teach: '教学互动',
} as const
type Role = keyof typeof roles

/** 设置按职责分区，共用同一注册表；保存不自动调用模型或改写旧课。 */
export default function LearningModelRoutes({ learning = false }: { learning?: boolean }) {
  const [shared, setShared] = useState<SharedModels | null>(null)
  const [routes, setRoutes] = useState<Partial<Record<Role, number | null>>>({})
  const [busy, setBusy] = useState(false),
    [notice, setNotice] = useState('')
  const inFlight = useRef(false),
    mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    void getSharedModels()
      .then(value => {
        if (mounted.current) {
          setShared(value)
          setRoutes(value.learning_routes || {})
          const id = value.defaults[learning ? 'learning' : 'generation']
          if (id) void useModelStore.getState().loadRuntime(id)
        }
      })
      .catch(() => {
        if (mounted.current) setNotice('模型方案读取失败，请重试。')
      })
    return () => {
      mounted.current = false
    }
  }, [learning])
  const models =
    shared?.models.filter(model =>
      shared.providers.some(provider => provider.id === model.provider_id && provider.enabled)
    ) || []
  const label = (id: number) => {
    const model = shared?.models.find(item => item.id === id)
    return model
      ? (shared?.providers.find(item => item.id === model.provider_id)?.name || '供应商') +
          ' · ' +
          model.model_name
      : '已失效模型'
  }
  const perform = async (action: () => Promise<SharedModels>) => {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setNotice('正在保存…')
    try {
      const value = await action()
      if (mounted.current) {
        setShared(value)
        setRoutes(value.learning_routes || {})
        setNotice('已保存')
      }
    } catch {
      if (mounted.current) setNotice('保存待确认，请核对当前设置。')
    } finally {
      inFlight.current = false
      if (mounted.current) setBusy(false)
    }
  }
  return (
    <section className="border-b p-4" aria-label={learning ? '学习默认与四职责' : '业务默认模型'}>
      <h2 className="font-medium">{learning ? '学习默认与四职责' : '业务默认模型'}</h2>
      <div className="mt-4 max-w-3xl space-y-4">
        {(learning ? (['learning'] as const) : (['generation', 'chat'] as const)).map(business => (
          <label key={business} className="flex items-center gap-3 text-sm">
            <span className="w-24">
              {{ generation: '生成默认', chat: '普通问答默认', learning: '学习默认' }[business]}
            </span>
            <select
              aria-label={
                { generation: '生成默认', chat: '普通问答默认', learning: '学习默认' }[business]
              }
              className="min-w-0 flex-1 rounded border p-2"
              value={shared?.defaults[business] ?? ''}
              disabled={busy || !shared}
              onChange={event => {
                if (event.target.value) {
                  const id = Number(event.target.value)
                  void perform(() => selectSharedModel(business, id))
                  if (business !== 'chat') void useModelStore.getState().loadRuntime(id)
                }
              }}
            >
              <option value="">请选择已保存模型</option>
              {models.map(model => (
                <option key={model.id} value={model.id}>
                  {label(model.id)}
                </option>
              ))}
            </select>
          </label>
        ))}
        {learning && (
          <div className="space-y-3 rounded border p-3">
            {(Object.keys(roles) as Role[]).map(role => (
              <label key={role} className="flex items-center gap-3 text-sm">
                <span className="w-24">{roles[role]}</span>
                <select
                  aria-label={roles[role]}
                  className="min-w-0 flex-1 rounded border p-2"
                  disabled={busy || !shared}
                  value={routes[role] ?? ''}
                  onChange={event => {
                    const id = event.target.value ? Number(event.target.value) : null
                    setRoutes(previous => ({ ...previous, [role]: id }))
                    if (id) void useModelStore.getState().loadRuntime(id)
                  }}
                >
                  <option value="">
                    继承学习默认
                    {shared?.defaults.learning ? '：' + label(shared.defaults.learning) : ''}
                  </option>
                  {models.map(model => (
                    <option key={model.id} value={model.id}>
                      {label(model.id)}
                    </option>
                  ))}
                </select>
              </label>
            ))}
            <Button
              disabled={busy || !shared}
              onClick={() =>
                void perform(() =>
                  saveLearningRoutes(
                    Object.fromEntries(
                      (Object.keys(roles) as Role[]).map(role => [role, routes[role] ?? null])
                    )
                  )
                )
              }
            >
              保存职责方案
            </Button>
          </div>
        )}
        <p className="text-xs text-neutral-500">
          {learning
            ? '共用参数在“AI模型设置”中管理。'
            : '学习模型与云追踪在“学习教练”中管理。'}
        </p>
        {notice && (
          <p role="status" className="text-sm">
            {notice}
          </p>
        )}
      </div>
    </section>
  )
}
