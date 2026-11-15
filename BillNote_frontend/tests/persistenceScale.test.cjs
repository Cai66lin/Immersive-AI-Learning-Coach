const test = require('node:test')
const assert = require('node:assert/strict')
const load = require('./helpers/loadTypescript.cjs')({ 'idb-keyval': { get: async () => null, set: async () => {}, del: async () => {} } })
const { createTaskStorage } = load('store/taskStore/persistence.ts')
const tick = () => new Promise(resolve => setImmediate(resolve))

test('288篇约1160万字符：无变化零保存，慢存储1000次变化只保留最新一份', async () => {
  const state = { tasks: Array.from({ length: 288 }, (_, i) => ({ id: `合成-${i}`, status: 'PAUSED',
    markdown: [{ ver_id: `版本-${i}`, content: `合成笔记${i}\n${'合成'.repeat(20150)}` }],
    audioMeta: { title: `合成标题${i}` }, formData: { video_url: `https://example.test/${i}` } })),
    currentTaskId: null, groups: [{ id: '合成组', kind: 'manual', name: '合成组' }],
    assignments: {}, groupOrder: { 合成组: ['合成-0', '合成-1'] } }
  const originalStringify = JSON.stringify
  const characters = originalStringify({ state, version: 0 }).length
  assert.ok(characters >= 11600000)
  const metrics = { 篇数: 288, 单份字符数: characters, 原队列受控样本: 4,
    原队列序列化次数: 0, 原队列待写峰值: 0, 新队列重复输入序列化次数: 0,
    新队列变化输入: 1000, 新队列序列化次数: 0, 新队列待写峰值: 0 }

  // 对照复用审查时读到的原串行FIFO：先序列化再逐份排队。
  // 只阻塞4份大快照，避免为证明无界机制而耗尽主机内存。
  let releaseBaseline
  const baselineGate = new Promise(resolve => { releaseBaseline = resolve })
  let tail = Promise.resolve()
  let baselineStarted = 0
  for (let i = 0; i < 4; i++) {
    const text = originalStringify({ state: { ...state, currentTaskId: `合成-${i}` }, version: 0 })
    metrics.原队列序列化次数++
    tail = tail.then(async () => { baselineStarted++; await baselineGate; assert.ok(text.length >= characters) })
  }
  await tick()
  metrics.原队列待写峰值 = 4 - baselineStarted
  assert.equal(metrics.原队列待写峰值, 3)
  releaseBaseline()
  await tail
  global.gc?.()

  let blocked = false
  let release
  let latest
  let serializations = 0
  JSON.stringify = (value, ...options) => {
    if (value?.state?.tasks === state.tasks) {
      serializations++
      if (serializations > 6) throw new Error('序列化合并失效，提前停止规模试验，避免内存耗尽')
    }
    return originalStringify(value, ...options)
  }
  try {
  const storage = createTaskStorage({ read: async () => null, remove: async () => {}, write: (_, text) => {
    latest = text
    return blocked ? new Promise(resolve => { release = resolve }) : Promise.resolve()
  } })
  await storage.adapter.getItem('task-storage')
  storage.adapter.setItem('task-storage', { state, version: 0 })
  await storage.flush()
  serializations = 0
  for (let i = 0; i < 1000; i++) storage.adapter.setItem('task-storage', { state: { ...state }, version: 0 })
  await storage.flush()
  metrics.新队列重复输入序列化次数 = serializations
  assert.equal(serializations, 0)
  blocked = true
  storage.adapter.setItem('task-storage', { state: { ...state, currentTaskId: '合成-0' }, version: 0 })
  await tick()
  for (let i = 1; i <= 1000; i++) {
    storage.adapter.setItem('task-storage', { state: { ...state, currentTaskId: `合成-${i % 288}` }, version: 0 })
    metrics.新队列待写峰值 = Math.max(metrics.新队列待写峰值, storage.queue.stats().pending)
  }
  assert.equal(serializations, 1)
  assert.equal(storage.queue.stats().running, 1)
  assert.equal(metrics.新队列待写峰值, 1)
  release()
  await tick()
  release()
  await storage.flush()
  metrics.新队列序列化次数 = serializations
  assert.equal(serializations, 2)
  const saved = JSON.parse(latest)
  assert.equal(saved.state.currentTaskId, `合成-${1000 % 288}`)
  assert.equal(saved.state.tasks.length, 288)
  assert.equal(saved.state.tasks[287].markdown[0].content, state.tasks[287].markdown[0].content)
  assert.deepEqual(saved.state.groupOrder, state.groupOrder)
  console.log('规模对照统计：', JSON.stringify(metrics))
  } finally { JSON.stringify = originalStringify }
})
