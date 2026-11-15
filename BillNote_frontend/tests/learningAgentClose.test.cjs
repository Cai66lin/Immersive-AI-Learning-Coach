const test = require('node:test')
const assert = require('node:assert/strict')
const { fixture, deferred } = require('./helpers/learningAgentClose.cjs')

test('暂停已保存且没有新运行时首次关闭直接收尾，无需手动重试', async () => {
  const f = fixture({ status: 'waiting', pauseNoRun: true })
  try {
    await f.mount()
    await f.close(71)
    assert.deepEqual(f.finished, [71])
    assert.equal(f.calls.filter(value => value === 'action:pause').length, 1)
    assert.equal(f.learning.useLearningAgentStore.getState().course.status, 'paused')
    assert.equal(f.learning.useLearningAgentStore.getState().busy, false)
  } finally { f.cleanup() }
})

test('无新运行的暂停等待实际收尾，随后沿原关闭继续', async () => {
  const options = { status: 'waiting', pauseNoRun: true, pauseBusy: true }, f = fixture(options)
  try {
    await f.mount(); await f.close(72)
    assert.deepEqual(f.finished, [])
    options.pauseBusy = false
    await new Promise(resolve => setTimeout(resolve, 280)); await f.view.flush()
    assert.deepEqual(f.finished, [72])
    assert.equal(f.calls.filter(value => value === 'action:pause').length, 1)
  } finally { options.pauseBusy = false; f.cleanup() }
})

test('无新运行的暂停仍在收尾时取消退出，迟到状态不会再关闭窗口', async () => {
  const options = { status: 'waiting', pauseNoRun: true, pauseBusy: true }, f = fixture(options)
  try {
    await f.mount(); await f.close(73)
    f.cancel(73); options.pauseBusy = false
    await new Promise(resolve => setTimeout(resolve, 280)); await f.view.flush()
    assert.deepEqual(f.finished, [])
    assert.equal(f.calls.filter(value => value === 'action:pause').length, 1)
  } finally { options.pauseBusy = false; f.cleanup() }
})

test('记忆提交前的编辑草稿阻止关闭，取消编辑后才可退出', async () => {
  const f = fixture({ status: 'paused' })
  try {
    await f.mount()
    f.learning.useLearningAgentStore.getState().editMemoryDraft({ id: 'm', body: '尚未提交的更正', dirty: true })
    await f.close(51)
    assert.deepEqual(f.finished, [])
    assert.equal(f.learning.useLearningAgentStore.getState().memoryDraft.body, '尚未提交的更正')
    assert.equal(f.calls.some(value => value.startsWith('memory:')), false)
    f.cancel(51); f.learning.useLearningAgentStore.getState().editMemoryDraft(null)
    await f.close(52)
    assert.deepEqual(f.finished, [52])
  } finally { f.cleanup() }
})

test('记忆更正写入失败后即使清除展示错误仍阻止退出，原操作重试成功后可关闭', async () => {
  const options = { status: 'paused', memoryFailure: true }, f = fixture(options)
  try {
    await f.mount()
    const value = { operation_id: 'memory-one', memory_id: 'm', expected_revision: 'r1', body: '合成更正' }
    assert.equal(await f.learning.useLearningAgentStore.getState().changeMemory(value), null)
    f.learning.useLearningAgentStore.setState({ error: '', errorReadOnly: true })
    await f.close(41)
    assert.deepEqual(f.finished, [])
    assert.deepEqual(f.learning.useLearningAgentStore.getState().pendingMemoryWrite, value)
    f.cancel(41)
    assert.equal(await f.learning.useLearningAgentStore.getState().changeMemory({ ...value, operation_id: 'other' }), null)
    options.memoryFailure = false
    await f.learning.useLearningAgentStore.getState().changeMemory(value)
    assert.equal(f.learning.useLearningAgentStore.getState().pendingMemoryWrite, null)
    await f.close(42)
    assert.deepEqual(f.finished, [42])
    assert.deepEqual(f.calls.filter(x => x.startsWith('memory:')), ['memory:memory-one', 'memory:memory-one'])
  } finally { f.cleanup() }
})

test('退出等待已受理的同一次记忆写入，保存成功才封闭后端', async () => {
  const memoryGate = deferred(), f = fixture({ status: 'paused', memoryGate })
  try {
    await f.mount()
    const command = f.learning.useLearningAgentStore.getState().changeMemory({ operation_id: 'memory-gated', memory_id: 'm', delete: true })
    await f.close(43)
    assert.equal(f.calls.includes('desktop_prepare_close'), false)
    memoryGate.resolve(); await command; await f.view.flush()
    assert.deepEqual(f.finished, [43])
  } finally { memoryGate.resolve(); f.cleanup() }
})

