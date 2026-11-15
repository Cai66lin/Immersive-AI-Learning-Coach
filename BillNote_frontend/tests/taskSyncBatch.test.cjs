const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')()
const { createTaskSyncBatch } = load('services/taskSyncBatch.ts')

function clock() {
  let now = 0
  let serial = 0
  const timers = new Map()
  return {
    schedule(fn, delay) { const id = ++serial; timers.set(id, { at: now + delay, fn }); return id },
    cancel(id) { timers.delete(id) },
    advance(ms) {
      now += ms
      for (const [id, item] of [...timers]) if (item.at <= now) { timers.delete(id); item.fn() }
    },
    size: () => timers.size,
  }
}

test('默认20项立即提交，首项计时不因后续输入延长，末批显式排空', () => {
  const time = clock()
  const commits = []
  const batch = createTaskSyncBatch(rows => commits.push([...rows]), time)
  for (let i = 0; i < 19; i++) assert.equal(batch.add(i), false)
  assert.equal(commits.length, 0)
  assert.equal(batch.add(19), true)
  assert.equal(commits.length, 1)
  assert.equal(commits[0].length, 20)
  assert.equal(time.size(), 0)
  batch.add(20)
  time.advance(499)
  batch.add(21)
  assert.equal(commits.length, 1)
  time.advance(1)
  assert.deepEqual(commits[1], [20, 21])
  batch.add(22)
  batch.dispose()
  assert.deepEqual(commits[2], [22])
  assert.equal(time.size(), 0)
  assert.throws(() => batch.add(23), /失效/)
})

test('180个同步结果保持完整顺序，只需9次状态提交，缓冲不超过20', () => {
  const time = clock()
  const results = []
  let commits = 0
  const batch = createTaskSyncBatch(rows => { commits++; results.push(...rows) }, time)
  for (let i = 0; i < 180; i++) { batch.add(i); assert.ok(batch.size() < 20) }
  batch.dispose()
  assert.equal(commits, 9)
  assert.deepEqual(results, Array.from({ length: 180 }, (_, i) => i))
})

test('空批次与已失效批次不产生通知，旧计时器不影响新一轮', () => {
  const time = clock()
  const results = []
  const first = createTaskSyncBatch(rows => results.push(...rows), time)
  assert.equal(first.flush(), false)
  first.add('旧轮已接收')
  first.dispose()
  const next = createTaskSyncBatch(rows => results.push(...rows), time)
  next.add('新轮')
  time.advance(500)
  assert.deepEqual(results, ['旧轮已接收', '新轮'])
  next.dispose()
})

test('异步调度提交失败被记录，不误报排空或继续积攒，无未处理异常', () => {
  const time = clock()
  let errors = 0
  const batch = createTaskSyncBatch(() => { throw new Error('合成提交故障') }, {
    ...time, onError: () => { errors++ },
  })
  batch.add('已接收')
  time.advance(500)
  assert.equal(errors, 1)
  assert.equal(batch.size(), 1)
  assert.throws(() => batch.add('后续'), /合成提交故障/)
  assert.throws(() => batch.flush(), /合成提交故障/)
  assert.throws(() => batch.dispose(), /合成提交故障/)
  assert.equal(time.size(), 0)
})
