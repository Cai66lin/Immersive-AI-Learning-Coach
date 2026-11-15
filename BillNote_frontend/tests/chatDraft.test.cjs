const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')()
const { createBufferedChatStorage } = load('store/chatStore/persistence.ts')
const { useChatStore } = load('store/chatStore/index.ts')

test('聊天格式异常不被当作空草稿写回', () => {
  for (const raw of ['', 'false', '0', '[]', '{"state":[]}']) {
    let writes = 0
    const buffered = createBufferedChatStorage({ getItem: () => raw, setItem: () => { writes++ }, removeItem: () => {} }, () => {})
    assert.throws(() => buffered.adapter.getItem('chat-storage'))
    buffered.adapter.setItem('chat-storage', { state: { chatHistory: {}, drafts: {} } })
    assert.throws(() => buffered.flush())
    assert.equal(writes, 0)
  }
})

test('草稿按篇隔离；清空聊天保留，删除只清自己的草稿与请求', () => {
  const store = useChatStore.getState()
  store.setDraft('a', '草稿 A')
  store.setDraft('b', '草稿 B')
  store.addMessage('a', { role: 'user', content: '问题' })
  store.clearChat('a')
  assert.equal(useChatStore.getState().drafts.a, '草稿 A')
  store.removeDraft('a')
  assert.equal(useChatStore.getState().drafts.a, undefined)
  assert.equal(useChatStore.getState().drafts.b, '草稿 B')
})

test('请求按篇归属，失败恢复不覆盖新输入，删除使迟到请求失效', () => {
  const store = useChatStore.getState()
  store.setDraft('a', '原问题')
  const a = store.beginRequest('a')
  const b = store.beginRequest('b')
  assert.ok(a && b)
  assert.equal(store.beginRequest('a'), null)
  assert.equal(useChatStore.getState().drafts.a, '')
  store.restoreDraft('a', '原问题')
  assert.equal(useChatStore.getState().drafts.a, '原问题')
  store.setDraft('a', '新问题')
  store.restoreDraft('a', '不应覆盖')
  assert.equal(useChatStore.getState().drafts.a, '新问题')
  store.removeDraft('a')
  assert.equal(store.isRequestCurrent('a', a), false)
  assert.equal(store.isRequestCurrent('b', b), true)
  store.finishRequest('b', b)
})

test('草稿合并保存且可强制补存，忙碌变化不写盘；旧数据兼容', () => {
  const writes = []
  const existing = { state: { chatHistory: { old: [{ role: 'user', content: '旧聊天' }] } }, version: 0 }
  const persistence = createBufferedChatStorage({ getItem: () => JSON.stringify(existing), setItem: (_, value) => writes.push(JSON.parse(value)), removeItem: () => {} }, error => { throw error })
  const initial = persistence.adapter.getItem('chat').state
  const state = { chatHistory: initial.chatHistory, drafts: { a: '稿' } }
  persistence.adapter.setItem('chat', { state, version: 0 })
  persistence.adapter.setItem('chat', { state: { ...state, drafts: { a: '稿二' } }, version: 0 })
  assert.equal(writes.length, 0)
  persistence.flush()
  assert.equal(writes.length, 1)
  assert.equal(writes[0].state.drafts.a, '稿二')
  const latest = writes[0].state
  persistence.adapter.setItem('chat', { state: latest, version: 0 })
  persistence.flush()
})

test('聊天显式刷新传播失败，保留草稿可重试；读取失败不覆盖旧值', () => {
  let fail = true
  let written
  const buffered = createBufferedChatStorage({ getItem: () => null, setItem: (_, value) => {
    if (fail) throw new Error('模拟聊天存储不足')
    written = JSON.parse(value)
  }, removeItem: () => {} }, () => {})
  buffered.adapter.getItem('chat')
  buffered.adapter.setItem('chat', { state: { chatHistory: {}, drafts: { a: '待保存' } } })
  assert.throws(buffered.flush, /模拟聊天存储不足/)
  buffered.adapter.setItem('chat', { state: { chatHistory: {}, drafts: { a: '最新草稿' } } })
  fail = false
  buffered.flush()
  assert.equal(written.state.drafts.a, '最新草稿')
  let writes = 0
  const unread = createBufferedChatStorage({ getItem: () => { throw new Error('读取故障') }, setItem: () => { writes++ }, removeItem: () => {} }, () => {})
  assert.throws(() => unread.adapter.getItem('chat'), /读取故障/)
  unread.adapter.setItem('chat', { state: { chatHistory: {}, drafts: {} } })
  assert.throws(unread.flush, /读取故障/)
  assert.equal(writes, 0)
})
