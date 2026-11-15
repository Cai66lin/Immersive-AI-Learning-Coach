const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')
const component = require('./helpers/learningTeaching.cjs')
const { deferred, nodes, text, button } = component

function snapshot(revision = 3, changes = {}) {
  return {
    course_id: 'synthetic',
    course_revision: revision,
    course: {
      id: 'synthetic',
      revision,
      status: 'waiting',
      phase: 'analyse',
      activity: { id: 'a' },
      units: [],
      events: [],
    },
    monitoring: {
      version: 2,
      waiting: false,
      interrupt_state: 'idle',
      unsaved: false,
      save_error: null,
      counts: { requests: 2, finished: 1, repeats: 0 },
      revision,
      run_id: null,
      active_run_id: null,
      attempt_id: 'attempt',
      status: 'streaming',
      elapsed_seconds: 600,
      progress: { content_chars: 200, reasoning_chars: 30, argument_chars: 8 },
      event: null,
    },
    budget: {
      version: 2,
      revision,
      used: { model_requests: 4 },
      money: {
        enabled: true,
        amount: null,
        known_amount: null,
        currency: 'CNY',
        unknown_count: 1,
        warning: false,
        waiting: false,
        warning_ratio: 0.8,
      },
    },
    ...changes,
  }
}
function fixture(overrides = {}, watchRun = async () => {}) {
  const calls = []
  const api = {
    monitoring: async () => snapshot(),
    monitoringDecision: async (id, value) => {
      calls.push(value)
      return snapshot(4)
    },
    saveDraft: async () => {
      calls.push('save')
      return {}
    },
    course: async () => {
      calls.push('course')
      return snapshot().course
    },
    action: async (id, value) => {
      calls.push(['action', value])
      return { course_id: id }
    },
    ...overrides,
  }
  class AgentRequestError extends Error {
    constructor(category) {
      super(category)
      this.category = category
    }
  }
  const load = makeLoader({
    '@/services/learningAgent': { learningAgent: api, AgentRequestError, watchRun },
  })
  const module = load('store/learningAgentStore/index.ts')
  const store = module.useLearningAgentStore
  store.setState({ course: snapshot().course })
  return { store, calls, api, setClosing: module.setLearningAgentClosing,
    prepareClose: module.prepareLearningAgentClose }
}

