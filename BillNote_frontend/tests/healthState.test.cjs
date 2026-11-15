const test = require('node:test')
const assert = require('node:assert/strict')
const load = require('./helpers/loadTypescript.cjs')()
const { mediaFailure } = load('components/BackendHealth/healthState.ts')

test('用户暂停不是故障，和首次环境验证同时存在也不显示用户红字', () => {
  assert.equal(mediaFailure({ status: 'ok' }, { manual_paused: true, paused: true, environment_paused: false }).failed, false)
  const queue = { manual_paused: true, environment_paused: true, reason: { kind: 'global_manual', message: '全局暂停' },
    pause_reasons: [{ kind: 'global_manual', message: '全局暂停' }, { kind: 'checking', message: '首次验证中' }] }
  assert.equal(mediaFailure({ status: 'unknown' }, queue).failed, false)
  queue.pause_reasons[1] = { kind: 'missing', message: '工具缺失' }
  assert.equal(mediaFailure({ status: 'ok' }, queue).message, '工具缺失')
})
