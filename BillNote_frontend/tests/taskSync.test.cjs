const test = require('node:test')
const assert = require('node:assert/strict')
const load = require('./helpers/loadTypescript.cjs')()
const { shouldPollTask } = load('pages/HomePage/utils/taskSync.ts')
const { sameTaskPatch } = load('store/taskStore/equality.ts')

test('稳定暂停中断不轮询，运行阶段暂停中及活动补图继续观察', () => {
  assert.equal(shouldPollTask({ status: 'PAUSED' }), false)
  assert.equal(shouldPollTask({ status: 'INTERRUPTED' }), false)
  assert.equal(shouldPollTask({ status: 'PAUSING' }), true)
  assert.equal(shouldPollTask({ status: 'PENDING' }), true)
  assert.equal(shouldPollTask({ status: 'SUCCESS', repair: { state: 'running' } }), true)
  assert.equal(shouldPollTask({ status: 'SUCCESS', repair: { state: 'queued' }, queue: { control_state: 'paused' } }), false)
  assert.equal(shouldPollTask({ status: 'SUCCESS', repair: { state: 'queued' }, queue: { control_state: 'pausing' } }), true)
  assert.equal(shouldPollTask({ status: 'SUCCESS' }), false)
})

test('状态对象重建但字段不变不更新，真正变化与结果换代仍接收', () => {
  const task = { status: 'PAUSED', generation: 1, queue: { paused: true, pause_reasons: [{ message: '手动' }] }, markdown: [{ generation: 1, resultRevision: 2, content: '正文' }], resultRevision: 2 }
  assert.equal(sameTaskPatch(task, { status: 'PAUSED', queue: { paused: true, pause_reasons: [{ message: '手动' }] } }), true)
  assert.equal(sameTaskPatch(task, { queue: { paused: false } }), false)
  assert.equal(sameTaskPatch(task, { generation: 1, markdown: '正文', resultRevision: 2 }), true)
  assert.equal(sameTaskPatch(task, { markdown: '正文补图', generation: 1, resultRevision: 3 }), false)
})