function gateReleased(action) {
  const value = snapshot(4)
  Object.assign(value.course, {
    status: 'paused',
    transport_status: 'idle',
    failure: action === 'continue_budget' ? 'money_budget_waiting' : 'monitoring_waiting',
    pending_result_ref: 'synthetic-complete-result',
  })
  value.monitoring.status = 'finished'
  value.monitoring.event = { id: 'gate-event', revision: 2, evidence: {} }
  value.budget.uncertain = false
  value.budget.money.continue_until_boundary = action === 'continue_budget'
  value.budget.money.event_id = 'money-event'
  return value
}
function selectGate(store) {
  const current = snapshot()
  current.monitoring.event = { id: 'gate-event', revision: 1, evidence: {} }
  current.budget.money.event_id = 'money-event'
  store.setState({ monitoring: current })
}
test('观察及预算gate释放后在命令锁收尾后只接续一次continue并监听', async () => {
  for (const action of ['continue_observe', 'continue_budget']) {
    const value = gateReleased(action),
      sent = [],
      watched = [],
      accepted = deferred()
    const { store } = fixture(
      {
        monitoringDecision: async () => value,
        action: async (id, body) => {
          sent.push(body)
          assert.equal(store.getState().monitoringBusy, false)
          return accepted.promise
        },
      },
      async (id, run) => {
        watched.push([id, run])
        return new Promise(() => {})
      }
    )
    selectGate(store)
    const decision = store.getState().decideMonitoring(action)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(sent.length, 1)
    assert.equal(sent[0].kind, 'continue')
    assert.equal(sent[0].expected_revision, 4)
    assert.equal(sent[0].confirm_possible_charge, undefined)
    assert.equal(sent[0].snapshot_ref, undefined)
    assert.equal(await store.getState().decideMonitoring('interrupt_now'), false)
    accepted.resolve({ course_id: value.course_id, run_id: 'resumed-run' })
    assert.equal(await decision, true)
    assert.deepEqual(watched, [[value.course_id, 'resumed-run']])
    assert.equal(store.getState().runId, 'resumed-run')
  }
})
test('在途、其他失败、收费不确定或未释放的gate均不自动继续', async () => {
  const cases = [
    value => {
      value.course.status = 'waiting'
    },
    value => {
      value.course.readonly = true
    },
    value => {
      value.course.failure = 'request_uncertain'
    },
    value => {
      value.course.transport_status = 'busy'
    },
    value => {
      value.course.active_run_id = 'running'
    },
    value => {
      value.course.resource_uncertain = true
    },
    value => {
      value.budget.uncertain = true
    },
    value => {
      value.budget.pending = [{ uncertain: true }]
    },
    value => {
      value.monitoring.waiting = true
    },
    value => {
      value.monitoring.unsaved = true
    },
    value => {
      value.monitoring.save_error = 'monitoring_save_failed'
    },
    value => {
      value.budget.money.waiting = true
      value.budget.money.continue_until_boundary = false
    },
  ]
  for (const change of cases) {
    const value = gateReleased('continue_observe'),
      sent = []
    change(value)
    const { store } = fixture({
      monitoringDecision: async () => value,
      action: async (id, body) => {
        sent.push(body)
        return { course_id: id }
      },
    })
    selectGate(store)
    await store.getState().decideMonitoring('continue_observe')
    assert.deepEqual(sent, [])
  }
})
test('暂停和中断决策绝不接续Graph', async () => {
  for (const action of ['pause_after_current', 'interrupt_now']) {
    const sent = [],
      { store } = fixture({
        monitoringDecision: async () => gateReleased('continue_observe'),
        action: async (id, body) => {
          sent.push(body)
          return { course_id: id }
        },
      })
    selectGate(store)
    await store.getState().decideMonitoring(action)
    assert.deepEqual(sent, [])
  }
})
test('gate接续前保存失败保留草稿并反馈，不发送continue或确认收费', async () => {
  const sent = [],
    { store } = fixture({
      monitoringDecision: async () => gateReleased('continue_observe'),
      saveDraft: async () => {
        throw new Error('合成保存失败')
      },
      action: async (id, body) => {
        sent.push(body)
        return { course_id: id }
      },
    })
  selectGate(store)
  store.setState({ answer: { text: '合成未保存回答' }, draftState: 'dirty' })
  assert.equal(await store.getState().decideMonitoring('continue_observe'), false)
  assert.deepEqual(sent, [])
  assert.equal(store.getState().answer.text, '合成未保存回答')
  assert.equal(store.getState().draftState, 'failed')
  assert.ok(store.getState().monitoringError)
})
test('gate响应迟到时切课或关闭均不续接', async () => {
  for (const change of ['course', 'closing']) {
    const response = deferred(),
      sent = []
    const { store, setClosing } = fixture({
      monitoringDecision: async () => response.promise,
      action: async (id, body) => {
        sent.push(body)
        return { course_id: id }
      },
    })
    selectGate(store)
    const decision = store.getState().decideMonitoring('continue_observe')
    if (change === 'course')
      store.setState({ course: { ...snapshot().course, id: 'other-course' } })
    else setClosing(true)
    response.resolve(gateReleased('continue_observe'))
    assert.equal(await decision, false)
    assert.deepEqual(sent, [])
    setClosing(false)
  }
})
test('gate接续失败仅保留真实失败，不自动重试', async () => {
  let sent = 0
  const { store } = fixture({
    monitoringDecision: async () => gateReleased('continue_budget'),
    action: async () => {
      sent++
      throw new Error('合成接续失败')
    },
  })
  selectGate(store)
  assert.equal(await store.getState().decideMonitoring('continue_budget'), false)
  assert.equal(sent, 1)
  assert.ok(store.getState().monitoringError)
})
test('监控读取串行，保留本地回答且不调用导航、课程重开或草稿保存', async () => {
  const pending = deferred()
  let reads = 0
  const { store, calls } = fixture({
    monitoring: async () => {
      reads++
      return pending.promise
    },
  })
  const answer = { text: '合成本地草稿' }
  store.setState({ answer, draftState: 'dirty', progress: { phase: 'web' } })
  const first = store.getState().pollMonitoring(),
    second = store.getState().pollMonitoring()
  assert.equal(first, second)
  assert.equal(reads, 1)
  pending.resolve(snapshot(4))
  await first
  assert.equal(store.getState().course.revision, 4)
  assert.equal(store.getState().answer, answer)
  assert.equal(store.getState().draftState, 'dirty')
  assert.equal(store.getState().progress, null)
  assert.deepEqual(calls, [])
})
test('切换别课、运行变更及取消后丢弃迟到状态', async () => {
  for (const kind of ['course', 'run', 'abort']) {
    const pending = deferred(),
      controller = new AbortController()
    const { store } = fixture({ monitoring: async () => pending.promise })
    const read = store.getState().pollMonitoring(controller.signal)
    if (kind === 'course') store.setState({ course: { ...snapshot().course, id: 'another' } })
    if (kind === 'run')
      store.setState({ course: { ...snapshot().course, active_run_id: 'new-run' } })
    if (kind === 'abort') controller.abort()
    pending.resolve(snapshot(4))
    await read
    assert.equal(store.getState().monitoring, null)
  }
})
test('较旧课程、较旧监测版本和不一致运行身份不能覆盖新状态', async () => {
  for (const change of ['course', 'monitor', 'run']) {
    const value = snapshot(change === 'course' ? 2 : 3)
    if (change === 'monitor') value.monitoring.revision = 2
    if (change === 'run') {
      value.course.active_run_id = 'other-run'
      value.monitoring.active_run_id = 'old-sdk-run'
    }
    const { store } = fixture({ monitoring: async () => value })
    const previous = snapshot()
    store.setState({ monitoring: previous })
    await store.getState().pollMonitoring()
    assert.equal(store.getState().monitoring, previous)
  }
})
test('新活动出现时保留尚未保存的旧活动回答并提示', async () => {
  const value = snapshot(4)
  value.course.activity = { id: 'new-activity' }
  const { store } = fixture({ monitoring: async () => value })
  store.setState({ answer: { text: '合成草稿' }, draftState: 'dirty' })
  await store.getState().pollMonitoring()
  assert.equal(store.getState().staleDraft.answer.text, '合成草稿')
  assert.equal(store.getState().course.activity.id, 'new-activity')
  assert.equal(store.getState().staleDraft.activity_id, 'a')
  assert.equal(await store.getState().save(), false)
})
test('课程运行已开始但监测run尚为空时，接收合法的准备状态', async () => {
  const value = snapshot(4)
  value.course.active_run_id = 'new-run'
  value.monitoring.active_run_id = 'new-run'
  value.course.transport_status = 'busy'
  value.monitoring.run_id = null
  value.monitoring.status = 'prepared'
  const { store } = fixture({ monitoring: async () => value })
  await store.getState().pollMonitoring()
  assert.equal(store.getState().course.active_run_id, 'new-run')
  assert.equal(store.getState().monitoring.monitoring.status, 'prepared')
  assert.equal(store.getState().busy, true)
})
test('监测决策运行中可用、单次提交且采用事件修订', async () => {
  const pending = deferred()
  const { store, calls } = fixture({
    monitoringDecision: async (id, value) => {
      calls.push(value)
      return pending.promise
    },
  })
  const value = snapshot()
  value.monitoring.event = { id: 'event', revision: 8 }
  store.setState({ monitoring: value, busy: true })
  const decision = store.getState().decideMonitoring('pause_after_current')
  await store.getState().decideMonitoring('pause_after_current')
  assert.equal(calls.length, 1)
  assert.equal(calls[0].expected_revision, 8)
  assert.equal(calls[0].event_id, 'event')
  assert.ok(calls[0].request_id)
  const result = snapshot(4)
  result.monitoring.pause_requested = true
  pending.resolve(result)
  assert.equal(await decision, true)
  assert.equal(store.getState().monitoring.monitoring.pause_requested, true)
})

