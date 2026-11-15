import { useEffect, useRef, useState } from 'react'
import { learningAgent } from '@/services/learningAgent'
import type {
  Course,
  ModelSettings,
  ResourceLimits,
  Activity as ActivityType,
  LearningCapabilities,
} from '@/store/learningAgentStore/types'
import Content from './Content'
import {
  errorText,
  environmentText,
  parseEnvironment,
  scopeText,
} from '@/store/learningAgentStore/presentation'

const resourceNames: Record<keyof ResourceLimits, string> = {
  search_requests: '搜索次数',
  fetch_requests: '网页抓取次数',
  model_requests: '模型请求次数',
  model_input_tokens: '输入Token',
  model_output_tokens: '输出Token',
  transcript_seconds: '转录秒数',
  transcript_requests: '补取次数',
}
const kinds = { web: '外部网页', transcript: '原课转录', memory: '个人记忆' }
const capabilityNames: Record<keyof LearningCapabilities, string> = {
  web: '联网补课',
  memory: '跨课记忆',
  transcript: '字幕与转录补取',
  download: '下载课程媒体',
  audio: '处理课程音频',
  images: '保存知识笔记原图',
}

export default function CourseEvidence({
  course,
  settings,
  authorizing = false,
  consent = false,
  onConsent,
  environment = '',
  onEnvironment,
  activity = course.activity,
  action,
  busy = false,
  capabilities,
  onCapabilities,
}: {
  course: Course
  settings?: ModelSettings | null
  authorizing?: boolean
  consent?: boolean
  onConsent?: (value: boolean) => void
  environment?: string
  onEnvironment?: (value: string) => void
  activity?: ActivityType | null
  action?: (kind: string, value?: Record<string, unknown>) => Promise<void>
  busy?: boolean
  capabilities?: LearningCapabilities
  onCapabilities?: (value: LearningCapabilities) => void
}) {
  const [selected, setSelected] = useState<{
    id: string
    content: string
    next: number | null
  } | null>(null)
  const [notice, setNotice] = useState('')
  const [expanded, setExpanded] = useState(false),
    [retry, setRetry] = useState<string | null>(null)
  const generation = useRef<object | null>(null)
  const [editingScope, setEditingScope] = useState(false)
  const [scopeNotice, setScopeNotice] = useState('')
  const [scopeRequest, setScopeRequest] = useState({ saving: false })
  const applying = scopeRequest.saving
  const pendingApply = useRef<{ kind: 'tools' | 'versions'; revision?: string } | null>(null)
  useEffect(() => {
    const pending = pendingApply.current
    if (!pending) return
    if (course.tools_revision !== pending.revision) {
      setScopeNotice(pending.kind === 'versions' ? '课程版本已保存。' : '本课能力授权已应用。')
      setEditingScope(false)
      onConsent?.(false)
      pendingApply.current = null
      setScopeRequest({ saving: false })
    } else if (!busy && !applying) pendingApply.current = null
  }, [busy, course.tools_revision, onConsent, applying, scopeRequest])
  useEffect(() => {
    setEditingScope(false)
    setScopeNotice('')
    pendingApply.current = null
    setScopeRequest({ saving: false })
  }, [course.id])
  useEffect(() => {
    generation.current = null
    setSelected(null)
    setNotice('')
    setRetry(null)
    return () => {
      generation.current = null
    }
  }, [course.id, activity?.id])
  const load = async (id: string, offset = 0) => {
    const current = {}
    generation.current = current
    try {
      const note = course.sources?.some(row => row.id === id)
      const value = note
        ? await learningAgent
            .source(course.id, id, offset)
            .then(value => ({ ...value, content: value.text }))
        : await learningAgent.evidence(course.id, id, offset)
      if (current !== generation.current) return
      setSelected(previous => ({
        id,
        content: offset && previous?.id === id ? previous.content + value.content : value.content,
        next: value.next_offset,
      }))
      setNotice('')
    } catch {
      if (current === generation.current) setNotice('来源读取失败，请刷新来源状态。')
    }
  }
  const editing = authorizing || editingScope
  const tools = editing ? settings?.learning_tools : course.learning_tools
  const chosen = editing ? capabilities || tools : tools
  const used: ResourceLimits = course.resource_budget?.used || {}
  const safe =
    !busy &&
    !applying &&
    !course.readonly &&
    ['waiting', 'paused', 'failed', 'complete'].includes(course.status) &&
    !course.resource_budget?.pending?.length &&
    !course.resource_uncertain
  const applyScope = async (kind: 'tools' | 'versions') => {
    if (!action || !safe || pendingApply.current) return
    const versions = parseEnvironment(environment)
    if (versions === null) return
    const pending = { kind, revision: course.tools_revision }
    pendingApply.current = pending
    setScopeRequest({ saving: true })
    setScopeNotice('')
    try {
      await action('apply_learning_tools', {
        knowledge_environment: versions,
        ...(kind === 'tools' && settings?.learning_tools
          ? {
              learning_tools: {
                confirmed: true,
                configuration_revision: settings.learning_tools.configuration_revision,
                capabilities: capabilities || {
                  web: !!tools?.web,
                  transcript: !!tools?.transcript,
                  memory: !!tools?.memory,
                  download: !!tools?.download,
                  audio: !!tools?.audio,
                  images: !!tools?.images,
                },
              },
            }
          : {}),
      })
    } catch {
      if (pendingApply.current === pending) setScopeNotice('本次调整未完成，请重试。')
    } finally {
      // 同步结束也生成新状态，让前置保存失败的清理在React合并更新后执行。
      if (pendingApply.current === pending) setScopeRequest({ saving: false })
    }
  }
  const content = (
    <>
      {chosen && [chosen.transcript, chosen.web, chosen.memory].some(Boolean) && (
        <p>
          {editing ? '本次采用：' : '已采用：'}
          {[
            chosen.transcript && '原课字幕与转录',
            chosen.web && '联网补课',
            chosen.memory && '项目内跨课记忆',
          ]
            .filter(Boolean)
            .join('、')}
          。
        </p>
      )}
      {tools?.transcript && (
        <p>
          转录引擎：{tools.transcriber?.transcriber_type || '待配置'}
          {tools.audio ? ' · 按授权处理课程音频' : ''}
        </p>
      )}
      <dl className="mt-3 grid grid-cols-2 gap-2 text-sm">
        {Object.entries(used).map(([key, count]) => (
          <div key={key}>
            <dt>{resourceNames[key as keyof ResourceLimits]}</dt>
            <dd>{count}</dd>
          </div>
        ))}
      </dl>
      {editing && tools?.enabled && capabilities && (
        <fieldset className="my-3 space-y-2" disabled={busy || applying}>
          <legend>本课采用范围</legend>
          {(Object.keys(capabilityNames) as (keyof LearningCapabilities)[]).map(key => (
            <label key={key} className="la-check">
              <input
                type="checkbox"
                checked={capabilities[key]}
                disabled={!tools[key]}
                onChange={event =>
                  onCapabilities?.({ ...capabilities, [key]: event.target.checked })
                }
              />
              {capabilityNames[key]}
            </label>
          ))}
        </fieldset>
      )}
      {editing && (
        <details>
          <summary>课程技术版本（可选）</summary>
          <label className="block">
            每行填写 技术=精确版本
            <textarea
              aria-label="课程技术版本"
              value={environment}
              disabled={busy || applying}
              onChange={event => onEnvironment?.(event.target.value)}
            />
          </label>
          {parseEnvironment(environment) === null && (
            <p role="status">请逐行填写，例如 Python=3.12。</p>
          )}
        </details>
      )}
      {!editing && Object.keys(course.knowledge_environment || {}).length > 0 && (
        <p className="whitespace-pre-wrap">
          课程版本：{environmentText(course.knowledge_environment)}
        </p>
      )}
      {editing && tools?.enabled && (
        <label className="la-check mt-4">
          <input
            type="checkbox"
            checked={consent}
            disabled={busy || applying}
            onChange={event => onConsent?.(event.target.checked)}
          />
          确认本课能力授权，相关请求按服务商用量计费。
        </label>
      )}
      {editingScope && action && (
        <div className="la-actions mt-3">
          <button
            disabled={!safe || parseEnvironment(environment) === null}
            onClick={() => applyScope('versions')}
          >
            保存课程版本
          </button>
          <button
            disabled={
              !safe || !tools?.enabled || !consent || parseEnvironment(environment) === null
            }
            onClick={() => applyScope('tools')}
          >
            应用本课能力授权
          </button>
        </div>
      )}
    </>
  )
  if (authorizing)
    return (
      <section aria-label="课程补课授权" className="my-4 rounded border p-4">
        {content}
      </section>
    )
  return (
    <>
      {!!activity?.references?.length && (
        <section aria-label="本次活动依据" className="my-4 space-y-2">
          <p className="font-medium">本次活动依据</p>
          {activity.references.map(id => {
            const note = course.sources?.find(row => row.id === id),
              evidence = course.evidence?.find(row => row.id === id)
            return (
              <p key={id}>
                {note ? '课程笔记' : evidence ? kinds[evidence.kind] : '来源'} ·{' '}
                {note?.title || evidence?.title || '待核对'}
                <button
                  className="ml-3"
                  disabled={!note && !evidence?.available}
                  onClick={() => {
                    setExpanded(true)
                    void load(id)
                  }}
                >
                  查看这条依据
                </button>
              </p>
            )
          })}
        </section>
      )}
      {!!course.resource_budget?.pending?.length && action && (
        <section aria-label="补课请求核对" className="my-4 space-y-3">
          <button disabled={busy} onClick={() => void action('recover_resource')}>
            核对已存结果
          </button>
          {course.resource_budget.pending.map(row => (
            <div key={row.id}>
              <p>
                {row.resources
                  .map(key => resourceNames[key as keyof ResourceLimits] || key)
                  .join('、')}{' '}
                · {row.uncertain ? '结果待核对' : '请求未完成'}
              </p>
              {row.retry_available && (
                <>
                  {row.uncertain && (
                    <label>
                      <input
                        type="checkbox"
                        checked={retry === row.id}
                        disabled={busy}
                        onChange={event => setRetry(event.target.checked ? row.id : null)}
                      />
                      确认继续处理，接受本次可能重复计费
                    </label>
                  )}
                  <button
                    disabled={busy || (row.uncertain && retry !== row.id)}
                    onClick={() => {
                      setRetry(null)
                      void action('confirm_resource', {
                        operation_id: row.id,
                        expected_receipt: row.receipt,
                        confirm_possible_charge: true,
                      })
                    }}
                  >
                    {row.uncertain ? '确认本次重试' : '重试此请求'}
                  </button>
                </>
              )}
              {row.confirmed && (
                <button
                  disabled={busy}
                  onClick={() =>
                    void action('confirm_resource', {
                      operation_id: row.id,
                      expected_receipt: row.receipt,
                      confirmation_id: row.confirmation_id,
                      confirm_possible_charge: true,
                    })
                  }
                >
                  继续已确认的请求
                </button>
              )}
            </div>
          ))}
        </section>
      )}
      <details
        className="my-4 rounded border p-4"
        open={expanded}
        onToggle={event => setExpanded(event.currentTarget.open)}
      >
        <summary>教学依据与用量</summary>
        <div className="mt-3 space-y-3">
          {content}
          {course.resource_uncertain && <p role="status">补课请求结果待核对，请查看过程记录。</p>}
          {course.resource_budget?.unknown_usage && <p role="status">部分请求的实际用量待核对。</p>}
          {course.source_tasks?.map(task => (
            <p key={task.source_id}>
              {task.title} ·{' '}
              {
                {
                  pending: '等待补取',
                  running: '正在补取',
                  ready: '转录已保存',
                  failed: '补取待处理',
                  uncertain: '结果待核对',
                }[task.status]
              }
              {task.reason ? ` · ${errorText(task.reason)}` : ''}
            </p>
          ))}
          {course.evidence?.map(row => (
            <p key={row.id}>
              {kinds[row.kind]} · {row.title || '来源'}
              {row.version ? ` · ${row.version}` : ''}
              {row.scope ? ` · ${scopeText(row.scope)}` : ''}
              {row.representation === 'search_summary' && ' · 搜索摘要'}
              <button disabled={!row.available} onClick={() => void load(row.id)} className="ml-3">
                {row.available ? '查看依据' : '记忆已更新'}
              </button>
            </p>
          ))}
          {notice && <p role="status">{notice}</p>}
          {selected && (
            <div>
              <Content text={selected.content} />
              {selected.next != null && (
                <button onClick={() => void load(selected.id, selected.next!)}>继续读取</button>
              )}
            </div>
          )}
        </div>
      </details>
      {action && !course.readonly && (
        <button
          disabled={busy || applying}
          onClick={() => {
            setEditingScope(value => !value)
            setExpanded(true)
          }}
        >
          {editingScope ? '收起调整' : '调整本课能力授权'}
        </button>
      )}
      {scopeNotice && <p role="status">{scopeNotice}</p>}
    </>
  )
}
