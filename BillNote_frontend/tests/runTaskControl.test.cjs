const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')()
const { prepareActionTargets, performTaskControl, failedActionTargets } = load('pages/HomePage/utils/runTaskControl.ts')
const target = (id, generation = 1) => ({ task_id: id, generation, name: `完整名称${id}` })

test('已知代次变化拒绝，明确刷新后保留变化提示供再次确认', async () => {
  const read = async () => [{ task_id: 'a', generation: 2, queue: { state: 'running' } }]
  const refused = await prepareActionTargets([target('a')], read)
  assert.match(refused[0].issue, /代次已变化/)
  const refreshed = await prepareActionTargets([target('a')], read, undefined, true)
  assert.equal(refreshed[0].generation, 2)
  assert.equal(refreshed[0].changedFrom, 1)
})

test('旧前端版本未知时核对0代次；缺失回复不能默认为成功', async () => {
  const rows = await prepareActionTargets([{ ...target('legacy'), generation: undefined }, target('missing')], async () => [{ task_id: 'legacy', generation: 0, queue: null }])
  assert.equal(rows[0].generation, 0)
  assert.match(rows[1].issue, /任务状态待确认/)
})

test('失败批次不阻止其他批次，等待全部结束并准确汇总', async () => {
  const targets = Array.from({ length: 40 }, (_, i) => target(String(i)))
  const calls = []
  const results = await performTaskControl('pause', targets, async (action, batch) => {
    calls.push(batch.length)
    if (calls.length === 1) throw new Error('模拟网络失败')
    return batch.map(row => ({ ...row, status: 'success', message: '', queue: { task_paused: true } }))
  })
  assert.deepEqual(calls, [32, 8])
  assert.equal(results.filter(row => row.status === 'failed').length, 32)
  assert.equal(results.filter(row => row.status === 'success').length, 8)
  assert.equal(failedActionTargets(targets, results).length, 32)
})

test('取消缺少权威确认或返回了其他代次时绝不本地移除', async () => {
  const results = await performTaskControl('cancel', [target('a'), target('b')], async () => [
    { task_id: 'a', generation: 1, status: 'success', message: '', queue: { cancelled: false } },
    { task_id: 'b', generation: 2, status: 'success', message: '', queue: { cancelled: true } },
  ])
  assert.equal(results.every(row => row.status === 'failed'), true)
})

test('预检失败项不执行，确认集合不会扩大到意外返回的记录', async () => {
  let executed
  const results = await performTaskControl('cancel', [{ ...target('a'), issue: '核对失败' }, target('b')], async (action, batch) => {
    executed = batch.map(row => row.task_id)
    return [{ ...target('b'), status: 'success', message: '', queue: { cancelled: true } },
      { ...target('other'), status: 'success', message: '', queue: { cancelled: true } }]
  })
  assert.deepEqual(executed, ['b'])
  assert.deepEqual(results.map(row => row.task_id), ['a', 'b'])
})