test('SDK运行身份与监测内部身份不同仍接收，决策仅使用内部身份', async () => {
  const value = snapshot(4)
  value.course.active_run_id = value.monitoring.active_run_id = 'sdk-root'
  value.monitoring.run_id = 'internal-run'
  value.monitoring.event = { id: 'gate-event', revision: 2, evidence: {} }
  const { store, calls } = fixture({ monitoring: async () => value })
  store.setState({ course: { ...snapshot().course, active_run_id: 'sdk-root' } })
  await store.getState().pollMonitoring()
  assert.equal(store.getState().monitoring, value)
  await store.getState().decideMonitoring('pause_after_current')
  assert.equal(calls[0].run_id, 'internal-run')
})

test('普通SSE保留已知SDK身份，权威运行结束快照清理身份', async () => {
  const ended = deferred()
  let stream
  const { store } = fixture({
    action: async id => ({ course_id: id, run_id: 'sdk-live' }),
    course: async () => ({ ...snapshot().course, status: 'paused' }),
    draft: async () => ({ answer: {} }),
  }, (id, run, signal, listener) => { stream = listener; return ended.promise })
  await store.getState().action('continue')
  stream('view', { ...snapshot().course, status: 'running' })
  assert.equal(store.getState().course.active_run_id, 'sdk-live')
  assert.equal(store.getState().runId, 'sdk-live')
  ended.resolve()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(store.getState().course.active_run_id, undefined)
  assert.equal(store.getState().runId, null)
})

test('同课新监听结束后身份回到空值，旧轮询仍按监听代次拒绝', async () => {
  for (const failed of [false, true]) {
    const response = deferred(), ended = deferred()
    let stream
    const { store } = fixture({
      monitoring: async () => response.promise,
      action: async id => ({ course_id: id, run_id: 'sdk-new' }),
      course: async () => snapshot().course,
      draft: async () => ({ answer: {} }),
    }, (id, run, signal, listener) => { stream = listener; return ended.promise })
    const read = store.getState().pollMonitoring()
    await store.getState().action('continue')
    stream('view', snapshot().course)
    assert.equal(store.getState().course.active_run_id, 'sdk-new')
    ended.resolve()
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(store.getState().course.active_run_id, undefined)
    assert.equal(store.getState().runId, null)
    if (failed) response.reject(Error('合成旧轮询失败'))
    else response.resolve(snapshot())
    await read
    assert.equal(store.getState().monitoring, null)
    assert.equal(store.getState().monitoringError, '')
  }
})

test('同监听代次失去SDK监听时，旧轮询响应和错误均隔离', async () => {
  for (const failed of [false, true]) {
    const response = deferred(), ended = deferred()
    const course = { ...snapshot().course, transport_status: 'busy', active_run_id: 'sdk-live' }
    const { store } = fixture({
      monitoring: async () => response.promise,
      action: async id => ({ course_id: id, run_id: 'sdk-live' }),
      course: async () => course,
      draft: async () => ({ answer: {} }),
    }, () => ended.promise)
    await store.getState().action('continue')
    const read = store.getState().pollMonitoring()
    ended.resolve()
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(store.getState().course.active_run_id, 'sdk-live')
    assert.equal(store.getState().runId, null)
    const value = snapshot()
    value.course = course
    value.monitoring.active_run_id = 'sdk-live'
    if (failed) response.reject(Error('合成旧监听失败'))
    else response.resolve(value)
    await read
    assert.equal(store.getState().monitoring, null)
    assert.equal(store.getState().monitoringError, '')
  }
})

test('本人继续意图跨busy到paused保留，同课程同事件只消费一次', async () => {
  for (const action of ['continue_observe', 'continue_budget']) {
    const busy = gateReleased(action)
    busy.course.transport_status = 'busy'
    busy.course.active_run_id = busy.monitoring.active_run_id = 'sdk-original'
    busy.monitoring.run_id = 'internal-original'
    const stopped = gateReleased(action)
    stopped.course.revision = stopped.course_revision = 5
    stopped.monitoring.run_id = 'internal-original'
    const { store, calls } = fixture({ monitoringDecision: async () => busy, monitoring: async () => stopped })
    selectGate(store)
    store.setState({ monitoring: { ...store.getState().monitoring,
      monitoring: { ...store.getState().monitoring.monitoring, run_id: 'internal-original' } } })
    assert.equal(await store.getState().decideMonitoring(action), true)
    assert.ok(store.getState().continuationIntent)
    assert.equal(calls.length, 0)
    await store.getState().pollMonitoring()
    await store.getState().pollMonitoring()
    assert.equal(calls.filter(row => Array.isArray(row) && row[0] === 'action').length, 1)
    assert.equal(store.getState().continuationIntent, null)
    assert.equal(calls[0][1].confirm_possible_charge, undefined)
  }
})