test('追踪配置保存受理中必须等同一次写入完成后才能退出，失败保留窗口', async () => {
  for (const configFailure of [false, true]) {
    const configGate = deferred(), f = fixture({ status: 'paused', configGate, configFailure })
    try {
      await f.mount()
      const saving = f.learning.useLearningAgentStore.getState().configure('observation', { enabled: false })
      await f.close(27); assert.deepEqual(f.finished, [])
      configGate.resolve(); await saving; await f.view.flush()
      assert.deepEqual(f.finished, configFailure ? [] : [27])
      assert.equal(f.calls.filter(value => value === 'configure').length, 1)
    } finally { configGate.resolve(); f.cleanup() }
  }
})

test('配置不可调用的只读课程仍可暂停保存，原不确定收据不变', async () => {
  const f = fixture()
  try {
    f.learning.useLearningAgentStore.setState({ course: { ...f.learning.useLearningAgentStore.getState().course, readonly: true, readonly_reason: 'capability_required' } })
    await f.mount(); await f.close(25)
    assert.deepEqual(f.finished, [25]); assert.equal(f.calls.filter(value => value === 'action:pause').length, 1)
    assert.equal(f.receipt.status, 'uncertain')
  } finally { f.cleanup() }
})

test('纯读取配置错误不阻塞已暂停课程退出，真写错误仍阻止', async () => {
  for (const readOnly of [true, false]) {
    const f = fixture({ status: 'paused' })
    try {
      f.learning.useLearningAgentStore.setState({ error: '合成读取或写入失败', errorReadOnly: readOnly })
      await f.mount(); await f.close(26)
      assert.deepEqual(f.finished, readOnly ? [26] : [])
    } finally { f.cleanup() }
  }
})

test('不确定停点先完成真实Store暂停，再封闭后端，收据不变且不确认费用', async () => {
  const f = fixture()
  try {
    await f.mount(); await f.close(1)
    assert.deepEqual(f.finished, [1])
    assert.ok(f.calls.indexOf('action:pause') < f.calls.indexOf('desktop_prepare_close'))
    assert.equal(f.learning.useLearningAgentStore.getState().course.status, 'paused')
    assert.equal(f.learning.useLearningAgentStore.getState().course.failure, 'request_uncertain')
    assert.deepEqual(f.receipt, { status: 'uncertain', input: '合成已保存输入' })
    assert.equal(f.calls.some(value => value === 'action:confirm_retry' || value === 'action:continue'), false)
  } finally { f.cleanup() }
})

test('已暂停及已完成课程不新开暂停运行，仍核对必要保存', async () => {
  for (const status of ['paused', 'complete']) {
    const f = fixture({ status })
    try { await f.mount(); await f.close(2); assert.deepEqual(f.finished, [2]); assert.equal(f.calls.includes('action:pause'), false) }
    finally { f.cleanup() }
  }
})

test('草稿在途时不提前封门，确认保存后才暂停与关闭', async () => {
  const draftGate = deferred(), f = fixture({ draftGate })
  try {
    await f.mount(); f.learning.useLearningAgentStore.getState().edit({ text: '合成未保存回答' })
    await f.close(3); assert.deepEqual(f.finished, []); assert.equal(f.calls.includes('desktop_prepare_close'), false)
    draftGate.resolve(); await f.view.flush(); assert.deepEqual(f.finished, [3])
    assert.ok(f.calls.indexOf('draft-save') < f.calls.indexOf('action:pause'))
  } finally { draftGate.resolve(); f.cleanup() }
})

test('草稿真写失败保留输入且不暂停或确认退出', async () => {
  const f = fixture({ draftFailure: true })
  try {
    await f.mount(); f.learning.useLearningAgentStore.getState().edit({ text: '合成失败输入' }); await f.close(4)
    assert.deepEqual(f.finished, []); assert.equal(f.calls.includes('action:pause'), false)
    assert.equal(f.learning.useLearningAgentStore.getState().draftState, 'failed')
    assert.equal(f.learning.useLearningAgentStore.getState().answer.text, '合成失败输入')
  } finally { f.cleanup() }
})

test('暂停拒绝不能冒充已保存或自动重发', async () => {
  const f = fixture({ pauseFailure: true })
  try { await f.mount(); await f.close(5); assert.deepEqual(f.finished, []); assert.equal(f.calls.filter(value => value === 'action:pause').length, 1) }
  finally { f.cleanup() }
})

test('已有动作受理中先等待收敛，再以最新修订暂停，不丢掉暂停要求', async () => {
  const commandGate = deferred(), f = fixture({ commandGate, status: 'waiting' })
  try {
    await f.mount(); const command = f.learning.useLearningAgentStore.getState().action('answer')
    await f.view.flush(); await f.close(6)
    assert.deepEqual(f.finished, []); assert.equal(f.calls.includes('desktop_prepare_close'), false)
    commandGate.resolve(); await command; await f.view.flush()
    assert.deepEqual(f.finished, [6]); assert.equal(f.calls.filter(value => value === 'action:answer').length, 1)
    assert.equal(f.calls.filter(value => value === 'action:pause').length, 1)
  } finally { commandGate.resolve(); f.cleanup() }
})

