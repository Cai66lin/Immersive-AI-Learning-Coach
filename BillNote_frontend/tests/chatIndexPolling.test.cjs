const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')({
  react: {},
  '@/services/chat': {},
  '@/store/chatStore': {},
})
const { createChatIndexObserver } = load('hooks/useChatIndexStatus.ts')
const state = (status, token = 'v1:a') => ({ status, indexed: status === 'indexed', knowledge_token: token })
const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve() }
function clock() {
  let id = 0
  const timers = new Map()
  return {
    set(fn) { timers.set(++id, fn); return id },
    clear(key) { timers.delete(key) },
    async tick() { const next = timers.entries().next().value; if (next) { timers.delete(next[0]); next[1]() }; await flush() },
    timers,
  }
}
function actualRetryClick(retry) {
  const source = fs.readFileSync(path.join(__dirname, '../src/pages/HomePage/components/ChatPanel.tsx'), 'utf8')
  const file = ts.createSourceFile('ChatPanel.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  let callback
  const visit = node => {
    if (ts.isJsxAttribute(node) && node.name.getText(file) === 'onClick') {
      const expression = node.initializer?.expression
      if (expression && expression.getText(file).includes('retry()')) callback = expression.getText(file)
    }
    ts.forEachChild(node, visit)
  }
  visit(file)
  assert.ok(callback, '实际按钮必须接入受控重试')
  const compiled = ts.transpileModule(`module.exports = ${callback}`, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const module = { exports: {} }
  new Function('module', 'retry', compiled)(module, retry)
  return module.exports
}

test('重新索引按钮在查询失败后恢复观察，直到完整成功', async () => {
  const time = clock()
  const changes = []
  let observed = 0
  const retries = []
  const observer = createChatIndexObserver('synthetic', {
    status: async () => { observed++; if (observed === 1) throw Error('合成网络失败'); return state(observed === 2 ? 'indexing' : 'indexed') },
    index: async (_, retry) => { retries.push(retry); return state('indexing') },
  }, next => changes.push(next), time)
  await observer.start()
  assert.equal(changes.at(-1).status, 'failed')
  assert.equal(time.timers.size, 0)
  actualRetryClick(observer.retry)()
  await flush()
  assert.deepEqual(retries, [true])
  assert.equal(changes.at(-1).status, 'indexing')
  assert.equal(time.timers.size, 1)
  await time.tick()
  assert.equal(changes.at(-1).status, 'indexed')
  assert.equal(observed, 3)
  assert.equal(time.timers.size, 0)
  observer.stop()
})

test('慢请求中的刷新和重试串行合并，不重叠或堆积定时器', async () => {
  const time = clock()
  let release
  let active = 0
  let maximum = 0
  let calls = 0
  const counted = async fn => {
    active++; maximum = Math.max(maximum, active)
    try { return await fn() } finally { active-- }
  }
  const observer = createChatIndexObserver('synthetic', {
    status: () => counted(async () => { if (++calls === 1) await new Promise(resolve => { release = resolve }); return state('indexed') }),
    index: () => counted(async () => state('indexing')),
  }, () => {}, time)
  const first = observer.start()
  observer.refresh()
  observer.retry()
  observer.retry()
  assert.equal(active, 1)
  release()
  await first
  await flush()
  assert.equal(maximum, 1)
  assert.equal(calls, 2)
  assert.equal(time.timers.size, 0)
  observer.stop()
})

test('卸载或切篇后忽略旧请求，不写入新任务也不留下定时器', async () => {
  const time = clock()
  let release
  const changes = []
  const old = createChatIndexObserver('old', {
    status: () => new Promise(resolve => { release = resolve }),
    index: async () => state('indexing'),
  }, next => changes.push(['old', next.status]), time)
  const pending = old.start()
  old.stop()
  const fresh = createChatIndexObserver('new', {
    status: async () => state('indexed'), index: async () => state('indexing'),
  }, next => changes.push(['new', next.status]), time)
  await fresh.start()
  release(state('indexing'))
  await pending
  assert.deepEqual(changes, [['new', 'indexed']])
  assert.equal(time.timers.size, 0)
  fresh.stop()
})

test('缺失或过期只补建一次，失败不无限重试', async () => {
  for (const initial of ['idle', 'stale']) {
    const time = clock()
    let submissions = 0
    const changes = []
    const observer = createChatIndexObserver('synthetic', {
      status: async () => state(initial),
      index: async () => { submissions++; return state('failed') },
    }, next => changes.push(next), time)
    await observer.start()
    await observer.refresh()
    assert.equal(submissions, 1)
    assert.equal(time.timers.size, 0)
    observer.stop()
  }
})

test('已完成必须有知识标记；不可用和失败都是停止态', async () => {
  for (const status of ['failed', 'unavailable', 'indexed']) {
    const time = clock()
    const changes = []
    const observer = createChatIndexObserver('synthetic', {
      status: async () => state(status, null),
      index: async () => { throw Error('不应自动提交') },
    }, next => changes.push(next), time)
    await observer.start()
    assert.equal(changes.at(-1).status, status === 'indexed' ? 'failed' : status)
    assert.equal(time.timers.size, 0)
    observer.stop()
  }
})
