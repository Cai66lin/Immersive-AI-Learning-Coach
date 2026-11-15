const test = require('node:test')
const assert = require('node:assert/strict')
const { fixture } = require('./helpers/noteUncertainRestart.cjs')
const { storeFixture, sourceTask, makeLoader } = require('./helpers/noteRegeneration.cjs')

test('打开或取消确认不会生成，模型与视频理解取当前表单', async () => {
  const f = fixture()
  f.render(); await f.flush()
  Object.assign(f.values, { video_understanding: true, video_interval: 6, grid_size: [2, 2] })
  await f.open()
  assert.equal(f.requests.length, 0)
  assert.ok(f.dialog())
  assert.match(f.text(f.dialog()), /可能重复计费/)
  assert.match(f.text(f.dialog()), /model-synthetic/)
  assert.match(f.text(f.dialog()), /6秒，2×2/)
  f.cancel(); f.render()
  assert.equal(f.dialog(), undefined)
  assert.equal(f.requests.length, 0)
})

test('明确确认只向原笔记提交一个操作，旧正文保持且确认不混入表单', async () => {
  let finish
  const f = fixture({ generate: () => new Promise(resolve => { finish = resolve }) })
  await f.open()
  const first = f.confirm()
  const second = f.confirm()
  assert.equal(f.requests.length, 1)
  assert.equal(f.requests[0].task_id, f.task.id)
  assert.equal(f.requests[0].restart_confirmation.run_id, 'uncertain-run')
  assert.equal(f.requests[0].restart_confirmation.confirmed, true)
  assert.ok(f.requests[0].restart_confirmation.operation_id)
  finish({ generation: 2, run_id: 'accepted-new-run', queue: { generation: 2, state: 'queued' } })
  await Promise.all([first, second]); f.render()
  const current = f.store.getState().tasks[0]
  assert.equal(current.generation, 2)
  assert.equal(current.repository.runId, 'accepted-new-run')
  assert.equal(current.repository.uncertain, false)
  assert.equal(current.formData.restart_confirmation, undefined)
  assert.deepEqual(current.markdown, f.task.markdown)
})

test('确认后配置变化使旧确认失效，不隐式提交', async () => {
  const f = fixture()
  await f.open()
  const oldConfirm = f.confirm
  f.values.video_interval = 12
  await oldConfirm()
  f.render(); await f.flush()
  assert.equal(f.requests.length, 0)
  assert.equal(f.dialog(), undefined)
})

test('切换笔记或原运行已变化不会向旧目标提交', async () => {
  for (const mode of ['note', 'run']) {
    const f = fixture()
    await f.open()
    if (mode === 'note') f.store.setState({ currentTaskId: 'another-note', tasks: [sourceTask({ id: 'another-note' })] })
    else f.store.setState({ tasks: [{ ...f.task, repository: { ...f.task.repository, runId: 'newer-run' } }] })
    await f.confirm()
    assert.equal(f.requests.length, 0)
  }
})

test('保存阻挡或真正仍在运行时，不开放恢复提交', async () => {
  for (const options of [{ saveBlocked: true }, { task: { status: 'RUNNING', queue: { state: 'running' } } }]) {
    const f = fixture(options)
    f.render(); await f.flush(); await f.submit(); f.render()
    assert.equal(f.primary().props.disabled, true)
    assert.equal(f.requests.length, 0)
    assert.equal(f.dialog(), undefined)
  }
})

test('受理结果不确定不自动重发，再核对同操作仍使用原操作ID', async () => {
  const f = fixture({ generate: async () => { throw Object.assign(new Error('合成等待失败'), { code: -1 }) } })
  await f.open(); await f.confirm(); f.render(); await f.flush()
  assert.equal(f.requests.length, 1)
  const operation = f.requests[0].restart_confirmation.operation_id
  assert.deepEqual(f.store.getState().tasks[0].markdown, f.task.markdown)
  assert.equal(f.store.getState().tasks[0].repository.uncertain, true)
  await f.confirm()
  assert.equal(f.requests.length, 2)
  assert.equal(f.requests[1].restart_confirmation.operation_id, operation)
})

test('Store本身拒绝没有确认、错运行或非真布尔值的旁路提交', async () => {
  const f = storeFixture({ task: { status: 'PAUSED', repository: { ...sourceTask().repository, runId: 'uncertain-run', uncertain: true } } })
  await f.store.getState().retryTask(f.task.id)
  assert.equal(f.requests.length, 0)
  for (const restart_confirmation of [
    { run_id: 'wrong', operation_id: 'one', confirmed: true },
    { run_id: 'uncertain-run', operation_id: 'one', confirmed: 'true' },
  ]) {
    await assert.rejects(() => f.store.getState().retryTask(f.task.id, { ...f.task.formData, restart_confirmation }))
  }
  assert.equal(f.requests.length, 0)
})

test('冷投影只显示白名单错误类别，历史缺失原因不补造', () => {
  const { projectNote } = makeLoader()('store/noteRepository/projection.ts')
  const note = { id: 'synthetic', head: null, run: { id: 'old', generation: 1, state: 'paused', uncertain: 1,
    request: {}, failure: { category: 'connection', http_status: 500, text: '合成机密不得显示' } } }
  assert.match(projectNote(note).message, /模型连接异常/)
  assert.doesNotMatch(projectNote(note).message, /合成机密/)
  assert.doesNotMatch(projectNote({ ...note, run: { ...note.run, failure: null } }).message, /连接异常/)
  assert.equal(projectNote({ ...note, run: { ...note.run, failure: { category: 'toString' } } }).message, '请求结果待确认，再次提交可能重复计费。')
})
