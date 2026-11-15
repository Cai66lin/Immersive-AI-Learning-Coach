const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')()
const { useChatStore } = load('store/chatStore/index.ts')
const { createBufferedChatStorage } = load('store/chatStore/persistence.ts')
const logic = require('./helpers/loadTypescript.cjs')({ react: {}, '@/services/chat': {}, '@/store/chatStore': {} })('hooks/useChatIndexStatus.ts')
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')

/** 执行真实ChatPanel提交处理；只替换渲染壳、网络和内存状态，不渲染浏览器。 */
function panelCase(taskId, ask) {
  const realStore = useChatStore
  const task = { id: taskId, status: 'SUCCESS', generation: 1, resultRevision: 1,
    formData: { provider_id: 'synthetic-provider', model_name: 'synthetic-model' } }
  const taskState = { tasks: [task], currentTaskId: taskId }
  const chatStore = selector => selector(realStore.getState())
  chatStore.getState = realStore.getState
  const taskStore = selector => selector(taskState)
  taskStore.getState = () => taskState
  const refreshes = []
  const notices = []
  const jsx = (type, props) => ({ type, props })
  const sender = Symbol('SyntheticSender')
  const noop = () => {}
  const dependencies = {
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'fragment' },
    react: { useState: value => [value, noop], useEffect: noop, useCallback: fn => fn, useMemo: fn => fn() },
    '@ant-design/x': { Bubble: { List: 'bubbles' }, Sender: sender },
    'react-markdown': { default: 'markdown' }, 'remark-gfm': { default: noop },
    '@/components/ui/button': { Button: 'button' }, '@/components/ui/badge': { Badge: 'badge' },
    'lucide-react': {}, 'react-hot-toast': { toast: { error: value => notices.push(value), success: noop } },
    '@/store/chatStore': { useChatStore: chatStore },
    '@/store/chatStore/persistence': { flushChatPersistence: noop },
    '@/store/noteRepository': { isNoteRepository: false, useNoteRepository: { getState: () => { throw new Error('旧模式不得读取新仓库') } } },
    '@/store/noteRepository/chat': { loadServerChat: () => { throw new Error('旧模式不得读取新问答') } },
    '@/store/persistenceStatus': { assertPersistenceWritable: noop, persistenceBlocked: () => false },
    '@/hooks/usePersistenceStatus': { usePersistenceStatus: noop },
    '@/store/taskStore': { useTaskStore: taskStore },
    '@/services/chat': { askQuestion: ask },
    '@/utils/apiBase': { isProjectDesktop: false },
    '@/services/model': { getSharedModels: async () => { throw new Error('此用例不得读取项目模型') }, selectSharedModel: noop },
    '@/hooks/useChatIndexStatus': { ...logic, useChatIndexStatus: () => ({
      status: 'indexed', knowledge_token: 'v1:current', retry: noop, refresh: () => refreshes.push(taskId),
    }) },
  }
  const source = fs.readFileSync(path.join(__dirname, '../src/pages/HomePage/components/ChatPanel.tsx'), 'utf8')
  const compiled = ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
  } }).outputText
  const module = { exports: {} }
  new Function('require', 'module', 'exports', compiled)(name => {
    assert.ok(Object.hasOwn(dependencies, name), '不得意外加载真实界面或网络依赖')
    return dependencies[name]
  }, module, module.exports)
  realStore.getState().setKnowledge(taskId, 'v1:current', true)
  const tree = module.exports.default({ taskId, mode: 'half', onModeChange: noop })
  let submit
  const visit = value => {
    if (!value || typeof value !== 'object') return
    if (value.type === sender) submit = value.props.onSubmit
    const children = value.props?.children
    for (const child of Array.isArray(children) ? children : [children]) visit(child)
  }
  visit(tree)
  assert.ok(submit)
  return { submit, task, notices, refreshes, taskState }
}

test('旧聊天仍保留显示，但只有当前知识版本可进入模型上下文', () => {
  const store = useChatStore.getState()
  store.addMessage('synthetic-version', { role: 'user', content: '无版本旧问题' })
  store.addMessage('synthetic-version', { role: 'assistant', content: '旧版回答', knowledge_token: 'v1:old' })
  store.addMessage('synthetic-version', { role: 'user', content: '当前问题', knowledge_token: 'v1:new', requestId: 'one' })
  store.addMessage('synthetic-version', { role: 'assistant', content: '当前回答', knowledge_token: 'v1:new' })
  assert.equal(store.getMessages('synthetic-version').length, 4)
  assert.deepEqual(store.getMessagesForKnowledge('synthetic-version', 'v1:new').map(msg => msg.content), ['当前问题', '当前回答'])
  store.invalidateQuestion('synthetic-version', 'one')
  assert.equal(store.getMessages('synthetic-version').length, 4)
  assert.deepEqual(store.getMessagesForKnowledge('synthetic-version', 'v1:new').map(msg => msg.content), ['当前回答'])
})

