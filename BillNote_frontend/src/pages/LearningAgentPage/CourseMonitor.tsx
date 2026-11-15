import { useEffect, useRef, useState } from 'react'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'
import { learningAgent } from '@/services/learningAgent'
import { useLearningAgentStore } from '@/store/learningAgentStore'
import {
  moneyText,
  monitorStatus,
  monitoringReasons,
  phaseNames,
} from '@/store/learningAgentStore/presentation'
import type { MonitorView, MonitoringAction, MonitoringSnapshot } from '@/store/learningAgentStore/types'
import { useLocation } from 'react-router-dom'
const detailNames: Record<string, string> = {
  request: '实际输入与工具',
  partial: '未完成片段',
  output: '模型输出',
  reasoning: '思考内容',
  correction_error: '纠错依据',
}

function monitorReminder(snapshot: MonitoringSnapshot | null | undefined, error: string) {
  const money = snapshot?.budget.money, monitor = snapshot?.monitoring, event = monitor?.event
  if (error) return '状态待核对'
  if (money?.waiting && !money.continue_until_boundary) return '后续费用待确认'
  if (money?.warning) return '费用预警'
  if (event && !['resolved', 'closed', 'observing', 'dismissed'].includes(event.state))
    return event.severity === 'info' ? '运行提醒' : '运行待核对'
  if (monitor?.waiting || monitor?.unsaved || monitor?.save_error) return '等待处理'
  return ''
}

export function CourseMonitorEntry() {
  const state = useLearningAgentStore()
  if (!state.course) return null
  const snapshot = state.monitoring?.course_id === state.course.id ? state.monitoring : null
  const reminder = monitorReminder(snapshot, state.monitoringError)
  return <button type="button" className="la-monitor-entry" aria-label={reminder ? `${reminder}，查看课程运行状态` : '查看课程运行状态'}
    onClick={() => state.setMonitorPanelOpen(true)}>
    <span aria-hidden="true" style={reminder ? { color: '#a56b15' } : undefined}>●</span> {reminder || monitorStatus(snapshot?.monitoring)}
  </button>
}