test('继续意图不跨事件、内部运行、SDK运行或不确定收费，也不在关闭后复活', async () => {
  for (const change of ['event', 'internal', 'sdk', 'uncertain', 'closing']) {
    const busy = gateReleased('continue_observe')
    busy.course.transport_status = 'busy'
    busy.course.active_run_id = busy.monitoring.active_run_id = 'sdk-original'
    const stopped = gateReleased('continue_observe')
    stopped.course.revision = stopped.course_revision = 5
    if (change === 'event') stopped.monitoring.event.id = 'another-event'
    if (change === 'internal') stopped.monitoring.run_id = 'another-internal'
    if (change === 'sdk') stopped.course.active_run_id = stopped.monitoring.active_run_id = 'another-sdk'
    if (change === 'uncertain') stopped.budget.pending = [{ uncertain: true }]
    const { store, calls, setClosing } = fixture({ monitoringDecision: async () => busy, monitoring: async () => stopped })
    selectGate(store)
    await store.getState().decideMonitoring('continue_observe')
    if (change === 'closing') { setClosing(true); setClosing(false) }
    await store.getState().pollMonitoring()
    assert.equal(calls.length, 0)
    assert.equal(store.getState().continuationIntent, null)
  }
})

test('保存期间离开、切课、活动更新或关闭使未发送的continue失效', async () => {
  for (const change of ['leave', 'open', 'activity', 'revision', 'closing']) {
    const save = deferred()
    const { store, calls, setClosing } = fixture({ saveDraft: async () => save.promise })
    store.setState({ answer: { text: '合成待保存' }, draftState: 'dirty' })
    const pending = store.getState().action('continue')
    let navigating
    if (change === 'leave') navigating = store.getState().leave()
    if (change === 'open') navigating = store.getState().open('other-course')
    if (change === 'activity') store.setState({ course: { ...snapshot().course, activity: { id: 'new' } } })
    if (change === 'revision') store.setState({ course: { ...snapshot().course, revision: 4 } })
    if (change === 'closing') setClosing(true)
    save.resolve({ saved: true })
    await pending
    if (navigating) await navigating
    assert.equal(calls.some(row => Array.isArray(row) && row[0] === 'action' && row[1].kind === 'continue'), false)
    setClosing(false)
  }
})

test('决策已确认但保存等待期间更换事件，最终发送守卫取消旧继续意图', async () => {
  const save = deferred()
  const { store, calls } = fixture({ monitoringDecision: async () => gateReleased('continue_observe'),
    saveDraft: async () => save.promise })
  selectGate(store)
  store.setState({ answer: { text: '合成草稿' }, draftState: 'dirty' })
  const decision = store.getState().decideMonitoring('continue_observe')
  await new Promise(resolve => setImmediate(resolve))
  const value = store.getState().monitoring
  store.setState({ monitoring: { ...value, monitoring: { ...value.monitoring,
    event: { ...value.monitoring.event, id: 'new-event', revision: 9 } } } })
  save.resolve({ saved: true })
  await decision
  assert.equal(calls.length, 0)
  assert.equal(store.getState().continuationIntent, null)
})