test('等待动作时取消退出，迟到响应不能再派暂停或封门', async () => {
  const commandGate = deferred(), f = fixture({ commandGate, status: 'waiting' })
  try {
    await f.mount(); const command = f.learning.useLearningAgentStore.getState().action('answer')
    await f.view.flush(); await f.close(7); f.cancel(7); commandGate.resolve(); await command; await f.view.flush()
    assert.deepEqual(f.finished, []); assert.equal(f.calls.includes('desktop_prepare_close'), false)
    assert.equal(f.calls.includes('action:pause'), false)
  } finally { commandGate.resolve(); f.cleanup() }
})

test('已有运行等待暂停收尾时冻结新动作，不能创建课程或确认重试', async () => {
  const runGate = deferred(), f = fixture({ runGate, status: 'waiting' })
  try {
    await f.mount(); await f.learning.useLearningAgentStore.getState().action('answer'); await f.close(12)
    assert.deepEqual(f.finished, [])
    await f.learning.useLearningAgentStore.getState().action('confirm_retry', { confirm_possible_charge: true })
    await f.learning.useLearningAgentStore.getState().createCourse(['synthetic-source'], true)
    assert.equal(f.calls.includes('action:confirm_retry'), false); assert.equal(f.calls.includes('create'), false)
    assert.equal(f.calls.filter(value => value === 'action:pause').length, 1)
    assert.equal(f.calls.includes('desktop_prepare_close'), false)
    runGate.resolve(); await f.view.flush(); assert.deepEqual(f.finished, [12])
  } finally { runGate.resolve(); f.cleanup() }
})

test('创建受理在途时先等同一次创建完成，再暂停该新课程', async () => {
  const commandGate = deferred(), f = fixture({ commandGate, status: 'paused' })
  try {
    await f.mount(); const creating = f.learning.useLearningAgentStore.getState().createCourse(['synthetic-source'], true)
    await f.view.flush(); await f.close(13)
    assert.deepEqual(f.finished, []); assert.equal(f.calls.includes('desktop_prepare_close'), false)
    commandGate.resolve(); await creating; await f.view.flush()
    assert.deepEqual(f.finished, [13]); assert.equal(f.calls.filter(value => value === 'create').length, 1)
    assert.equal(f.calls.filter(value => value === 'action:pause').length, 1)
  } finally { commandGate.resolve(); f.cleanup() }
})

test('旧退出与新轮次交错时只允许新轮次完成', async () => {
  const draftGate = deferred(), f = fixture({ draftGate })
  try {
    await f.mount(); f.learning.useLearningAgentStore.getState().edit({ text: '合成回答' })
    await f.close(8); f.cancel(8); await f.close(9); draftGate.resolve(); await f.view.flush()
    assert.deepEqual(f.finished, [9]); assert.equal(f.calls.filter(value => value === 'action:pause').length, 1)
  } finally { draftGate.resolve(); f.cleanup() }
})

test('原9.5秒超时保留窗口，迟到动作不再触发后续封门', async () => {
  const original = global.setTimeout, clear = global.clearTimeout, timers = new Map()
  global.setTimeout = (callback, delay, ...args) => { if (delay !== 9500) return original(callback, delay, ...args); const key = {}; timers.set(key, callback); return key }
  global.clearTimeout = key => { if (!timers.delete(key)) clear(key) }
  const commandGate = deferred(), f = fixture({ commandGate, status: 'waiting' })
  try {
    await f.mount(); const command = f.learning.useLearningAgentStore.getState().action('answer')
    await f.view.flush(); await f.close(10); for (const callback of [...timers.values()]) callback(); await f.view.flush()
    assert.match(f.text(f.view.tree()), /超时/); assert.deepEqual(f.finished, [])
    commandGate.resolve(); await command; await f.view.flush()
    assert.equal(f.calls.includes('desktop_prepare_close'), false); assert.equal(f.calls.includes('action:pause'), false)
  } finally { commandGate.resolve(); f.cleanup(); global.setTimeout = original; global.clearTimeout = clear }
})

test('非项目关闭保持任务保存，退场学习入口不参与', async () => {
  const f = fixture({ legacy: true })
  try { await f.mount(); await f.close(11); assert.deepEqual(f.finished, [11]); assert.equal(f.calls.includes('action:pause'), false)
    assert.ok(f.calls.includes('desktop_prepare_close')); assert.equal(f.calls.includes('legacy-learning'), false) }
  finally { f.cleanup() }
})
