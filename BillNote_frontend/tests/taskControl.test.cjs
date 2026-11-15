const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')()
const { canControlTask, statusAfterControl, operationCounts, lockTaskActions, isTaskActionLocked } = load('pages/HomePage/utils/taskControl.ts')
const { createTaskWriteQueue } = load('store/taskStore/persistence.ts')

test('原有终态不能误暂停，补图与中断按权威资格控制', () => {
  assert.equal(canControlTask({ status: 'SUCCESS' }, 'pause'), false)
  assert.equal(canControlTask({ status: 'FAILED' }, 'resume'), false)
  assert.equal(canControlTask({ status: 'SUCCESS', queue: { can_pause: true } }, 'pause'), true)
  assert.equal(canControlTask({ status: 'INTERRUPTED' }, 'resume'), true)
  assert.equal(canControlTask({ status: 'PAUSED', queue: { task_paused: false, manual_paused: true, can_resume: false } }, 'resume'), false)
  assert.equal(canControlTask({ status: 'CANCELLED', queue: { can_resume: true } }, 'resume'), false)
})

test('正文未读回仍继续轮询，补图控制不倒退已完成正文', () => {
  assert.equal(statusAfterControl({ status: 'PENDING' }, { state: 'succeeded' }), 'RUNNING')
  assert.equal(statusAfterControl({ status: 'SUCCESS' }, { state: 'succeeded', control_state: 'paused', active_kind: 'repair' }), 'SUCCESS')
  assert.equal(statusAfterControl({ status: 'TRANSCRIBING' }, { state: 'running', control_state: 'pausing' }), 'PAUSING')
  assert.equal(statusAfterControl({ status: 'PAUSED' }, { state: 'queued' }), 'PENDING')
  assert.equal(statusAfterControl({ status: 'PAUSING' }, { cancelled: true }), 'CANCELLED')
})

test('反馈分别统计成功、失败、跳过，不提前全成功', () => {
  assert.deepEqual(operationCounts([{ status: 'success' }, { status: 'failed' }, { status: 'skipped' }]), { success: 1, failed: 1, skipped: 1 })
})

test('同篇控制不可重入，解除锁后可再操作', () => {
  const release = lockTaskActions(['a', 'b', 'a'])
  assert.equal(isTaskActionLocked('a'), true)
  assert.equal(lockTaskActions(['b', 'c']), null)
  assert.equal(isTaskActionLocked('c'), false)
  release()
  release()
  assert.equal(isTaskActionLocked('a'), false)
})

test('异步保存严格有序，失败后可继续但失败不会伪装成功', async () => {
  const queue = createTaskWriteQueue()
  const calls = []
  let finish
  const first = queue.enqueue(() => new Promise(resolve => { calls.push('旧'); finish = resolve }))
  const second = queue.enqueue(async () => { calls.push('新') })
  await Promise.resolve()
  assert.deepEqual(calls, ['旧'])
  finish()
  await Promise.all([first, second])
  assert.deepEqual(calls, ['旧', '新'])
  const failed = queue.enqueue(async () => { throw new Error('模拟写入失败') })
  await assert.rejects(failed)
  await assert.rejects(queue.flush())
  await queue.enqueue(async () => { calls.push('恢复') })
  await queue.flush()
  assert.equal(calls.at(-1), '恢复')
})