test('外部推进留下独立旧草稿，处理前保持关闭保护，舍弃后可离开', async () => {
  const value = snapshot(4)
  value.course.status = 'paused'
  value.course.activity = { id: 'new-activity' }
  const { store, calls, prepareClose, setClosing } = fixture({ monitoring: async () => value })
  const answer = { text: '保留的完整旧草稿' }
  store.setState({ answer, draftState: 'dirty' })
  await store.getState().pollMonitoring()
  assert.equal(store.getState().course.revision, 4)
  assert.equal(store.getState().staleDraft.answer, answer)
  assert.deepEqual(store.getState().answer, {})
  await assert.rejects(prepareClose(), /草稿尚未保存/)
  setClosing(false)
  assert.equal(calls.length, 0)
  store.getState().discardStaleDraft()
  assert.equal(await store.getState().leave(), true)
  assert.equal(store.getState().course, null)
})
test('预算使用独立修订，确认后的自然停点范围由响应保留', async () => {
  const result = snapshot(4)
  result.budget.revision = 13
  result.budget.money.continue_until_boundary = true
  const { store, calls } = fixture({
    monitoringDecision: async (id, value) => {
      calls.push(value)
      return result
    },
  })
  const value = snapshot()
  value.budget.revision = 12
  value.budget.money.event_id = 'money-event'
  store.setState({ monitoring: value })
  await store.getState().decideMonitoring('continue_budget')
  assert.equal(calls[0].expected_revision, 12)
  assert.equal(calls[0].event_id, 'money-event')
  assert.equal(store.getState().monitoring.budget.money.continue_until_boundary, true)
})
test('决策响应优先于先前在途的状态读取', async () => {
  const pending = deferred(),
    { store } = fixture({ monitoring: async () => pending.promise })
  const value = snapshot()
  value.monitoring.event = { id: 'event', revision: 1 }
  store.setState({ monitoring: value })
  const read = store.getState().pollMonitoring()
  await store.getState().decideMonitoring('interrupt_now')
  pending.resolve(snapshot())
  await read
  assert.equal(store.getState().monitoring.course_revision, 4)
})
test('决策失败保留提醒且不自动重发，过期响应不能冒充完成', async () => {
  for (const failure of ['network', 'stale']) {
    let sent = 0
    const { store } = fixture({
      monitoringDecision: async () => {
        sent++
        if (failure === 'network') throw new Error('合成失败')
        return snapshot(2)
      },
    })
    const value = snapshot()
    value.monitoring.event = { id: 'event', revision: 3 }
    store.setState({ monitoring: value })
    assert.equal(await store.getState().decideMonitoring('interrupt_now'), false)
    assert.equal(sent, 1)
    assert.equal(store.getState().monitoring, value)
    assert.ok(store.getState().monitoringError)
  }
})
test('未知价格与部分已知费用不显示为总费用零', () => {
  const { moneyText } = makeLoader()('store/learningAgentStore/presentation.ts')
  assert.equal(moneyText(snapshot().budget.money), '费用未知')
  assert.equal(moneyText({ ...snapshot().budget.money, known_amount: '0.00' }), '费用未知')
  assert.match(
    moneyText({ ...snapshot().budget.money, amount: '0', known_amount: '1.20' }),
    /已知费用 1.20 CNY/
  )
  assert.equal(moneyText({ ...snapshot().budget.money, amount: '0', unknown_count: 0 }), '0 CNY')
})
test('Monitor v2真实中断和保存状态分别展示，原因使用中文', () => {
  const { monitorStatus, monitoringReasons, errorText } = makeLoader()(
    'store/learningAgentStore/presentation.ts'
  )
  const base = snapshot().monitoring
  for (const [change, expected] of [
    [{ interrupt_state: 'requested' }, /已请求中断/],
    [{ interrupt_state: 'dispatched' }, /中断已派发/],
    [{ interrupt_state: 'unavailable' }, /中断未完成/],
    [{ status: 'finishing' }, /收尾保存/],
    [{ status: 'incomplete' }, /片段已保留/],
    [{ interrupt_state: 'saved', waiting: true }, /已保存，等待本人确认/],
    [{ unsaved: true, save_error: 'monitoring_save_failed' }, /保存待完成/],
  ])
    assert.match(monitorStatus({ ...base, ...change }), expected)
  for (const key of ['no_output', 'long_output', 'repeated_result', 'interrupted'])
    assert.match(monitoringReasons[key], /[\u4e00-\u9fff]/)
  assert.match(errorText('monitoring_decision_stale'), /运行提醒已更新/)
})
test('普通监控拒绝旧协议，不污染当前课程状态', async () => {
  const value = snapshot()
  value.monitoring.version = 1
  const { store } = fixture({ monitoring: async () => value })
  await store.getState().pollMonitoring()
  assert.equal(store.getState().monitoring, null)
})
test('未完成片段仅本人选择，下次确认继续才提交精确快照', async () => {
  const { store, calls } = fixture()
  const value = snapshot()
  value.monitoring.status = 'incomplete'
  value.monitoring.event = {
    id: 'event',
    revision: 11,
    evidence: { snapshot_ref: 'frozen-snapshot' },
  }
  store.setState({ monitoring: value })
  assert.equal(store.getState().choosePartialReference('other-snapshot'), false)
  assert.equal(calls.length, 0)
  assert.equal(store.getState().choosePartialReference('frozen-snapshot'), true)
  assert.equal(calls.length, 0)
  await store.getState().action('continue')
  assert.equal(calls[0][0], 'action')
  assert.equal(calls[0][1].kind, 'continue')
  assert.equal(calls[0][1].snapshot_ref, 'frozen-snapshot')
  assert.equal(calls[0][1].expected_revision, 3)
  assert.equal(store.getState().partialReference, null)
})
test('两种明确收费确认均携带本人选择的参考，保持原收据和确认字段', async () => {
  for (const kind of ['confirm_retry', 'confirm_resource']) {
    const { store, calls } = fixture()
    const value = snapshot()
    value.course.status = 'uncertain'
    value.monitoring.status = 'incomplete'
    value.monitoring.event = { id: 'event', revision: 3, evidence: {} }
    value.budget.uncertain = true
    store.setState({ course: value.course, monitoring: value })
    assert.equal(store.getState().choosePartialReference('attempt'), true)
    assert.equal(calls.length, 0)
    const confirmation = {
      confirm_possible_charge: true,
      operation_id: 'original-operation',
      expected_receipt: 'original-receipt',
    }
    await store.getState().action(kind, confirmation)
    assert.equal(calls.length, 1)
    assert.equal(calls[0][1].kind, kind)
    assert.equal(calls[0][1].snapshot_ref, 'attempt')
    for (const [key, value] of Object.entries(confirmation)) assert.equal(calls[0][1][key], value)
    assert.equal(store.getState().partialReference, null)
  }
})
test('参考选择不会补造收费确认，确认被拒绝后保留选择且不自动重试', async () => {
  const sent = []
  const { store } = fixture({
    action: async (id, value) => {
      sent.push(value)
      throw new Error('合成确认拒绝')
    },
  })
  const value = snapshot()
  value.monitoring.status = 'incomplete'
  store.setState({ monitoring: value })
  store.getState().choosePartialReference('attempt')
  await store.getState().action('confirm_retry', { confirm_possible_charge: false })
  assert.equal(sent.length, 1)
  assert.equal(sent[0].confirm_possible_charge, false)
  assert.equal(store.getState().partialReference.snapshot_ref, 'attempt')
})
test('参考快照可回落至attempt，完整结果或保存未完成时不能提交片段', async () => {
  for (const status of ['finished', 'unsaved', 'incomplete']) {
    const { store, calls } = fixture()
    const value = snapshot()
    value.monitoring.status = status === 'finished' ? 'finished' : 'incomplete'
    value.monitoring.unsaved = status === 'unsaved'
    value.monitoring.event = { id: 'event', revision: 3, evidence: {} }
    store.setState({ monitoring: value })
    store.getState().choosePartialReference('attempt')
    assert.equal(calls.length, 0)
    await store.getState().action('continue')
    assert.equal(calls[0][1].snapshot_ref, status === 'incomplete' ? 'attempt' : undefined)
  }
})
test('新attempt清除旧参考选择，选择不跨课程附加', async () => {
  for (const change of ['attempt', 'course']) {
    const incoming = snapshot(4)
    incoming.monitoring.status = 'incomplete'
    incoming.monitoring.attempt_id = 'next-attempt'
    const { store, calls } = fixture({ monitoring: async () => incoming })
    const current = snapshot()
    current.monitoring.status = 'incomplete'
    store.setState({ monitoring: current })
    assert.equal(store.getState().choosePartialReference('attempt'), true)
    if (change === 'attempt') {
      await store.getState().pollMonitoring()
      assert.equal(store.getState().partialReference, null)
    } else store.setState({ course: { ...current.course, id: 'other-course' } })
    await store.getState().action('continue')
    assert.equal(calls[0][1].snapshot_ref, undefined)
  }
})
test('监测API只使用固定端点，详情为显式读取', async t => {
  const calls = []
  t.mock.method(global, 'fetch', async (url, init) => {
    calls.push([url, init])
    return {
      ok: true,
      json: async () =>
        url.endsWith('/details')
          ? {
              ...snapshot(),
              details: {
                request: '合成请求',
                partial: { content: '片段', reasoning: '', arguments: '' },
              },
            }
          : {},
    }
  })
  const { learningAgent } = makeLoader({ '@/utils/apiBase': { apiUrl: () => '/synthetic' } })(
    'services/learningAgent.ts'
  )
  await learningAgent.monitoring('id/one')
  assert.equal(calls.length, 1)
  assert.match(calls[0][0], /id%2Fone\/monitoring$/)
  const details = await learningAgent.monitoringDetails('id/one')
  assert.equal(details.version, 2)
  assert.equal(details.details.request, '合成请求')
  assert.match(calls[1][0], /monitoring\/details$/)
  await learningAgent.monitoringDecision('id/one', {
    action: 'continue_budget',
    event_id: 'e',
    expected_revision: 1,
    request_id: 'r',
  })
  assert.equal(calls[2][1].method, 'POST')
})
function monitorComponent(value, overrides = {}, pathname = '/learning') {
  const state = {
    course: value.course,
    monitoring: value,
    monitoringBusy: false,
    monitoringError: '',
    monitorPanelOpen: false,
    setMonitorPanelOpen: open => { state.monitorPanelOpen = open },
    pollMonitoring: async () => {},
    decideMonitoring: async () => true,
    partialReference: null,
    choosePartialReference: snapshotRef => {
      state.partialReference = snapshotRef
        ? { course_id: value.course_id, snapshot_ref: snapshotRef }
        : null
      return true
    },
  }
  const store = () => state
  store.getState = () => state
  const dialogs = Object.fromEntries(
    ['Dialog', 'DialogContent', 'DialogDescription', 'DialogTitle'].map(name => [name, name])
  )
  return {
    state,
    view: component('pages/LearningAgentPage/CourseMonitor.tsx', {
      'react-router-dom': { useLocation: () => ({ pathname }) },
      '@/store/learningAgentStore': { useLearningAgentStore: store },
      '@/components/ui/dialog': dialogs,
      '@/services/learningAgent': {
        learningAgent: { monitoringDetails: async () => value.monitoring, ...overrides },
      },
    }),
  }
}
test('模型与服务费用分别显示币种及每百万Token、每次、每秒', async t => {
  const value = snapshot()
  value.course.learning_tools = { rates: [
    { source: '合成价目', at: '2026-11-02', currency: 'CNY', endpoint: 'https://synthetic.invalid', model: 'synthetic', input: '1.5', output: '2.5' },
    { service: 'search', source: '合成价目', at: '2026-11-02', currency: 'USD', per_request: '0.1' },
    { service: 'transcript', source: '合成价目', at: '2026-11-02', currency: 'CNY', per_second: '0.2' },
  ] }
  const { view } = monitorComponent(value)
  t.after(view.unmount)
  view.render(); await view.flush()
  assert.match(text(view.tree()), /每百万 Token（ CNY ）|每百万 Token（CNY）/)
  assert.match(text(view.tree()), /每次\s+0.1\s+USD/)
  assert.match(text(view.tree()), /每秒\s+0.2\s+CNY/)
})

