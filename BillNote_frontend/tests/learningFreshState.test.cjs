const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const root = path.resolve(__dirname, '..')

test('合成预加载器拦截各TCP入口，漏拦时只触发内存替身', () => {
  const vm = require('node:vm')
  const source = fs.readFileSync(path.resolve(root,
    '../.planning/learning-agent-implementation-20261019-001/learning-teaching-acceptance-20261031-001/scripts/run_fresh_state_frontend.cjs'), 'utf8')
  let attempts = 0
  class Socket { connect() { attempts++; throw new Error('护栏漏拦') } }
  const connect = (...args) => new Socket().connect(...args)
  const net = { Socket, connect, createConnection: connect }
  const http = { request: connect }, https = { request: connect }
  const context = { globalThis: {}, process: { env: { BILINOTE_FRESH_STATE_TEST_WORKER: '1' } },
    __dirname: path.resolve(root, '../.planning/learning-agent-implementation-20261019-001/learning-teaching-acceptance-20261031-001/scripts'),
    require(name) { return ({ 'node:net': net, 'node:http': http, 'node:https': https })[name] || require(name) } }
  vm.runInNewContext(source, context)
  for (const call of [context.globalThis.fetch, http.request, https.request, net.connect,
    net.createConnection, (...args) => new Socket().connect(...args)])
    assert.throws(() => call({ host: 'synthetic.invalid', port: 443 }), /合成验收禁止业务网络/)
  assert.equal(attempts, 0)
})

test('活跃入口只装配当前Agent，旧学习组件与独立模型配置入口退场', () => {
  for (const filename of ['src/pages/LearningPage', 'src/store/learningStore',
    'src/services/learning.ts', 'src/pages/LearningAgentPage/ModelPanel.tsx']) {
    const target = path.join(root, filename)
    if (fs.existsSync(target)) assert.deepEqual(fs.readdirSync(target), [], filename)
  }
  const app = fs.readFileSync(path.join(root, 'src/App.tsx'), 'utf8')
  assert.doesNotMatch(app, /LearningPage|ReviewReminders|learningStore/)
  const page = fs.readFileSync(path.join(root, 'src/pages/LearningAgentPage/index.tsx'), 'utf8')
  assert.doesNotMatch(page, /ModelPanel|onModels|setPanel\('model'\)/)
  assert.doesNotMatch(page, /isProjectDesktop|initialSources|独立学习工作区/)
  assert.match(page, /CourseModelPlan/)
  const api = fs.readFileSync(path.join(root, 'src/services/learningAgent.ts'), 'utf8')
  assert.doesNotMatch(api, /analyse_batch|analysis_scope/)
})
