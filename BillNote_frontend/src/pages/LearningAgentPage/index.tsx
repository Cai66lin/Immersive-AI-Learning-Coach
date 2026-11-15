import { useEffect, useRef, useState } from 'react'
import { BookOpen, ChevronLeft, List, Pause, RefreshCw, History } from 'lucide-react'
import { useLearningAgentStore } from '@/store/learningAgentStore'
import { learningAgent as api } from '@/services/learningAgent'
import {
  errorText,
  eventNames as previousEventNames,
  phaseNames,
  progressText,
  parseEnvironment,
  environmentText,
} from '@/store/learningAgentStore/presentation'
import type { Activity as ActivityType, Answer } from '@/store/learningAgentStore/types'
import Activity from './Activity'
import Content from './Content'
import CourseModelPlan from './CourseModelPlan'
import Reviews from './Reviews'
import './learning-agent.css'
import { apiUrl } from '@/utils/apiBase'
import { useTaskStore } from '@/store/taskStore'
import { freezeProjectSources } from '@/services/projectData'
import { learningNotes } from '@/utils/projectData'
import WorkspaceNavigation from '@/components/WorkspaceNavigation'
import HistorySourceSelector from './HistorySourceSelector'
import CourseFramework from './CourseFramework'
import CourseEvidence from './CourseEvidence.tsx'
import { historySourceRows, selectedHistorySources } from './historySources'
import KnowledgeSummaryReader from './KnowledgeSummaryReader.tsx'
import { CourseMonitorEntry } from './CourseMonitor'

const eventNames: Record<string, string> = {
  ...previousEventNames,
  model_plan_requested: '后续模型方案已记录，等待当前活动收尾',
  model_plan_applied: '后续模型方案已安全应用',
}

const time = (value?: string) =>
  value
    ? new Date(value).toLocaleString('zh-CN', {
        month: 'numeric',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      })
    : ''

