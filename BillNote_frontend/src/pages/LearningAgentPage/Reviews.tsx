import { useEffect, useRef, useState } from 'react'
import { learningAgent as api } from '@/services/learningAgent'
import { useLearningAgentStore } from '@/store/learningAgentStore'
import Content from './Content'

interface Review {
  id: string
  body: string
  personal_summaries?: string[]
  due_at: string
  status: string
  resume_available?: boolean
  title?: string
}
export default function Reviews({ suggestedOnly = false }: { suggestedOnly?: boolean } = {}) {
  const { course, action, busy } = useLearningAgentStore()
  const [rows, setRows] = useState<Review[]>([]),
    [error, setError] = useState('')
  const [next, setNext] = useState<number | null>(0)
  const courseId = course?.id
  const revision = course?.revision
  const generation = useRef<object | null>(null)
  useEffect(() => {
    let active = true
    const current = {}
    generation.current = current
    setRows([])
    setError('')
    if (courseId && !suggestedOnly)
      void api
        .history(courseId, 'reviews')
        .then(page => {
          if (active) {
            setRows(page.items as Review[])
            setNext(page.next_offset)
          }
        })
        .catch(() => {
          if (active) setError('小结暂时无法读取，请稍后刷新。')
        })
    return () => {
      active = false
      generation.current = null
    }
  }, [courseId, revision, suggestedOnly])
  const more = async () => {
    if (!course || next == null) return
    const current = generation.current
    try {
      const page = await api.history(course.id, 'reviews', next)
      if (current !== generation.current) return
      setRows(previous => [...previous, ...(page.items as Review[])])
      setNext(page.next_offset)
    } catch {
      if (current === generation.current) setError('更早记录暂时无法读取。')
    }
  }
  const suggestions = course?.review_suggestions || []
  const metadata = new Map(suggestions.map(row => [row.id, row]))
  const shown: Review[] = suggestedOnly
    ? suggestions.filter(row => row.due || row.resume_available).map(row => ({ ...row, body: '' }))
    : rows.map(row => ({ ...row, ...metadata.get(row.id) }))
  const owned = new Set(suggestions.filter(row => !suggestedOnly || row.due || row.resume_available).flatMap(row => row.memory_ids || []))
  const related = (course?.related_memories || []).filter(row => !owned.has(row.id))
  if (suggestedOnly && (busy || course?.readonly || course?.review_round || !shown.length && !related.length)) return null
  return (
    <section>
      <h3>{suggestedOnly ? '可回顾的知识' : '知识小结与复习'}</h3>
      {error && <p role="alert">{error}</p>}
      {!suggestedOnly && !rows.length && (
        <p className="la-muted">确认知识小结后，可在这里查看记录和复习安排。</p>
      )}
      {shown.map(row => (
        <details key={row.id}>
          <summary>
            {row.title || '知识回顾'} · {' '}
            {row.status === 'withdrawn' ? '对应记忆已更新' : row.status === 'reviewed'
              ? '已复习'
              : new Date(row.due_at) <= new Date()
                ? '到期可复习'
                : '已安排'}{' '}
            · {new Date(row.due_at).toLocaleDateString('zh-CN')}
          </summary>
          {!suggestedOnly && <Content text={row.body} />}
          {row.personal_summaries?.map((text, index) => (
            <blockquote key={index}>
              <Content text={text} />
            </blockquote>
          ))}
          {course && ['waiting', 'paused', 'complete'].includes(course.status) && (
            <button
              disabled={busy || course.readonly || row.status === 'withdrawn'}
              onClick={() =>
                void action(course.learning_tools?.enabled ? 'start_review' : 'review_complete', {
                  review_id: row.id,
                })
              }
            >
              {course.learning_tools?.enabled
                ? row.resume_available
                  ? '继续本次复习'
                  : '开始复习与应用'
                : '我已结合实际问题回顾这张卡'}
            </button>
          )}
        </details>
      ))}
      {related.map(row => (
        <p key={row.id}>
          {row.title}{row.emphasized ? ' · 易错点' : ' · 当前学习相关'}
          <button disabled={busy || course?.readonly || !!course?.review_round}
            onClick={() => void action('start_review', { memory_id: row.id })}>回顾相关知识</button>
        </p>
      ))}
      {!suggestedOnly && next != null && rows.length > 0 && (
        <button onClick={() => void more()}>读取更早小结</button>
      )}
      {!suggestedOnly && <p className="la-muted">结合实际问题回忆与应用，完成后查看反馈。</p>}
    </section>
  )
}