test('详情响应只认当前内部身份和修订，不把SDK身份用作监测身份', async t => {
  const value = snapshot()
  value.monitoring.run_id = 'internal-run'
  value.monitoring.active_run_id = value.course.active_run_id = 'sdk-run'
  const pending = deferred()
  const { view, state } = monitorComponent(value, { monitoringDetails: async () => pending.promise })
  t.after(view.unmount)
  view.render(); await view.flush()
  button(view, '刷新详情').props.onClick()
  state.monitoring = { ...value, monitoring: { ...value.monitoring, revision: 4 } }
  pending.resolve({ ...value.monitoring, details: { request: '旧详情应隔离' } })
  await view.flush()
  assert.doesNotMatch(text(view.tree()), /旧详情应隔离/)
})
test('持续输出仅展示进展；展开前不读取正文详情', async t => {
  let reads = 0
  const decisions = []
  const value = snapshot()
  value.monitoring.event = {
    id: 'long',
    revision: 1,
    severity: 'info',
    state: 'open',
    reason: 'long_output',
  }
  const { state, view } = monitorComponent(value, {
    monitoringDetails: async () => {
      reads++
      return { ...value.monitoring, details: { request: '合成脱敏输入' } }
    },
  })
  state.decideMonitoring = async action => {
    decisions.push(action)
    return true
  }
  t.after(view.unmount)
  view.render()
  await view.flush()
  assert.equal(reads, 0)
  assert.match(text(view.tree()), /已运行\s+600\s+秒/)
  assert.equal(nodes(view.tree()).find(row => row.type === 'Dialog' && !row.props.onOpenChange).props.open, false)
  assert.match(text(view.tree()), /模型仍在持续输出/)
  assert.ok(button(view, '继续观察'))
  assert.ok(button(view, '当前请求收尾后暂停'))
  button(view, '继续观察').props.onClick()
  await view.flush()
  button(view, '当前请求收尾后暂停').props.onClick()
  await view.flush()
  assert.deepEqual(decisions, ['continue_observe', 'pause_after_current'])
  assert.equal(nodes(view.tree()).find(row => row.type === 'Dialog' && !row.props.onOpenChange).props.open, false)
  button(view, '刷新详情').props.onClick()
  await view.flush()
  assert.equal(reads, 1)
  assert.match(text(view.tree()), /合成脱敏输入/)
  view.unmount()
})
test('异常弹窗提供三个明确动作；预算确认显示自然停点', () => {
  const value = snapshot()
  value.monitoring.event = {
    id: 'repeat',
    revision: 2,
    severity: 'warning',
    state: 'open',
    reason: '重复请求',
  }
  const first = monitorComponent(value)
  first.view.render()
  assert.equal(nodes(first.view.tree()).find(row => row.type === 'Dialog' && !row.props.onOpenChange).props.open, true)
  for (const name of ['继续观察', '当前请求收尾后暂停', '立即中断'])
    assert.ok(button(first.view, name))
  const budget = snapshot()
  budget.budget.money.waiting = true
  budget.budget.money.event_id = 'budget-event'
  const second = monitorComponent(budget)
  second.view.render()
  assert.ok(button(second.view, '继续到下一自然停点'))
  assert.match(text(second.view.tree()), /本人作答、框架确认或阶段完成/)
})
test('目标纠错显示同错次数与活跃时间，已收尾时只提供观察或暂停后续', async t => {
  const value = snapshot()
  value.monitoring.status = 'finished'
  value.monitoring.interrupt_state = 'finished'
  value.monitoring.correction = {
    target: 'target', operation: 'teach', active: false, error_count: 3, elapsed_seconds: 601,
  }
  value.monitoring.event = {
    id: 'correction', revision: 1, severity: 'warning', state: 'open', reason: 'correction_repeated',
  }
  let reads = 0
  const { view } = monitorComponent(value, {
    monitoringDetails: async () => {
      reads++
      return { ...value.monitoring, details: { correction_error: '合成字段错误：recogn' } }
    },
  })
  t.after(view.unmount)
  view.render()
  await view.flush()
  assert.match(text(view.tree()), /同错\s+3\s+次/)
  assert.match(text(view.tree()), /活跃\s+601\s+秒/)
  assert.match(text(view.tree()), /同一错误已多次出现/)
  assert.ok(button(view, '继续观察'))
  assert.ok(button(view, '暂停后续'))
  assert.equal(nodes(view.tree()).some(row => row.type === 'button' && text(row).trim() === '立即中断'), false)
  assert.equal(reads, 0)
  button(view, '刷新详情').props.onClick()
  await view.flush()
  assert.equal(reads, 1)
  assert.match(text(view.tree()), /纠错依据/)
  assert.match(text(view.tree()), /合成字段错误：recogn/)
})
test('本人选择参考仅改变本地状态，监测决策新修订不重复弹窗', async t => {
  const value = snapshot()
  value.monitoring.status = 'incomplete'
  value.monitoring.event = {
    id: 'e',
    revision: 1,
    kind: 'interrupted',
    severity: 'warning',
    state: 'open',
    reason: 'interrupted',
    evidence: { snapshot_ref: 'frozen' },
  }
  const calls = []
  const { state, view } = monitorComponent(value, {
    monitoringDetails: async () => ({
      ...value.monitoring,
      details: {
        request: '合成请求',
        partial: { content: '合成片段', reasoning: '合成思考', arguments: '{}' },
      },
    }),
  })
  state.decideMonitoring = async (...args) => {
    calls.push(args)
    state.monitoring = {
      ...value,
      monitoring: { ...value.monitoring, event: { ...value.monitoring.event, revision: 2 } },
    }
    return true
  }
  t.after(view.unmount)
  view.render()
  await view.flush()
  assert.match(text(view.tree()), /本次请求未完成，可查看已保留片段/)
  assert.equal(calls.length, 0)
  button(view, '刷新详情').props.onClick()
  await view.flush()
  assert.equal(calls.length, 0)
  const choice = nodes(view.tree()).find(
    row => row.type === 'input' && row.props.type === 'checkbox'
  )
  choice.props.onChange({ target: { checked: true } })
  view.render()
  assert.equal(state.partialReference.snapshot_ref, 'frozen')
  assert.equal(calls.length, 0)
  button(view, '继续观察').props.onClick()
  await view.flush()
  assert.deepEqual(calls, [['continue_observe']])
  assert.equal(nodes(view.tree()).find(row => row.type === 'Dialog' && !row.props.onOpenChange).props.open, false)
  assert.equal(
    nodes(view.tree()).find(row => row.type === 'input' && row.props.type === 'checkbox').props
      .checked,
    true
  )
  state.monitoring = { ...value, monitoring: { ...value.monitoring, attempt_id: 'new-attempt' } }
  view.render()
  assert.doesNotMatch(text(view.tree()), /合成片段/)
  assert.equal(
    nodes(view.tree()).some(row => row.type === 'input' && row.props.type === 'checkbox'),
    false
  )
})
test('已暂停状态优先于保留的暂停请求标志', () => {
  const value = snapshot()
  value.monitoring.status = 'paused'
  value.monitoring.pause_requested = true
  const { view } = monitorComponent(value)
  view.render()
  const status = nodes(view.tree()).find(row => row.type === 'p' && row.props.role === 'status')
  assert.equal(text(status), '已暂停')
})
test('关闭金额预算提交null金额，保留能力、监测和显式价目资料', async t => {
  const calls = []
  const policy = {
    version: 2,
    enabled: true,
    web: false,
    transcript: false,
    memory: true,
    download: false,
    audio: false,
    search_provider_id: null,
    transcriber: null,
    configuration_revision: 'policy',
    rates: [],
    monitoring: { repeat_limit: 3, stall_seconds: 120, long_seconds: 600, recheck_seconds: 300 },
    money_budget: { enabled: true, amount: '12.34', currency: 'CNY', warning_ratio: 0.8 },
  }
  const state = {
    settings: { learning_tools: policy },
    configure: async (kind, value) => {
      calls.push(value)
      return true
    },
  }
  const view = component('pages/SettingPage/LearningCoach.tsx', {
    './LearningModelRoutes': () => null,
    './LearningMemory.tsx': () => null,
    '@/store/learningAgentStore': { useLearningAgentStore: { getState: () => state } },
    '@/services/learningAgent': {
      learningAgent: { settings: async () => state.settings, transcriber: async () => null },
    },
  })
  t.after(view.unmount)
  view.render()
  await view.flush()
  const label = nodes(view.tree()).find(
    row => row.type === 'label' && text(row).includes('启用本课金额预算')
  )
  nodes(label)
    .find(row => row.type === 'input')
    .props.onChange({ target: { checked: false } })
  view.render()
  button(view, '保存补课设置').props.onClick()
  await view.flush()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].money_budget.enabled, false)
  assert.equal(calls[0].money_budget.amount, null)
  assert.equal(calls[0].limits, undefined)
  assert.deepEqual(calls[0].monitoring, policy.monitoring)
})