export default function CourseMonitor() {
  const state = useLearningAgentStore()
  const setMonitorPanelOpen = state.setMonitorPanelOpen
  const location = useLocation()
  const id = state.course?.id
  const [details, setDetails] = useState<(MonitorView & { course_id: string }) | null>(null)
  const [detailError, setDetailError] = useState('')
  const [detailBusy, setDetailBusy] = useState(false)
  const [hidden, setHidden] = useState('')
  const detailRequest = useRef<AbortController | null>(null)
  const snapshot = state.monitoring?.course_id === id ? state.monitoring : null
  const monitor = snapshot?.monitoring
  useEffect(() => {
    if (!id) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const poll = async () => {
      await useLearningAgentStore.getState().pollMonitoring(controller.signal)
      if (!controller.signal.aborted) timer = setTimeout(() => void poll(), 3000)
    }
    void poll()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [id])
  useEffect(() => {
    detailRequest.current?.abort()
    setMonitorPanelOpen(false)
    setDetails(null)
    setDetailBusy(false)
    setDetailError('')
    return () => {
      detailRequest.current?.abort()
    }
  }, [id, monitor?.run_id, monitor?.attempt_id, setMonitorPanelOpen])
  const loadDetails = async () => {
    if (!id || !monitor || detailBusy) return
    const controller = new AbortController()
    detailRequest.current?.abort()
    detailRequest.current = controller
    setDetailBusy(true)
    setDetailError('')
    try {
      const value = await learningAgent.monitoringDetails(id, controller.signal)
      const current = useLearningAgentStore.getState()
      if (
        !controller.signal.aborted &&
        value.version === 2 &&
        current.course?.id === id &&
        current.monitoring?.monitoring.run_id === monitor.run_id &&
        current.monitoring.monitoring.attempt_id === monitor.attempt_id &&
        current.monitoring.monitoring.revision === monitor.revision &&
        value.run_id === monitor.run_id &&
        value.attempt_id === monitor.attempt_id &&
        value.revision === monitor.revision
      )
        setDetails({ ...value, course_id: id })
    } catch {
      if (!controller.signal.aborted) setDetailError('详情读取失败，请重试。')
    } finally {
      if (!controller.signal.aborted) setDetailBusy(false)
    }
  }
  if (!id) return null
  const event = monitor?.event
  const currentDetails =
    details?.course_id === id &&
    details.run_id === monitor?.run_id &&
    details.attempt_id === monitor?.attempt_id
      ? details
      : null
  const money = snapshot?.budget.money
  const eventKey = event ? `${id}:${event.id}:${event.revision}` : ''
  const budgetKey = money?.event_id ? `${id}:budget:${money.event_id}` : ''
  const abnormal =
    !!event &&
    event.severity !== 'info' &&
    !['resolved', 'closed', 'observing', 'dismissed'].includes(event.state)
  const budgetWaiting = !!money?.waiting && !money.continue_until_boundary
  const showGlobalEntry = location.pathname !== '/learning' && (state.busy || !!monitorReminder(snapshot, state.monitoringError) ||
    ['running', 'streaming', 'started', 'finishing'].includes(monitor?.status || ''))
  const canInterrupt =
    !!monitor &&
    ['running', 'streaming', 'started'].includes(monitor.status) &&
    !['finishing', 'saved', 'unavailable', 'dispatched', 'requested'].includes(monitor.interrupt_state)
  const dialogKey = abnormal ? eventKey : budgetWaiting ? budgetKey : ''
  const snapshotRef = event?.evidence?.snapshot_ref || monitor?.attempt_id
  const partial = currentDetails?.details?.partial
  const canReference =
    !!snapshotRef &&
    !!partial &&
    Object.values(partial).some(Boolean) &&
    !!monitor &&
    ['incomplete', 'failed'].includes(monitor.status) &&
    !monitor.unsaved &&
    !monitor.save_error
  const decide = async (action: MonitoringAction) => {
    const saved = await state.decideMonitoring(action)
    if (!saved || useLearningAgentStore.getState().course?.id !== id) return
    const current = useLearningAgentStore.getState().monitoring
    const currentEvent = current?.monitoring.event
    setHidden(
      action === 'continue_budget'
        ? budgetKey
        : currentEvent
          ? `${id}:${currentEvent.id}:${currentEvent.revision}`
          : dialogKey
    )
  }
  const callDetails = (
    <>
      <button disabled={detailBusy || !monitor} onClick={() => void loadDetails()}>
        {detailBusy ? '读取中…' : '刷新详情'}
      </button>
      {detailError && <p role="status">{detailError}</p>}
      {currentDetails?.details &&
        Object.entries(currentDetails.details).map(([name, value]) => (
          <details key={name}>
            <summary>{detailNames[name] || '调用证据'}</summary>
            <pre className="max-h-64 overflow-auto text-xs break-words whitespace-pre-wrap">
              {typeof value === 'string' ? value : JSON.stringify(value, null, 2)}
            </pre>
          </details>
        ))}
      {canReference && (
        <div className="my-2 space-y-2">
          <label>
            <input
              type="checkbox"
              disabled={state.monitoringBusy}
              checked={
                state.partialReference?.course_id === id &&
                state.partialReference?.snapshot_ref === snapshotRef
              }
              onChange={event =>
                state.choosePartialReference(event.target.checked ? snapshotRef : null)
              }
            />
            下次确认继续或重试时附作参考
          </label>
          <p>完整结果优先复用；勾选的片段在本人确认继续或重试时采用。</p>
        </div>
      )}
      {monitor?.status === 'finished' && <p>本次请求已完成，后续优先复用完整结果。</p>}
    </>
  )
  return (
    <>
      {showGlobalEntry && <div className="la-monitor-global"><CourseMonitorEntry /></div>}
      <Dialog open={state.monitorPanelOpen && (!dialogKey || hidden === dialogKey)} onOpenChange={state.setMonitorPanelOpen}>
      <DialogContent showCloseButton={false} className="max-h-[80vh] overflow-auto">
        <DialogTitle>课程运行状态</DialogTitle>
        <DialogDescription>{state.course?.name || '当前课程'}</DialogDescription>
        <button type="button" onClick={() => state.setMonitorPanelOpen(false)}>关闭详情</button>
      <section
        aria-label="课程运行监测"
        className="space-y-3"
      >
        <p className="font-medium">课程运行监测</p>
        <p role="status">{monitorStatus(monitor)}</p>
        {monitor?.waiting && <p role="status">后续请求等待本人处理。</p>}
        {monitor && (
          <p className="text-sm">
            {phaseNames[snapshot?.course.phase || ''] || '学习活动'} · 已运行{' '}
            {Math.floor(monitor.elapsed_seconds)} 秒<br />
            输出 {monitor.progress.content_chars} 字符 · 思考 {monitor.progress.reasoning_chars}{' '}
            字符 · 工具参数 {monitor.progress.argument_chars} 字符
          </p>
        )}
        {monitor && (
          <p className="text-sm">
            请求 {monitor.counts.requests} 次 · 收尾 {monitor.counts.finished} 次 · 连续重复{' '}
            {monitor.counts.repeats} 次
          </p>
        )}
        {monitor?.correction && (
          <p className="text-sm" role="status">
            当前目标纠错 · 同错 {monitor.correction.error_count} 次 · 活跃{' '}
            {Math.floor(monitor.correction.elapsed_seconds)} 秒
          </p>
        )}
        {event?.state === 'observing' && (
          <p role="status">已继续观察，将按设置的观察时长或再次重复次数复查。</p>
        )}
        {event?.reason === 'long_output' && event.severity === 'info' && event.state === 'open' && (
          <div className="my-2 space-y-2" role="status">
            <p>{monitoringReasons.long_output}</p>
            <div className="flex flex-wrap gap-3">
              <button
                disabled={state.monitoringBusy}
                onClick={() => void decide('continue_observe')}
              >
                继续观察
              </button>
              <button
                disabled={state.monitoringBusy}
                onClick={() => void decide('pause_after_current')}
              >
                当前请求收尾后暂停
              </button>
            </div>
          </div>
        )}
        <p>{moneyText(money)}</p>
        {money?.warning && <p role="status">费用已达到预警比例，请核对预算。</p>}
        {money?.continue_until_boundary && (
          <p>已确认继续到下一自然停点：本人作答、框架确认或阶段完成。</p>
        )}
        {state.monitoringError && <p role="status">{state.monitoringError}</p>}
        {(abnormal || budgetWaiting) && hidden === dialogKey && (
          <button onClick={() => setHidden('')}>核对运行提醒</button>
        )}
        <details
          onToggle={event => {
            if (event.currentTarget.open && !details) void loadDetails()
          }}
        >
          <summary>实际调用详情</summary>
          {callDetails}
        </details>
        <details>
          <summary>费用依据</summary>
          {snapshot?.course.learning_tools?.rates?.length ? (
            snapshot.course.learning_tools.rates.map((rate, index) => (
              <p key={index} className="text-sm">
                {rate.source} · {rate.at} · {rate.currency}
                <br />
                {rate.service || rate.model} · {rate.endpoint}
                <br />
                {!rate.service || rate.service === 'model' ? (
                  <>
                    每百万 Token（{rate.currency}）：输入 {rate.input ?? '未知'} · 缓存读取{' '}
                    {rate.cache_read ?? '未知'} · 缓存写入{' '}
                    {rate.cache_write_applicable === false
                      ? '不适用'
                      : (rate.cache_write ?? '未知')}{' '}
                    · 输出 {rate.output ?? '未知'}
                  </>
                ) : rate.service === 'transcript' ? (
                  <>
                    每秒 {rate.per_second ?? '未知'} {rate.currency}
                  </>
                ) : (
                  <>
                    每次 {rate.per_request ?? '未知'} {rate.currency}
                  </>
                )}
              </p>
            ))
          ) : (
            <p>价目资料待补充。</p>
          )}
        </details>
      </section>
      </DialogContent></Dialog>
      <Dialog open={!!dialogKey && hidden !== dialogKey}>
        <DialogContent
          showCloseButton={false}
          onEscapeKeyDown={event => event.preventDefault()}
          onPointerDownOutside={event => event.preventDefault()}
        >
          <DialogTitle>{abnormal ? '课程运行需要核对' : '确认后续费用'}</DialogTitle>
          <DialogDescription>
            {abnormal
              ? monitoringReasons[event?.reason || ''] || '请核对当前运行状态。'
              : `${moneyText(money)}。确认后继续到下一自然停点：本人作答、框架确认或阶段完成。`}
          </DialogDescription>
          {abnormal && event?.evidence != null && (
            <details>
              <summary>提醒依据</summary>
              <pre className="max-h-48 overflow-auto text-xs whitespace-pre-wrap">
                {JSON.stringify(event.evidence, null, 2)}
              </pre>
            </details>
          )}
          {abnormal && (
            <details
              onToggle={event => {
                if (event.currentTarget.open && !details) void loadDetails()
              }}
            >
              <summary>实际调用与片段</summary>
              {callDetails}
            </details>
          )}
          {state.monitoringError && <p role="alert">{state.monitoringError}</p>}
          <div className="flex flex-wrap gap-3">
            {abnormal ? (
              <>
                <button
                  disabled={state.monitoringBusy}
                  onClick={() => void decide('continue_observe')}
                >
                  继续观察
                </button>
                <button
                  disabled={state.monitoringBusy}
                  onClick={() => void decide('pause_after_current')}
                >
                  {canInterrupt ? '当前请求收尾后暂停' : '暂停后续'}
                </button>
                {canInterrupt && (
                  <button
                    disabled={state.monitoringBusy}
                    onClick={() => void decide('interrupt_now')}
                  >
                    立即中断
                  </button>
                )}
              </>
            ) : (
              <>
                <button
                  disabled={state.monitoringBusy}
                  onClick={() => void decide('continue_budget')}
                >
                  继续到下一自然停点
                </button>
                <button disabled={state.monitoringBusy} onClick={() => setHidden(dialogKey)}>
                  保持等待
                </button>
              </>
            )}
          </div>
        </DialogContent>
      </Dialog>
    </>
  )
}