test('回答必须同时匹配请求、响应与已观察知识标记；未就绪不接纳', () => {
  const accept = logic.canAcceptKnowledgeReply
  assert.equal(accept('v1:a', 'v1:a', { token: 'v1:a', ready: true }), true)
  assert.equal(accept('v1:a', 'v1:b', { token: 'v1:a', ready: true }), false)
  assert.equal(accept('v1:a', 'v1:a', { token: 'v1:b', ready: true }), false)
  assert.equal(accept('v1:a', 'v1:a', { token: 'v1:a', ready: false }), false)
  assert.equal(accept('v1:a', '', undefined), false)
  assert.equal(accept('', '', { token: '', ready: true }), false)
})

test('任务变化只产生刷新提示，不冒充knowledge_token；删除清理本任务归属', () => {
  const hint = logic.chatTaskVersionHint({ generation: 1, resultRevision: 1, resultToken: 'file-a', status: 'SUCCESS' })
  assert.notEqual(hint, logic.chatTaskVersionHint({ generation: 2, resultRevision: 1, resultToken: 'file-a', status: 'SUCCESS' }))
  const store = useChatStore.getState()
  store.setKnowledge('deleted', 'v1:a', true)
  store.setKnowledge('retained', 'v1:b', true)
  store.removeDraft('deleted')
  assert.equal(useChatStore.getState().knowledge.deleted, undefined)
  assert.deepEqual(useChatStore.getState().knowledge.retained, { token: 'v1:b', ready: true })
  const persisted = useChatStore.persist.getOptions().partialize(useChatStore.getState())
  assert.equal(persisted.knowledge, undefined)
})

test('知识标记、原消息及草稿在原localStorage格式中完整回读', () => {
  const previous = { state: { chatHistory: { a: [{ role: 'user', content: '原旧文' },
    { role: 'assistant', content: '新版回答', knowledge_token: 'v1:a' }] }, drafts: { a: '原草稿' } }, version: 0 }
  let saved
  const persistence = createBufferedChatStorage({
    getItem: () => JSON.stringify(previous),
    setItem: (_, value) => { saved = JSON.parse(value) },
    removeItem() {},
  }, error => { throw error })
  const loaded = persistence.adapter.getItem('bilinote-chat-storage')
  assert.deepEqual(loaded, previous)
  persistence.adapter.setItem('bilinote-chat-storage', { ...loaded,
    state: { ...loaded.state, drafts: { a: '新草稿' } } })
  persistence.flush()
  assert.deepEqual(saved.state.chatHistory, previous.state.chatHistory)
  assert.equal(saved.state.drafts.a, '新草稿')
})

test('真实提交处理只发送当前版历史，问题不重复，回答按同一知识版本保存', async () => {
  const taskId = 'synthetic-panel-current'
  const store = useChatStore.getState()
  store.addMessage(taskId, { role: 'user', content: '原旧问题' })
  store.addMessage(taskId, { role: 'user', content: '同版历史', knowledge_token: 'v1:current' })
  let sent
  const ui = panelCase(taskId, async data => { sent = data; return { answer: '合成回答', sources: [], knowledge_token: 'v1:current' } })
  await ui.submit('本次问题')
  assert.equal(sent.knowledge_token, 'v1:current')
  assert.deepEqual(sent.history.map(msg => msg.content), ['同版历史'])
  assert.equal(store.getMessages(taskId).at(-1).content, '合成回答')
  assert.equal(store.getMessages(taskId).at(-1).knowledge_token, 'v1:current')
})

test('真实提交中已知版本变化或后端拒绝时，丢弃回答、保留问题和草稿，不自动重问', async () => {
  for (const change of ['task-revision', 'response-token', 'backend-reject']) {
    const taskId = 'synthetic-panel-stale-' + change
    let calls = 0
    let ui
    ui = panelCase(taskId, async () => {
      calls++
      if (change === 'task-revision') ui.task.resultRevision = 2
      if (change === 'backend-reject') throw { code: 409, data: { reason: 'knowledge_changed' } }
      return { answer: '不得保存的旧回答', sources: [], knowledge_token: change === 'response-token' ? 'v1:old' : 'v1:current' }
    })
    await ui.submit('应恢复的问题')
    const state = useChatStore.getState()
    const messages = state.getMessages(taskId)
    assert.equal(calls, 1)
    assert.equal(messages.length, 1)
    assert.equal(messages[0].content, '应恢复的问题')
    assert.equal(messages[0].contextEligible, false)
    assert.equal(state.drafts[taskId], '应恢复的问题')
    assert.equal(state.pending[taskId], undefined)
    assert.equal(ui.refreshes.length, 1)
  }
})