test('其他页面仅在运行或待处理时显示紧凑入口，展开不新增轮询', async t => {
  const value = snapshot()
  value.monitoring.status = 'finished'; value.monitoring.waiting = false
  const { view, state } = monitorComponent(value, {}, '/notes')
  let polls = 0
  state.pollMonitoring = async () => { polls++ }
  t.after(view.unmount)
  view.render(); await view.flush()
  assert.equal(nodes(view.tree()).some(row => row.props.className === 'la-monitor-global'), false)
  value.monitoring.status = 'streaming'
  view.render()
  assert.equal(nodes(view.tree()).some(row => row.props.className === 'la-monitor-global'), true)
  state.setMonitorPanelOpen(true); view.render(); await view.flush()
  assert.equal(nodes(view.tree()).find(row => row.type === 'Dialog' && row.props.onOpenChange).props.open, true)
  assert.equal(polls, 1)
  assert.equal(nodes(view.tree()).find(row => row.type === 'Dialog' && !row.props.onOpenChange).props.open, false)
})

for (const kind of ['费用预警', '运行提醒']) test(`请求已收尾后的${kind}仍在跨页紧凑入口可见`, async t => {
  const value = snapshot()
  value.monitoring.status = 'finished'; value.monitoring.waiting = false
  if (kind === '费用预警') {
    value.budget.money.warning = true; value.budget.money.waiting = false
  } else value.monitoring.event = { id: 'synthetic-info', revision: 1, severity: 'info', state: 'open', reason: 'long_output' }
  const { view, state } = monitorComponent(value, {}, '/notes')
  t.after(view.unmount)
  view.render(); await view.flush()
  assert.equal(nodes(view.tree()).some(row => row.props.className === 'la-monitor-global'), true)
  const store = Object.assign(() => state, { getState: () => state })
  const entry = component('pages/LearningAgentPage/CourseMonitor.tsx', {
    '@/store/learningAgentStore': { useLearningAgentStore: store },
    '@/components/ui/dialog': {}, '@/services/learningAgent': { learningAgent: {} },
  }, 'CourseMonitorEntry')
  entry.render()
  assert.match(text(entry.tree()), new RegExp(kind))
  entry.tree().props.onClick(); assert.equal(state.monitorPanelOpen, true)
  assert.equal(nodes(view.tree()).find(row => row.type === 'Dialog' && !row.props.onOpenChange).props.open, false)
})
