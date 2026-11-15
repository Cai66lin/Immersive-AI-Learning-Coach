const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')()
const { captureReadingPosition, resolveReadingTop } = load('pages/HomePage/utils/readingPosition.ts')
const { createReadingRepository, readingKey } = load('store/readingPosition/index.ts')

function viewport(entries, top = 0) {
  const view = { scrollTop: top, scrollHeight: 2000, clientHeight: 500, getBoundingClientRect: () => ({ top: 10 }), querySelector: () => ({ querySelectorAll: () => entries }) }
  for (const entry of entries) {
    entry.tagName = 'P'
    entry.textContent ||= entry.id || ''
    entry.getAttribute = name => name === 'data-reading-time' ? entry.time ?? null : null
    entry.getBoundingClientRect = () => ({ top: 10 + entry.top - view.scrollTop, height: entry.height })
  }
  return view
}

test('内容锚点随上方图片增高及段落换行移动，不固守旧像素', () => {
  const entry = { id: '章', top: 400, height: 200 }
  const view = viewport([entry], 450)
  const saved = captureReadingPosition(view)
  entry.top = 700
  entry.height = 400
  assert.equal(resolveReadingTop(view, saved), 800)
})

test('失效锚点按进度回退；首访、非法数字和底部均有安全边界', () => {
  const view = viewport([], 600)
  const saved = captureReadingPosition(view)
  view.scrollHeight = 3500
  assert.equal(resolveReadingTop(view, saved), 1200)
  assert.equal(resolveReadingTop(view, null), 0)
  assert.equal(resolveReadingTop(view, { schema: 1, progress: Infinity, atEnd: false }), 0)
  assert.equal(resolveReadingTop(view, { schema: 1, progress: 0.5, atEnd: true }), 3000)
})

test('原文发生变化仍寻找最近时间点，不跨到正文', () => {
  const view = viewport([{ time: '10', top: 100, height: 100 }, { time: '20', top: 300, height: 100 }], 325)
  const saved = captureReadingPosition(view)
  const changed = viewport([{ time: '9', top: 200, height: 120 }, { time: '21', top: 700, height: 200 }])
  assert.equal(resolveReadingTop(changed, saved), 750)
})

test('按笔记和版本隔离，读取竞争不覆盖新保存，删除后迟到写入不复活', async () => {
  const data = new Map()
  let resolveLoad
  const repository = createReadingRepository({ get: () => new Promise(resolve => { resolveLoad = resolve }), set: async (key, value) => { data.set(key, value) }, keys: async () => [...data.keys()], remove: async owned => { owned.forEach(key => data.delete(key)) } })
  const a1 = readingKey('a', 'markdown', 'v1')
  const a2 = readingKey('a', 'markdown', 'v2')
  const b = readingKey('b', 'transcript')
  assert.notEqual(a1, a2)
  const oldLoad = repository.load(a1)
  const saved = { schema: 1, progress: 0.7, atEnd: false }
  await repository.save(a1, saved)
  resolveLoad({ schema: 1, progress: 0.1, atEnd: false })
  assert.equal((await oldLoad).progress, 0.7)
  await repository.save(a2, saved)
  await repository.save(b, saved)
  const removal = repository.removeTask('a')
  await repository.save(a1, saved)
  await removal
  assert.deepEqual([...data.keys()], [b])
  assert.equal(await repository.load(a1), null)
})

test('重建仓库模拟重启，读取已持久化位置', async () => {
  const data = new Map()
  const storage = { get: async key => data.get(key), set: async (key, value) => data.set(key, value), keys: async () => [...data.keys()], remove: async owned => owned.forEach(key => data.delete(key)) }
  const key = readingKey('a', 'markdown', 'v')
  await createReadingRepository(storage).save(key, { schema: 1, progress: 0.3, atEnd: false })
  assert.equal((await createReadingRepository(storage).load(key)).progress, 0.3)
})

test('未知位置格式不能静默重置并覆盖旧位置', async () => {
  let writes = 0
  const repository = createReadingRepository({ get: async () => ({ schema: 2, progress: 0.8 }), set: async () => { writes++ }, keys: async () => [], remove: async () => {} })
  const key = readingKey('合成', 'markdown')
  await assert.rejects(repository.load(key), /格式异常/)
  await assert.rejects(repository.save(key, { schema: 1, progress: 0, atEnd: false }))
  assert.equal(writes, 0)
})

test('位置写失败仍保留最新位置，重试后真实确认；读失败不落空值', async () => {
  let fail = true
  const data = new Map()
  const repository = createReadingRepository({ get: async key => data.get(key), set: async (key, value) => {
    if (fail) throw new Error('位置写入失败')
    data.set(key, value)
  }, keys: async () => [...data.keys()], remove: async keys => keys.forEach(key => data.delete(key)) })
  const key = readingKey('a', 'markdown')
  await assert.rejects(repository.save(key, { schema: 1, progress: 0.3, atEnd: false }))
  await assert.rejects(repository.save(key, { schema: 1, progress: 0.7, atEnd: false }))
  fail = false
  await repository.retry()
  await repository.flush()
  assert.equal(data.get(key).progress, 0.7)
  let writes = 0
  const unread = createReadingRepository({ get: async () => { throw new Error('读取失败') }, set: async () => { writes++ }, keys: async () => [], remove: async () => {} })
  await assert.rejects(unread.load(key))
  await assert.rejects(unread.save(key, { schema: 1, progress: 0, atEnd: false }))
  assert.equal(writes, 0)
})
