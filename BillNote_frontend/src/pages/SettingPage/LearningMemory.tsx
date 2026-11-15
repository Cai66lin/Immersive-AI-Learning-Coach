import { useCallback, useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { useLocation, useNavigate } from 'react-router-dom'
import { learningAgent } from '@/services/learningAgent'
import { useLearningAgentStore } from '@/store/learningAgentStore'
import type { MemoryChange, MemoryDraft, MemoryRecord } from '@/store/learningAgentStore/types'
import {
  environmentText,
  parseEnvironment,
  scopeText,
} from '@/store/learningAgentStore/presentation'

const names = {
  experience: '学情经历',
  method: '个人方法',
  knowledge: '有来源知识',
  inference: '待确认推测',
}
const draftFor = (row: MemoryRecord): MemoryDraft => ({
  id: row.id,
  revision: row.revision,
  body: row.body,
  scopeKind:
    row.scope?.kind ||
    (row.version
      ? 'versions'
      : ['knowledge', 'inference'].includes(row.kind)
        ? 'pending'
        : 'general'),
  versionsText: environmentText(
    row.scope?.versions || (row.version ? { legacy: row.version } : {})
  ),
  record: row,
  dirty: false,
})

export default function LearningMemory() {
  const navigate = useNavigate(),
    location = useLocation()
  const openSummary = async (row: MemoryRecord) => {
    if (useLearningAgentStore.getState().memoryDraft?.dirty) {
      setNotice('请先保存适用范围修改，再打开知识笔记。')
      return
    }
    if (!row.summary_ref || !(await useLearningAgentStore.getState().save())) return
    useLearningAgentStore.getState().editMemoryDraft(null)
    const query = new URLSearchParams({
      knowledge_course: row.summary_ref.course_id,
      knowledge_note: row.summary_ref.note_id,
      knowledge_anchor: row.summary_ref.anchor,
    })
    navigate(`/learning?${query}`, {
      state: { summaryReturn: location.pathname + location.search },
    })
  }
  const [rows, setRows] = useState<MemoryRecord[]>([])
  const [next, setNext] = useState<number | null>(null)
  const [editing, localEditing] = useState<MemoryDraft | null>(
    () => useLearningAgentStore.getState().memoryDraft || null
  )
  const setEditing = (value: MemoryDraft | null) => {
    if (value) {
      const original = draftFor(value.record)
      value = {
        ...value,
        dirty:
          value.body !== original.body ||
          value.scopeKind !== original.scopeKind ||
          value.versionsText !== original.versionsText,
      }
    }
    useLearningAgentStore.getState().editMemoryDraft(value)
    localEditing(value)
  }
  const [pending, setPending] = useState<MemoryChange | null>(
    () => useLearningAgentStore.getState().pendingMemoryWrite
  )
  const [notice, setNotice] = useState(''),
    [busy, setBusy] = useState(false)
  const generation = useRef<object | null>(null),
    inFlight = useRef(false),
    mounted = useRef(true)
  const load = useCallback(async (offset = 0) => {
    const current = {}
    generation.current = current
    try {
      const page = await learningAgent.memories(offset)
      if (!mounted.current || current !== generation.current) return
      setRows(previous => (offset ? [...previous, ...page.items] : page.items))
      setNext(page.next_offset)
    } catch {
      if (mounted.current && current === generation.current) setNotice('记忆读取失败，请刷新记录。')
    }
  }, [])
  useEffect(() => {
    mounted.current = true
    void load()
    return () => {
      mounted.current = false
      generation.current = null
    }
  }, [load])
  const change = async (value: MemoryChange) => {
    if (inFlight.current) return
    inFlight.current = true
    generation.current = null
    setBusy(true)
    setPending(value)
    try {
      const result = await useLearningAgentStore.getState().changeMemory(value)
      if (!mounted.current) return
      if (!result) {
        const retained = useLearningAgentStore.getState().pendingMemoryWrite
        setPending(retained)
        setNotice(retained ? '保存待确认，请重试本次操作。' : '请刷新记录后重新编辑。')
        return
      }
      setPending(null)
      setEditing(null)
      setNotice(result.status === 'deleted' ? '记忆已删除' : '记忆已保存，后续教学使用更新后的内容')
      await load()
    } finally {
      inFlight.current = false
      if (mounted.current) setBusy(false)
    }
  }
  return (
    <section aria-label="长期学习记忆" className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="font-medium">长期学习记忆</h2>
        <Button disabled={busy} onClick={() => void load()}>
          刷新记录
        </Button>
      </div>
      <p className="text-sm text-neutral-600">
        查看和更正跨课程使用的知识笔记、学习经历及个人方法。
      </p>
      {notice && <p role="status">{notice}</p>}
      {pending && (
        <Button disabled={busy} onClick={() => void change(pending)}>
          重试本次保存
        </Button>
      )}
      {!rows.length && <p className="text-sm">确认知识笔记后，可在这里查看学习记忆。</p>}
      {(editing && !rows.some(row => row.id === editing.id) ? [editing.record, ...rows] : rows).map(
        row => (
          <article key={row.id} className="space-y-3 rounded border p-4">
            <div className="flex flex-wrap justify-between gap-2">
              <strong>{row.knowledge_key ? '知识笔记' : names[row.kind]}</strong>
              <span className="text-sm text-neutral-600">
                {row.status === 'ready'
                  ? '可用于教学'
                  : row.status === 'pending_confirmation'
                    ? '待确认'
                    : '正在完成保存'}
                {row.version ? ` · ${row.version}` : ''}
                {row.scope ? ` · ${scopeText(row.scope)}` : ''}
              </span>
            </div>
            {editing?.id === row.id ? (
              <div className="space-y-3">
                <label className="block">
                  记忆正文
                  <textarea
                    rows={5}
                    className="mt-2 w-full rounded border p-2"
                    value={editing.body}
                    readOnly={!!editing.record.summary_ref}
                    disabled={busy || !!pending}
                    onChange={event => {
                      if (!editing.record.summary_ref)
                        setEditing({ ...editing, body: event.target.value })
                    }}
                  />
                  {editing.record.summary_ref && (
                    <Button
                      disabled={busy || !!pending}
                      onClick={() => void openSummary(editing.record)}
                    >
                      查看或编辑关联知识笔记
                    </Button>
                  )}
                </label>
                <label className="block">
                  适用范围
                  <select
                    aria-label="适用范围"
                    disabled={busy || !!pending}
                    value={editing.scopeKind}
                    onChange={event =>
                      setEditing({
                        ...editing,
                        scopeKind: event.target.value as MemoryDraft['scopeKind'],
                      })
                    }
                  >
                    <option value="general">通用</option>
                    <option value="versions">指定技术版本</option>
                    <option value="pending">待确认</option>
                  </select>
                </label>
                {editing.scopeKind === 'versions' && (
                  <label className="block">
                    技术与版本，每行填写 技术=版本
                    <textarea
                      aria-label="技术与版本"
                      value={editing.versionsText}
                      disabled={busy || !!pending}
                      onChange={event =>
                        setEditing({ ...editing, versionsText: event.target.value })
                      }
                    />
                  </label>
                )}
              </div>
            ) : (
              <p className="whitespace-pre-wrap">{row.body}</p>
            )}
            <details>
              <summary>查看来源与证据</summary>
              {row.sources.map((source, index) => {
                const item = (source && typeof source === 'object' ? source : {}) as {
                  url?: string
                  id?: string
                  title?: string
                }
                return <p key={index}>{item.title || item.url || item.id || `来源 ${index + 1}`}</p>
              })}
              {row.evidence.map((evidence, index) => {
                const value = (evidence && typeof evidence === 'object' ? evidence : {}) as {
                  text?: string
                }
                return value.text ? (
                  <blockquote key={index} className="mt-2 border-l-2 pl-3 whitespace-pre-wrap">
                    {value.text}
                  </blockquote>
                ) : null
              })}
            </details>
            {row.pending_operation_id ? (
              <Button
                disabled={busy}
                onClick={() =>
                  void change({
                    operation_id: row.pending_operation_id!,
                    resume: true,
                  })
                }
              >
                完成这次保存
              </Button>
            ) : (
              <div className="flex gap-2">
                {editing?.id === row.id ? (
                  <>
                    <Button
                      disabled={busy || !!pending || !editing.body.trim()}
                      onClick={() => {
                        const versions =
                          editing.scopeKind === 'versions'
                            ? parseEnvironment(editing.versionsText)
                            : {}
                        if (
                          !versions ||
                          (editing.scopeKind === 'versions' && !Object.keys(versions).length)
                        ) {
                          setNotice('请逐行填写技术与精确版本，例如 Python=3.12。')
                          return
                        }
                        void change({
                          operation_id: crypto.randomUUID(),
                          memory_id: row.id,
                          expected_revision: editing.revision,
                          body: editing.body,
                          scope: { kind: editing.scopeKind, versions },
                        })
                      }}
                    >
                      保存更正
                    </Button>
                    <Button disabled={busy || !!pending} onClick={() => setEditing(null)}>
                      取消编辑
                    </Button>
                  </>
                ) : (
                  <Button
                    disabled={busy || !!pending || !!editing}
                    onClick={() => setEditing(draftFor(row))}
                  >
                    {row.summary_ref ? '管理适用范围' : '更正'}
                  </Button>
                )}
                <Button
                  disabled={busy || !!pending}
                  onClick={() => {
                    if (window.confirm('删除这条记忆？后续教学将使用其余有效记忆。'))
                      void change({
                        operation_id: crypto.randomUUID(),
                        memory_id: row.id,
                        expected_revision: row.revision,
                        delete: true,
                      })
                  }}
                >
                  删除
                </Button>
              </div>
            )}
          </article>
        )
      )}
      {next != null && (
        <Button disabled={busy} onClick={() => void load(next)}>
          读取更多记忆
        </Button>
      )}
    </section>
  )
}
