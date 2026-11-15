import { useEffect, useRef, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { useProviderStore } from '@/store/providerStore'
import {
  fetchEnableModelById,
  deleteModelById,
  testConnection,
  type StoredModel,
  type ModelProbeResult,
} from '@/services/model'
import { isDesktopWorkspace } from '@/utils/apiBase'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ModelSelector } from './ModelSelector'
import toast from 'react-hot-toast'

const reasons: Record<string, string> = {
  tool_required: '模型已响应，工具调用测试失败',
  tool_contract_failed: '测试工具的名称或参数未通过校验',
  output_truncated: '响应被截断，工具能力尚未通过',
  no_choices: '未取得有效模型响应',
  model_request_rejected: '请求被拒绝，请检查模型与请求参数',
  model_authentication: '鉴权失败',
  model_permission: '供应商拒绝访问',
  model_not_found: '所选模型不可用',
  model_rate_limited: '供应商限流',
  model_connection: '连接失败',
  model_timeout: '请求超时，结果待确认',
  model_provider: '供应商服务异常',
  model_response: '未取得有效模型响应',
}

/** 密钥只留当前表单；测试不保存，固定圆点绝不提交。 */
export default function ProviderForm({ isCreate = false }: { isCreate?: boolean }) {
  const { id } = useParams()
  const navigate = useNavigate()
  const store = useProviderStore()
  const loadProviderById = useProviderStore(state => state.loadProviderById)
  const [name, setName] = useState('')
  const [address, setAddress] = useState('')
  const [previousAddress, setPreviousAddress] = useState('')
  const [key, setKey] = useState('')
  const [configured, setConfigured] = useState(false)
  const [builtIn, setBuiltIn] = useState(false)
  const [reuse, setReuse] = useState(false)
  const [models, setModels] = useState<StoredModel[]>([])
  const [modelName, setModelName] = useState('')
  const [busy, setBusy] = useState(false)
  const [test, setTest] = useState<ModelProbeResult | null>(null)
  const [loadedFor, setLoadedFor] = useState<string | null>(null)
  const ready = loadedFor === (isCreate ? 'new' : id)
  const generation = useRef(0)
  const inFlight = useRef(false)
  const changedAddress = address.replace(/\/$/, '') !== previousAddress.replace(/\/$/, '')
  useEffect(() => {
    const current = ++generation.current
    inFlight.current = false
    setLoadedFor(null)
    setKey('')
    setReuse(false)
    setTest(null)
    setModelName('')
    setModels([])
    setBusy(false)
    if (isCreate || !id) {
      setName('')
      setAddress('')
      setPreviousAddress('')
      setConfigured(false)
      setBuiltIn(false)
      setLoadedFor('new')
      return () => {
        generation.current = current + 1
      }
    }
    void Promise.all([loadProviderById(id), fetchEnableModelById(id)])
      .then(([value, list]) => {
        if (current !== generation.current) return
        setName(value.name)
        setAddress(value.baseUrl)
        setPreviousAddress(value.baseUrl)
        setConfigured(value.keyConfigured ?? !!value.apiKey)
        setBuiltIn(value.type === 'built-in')
        setModels(list)
        setLoadedFor(id)
      })
      .catch(() => {
        if (current === generation.current) toast.error('配置读取失败，请重试。')
      })
    return () => {
      generation.current = current + 1
    }
  }, [id, isCreate, loadProviderById])
  useEffect(() => {
    setTest(null)
  }, [id, address, key, modelName, reuse])
  const save = async () => {
    if (!ready || busy || inFlight.current || !name.trim() || !address.trim()) return
    inFlight.current = true
    const current = generation.current
    setBusy(true)
    try {
      const data = {
        name: name.trim(),
        apiKey: key,
        baseUrl: address.trim(),
        type: builtIn ? 'built-in' : 'custom',
        confirm_address_reuse: changedAddress && reuse,
      }
      if (!isCreate && id) await store.updateProvider({ ...data, id })
      else {
        const created = await store.addNewProvider(data)
        navigate('/settings/model/' + created)
      }
      if (current !== generation.current) return
      setKey('')
      setConfigured(configured || !!key)
      setPreviousAddress(address)
      setReuse(false)
      toast.success('配置已保存')
    } catch {
      if (current === generation.current) toast.error('保存失败，请重试')
    } finally {
      if (current === generation.current) {
        inFlight.current = false
        setBusy(false)
      }
    }
  }
  const runTest = async () => {
    if (
      !ready ||
      busy ||
      inFlight.current ||
      !modelName.trim() ||
      !confirm(
        '向所选模型发送一次工具测试请求，可能计费。开始测试？'
      )
    )
      return
    const current = generation.current
    inFlight.current = true
    setBusy(true)
    setTest(null)
    try {
      const result = await testConnection({
        id: isCreate ? undefined : id,
        model: modelName.trim(),
        base_url: address.trim(),
        api_key: key,
        confirm_address_reuse: changedAddress && reuse,
        acknowledged: true,
      })
      if (current === generation.current) setTest(result)
    } catch {
      if (current === generation.current)
        toast.error('测试未完成，请检查地址、模型和密钥。')
    } finally {
      if (current === generation.current) {
        inFlight.current = false
        setBusy(false)
      }
    }
  }
  const remove = async (modelId: string | number) => {
    if (
      !ready ||
      !id ||
      busy ||
      inFlight.current ||
      !confirm('删除模型会阻止绑定该修订的课程继续。确认删除？')
    )
      return
    const current = generation.current
    inFlight.current = true
    setBusy(true)
    try {
      await deleteModelById(Number(modelId))
      const list = await fetchEnableModelById(id)
      if (current === generation.current) setModels(list)
    } catch {
      if (current === generation.current) toast.error('模型删除失败')
    } finally {
      if (current === generation.current) {
        inFlight.current = false
        setBusy(false)
      }
    }
  }
  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-6 p-6">
      <h2 className="text-xl font-semibold">{isCreate ? '新增供应商' : '编辑模型供应商'}</h2>
      {!ready && (
        <p role="status" className="text-sm text-neutral-500">
          当前供应商配置尚未就绪，暂不能保存或测试。
        </p>
      )}
      <form
        className="space-y-4"
        onSubmit={event => {
          event.preventDefault()
          void save()
        }}
      >
        <label className="block">
          名称
          <Input
            value={name}
            disabled={builtIn || busy || !ready}
            onChange={event => setName(event.target.value)}
          />
        </label>
        <label className="block">
          API地址
          <Input
            value={address}
            disabled={busy || !ready}
            onChange={event => {
              setAddress(event.target.value)
              setReuse(false)
            }}
          />
        </label>
        <label className="block">
          API密钥
          <Input
            type="password"
            autoComplete="new-password"
            value={key}
            disabled={busy || !ready}
            placeholder={configured && !changedAddress ? '••••••••••••' : ''}
            onChange={event => setKey(event.target.value)}
          />
        </label>
        {changedAddress && configured && !key && (
          <label className="flex gap-2">
            <input
              type="checkbox"
              disabled={busy || !ready}
              checked={reuse}
              onChange={event => setReuse(event.target.checked)}
            />
            确认向此新地址复用已保存密钥
          </label>
        )}
        <Button
          type="submit"
          disabled={
            !ready ||
            busy ||
            !name.trim() ||
            !address.trim() ||
            (isDesktopWorkspace && changedAddress && configured && !key && !reuse)
          }
        >
          保存配置
        </Button>
      </form>
      <section className="space-y-4 border-t pt-4">
        <h3 className="font-semibold">模型列表</h3>
        <ModelSelector
          key={id || 'new'}
          providerId={isCreate ? undefined : id}
          saved={models}
          selected={modelName}
          onSelect={setModelName}
          disabled={busy || !ready}
          refreshDisabled={changedAddress || !!key}
          onSaved={async () => {
            const current = generation.current
            if (id) {
              const list = await fetchEnableModelById(id)
              if (current === generation.current) setModels(list)
            }
          }}
        />
        <Button
          variant="outline"
          disabled={
            !ready ||
            busy ||
            !modelName.trim() ||
            !address.trim() ||
            (!key && !configured) ||
            (changedAddress && !key && !reuse)
          }
          onClick={() => void runTest()}
        >
          {busy ? '操作中…' : '综合测试所选模型'}
        </Button>
        {test && (
          <div
            role="status"
            className={
              test.passed
                ? 'rounded border border-green-200 bg-green-50 p-3 text-sm'
                : 'rounded border border-amber-200 bg-amber-50 p-3 text-sm'
            }
          >
            <strong>
              {test.passed
                ? '综合测试通过'
                : test.response === 'passed'
                  ? '部分失败'
                  : '测试未通过'}
            </strong>
            <span className="ml-3">{test.elapsed_ms} ms</span>
            <p>
              响应：{test.response === 'passed' ? '通过' : '未验证'} · 工具：
              {test.tools === 'passed' ? '通过' : test.tools === 'failed' ? '未通过' : '未验证'}
            </p>
            {test.reason && (
              <p>
                {reasons[test.reason] || '本次请求未完成能力核验'}
                {test.http_status ? '（HTTP ' + test.http_status + '）' : ''}
              </p>
            )}
            <p className="text-xs text-neutral-500">
              测试通过后，点击“保存配置”即可使用。
            </p>
          </div>
        )}
        {!!models.length && (
          <div className="space-y-2">
            <h4 className="text-sm font-medium">已保存模型</h4>
            {models.map(model => (
              <div className="flex items-center justify-between text-sm" key={model.id}>
                <span>{model.model_name}</span>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy || !ready}
                  onClick={() => void remove(model.id)}
                >
                  移除
                </Button>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
