import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { learningAgent } from '@/services/learningAgent'
import type { LearningTools, ModelSettings } from '@/store/learningAgentStore/types'
import LearningModelRoutes from './LearningModelRoutes'
import { useLearningAgentStore } from '@/store/learningAgentStore'
import LearningMemory from './LearningMemory.tsx'

/** 学习专属配置的唯一设置入口；空密钥沿用服务端原加密值。 */
export default function LearningCoach() {
  const [settings, setSettings] = useState<ModelSettings | null>(null)
  const [tools, setTools] = useState<LearningTools | null>(null)
  const [rates, setRates] = useState('[]')
  const [toolsSaving, setToolsSaving] = useState(false),
    [toolsNotice, setToolsNotice] = useState('')
  const [memoryOpen, setMemoryOpen] = useState(false)
  const toolsInFlight = useRef(false)
  const transcriber = useRef<LearningTools['transcriber']>(null)
  const [key, setKey] = useState(''),
    [project, setProject] = useState('')
  const [enabled, setEnabled] = useState(false),
    [consent, setConsent] = useState(false)
  const [notice, setNotice] = useState(''),
    [saving, setSaving] = useState(false)
  const mounted = useRef(true),
    inFlight = useRef(false)
  useEffect(() => {
    mounted.current = true
    void learningAgent
      .settings()
      .then(value => {
        if (mounted.current) {
          setSettings(value)
          if (value.learning_tools) {
            const { configuration_revision: _revision, ...policy } = value.learning_tools
            if (_revision) {
              setTools({ ...policy, transcriber: transcriber.current || policy.transcriber })
              setRates(JSON.stringify(policy.rates, null, 2))
            }
          }
          setEnabled(value.tracing_enabled)
          setProject(value.trace_project)
        }
      })
      .catch(() => {
        if (mounted.current) setNotice('学习设置读取失败，请检查服务状态。')
      })
    void learningAgent
      .transcriber()
      .then(engine => {
        transcriber.current = engine
        if (mounted.current)
          setTools(previous => (previous ? { ...previous, transcriber: engine } : previous))
      })
      .catch(() => {
        if (mounted.current) setToolsNotice('转录配置读取失败，请查看音频转写设置。')
      })
      .catch(() => {
        if (mounted.current) setNotice('学习设置读取失败，请检查服务状态。')
      })
    return () => {
      mounted.current = false
    }
  }, [])
  const save = async () => {
    if (inFlight.current || !settings || (enabled && !consent)) return
    inFlight.current = true
    setSaving(true)
    setNotice('正在保存追踪设置…')
    try {
      const saved = await useLearningAgentStore.getState().configure('observation', {
        enabled,
        ...(key ? { api_key: key } : {}),
        project,
        confirm_cloud_context: consent,
      })
      if (!saved) throw new Error('追踪保存未确认')
      const value = useLearningAgentStore.getState().settings!
      if (mounted.current) {
        setSettings(value)
        setKey('')
        setConsent(false)
        setNotice('追踪设置已保存')
      }
    } catch {
      if (mounted.current) setNotice('追踪设置保存待确认，请重试。')
    } finally {
      inFlight.current = false
      if (mounted.current) setSaving(false)
    }
  }
  const saveTools = async () => {
    if (!tools || toolsInFlight.current) return
    let parsed: LearningTools['rates']
    try {
      parsed = JSON.parse(rates)
      if (
        !Array.isArray(parsed) ||
        parsed.some(
          row =>
            !row ||
            typeof row !== 'object' ||
            (['source', 'at', 'currency'] as const).some(
              key => typeof row[key] !== 'string' || !row[key].trim()
            ) ||
            !['model', 'search', 'fetch', 'transcript'].includes(row.service || 'model') ||
            ((!row.service || row.service === 'model') &&
              (['endpoint', 'model'] as const).some(
                key => typeof row[key] !== 'string' || !row[key]!.trim()
              ))
        )
      )
        throw new Error()
      if (tools.money_budget.enabled && !/^\d+(?:\.\d+)?$/.test(tools.money_budget.amount || ''))
        throw new Error()
      if (
        !(tools.money_budget.warning_ratio > 0 && tools.money_budget.warning_ratio <= 1) ||
        Object.values(tools.monitoring).some(value => !Number.isSafeInteger(value) || value <= 0)
      )
        throw new Error()
    } catch {
      setToolsNotice('请核对监测参数、预算金额和价目资料。')
      return
    }
    toolsInFlight.current = true
    setToolsSaving(true)
    try {
      const saved = await useLearningAgentStore
        .getState()
        .configure('tools', { ...tools, rates: parsed })
      if (mounted.current) {
        if (saved) setSettings(useLearningAgentStore.getState().settings)
        setToolsNotice(saved ? '补课设置已保存' : '补课设置保存待确认，请重试。')
      }
    } finally {
      toolsInFlight.current = false
      if (mounted.current) setToolsSaving(false)
    }
  }
  return (
    <div className="h-full overflow-y-auto bg-white p-6">
      <h1 className="text-2xl font-semibold">学习教练</h1>
      <p className="my-3 text-sm text-neutral-600">设置学习模型、职责分工和云追踪。</p>
      <LearningModelRoutes learning />
      <p className="my-3 text-sm" role="status">{settings?.note_tools?.ready ? '知识笔记工具已就绪' : '知识笔记工具待配置'}</p>
      {tools && (
        <section aria-label="学习补课设置" className="mt-5 max-w-3xl space-y-4 rounded border p-4">
          <h2 className="font-medium">补课与学习记忆</h2>
          <p className="text-sm">设置课程可用的资料能力、运行监测和费用预算。</p>
          <fieldset disabled={toolsSaving} className="space-y-3">
            {(['enabled', 'web', 'transcript', 'memory', 'download', 'audio', 'images'] as const).map(
              (key, index) => (
                <label key={key} className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={tools[key]}
                    onChange={event => setTools({ ...tools, [key]: event.target.checked })}
                  />
                  {
                    [
                      '启用补课与记忆',
                      '联网补课',
                      '原课字幕与转录',
                      '项目内跨课记忆',
                      '补取课程媒体',
                      '使用配置的引擎处理音频',
                      '保存知识笔记所需原图',
                    ][index]
                  }
                </label>
              )
            )}
            {tools.web && (
              <label className="block">
                搜索服务
                <select
                  className="mt-1 block w-full rounded border p-2"
                  value={tools.search_provider_id || ''}
                  onChange={event =>
                    setTools({ ...tools, search_provider_id: event.target.value || null })
                  }
                >
                  <option value="">选择已配置的DeepSeek服务</option>
                  {settings?.search_providers?.map(row => (
                    <option key={row.id} value={row.id}>
                      {row.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {tools.transcript && (
              <p className="text-sm">
                转录引擎：{tools.transcriber?.transcriber_type || '待读取'} · 在音频转写设置中管理
              </p>
            )}
            <fieldset className="grid grid-cols-2 gap-3">
              <legend>运行监测</legend>
              {(
                Object.entries({
                  repeat_limit: '重复次数',
                  stall_seconds: '无新片段提醒（秒）',
                  long_seconds: '持续输出进展提示（秒）',
                  recheck_seconds: '继续观察后复查（秒）',
                }) as [keyof LearningTools['monitoring'], string][]
              ).map(([name, label]) => (
                <label key={name}>
                  {label}
                  <input
                    aria-label={label}
                    type="number"
                    min={1}
                    step={1}
                    className="block w-full rounded border p-2"
                    value={tools.monitoring[name]}
                    onChange={event =>
                      setTools({
                        ...tools,
                        monitoring: { ...tools.monitoring, [name]: Number(event.target.value) },
                      })
                    }
                  />
                </label>
              ))}
            </fieldset>
            <fieldset className="space-y-3">
              <legend>费用预算</legend>
              <label>
                <input
                  type="checkbox"
                  checked={tools.money_budget.enabled}
                  onChange={event =>
                    setTools({
                      ...tools,
                      money_budget: {
                        ...tools.money_budget,
                        enabled: event.target.checked,
                        amount: event.target.checked ? tools.money_budget.amount : null,
                      },
                    })
                  }
                />
                启用本课金额预算
              </label>
              {tools.money_budget.enabled && (
                <label className="block">
                  预算金额
                  <input
                    aria-label="预算金额"
                    inputMode="decimal"
                    className="block rounded border p-2"
                    value={tools.money_budget.amount || ''}
                    onChange={event =>
                      setTools({
                        ...tools,
                        money_budget: { ...tools.money_budget, amount: event.target.value },
                      })
                    }
                  />
                </label>
              )}
              <label className="block">
                币种
                <input
                  aria-label="预算币种"
                  className="block rounded border p-2"
                  value={tools.money_budget.currency}
                  onChange={event =>
                    setTools({
                      ...tools,
                      money_budget: { ...tools.money_budget, currency: event.target.value },
                    })
                  }
                />
              </label>
              <label className="block">
                预警百分比
                <input
                  aria-label="预警百分比"
                  type="number"
                  min={1}
                  max={100}
                  className="block rounded border p-2"
                  value={tools.money_budget.warning_ratio * 100}
                  onChange={event =>
                    setTools({
                      ...tools,
                      money_budget: {
                        ...tools.money_budget,
                        warning_ratio: Number(event.target.value) / 100,
                      },
                    })
                  }
                />
              </label>
            </fieldset>
            <details>
              <summary>高级价目资料</summary>
              <p className="my-2 text-sm">
                记录来源、生效时点和币种。模型填写地址、型号，单价按每百万 Token；Search／Fetch
                按每次，转录按每秒。所有单价均使用所填币种。
              </p>
              <textarea
                aria-label="价目资料"
                className="min-h-48 w-full rounded border p-2 font-mono"
                value={rates}
                onChange={event => setRates(event.target.value)}
              />
            </details>
            <Button onClick={() => void saveTools()}>
              {toolsSaving ? '保存中…' : '保存补课设置'}
            </Button>
          </fieldset>
          {toolsNotice && <p role="status">{toolsNotice}</p>}
        </section>
      )}
      <details
        className="mt-5 max-w-3xl rounded border p-4"
        onToggle={event => setMemoryOpen(event.currentTarget.open)}
      >
        <summary>长期学习记忆</summary>
        {memoryOpen && (
          <div className="mt-4">
            <LearningMemory />
          </div>
        )}
      </details>
      <section aria-label="LangSmith云追踪" className="mt-5 max-w-3xl space-y-4 rounded border p-4">
        <h2 className="font-medium">LangSmith 云追踪</h2>
        <p className="text-sm">将后续学习活动的上下文与输出发送到LangSmith，查看调用过程。</p>
        <dl className="text-sm">
          <dt>追踪目标</dt>
          <dd>{settings?.trace_endpoint || '待读取'}</dd>
          <dt>Agent / Environment</dt>
          <dd>
            {settings
              ? (settings.trace_agent_id || '未设置') +
                ' / ' +
                (settings.trace_environment || '未设置')
              : '待读取'}
          </dd>
        </dl>
        <fieldset disabled={!settings || saving} className="space-y-4">
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={enabled}
              onChange={event => {
                setEnabled(event.target.checked)
                setConsent(false)
              }}
            />
            启用云追踪
          </label>
          <label className="block text-sm">
            追踪项目
            <input
              className="mt-1 block w-full rounded border p-2"
              value={project}
              onChange={event => setProject(event.target.value)}
            />
          </label>
          <label className="block text-sm">
            追踪密钥
            <input
              className="mt-1 block w-full rounded border p-2"
              type="password"
              autoComplete="new-password"
              value={key}
              onChange={event => setKey(event.target.value)}
              placeholder={settings?.trace_key_configured ? '已配置，留空保留' : '仅在本机填写'}
            />
          </label>
          {enabled && (
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                checked={consent}
                onChange={event => setConsent(event.target.checked)}
              />
              同意将后续活动的上下文、模型输出及思考内容发送到LangSmith
            </label>
          )}
          <Button disabled={enabled && !consent} onClick={() => void save()}>
            {saving ? '保存中…' : '保存追踪设置'}
          </Button>
        </fieldset>
      </section>
      {notice && (
        <p role="status" className="mt-4 text-sm">
          {notice}
        </p>
      )}
    </div>
  )
}
