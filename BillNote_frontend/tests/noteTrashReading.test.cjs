const test = require('node:test')
const assert = require('node:assert/strict')
const { fixture, deferred } = require('./helpers/noteTrashReading.cjs')
const target = [{ task_id: 'a', generation: 0 }]

test('实际阅读卸载与回收协调连接后不向已回收笔记迟到写入，恢复后仍可正常保存', async () => {
  const f = fixture()
  try {
    await f.mount()
    const [result] = await f.logic.recycleTasks(target)
    await f.tick()
    assert.equal(result.status, 'success')
    await assert.doesNotReject(f.reading.flushReadingPositions())
    assert.deepEqual(f.repository.getState().failedWrites, {})
    assert.equal(f.readings.get('a').value.progress, .2)
    const item = (await f.adapter.listRepositoryTrash()).items[0]
    await f.logic.restoreTrash(item, 'g')
    assert.ok(f.repository.getState().notes.a)
    await f.mount()
    await f.reading.flushReadingPositions()
    assert.equal(f.status.getPersistenceStatus().reading.write, 'saved')
    assert.equal(f.calls.filter(call => call[0] === 'POST' && call[1].endsWith('/trash')).length, 1)
  } finally { await f.close() }
})

test('回收前等待真实在途阅读保存完成，再提交一次回收', async () => {
  const f = fixture()
  try {
    await f.mount()
    const gate = deferred(); f.options.writeGate = gate
    const saved = f.reading.readingPositions.save('["a","markdown","ra"]', { schema: 1, progress: .44, atEnd: false })
    await f.tick()
    const removed = f.adapter.recycleRepositoryNote('a', 0)
    await f.tick()
    assert.equal(f.calls.filter(call => call[0] === 'POST').length, 0)
    gate.resolve(); await saved; await removed; await f.tick()
    assert.equal(f.readings.get('a').value.progress, .44)
    await f.reading.flushReadingPositions()
  } finally { await f.close() }
})

test('回收准备前发起的迟到404只失效旧读取，不污染当前保存状态', async () => {
  const f = fixture()
  try {
    await f.mount()
    const gate = f.holdRead(true)
    const reading = f.reading.readingPositions.load('["b","markdown","rb"]')
    await f.tick()
    await f.reading.readingPositions.prepareTrash(['b'])
    f.reading.readingPositions.confirmTrash('b')
    gate.resolve()
    assert.equal(await reading, null)
    await f.reading.flushReadingPositions()
    assert.equal(f.status.getPersistenceStatus().reading.read, 'ready')
    assert.deepEqual(f.repository.getState().failedWrites, {})
  } finally { await f.close() }
})

test('旧成功响应晚于恢复后的新读取时，不能恢复旧版本缓存', async () => {
  const f = fixture()
  try {
    await f.mount()
    const gate = f.holdRead()
    const old = f.reading.readingPositions.load('["b","markdown","rb"]')
    await f.tick()
    await f.reading.readingPositions.prepareTrash(['b'])
    f.reading.readingPositions.confirmTrash('b')
    await f.reading.readingPositions.releaseTrash('b')
    f.readings.get('b').version = 5
    await f.reading.readingPositions.load('["b","markdown","rb"]')
    gate.resolve(); await old
    await f.reading.readingPositions.save('["b","markdown","rb"]', { schema: 1, progress: .55, atEnd: false })
    assert.equal(f.readings.get('b').version, 6)
    assert.equal(f.readings.get('b').value.progress, .55)
  } finally { await f.close() }
})

test('明确拒绝且只读确认仍活动时解除隔离，原阅读可继续保存', async () => {
  const f = fixture({ archiveReject: true })
  try {
    await f.mount()
    const [row] = await f.logic.recycleTasks(target)
    assert.equal(row.status, 'failed')
    assert.equal(f.notes.a.archived, false)
    await f.reading.flushReadingPositions()
    assert.deepEqual(f.repository.getState().failedWrites, {})
    assert.equal(f.calls.filter(call => call[0] === 'POST').length, 1)
  } finally { await f.close() }
})

