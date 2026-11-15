import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import {
  getSharedModels,
  saveModelCapabilities,
  saveRuntimeDefaults,
  type RuntimeDefaults,
  type SharedModels,
} from '@/services/model'
import { useModelStore } from '@/store/modelStore'

const fields = {
  context_tokens: '估算上下文窗口',
  request_output_tokens: '请求输出预算',
  read_timeout_seconds: '读取等待（秒）',
} as const
const defaults: RuntimeDefaults = {
  context_tokens: 65536,
  request_output_tokens: 8192,
  read_timeout_seconds: 300,
  thinking: null,
}
const sources: Record<string, string> = {
  default: '统一默认',
  override: '单模型覆盖',
  unknown: '未知',
  manual: '手工声明',
  builtin: '本机预设',
  provider_api: '供应商API',
  legacy: '旧运行快照',
}
const valueText = (value: number | boolean | null | undefined) =>
  value == null ? '未知' : typeof value === 'boolean' ? (value ? '支持' : '不支持') : String(value)

/** 应用预算与真实能力分开展示，未知能力不会变成虚构的模型上限。 */
export default function ModelRuntimeSettings() {
  const [shared, setShared] = useState<SharedModels | null>(null)
  const [global, setGlobal] = useState(defaults),
    [selected, setSelected] = useState('')
  const [overrides, setOverrides] = useState<Record<string, number | boolean>>({})
  const [busy, setBusy] = useState(false),
    [notice, setNotice] = useState('')
  const mounted = useRef(true),
    inFlight = useRef(false),
    epoch = useRef(0)
  const runtime = useModelStore(state => state.runtimeById[selected])
  const error = useModelStore(state => state.runtimeErrors[selected])
  const loadRuntime = useModelStore(state => state.loadRuntime)
  useEffect(() => {
    mounted.current = true
    void getSharedModels()
      .then(value => {
        if (mounted.current) {
          setShared(value)
          setGlobal(value.runtime_defaults || defaults)
        }
      })
      .catch(() => {
        if (mounted.current) setNotice('参数读取失败，请重试。')
      })
    return () => {
      mounted.current = false
    }
  }, [])
  useEffect(() => {
    if (selected) void loadRuntime(Number(selected))
  }, [selected, loadRuntime])
  const perform = async (action: () => Promise<void>) => {
    if (inFlight.current) return
    const current = epoch.current
    inFlight.current = true
    setBusy(true)
    setNotice('正在保存…')
    try {
      await action()
      if (mounted.current && current === epoch.current)
        setNotice('已保存；新运行采用新参数，旧运行和课程保持原方案')
    } catch {
      if (mounted.current && current === epoch.current)
        setNotice('保存待确认，请核对当前设置。')
    } finally {
      inFlight.current = false
      if (mounted.current) setBusy(false)
    }
  }
  const saveOverride = (reset: { reset_fields?: string[]; reset_all?: boolean } = {}) => {
    if (
      !selected ||
      !confirm('保存此模型的运行参数？新任务将使用这些参数。')
    )
      return
    void perform(async () => {
      // 先收敛同模型元数据读取，再保存，避免旧响应覆盖新预算。
      await loadRuntime(Number(selected))
      const row = await saveModelCapabilities(
        Number(selected),
        reset.reset_fields || reset.reset_all ? {} : overrides,
        reset
      )
      if (!mounted.current) return
      setShared(
        previous =>
          previous && {
            ...previous,
            models: previous.models.map(item => (item.id === row.id ? row : item)),
          }
      )
      setOverrides({})
      await loadRuntime(Number(selected))
    })
  }
  const inputClass = 'min-w-0 rounded border p-2'
  const row = shared?.models.find(item => String(item.id) === selected)
  return (
    <section className="space-y-5 border-b p-4" aria-label="共用模型运行参数">
      <h2 className="font-medium">共用运行参数</h2>
      <p className="text-sm text-neutral-600">
        设置生成笔记和学习教练共用的运行预算。
      </p>
      <fieldset disabled={busy || !shared} className="max-w-3xl space-y-3 rounded border p-4">
        <legend>统一默认</legend>
        {(Object.keys(fields) as (keyof typeof fields)[]).map(name => (
          <label key={name} className="flex items-center justify-between gap-3 text-sm">
            {fields[name]}
            <input
              aria-label={'默认' + fields[name]}
              type="number"
              min="1"
              className={inputClass}
              value={global[name]}
              onChange={event =>
                setGlobal(previous => ({ ...previous, [name]: Number(event.target.value) }))
              }
            />
          </label>
        ))}
        <label className="flex items-center justify-between gap-3 text-sm">
          思考偏好
          <select
            aria-label="默认思考偏好"
            className={inputClass}
            value={global.thinking === null ? 'auto' : String(global.thinking)}
            onChange={event =>
              setGlobal(previous => ({
                ...previous,
                thinking: event.target.value === 'auto' ? null : event.target.value === 'true',
              }))
            }
          >
            <option value="auto">跟随模型默认</option>
            <option value="true">开启</option>
            <option value="false">关闭</option>
          </select>
        </label>
        <Button
          onClick={() =>
            void perform(async () => {
              if (selected) await loadRuntime(Number(selected))
              const value = await saveRuntimeDefaults(global)
              if (mounted.current) {
                setShared(value)
                setGlobal(value.runtime_defaults || global)
                if (selected) await loadRuntime(Number(selected))
              }
            })
          }
        >
          保存统一默认
        </Button>
      </fieldset>
      <fieldset disabled={busy || !shared} className="max-w-3xl space-y-3 rounded border p-4">
        <legend>单模型覆盖与能力资料</legend>
        <select
          aria-label="运行参数模型"
          className="w-full rounded border p-2"
          value={selected}
          onChange={event => {
            epoch.current++
            setSelected(event.target.value)
            setOverrides({})
            setNotice('')
          }}
        >
          <option value="">选择已保存模型</option>
          {shared?.models.map(model => (
            <option key={model.id} value={model.id}>
              {shared.providers.find(provider => provider.id === model.provider_id)?.name ||
                '供应商'}{' '}
              · {model.model_name}
            </option>
          ))}
        </select>
        {selected && (
          <>
            {(Object.keys(fields) as (keyof typeof fields)[]).map(name => (
              <div key={name} className="flex flex-wrap items-center gap-3 text-sm">
                <label className="flex flex-1 items-center justify-between gap-2">
                  {fields[name]}
                  <input
                    aria-label={'覆盖' + fields[name]}
                    className={inputClass}
                    type="number"
                    min="1"
                    value={typeof overrides[name] === 'number' ? (overrides[name] as number) : ''}
                    placeholder={String(row?.capabilities[name] ?? '继承统一默认')}
                    onChange={event =>
                      setOverrides(previous => {
                        const next = { ...previous }
                        if (event.target.value) next[name] = Number(event.target.value)
                        else delete next[name]
                        return next
                      })
                    }
                  />
                </label>
                <span>
                  {runtime
                    ? runtime.runtime_profile.runtime[name] +
                      ' · ' +
                      (sources[runtime.runtime_profile.sources.runtime[name]] || '未知来源')
                    : '正在读取有效参数…'}
                </span>
                <Button
                  variant="outline"
                  disabled={row?.capabilities[name] === undefined}
                  onClick={() => saveOverride({ reset_fields: [name] })}
                >
                  恢复继承
                </Button>
              </div>
            ))}
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <label>
                思考偏好
                <select
                  aria-label="覆盖思考偏好"
                  className={inputClass}
                  value={overrides.thinking === undefined ? 'keep' : String(overrides.thinking)}
                  onChange={event =>
                    setOverrides(previous => {
                      const next = { ...previous }
                      if (event.target.value === 'keep') delete next.thinking
                      else next.thinking = event.target.value === 'true'
                      return next
                    })
                  }
                >
                  <option value="keep">保留已保存覆盖／继承</option>
                  <option value="true">开启</option>
                  <option value="false">关闭</option>
                </select>
              </label>
              <span>
                {runtime
                  ? runtime.runtime_profile.runtime.thinking === null
                    ? '跟随模型默认'
                    : runtime.runtime_profile.runtime.thinking
                      ? '开启'
                      : '关闭'
                  : '待核对'}
              </span>
              <Button
                variant="outline"
                disabled={row?.capabilities.thinking === undefined}
                onClick={() => saveOverride({ reset_fields: ['thinking'] })}
              >
                恢复思考继承
              </Button>
            </div>
            <label className="flex flex-wrap items-center gap-3 text-sm">
              手工声明最大输出上限
              <input
                aria-label="声明最大输出上限"
                type="number"
                min="1"
                className={inputClass}
                value={
                  typeof overrides.max_output_tokens === 'number' ? overrides.max_output_tokens : ''
                }
                placeholder={String(row?.capabilities.max_output_tokens ?? '未知')}
                onChange={event =>
                  setOverrides(previous => {
                    const next = { ...previous }
                    if (event.target.value) next.max_output_tokens = Number(event.target.value)
                    else delete next.max_output_tokens
                    return next
                  })
                }
              />
              <Button
                variant="outline"
                disabled={row?.capabilities.max_output_tokens === undefined}
                onClick={() => saveOverride({ reset_fields: ['max_output_tokens'] })}
              >
                清除声明
              </Button>
            </label>
            <div className="flex flex-wrap gap-2">
              <Button disabled={!Object.keys(overrides).length} onClick={() => saveOverride()}>
                保存单模型覆盖
              </Button>
              <Button variant="outline" onClick={() => saveOverride({ reset_all: true })}>
                全部恢复继承
              </Button>
            </div>
            <div className="space-y-2 rounded bg-neutral-50 p-3 text-sm">
              <h3 className="font-medium">模型能力资料</h3>
              <dl>
                {(
                  ['context_tokens', 'max_output_tokens', 'vision', 'tools', 'thinking'] as const
                ).map(name => (
                  <div className="flex justify-between gap-3" key={name}>
                    <dt>
                      {
                        {
                          context_tokens: '上下文上限',
                          max_output_tokens: '最大输出上限',
                          vision: '图像理解',
                          tools: '工具调用',
                          thinking: '思考能力',
                        }[name]
                      }
                    </dt>
                    <dd>
                      {valueText(runtime?.runtime_profile.limits[name])} ·{' '}
                      {sources[runtime?.runtime_profile.sources.limits[name] || 'unknown'] ||
                        '未知'}
                    </dd>
                  </div>
                ))}
              </dl>
              <p>
                {runtime?.metadata.fetched_at
                  ? 'API资料时间：' +
                    new Date(runtime.metadata.fetched_at * 1000).toLocaleString('zh-CN')
                  : '供应商尚未提供可用能力资料'}
              </p>
              <p>
                状态：
                {{
                  fresh: '有效',
                  stale: '已过期，先沿用',
                  error: '能力资料查询失败',
                  loading: '查询中',
                  unknown: '未知',
                  not_provided: 'API未声明能力',
                }[runtime?.metadata.state || 'unknown'] || '未知'}
                。缓存有效期24小时。
              </p>
              <Button variant="outline" onClick={() => void loadRuntime(Number(selected), true)}>
                刷新能力资料
              </Button>
              <p>
                能力资料来自供应商API。
              </p>
            </div>
            {error && <p role="status">{error}</p>}
          </>
        )}
      </fieldset>
      {notice && (
        <p role="status" className="text-sm">
          {notice}
        </p>
      )}
    </section>
  )
}