export default function LearningAgentPage({
  initialTaskIds,
  onReturn,
  summaryTarget,
  onOpenSummary,
  onCloseSummary,
}: {
  initialTaskIds?: string[]
  onReturn?: () => void
  summaryTarget?: { courseId: string; moduleId?: string; noteId?: string; anchor?: string }
  onOpenSummary?: (courseId: string, moduleId?: string) => void
  onCloseSummary?: () => void
} = {}) {
  const state = useLearningAgentStore()
  const tasks = useTaskStore(value => value.tasks)
  const groups = useTaskStore(value => value.groups)
  const assignments = useTaskStore(value => value.assignments)
  const groupOrder = useTaskStore(value => value.groupOrder)
  const sourceRows = historySourceRows(tasks, groups, assignments, groupOrder)
  const creating = useRef(false)
  const creationEpoch = useRef(0)
  const [sourceBusy, setSourceBusy] = useState(false)
  const [environment, setEnvironment] = useState('')
  useEffect(
    () =>
      setEnvironment(
        environmentText(useLearningAgentStore.getState().course?.knowledge_environment || {})
      ),
    [state.course?.id]
  )
  const { boot, refresh, action, edit, course, busy, settings } = state
  const [panel, setPanel] = useState<'route' | 'history' | 'source' | null>(null)
  const [selected, setSelected] = useState<string[]>([]),
    [consent, setConsent] = useState(false)
  const [revising, setRevising] = useState<{ activity: ActivityType; answer?: Answer } | null>(null)
  const [revised, setRevised] = useState<Answer>({})
  const [history, setHistory] = useState<ActivityType[]>([]),
    [historyOffset, setHistoryOffset] = useState<number | null>(0)
  const [sourceText, setSourceText] = useState(''),
    [sourceId, setSourceId] = useState(''),
    [sourceOffset, setSourceOffset] = useState<number | null>(0)
  const [localError, setLocalError] = useState('')
  const [toolsConsent, setToolsConsent] = useState(false)
  const [capabilities, setCapabilities] = useState({
    web: false,
    transcript: false,
    memory: false,
    download: false,
    audio: false,
    images: false,
  })
  useEffect(() => {
    setToolsConsent(false)
    const tools = useLearningAgentStore.getState().settings?.learning_tools
    setCapabilities({
      web: !!tools?.web,
      transcript: !!tools?.transcript,
      memory: !!tools?.memory,
      download: !!tools?.download,
      audio: !!tools?.audio,
      images: !!tools?.images,
    })
  }, [course?.id, settings?.learning_tools?.configuration_revision])
  const currentRef = useRef(course),
    mainRef = useRef<HTMLElement>(null)
  currentRef.current = course
  useEffect(() => {
    void boot()
  }, [boot])
  useEffect(() => {
    if (initialTaskIds?.length) setSelected([...new Set(initialTaskIds)])
  }, [initialTaskIds])
  const createSelectedCourse = async () => {
    if (creating.current || busy || !consent) return
    const epoch = ++creationEpoch.current
    creating.current = true
    setSourceBusy(true)
    setLocalError('')
    try {
      const current = useTaskStore.getState()
      const chosen = selectedHistorySources(
        historySourceRows(current.tasks, current.groups, current.assignments, current.groupOrder),
        selected
      )
      const notes = learningNotes(current.tasks, chosen)
      const frozen = await freezeProjectSources(notes)
      if (epoch !== creationEpoch.current) return
      if (
        JSON.stringify(learningNotes(useTaskStore.getState().tasks, chosen)) !==
        JSON.stringify(notes)
      )
        throw new Error('history_changed')
      await state.createCourse(
        frozen.items.map(item => item.id),
        consent
      )
    } catch {
      setLocalError('所选笔记不可用或尚未保存，请核对选择。')
    } finally {
      creating.current = false
      setSourceBusy(false)
    }
  }
  useEffect(() => {
    const invalidateCreation = () => {
      creationEpoch.current++
    }
    const departing = () => {
      invalidateCreation()
      const current = currentRef.current
      if (!current || current.readonly || current.status === 'complete') return
      // 浏览器离开只能尽力发出暂停请求，不能承诺异常退出无损。
      navigator.sendBeacon(
        apiUrl(`learning-agent/courses/${current.id}/actions`),
        new Blob(
          [
            JSON.stringify({
              kind: 'pause',
              request_id: crypto.randomUUID(),
              expected_revision: current.revision,
            }),
          ],
          { type: 'application/json' }
        )
      )
    }
    window.addEventListener('pagehide', departing)
    const guard = (event: BeforeUnloadEvent) => {
      const current = useLearningAgentStore.getState()
      if (
        current.draftState !== 'saved' ||
        current.staleDraft ||
        current.notesDraft?.dirty ||
        current.pendingNotesWrite
      ) {
        event.preventDefault()
        event.returnValue = ''
      }
    }
    window.addEventListener('beforeunload', guard)
    return () => {
      invalidateCreation()
      window.removeEventListener('pagehide', departing)
      window.removeEventListener('beforeunload', guard)
    }
  }, [])
  useEffect(() => {
    // 仅新活动且用户未在回看上文时跟随；不在每次进度事件强制滚动。
    if (!revising && window.scrollY < 120)
      mainRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [course?.activity?.id, revising])
  const submit = (answer?: Answer) => {
    if (answer) edit(answer)
    void action('answer')
  }
  const returnOneLevel = () => {
    const current = useLearningAgentStore.getState()
    if (current.leaving || current.busy || sourceBusy) return
    if (current.course) void current.leave()
    else onReturn?.()
  }
  const loadHistory = async (offset = 0) => {
    if (!course) return
    try {
      const page = await api.history(course.id, 'activities', offset)
      setHistory(previous =>
        offset ? [...previous, ...(page.items as ActivityType[])] : (page.items as ActivityType[])
      )
      setHistoryOffset(page.next_offset)
      setPanel('history')
    } catch {
      setLocalError('学习记录读取失败，请重试。')
    }
  }
  const loadSource = async (id: string, offset = 0) => {
    if (!course) return
    try {
      const page = await api.source(course.id, id, offset)
      setSourceText(previous => (offset ? previous + page.text : page.text))
      setSourceId(id)
      setSourceOffset(page.next_offset)
      setPanel('source')
    } catch {
      setLocalError('来源版本已变化或暂不可读，请核对来源。')
    }
  }
  const [rename, setRename] = useState('')
  const active = revising?.activity || course?.activity
  const waitingForRecovery = !!course && ['paused', 'failed', 'uncertain'].includes(course.status)
  const analysisProgress = course?.phase === 'analyse' ? course.preparation : undefined
  if (summaryTarget)
    return (
      <KnowledgeSummaryReader
        courseId={summaryTarget.courseId}
        moduleId={summaryTarget.moduleId}
        noteId={summaryTarget.noteId}
        anchor={summaryTarget.anchor}
        onReturn={onCloseSummary || (() => {})}
      />
    )
  return (
    <div className="la-shell">
      {onReturn && (
        <WorkspaceNavigation
          current="learning"
          onSwitch={onReturn}
          disabled={busy || sourceBusy || state.leaving}
        />
      )}
      <header className="la-header">
        <div className="la-brand">
          <span className="la-logo">
            <BookOpen size={21} />
          </span>
          <div>
            <strong>学习教练</strong>
            <small>{course?.name || '把知识学厚，再把方法读薄'}</small>
          </div>
        </div>
        <div className="la-header-actions">
          <CourseMonitorEntry />
          {onReturn && (
            <button
              aria-label={course ? '返回课程列表' : '返回笔记'}
              disabled={busy || sourceBusy || state.leaving}
              onClick={returnOneLevel}
            >
              <ChevronLeft size={19} />
            </button>
          )}
          <span className={`la-mode ${settings?.mode === 'real' ? 'la-real' : ''}`}>
            {settings?.mode === 'real' ? '真实模型' : '合成演示'}
          </span>
          {course && onOpenSummary && (
            <button
              type="button"
              className="la-text-button"
              onClick={() => onOpenSummary(course.id, course.knowledge_summary?.documents[0]?.module_id)}
            >
              知识笔记
            </button>
          )}
          {course && (
            <>
              <button
                title="暂停并保存"
                aria-label="暂停并保存"
                disabled={course.status === 'paused'}
                onClick={() => void action('pause')}
              >
                <Pause size={19} />
              </button>
              <button
                title="学习路线与来源"
                aria-label="学习路线与来源"
                onClick={() => setPanel('route')}
              >
                <List size={20} />
              </button>
              <button
                title="已学活动与历史"
                aria-label="已学活动与历史"
                onClick={() => void loadHistory()}
              >
                <History size={19} />
              </button>
            </>
          )}
          <button title="刷新状态" aria-label="刷新服务状态" onClick={() => void refresh()}>
            <RefreshCw size={18} />
          </button>
        </div>
      </header>
      <main className={`la-main ${course?.knowledge_summary && active && ['summary', 'unit_complete'].includes(active.kind) ? 'la-main-review' : ''}`} ref={mainRef}>
        {state.staleDraft && (
          <section className="la-activity" aria-label="旧活动草稿">
            <h2>保留上个活动的回答</h2>
            <p>课程已有新活动。复制或舍弃这份草稿后继续。</p>
            <textarea
              aria-label="旧草稿内容"
              readOnly
              value={JSON.stringify(state.staleDraft.answer, null, 2)}
            />
            <div className="la-actions">
              <button
                onClick={async () => {
                  const draft = useLearningAgentStore.getState().staleDraft
                  if (!draft) return
                  try {
                    await navigator.clipboard.writeText(JSON.stringify(draft.answer, null, 2))
                    if (useLearningAgentStore.getState().staleDraft !== draft) return
                    state.discardStaleDraft()
                    setLocalError('')
                  } catch {
                    setLocalError('复制未完成，请选中草稿内容复制，或明确舍弃。')
                  }
                }}
              >
                复制并继续
              </button>
              <button
                onClick={() => {
                  state.discardStaleDraft()
                  setLocalError('')
                }}
              >
                舍弃旧草稿
              </button>
            </div>
          </section>
        )}
        {(state.error || localError || course?.readonly || course?.failure) && (
          <div className="la-notice" role="alert">
            {state.error ||
              localError ||
              errorText(course?.readonly_reason || course?.failure || 'readonly_course')}
          </div>
        )}
        {course ? (
          <>
            <div className="la-meta">
              <span>
                {phaseNames[course.phase] || '正在连接'}
                {course.units?.length
                  ? ` · ${Math.min(course.unit_index + 1, course.units.length)} / ${course.units.length}`
                  : ''}
              </span>
              <small>
                {state.draftState === 'saved'
                  ? '已保存'
                  : state.draftState === 'saving'
                    ? '保存中'
                    : state.draftState === 'failed'
                      ? '未保存，请保留输入'
                      : '草稿待保存'}
              </small>
            </div>
            {(busy || analysisProgress) && (
              <section className="la-progress" aria-live="polite">
                {busy && <span className="la-spinner" />}
                <div>
                  <strong>
                    {analysisProgress
                      ? `已分析 ${analysisProgress.analysed} / ${analysisProgress.total}`
                      : progressText(course, state.progress)}
                  </strong>
                  <p>
                    {busy
                      ? state.progress?.phase === 'pausing'
                        ? '正在保存当前进度…'
                        : '教练正在准备下一步。'
                      : course.status === 'paused'
                        ? '已暂停'
                        : course.status === 'failed'
                          ? '分析已停止'
                          : course.status === 'uncertain'
                            ? '请求结果待确认'
                            : '进度已保存'}
                  </p>
                </div>
                <button onClick={() => setPanel('history')}>查看过程</button>
              </section>
            )}
            {(course.guide_history?.length || 0) > 0 &&
              ['guide', 'await_prepare'].includes(course.phase) && (
                <nav className="la-guide" aria-label="目标引导顺序">
                  {course.guide_history?.map((step, index) => (
                    <button
                      key={`${step.activity.id}-${index}`}
                      disabled={busy || waitingForRecovery}
                      className={
                        (revising?.activity.id || course.activity?.id) === step.activity.id
                          ? 'la-guide-current'
                          : ''
                      }
                      onClick={() => {
                        setRevising(step)
                        setRevised(step.answer || {})
                      }}
                    >
                      {index + 1} · {step.activity.title}
                    </button>
                  ))}
                  {revising && <button onClick={() => setRevising(null)}>回到当前问题</button>}
                </nav>
              )}
            {course.phase === 'await_framework' && !!course.framework?.documents?.length && <section className="la-activity" aria-label="课程知识目录">
              <h2>课程知识目录</h2><p>先了解知识全貌，正文随学习逐步形成。</p>
              <ol>{course.framework.documents.map(document => <li key={document.module_id} className="my-4">
                <h3>{document.title}</h3><ol className="ml-4">{document.chapters.map((chapter, index) => <li key={chapter.unit_id}>
                  {index + 1}. {chapter.title}<ul className="ml-4">{chapter.sections?.map(section =>
                    <li key={section.knowledge_id}>{section.title}</li>)}</ul>
                </li>)}</ol>
              </li>)}</ol>
            </section>}
            {course.phase === 'await_framework' && course.framework && (
              <CourseFramework
                course={course}
                answer={state.answer}
                edit={edit}
                action={action}
                disabled={busy || waitingForRecovery || !!course.readonly}
              />
            )}
            {active && active.kind !== 'framework' && (
              <Activity
                activity={active}
                answer={revising ? revised : state.answer}
                edit={revising ? setRevised : edit}
                disabled={busy || waitingForRecovery || !!state.staleDraft}
                readonly={!!course.readonly}
                reviewRound={!!course.review_round && !revising}
                reviewStage={course.review_stage}
                summary={revising ? undefined : course.knowledge_summary}
                submit={
                  revising
                    ? answer => {
                        const isCurrent = revising.activity.id === course.activity?.id
                        setRevising(null)
                        if (isCurrent) {
                          if (answer) edit(answer)
                          void action('answer')
                        } else void action('revise', { activity_id: revising.activity.id, answer })
                      }
                    : submit
                }
              />
            )}
            {course.phase === 'learn' && course.status === 'waiting' && !revising && (
              <Reviews suggestedOnly />
            )}
            {!active && course.phase === 'await_prepare' && (
              <section className="la-activity">
                <p className="la-eyebrow">方向已确定</p>
                <h1>开始为你组织完整课程</h1>
                <p>
                  接下来逐篇读取所选{course.source_count}
                  份笔记，分析知识与先修，再给出可逐步深化的路线。
                </p>
                <p>
                  {settings?.mode === 'real'
                    ? `将所选笔记正文发送给 ${
                        course.model_plan
                          ? ['analyse', 'route']
                              .map(role => {
                                const model = course.model_plan!.roles[role as 'analyse' | 'route']
                                return `${model.provider_name} · ${model.model}`
                              })
                              .join('、')
                          : '课程模型方案待确认'
                      }，按实际用量计费。`
                    : '使用示例数据演示课程准备流程。'}
                </p>
                <CourseEvidence
                  course={course}
                  settings={settings}
                  authorizing
                  consent={toolsConsent}
                  onConsent={setToolsConsent}
                  environment={environment}
                  onEnvironment={setEnvironment}
                  capabilities={capabilities}
                  onCapabilities={setCapabilities}
                />
                <div className="la-actions">
                  <button
                    className="la-primary"
                    disabled={
                      busy ||
                      course.readonly ||
                      waitingForRecovery ||
                      (!!settings?.learning_tools?.enabled &&
                        Object.values(capabilities).some(Boolean) &&
                        !toolsConsent) ||
                      parseEnvironment(environment) === null
                    }
                    onClick={() =>
                      void action('prepare', {
                        consent_body: true,
                        knowledge_environment: parseEnvironment(environment),
                        ...(settings?.learning_tools?.enabled
                          ? {
                              learning_tools: {
                                confirmed: true,
                                configuration_revision:
                                  settings.learning_tools.configuration_revision,
                                capabilities: toolsConsent
                                  ? capabilities
                                  : {
                                      web: false,
                                      transcript: false,
                                      memory: false,
                                      download: false,
                                      audio: false,
    images: false,
                                    },
                              },
                            }
                          : {}),
                      })
                    }
                  >
                    确认范围，准备课程
                  </button>
                </div>
              </section>
            )}
            {!active && course.status === 'complete' && (
              <section className="la-activity">
                <p className="la-eyebrow">本轮归纳</p>
                <h1>把方法带回真实问题</h1>
                <p>本轮学习与作答已保存，可回看练习和方法卡。</p>
                <button onClick={() => void loadHistory()}>回看练习与方法卡</button>
              </section>
            )}
            {course.phase !== 'await_prepare' && (
              <CourseEvidence
                course={course}
                settings={settings}
                activity={active}
                action={action}
                busy={busy}
                consent={toolsConsent}
                onConsent={setToolsConsent}
                environment={environment}
                onEnvironment={setEnvironment}
                capabilities={capabilities}
                onCapabilities={setCapabilities}
              />
            )}
            {course.readonly &&
              course.readonly_reason === 'model_changed' &&
              course.saved_result_available && (
                <section className="la-resume">
                  <p>已完成的结果待保存。</p>
                  <button
                    className="la-primary"
                    disabled={busy || state.leaving || !!state.staleDraft}
                    onClick={() => void action('continue')}
                  >
                    保存已完成结果
                  </button>
                </section>
              )}
            {['paused', 'failed', 'uncertain'].includes(course.status) &&
              !course.readonly &&
              !course.resource_uncertain && (
                <section className="la-resume">
                  <p>
                    {course.status === 'uncertain'
                      ? '上次请求结果待确认，再次请求可能重复计费。'
                      : '从已保存的进度继续学习。'}
                  </p>
                  <button
                    className="la-primary"
                    disabled={busy}
                    onClick={() => {
                      if (
                        course.status === 'uncertain' &&
                        !window.confirm('上次请求结果待确认，再次请求可能重复计费。确认重试？')
                      )
                        return
                      void action(course.status === 'uncertain' ? 'confirm_retry' : 'continue', {
                        confirm_possible_charge: course.status === 'uncertain',
                      })
                    }}
                  >
                    确认继续
                  </button>
                </section>
              )}
            {course.events?.length ? (
              <details className="la-recent">
                <summary>
                  {eventNames[course.events.at(-1)!.kind] || '最近一次状态已保存'} ·{' '}
                  {time(course.events.at(-1)!.at)}
                </summary>
                <ol>
                  {course.events.map(event => (
                    <li key={event.revision}>
                      {eventNames[event.kind] || event.kind}
                      <time>{time(event.at)}</time>
                    </li>
                  ))}
                </ol>
              </details>
            ) : null}
          </>
        ) : (
          <>
            <p className="la-eyebrow">从生成历史开始学习</p>
            <h1 className="la-welcome">
              先找到方向，
              <br />
              再一步步学会使用。
            </h1>
            <p className="la-intro">
              从已有笔记建立课程。教练会先了解你的目的，再讲解、走读示例，带你从模仿走向应用。
            </p>
            <section className="la-start">
              <HistorySourceSelector
                rows={sourceRows}
                selected={selected}
                change={ids => {
                  setSelected(ids)
                  setConsent(false)
                }}
                disabled={busy || sourceBusy}
              />
              <label className="la-check">
                <input
                  type="checkbox"
                  checked={consent}
                  onChange={event => setConsent(event.target.checked)}
                />
                {settings?.mode === 'real'
                  ? `同意向 ${settings.learning_plan?.roles.guide ? `${settings.learning_plan.roles.guide.provider_name} · ${settings.learning_plan.roles.guide.model}` : '模型方案待确认'} 发送课程目录与引导回答，按实际用量计费。`
                  : '使用示例数据演示学习流程'}
              </label>
              <button
                className="la-primary"
                disabled={
                  busy ||
                  sourceBusy ||
                  !selected.length ||
                  !consent ||
                  !state.health ||
                  selected.some(id => !sourceRows.some(row => row.id === id && row.available))
                }
                onClick={() => void createSelectedCourse()}
              >
                新建课程，确定学习方向
              </button>
              {sourceBusy && <p role="status">正在固定所选来源并保存课程，请稍候…</p>}
            </section>
            {state.courses.length > 0 && (
              <section className="la-courses">
                <h2>继续最近学习</h2>
                {state.courses.map(item => (
                  <div className="la-course-row" key={item.id}>
                    <button className="la-course" onClick={() => void state.open(item.id)}>
                      <strong>{item.name || '尚未完成创建的课程'}</strong>
                      <span>
                        {phaseNames[item.phase || ''] || '等待查看'}
                        <small>
                          创建 {time(item.created_at) || '未记录'} · 最近{' '}
                          {time(item.updated_at) || '未记录'}
                        </small>
                      </span>
                    </button>
                    {onOpenSummary && (
                      <button
                        type="button"
                        onClick={() => onOpenSummary(item.id)}
                        aria-label={`${item.name || '本课程'}的知识笔记`}
                      >
                        知识笔记
                      </button>
                    )}
                  </div>
                ))}
              </section>
            )}
          </>
        )}
      </main>
      {panel && (
        <div className="la-overlay" onClick={() => setPanel(null)}>
          <aside
            role="dialog"
            aria-modal="true"
            aria-labelledby="la-panel-title"
            className="la-drawer"
            onClick={event => event.stopPropagation()}
          >
            <div className="la-row">
              <h2 id="la-panel-title">
                {panel === 'route'
                  ? '路线与来源'
                  : panel === 'source'
                    ? '按需回看原笔记'
                    : '活动与过程'}
              </h2>
              <button onClick={() => setPanel(null)}>关闭</button>
            </div>
            {panel === 'route' && (
              <>
                <p>{course?.name}</p>
                <CourseModelPlan />
                <form
                  className="la-row"
                  onSubmit={event => {
                    event.preventDefault()
                    void action('rename', { name: rename })
                  }}
                >
                  <input
                    placeholder="修改课程名称"
                    value={rename}
                    onChange={event => setRename(event.target.value)}
                  />
                  <button disabled={busy || !rename.trim()}>保存名称</button>
                </form>
                <ol className="la-route">
                  {course?.units?.map((unit, index) => (
                    <li
                      key={index}
                      className={index === course.unit_index ? 'la-current-unit' : ''}
                    >
                      <strong>
                        {index + 1}. {unit.title}
                      </strong>
                      <p>{unit.objective}</p>
                    </li>
                  ))}
                </ol>
                <h3>课程来源</h3>
                {course?.sources?.map(source => (
                  <button
                    className="la-source-button"
                    key={source.id}
                    onClick={() => void loadSource(source.id)}
                  >
                    {source.title}
                  </button>
                ))}
              </>
            )}
            {panel === 'history' && (
              <>
                <Reviews />
                <p className="la-muted">查看学习活动、个人作答和方法卡。</p>
                <ol className="la-process">
                  {course?.events?.map(event => (
                    <li key={event.revision}>
                      <span>{eventNames[event.kind] || event.kind}</span>
                      <time>{time(event.at)}</time>
                    </li>
                  ))}
                </ol>
                <button onClick={() => void loadHistory()}>读取最近已学活动</button>
                {history.map((activity, index) => (
                  <details key={`${activity.id}-${index}`}>
                    <summary>{activity.title}</summary>
                    <Content text={activity.body} />
                  </details>
                ))}
                {history.length > 0 && historyOffset != null && (
                  <button onClick={() => void loadHistory(historyOffset)}>读取更早活动</button>
                )}
              </>
            )}
            {panel === 'source' && (
              <>
                <Content text={sourceText} />
                {sourceOffset != null && (
                  <button onClick={() => void loadSource(sourceId, sourceOffset)}>
                    继续读取原文
                  </button>
                )}
              </>
            )}
          </aside>
        </div>
      )}
    </div>
  )
}