test('超限保留状态和暂存位置，明确取消后补存，不伪造回收成功', async () => {
  const f = fixture({ archiveState: 'capacity' })
  try {
    await f.mount()
    const [row] = await f.logic.recycleTasks(target)
    assert.equal(row.status, 'failed')
    assert.equal(f.notes.a.archived, false)
    f.viewport.scrollTop = 600; f.viewport.emit('wheel'); f.viewport.emit('scroll')
    await assert.rejects(f.reading.flushReadingPositions(), /回收状态/)
    const item = (await f.adapter.listRepositoryTrash()).items[0]
    await f.logic.resolveTrashCapacity(item, false)
    await f.reading.flushReadingPositions()
    assert.equal(f.items[0].state, 'cancelled')
    assert.equal(f.readings.get('a').value.progress, .4)
    assert.deepEqual(f.repository.getState().failedWrites, {})
  } finally { await f.close() }
})

test('等待项由维护安全收尾时同样先隔离卸载保存，恢复后读回原位置', async () => {
  const f = fixture({ archiveState: 'waiting', settleWaiting: true })
  try {
    await f.mount()
    const [row] = await f.logic.recycleTasks(target)
    assert.equal(row.status, 'failed')
    await f.logic.maintainTrash()
    assert.equal(f.notes.a.archived, true)
    await f.reading.flushReadingPositions()
    const item = (await f.adapter.listRepositoryTrash()).items[0]
    await f.logic.restoreTrash(item, 'g')
    assert.equal((await f.reading.readingPositions.load('["a","markdown","ra"]')).progress, .2)
  } finally { await f.close() }
})

test('已提交但响应丢失只读确认原项，不重发回收请求', async () => {
  const f = fixture({ archiveUnknown: true })
  try {
    await f.mount()
    const [row] = await f.logic.recycleTasks(target)
    assert.equal(row.status, 'success')
    await f.reading.flushReadingPositions()
    assert.equal(f.calls.filter(call => call[0] === 'POST' && call[1].endsWith('/trash')).length, 1)
  } finally { await f.close() }
})

test('结果未知且无法读取时保留隔离与待确认状态，维护读到原项后才收敛', async () => {
  const f = fixture({ archiveUnknown: true, lookupUnavailable: true })
  try {
    await f.mount()
    const [row] = await f.logic.recycleTasks(target)
    assert.equal(row.status, 'failed')
    await f.repository.getState().refresh(); await f.tick()
    await assert.rejects(f.reading.flushReadingPositions(), /回收状态/)
    assert.deepEqual(f.repository.getState().failedWrites, {})
    assert.equal(f.calls.filter(call => call[0] === 'POST' && call[1].endsWith('/trash')).length, 1)
    f.options.lookupUnavailable = false
    await f.logic.maintainTrash()
    await f.reading.flushReadingPositions()
  } finally { await f.close() }
})

test('后台回收已提交但刷新失败时明确待核对，不伪装成未执行', async () => {
  const f = fixture({ refreshUnavailable: true })
  try {
    await f.mount()
    const [row] = await f.logic.recycleTasks(target)
    assert.equal(row.status, 'failed')
    assert.match(row.message, /后台回收已提交/)
    assert.equal(f.notes.a.archived, true)
    f.options.refreshUnavailable = false
    await f.repository.getState().refresh(); await f.tick()
    await f.reading.flushReadingPositions()
  } finally { await f.close() }
})

test('重复进入已回收项只核对已有身份，不重复提交', async () => {
  const f = fixture()
  try {
    await f.mount()
    await f.logic.recycleTasks(target)
    await f.adapter.recycleRepositoryNote('a', 0)
    assert.equal(f.calls.filter(call => call[0] === 'POST' && call[1].endsWith('/trash')).length, 1)
  } finally { await f.close() }
})

test('其他笔记真实写失败仍阻止回收，确认本篇回收不能清掉它', async () => {
  const f = fixture({ failWrite: 'b' })
  try {
    await f.mount()
    await f.reading.readingPositions.load('["b","markdown","rb"]')
    await assert.rejects(f.reading.readingPositions.save('["b","markdown","rb"]', { schema: 1, progress: .5, atEnd: false }))
    await assert.rejects(f.logic.recycleTasks(target))
    f.reading.readingPositions.confirmTrash('a')
    await assert.rejects(f.reading.flushReadingPositions(['a']))
    assert.equal(f.status.getPersistenceStatus().reading.write, 'error')
    assert.ok(Object.keys(f.repository.getState().failedWrites).some(key => key.includes('b')))
    assert.equal(f.calls.filter(call => call[0] === 'POST').length, 0)
  } finally { await f.close() }
})
