const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')

function fixture() {
  const requests = [], messages = [], conversations = [], drafts = []
  const receipts = new Map()
  class ErrorType extends Error { constructor(category) { super(category); this.category = category } }
  const api = {
    status: async () => ({ enabled: true, format: 'bilinote-note-repository-v1', authority: 'backend' }),
    list: async () => ({ notes: [{ id: 'note-1', head: 'revision-1', created: 1, metadata: {}, run: null }], removed: [], groups: [], memberships: [], sequence: 1, cursor: 1, more: false }),
    attachments: async () => structuredClone({ messages, conversations, drafts, reading: [] }),
    attachment: async (noteId, family, value) => {
      requests.push(['draft', value])
      if (receipts.has(value.operation_id)) return receipts.get(value.operation_id)
      const existing = drafts.find(row => row.revision_id === value.revision_id && row.kind === value.kind)
      assert.equal(value.expected_version, existing?.version ?? 0)
      const row = { note_id: noteId, revision_id: value.revision_id, kind: value.kind, value: value.value, version: value.expected_version + 1 }
      if (existing) Object.assign(existing, row)
      else drafts.push(row)
      const result = { saved: true, version: row.version }
      receipts.set(value.operation_id, result)
      return result
    },
    message: async (noteId, value) => {
      requests.push(['message', value])
      const existing = messages.find(row => row.id === value.message_id)
      if (existing) assert.deepEqual(existing.payload, value.payload)
      else {
        messages.push({ id: value.message_id, conversation_id: value.conversation_id, payload: value.payload })
        if (!conversations.some(row => row.id === value.conversation_id)) conversations.push({ id: value.conversation_id, note_id: noteId, revision_id: value.revision_id })
      }
      return { saved: true }
    },
    clearChat: async () => { requests.push(['clear']); messages.length = 0; conversations.length = 0; return { saved: true } },
  }
  const load = makeLoader({
    '@/services/noteRepository': { noteRepository: api, RepositoryRequestError: ErrorType },
    'idb-keyval': { createStore: () => { throw new Error('不应打开旧IndexedDB') }, get: () => { throw new Error('不应读取旧IndexedDB') } },
  }, { VITE_BILINOTE_NOTE_STORAGE: 'repository-v1', VITE_BILINOTE_PROFILE: 'development' })
  const repository = load('store/noteRepository/index.ts').useNoteRepository
  const chat = load('store/chatStore/index.ts').useChatStore
  const persistence = load('store/chatStore/persistence.ts')
  const server = load('store/noteRepository/chat.ts')
  const ready = async () => {
    await repository.getState().refresh()
    const saved = await server.loadServerChat('note-1')
    chat.setState({ chatHistory: { 'note-1': saved.messages }, drafts: { 'note-1': saved.draft } })
    await persistence.flushChatPersistence()
  }
  return { repository, chat, persistence, server, requests, api, messages, drafts, ready }
}

test('新格式问答不读取旧浏览器数据，先读取具体修订的服务端记录', async () => {
  const value = fixture()
  assert.deepEqual(value.requests, [])
  await value.ready()
  assert.deepEqual(value.chat.getState().chatHistory['note-1'], [])
  assert.deepEqual(value.requests, [])
})
test('消息和草稿收到服务端收据后才能确认保存，普通模型调用不由存储层发起', async () => {
  const value = fixture()
  await value.ready()
  value.chat.getState().setDraft('note-1', '合成草稿')
  value.chat.getState().addMessage('note-1', { role: 'user', content: '合成问题', knowledge_token: 'nr1:revision-1:synthetic' })
  await value.persistence.flushChatPersistence()
  assert.equal(value.messages.length, 1)
  assert.equal(value.drafts[0].value.text, '合成草稿')
  assert.equal(value.requests.find(row => row[0] === 'message')[1].revision_id, 'revision-1')
  assert.equal(value.repository.getState().settled(), true)
})
test('保存失败保留未保存草稿，不自动重试；明确重试才复用原操作', async () => {
  const value = fixture()
  await value.ready()
  let count = 0
  const original = value.api.attachment
  value.api.attachment = async (...args) => {
    const result = await original(...args)
    count++
    if (count === 1) throw new Error('response-lost')
    return result
  }
  value.chat.getState().setDraft('note-1', '仍未签收的草稿')
  await assert.rejects(value.persistence.flushChatPersistence())
  assert.equal(count, 1)
  assert.equal(value.chat.getState().drafts['note-1'], '仍未签收的草稿')
  assert.equal(value.repository.getState().settled(), false)
  await value.server.retryServerChat()
  assert.equal(count, 2)
  assert.equal(value.drafts[0].version, 1)
  assert.equal(value.repository.getState().settled(), true)
})
test('回收隐藏缓存但不清空权威问答记录', async () => {
  const value = fixture()
  await value.ready()
  value.chat.getState().addMessage('note-1', { role: 'user', content: '保留的合成历史' })
  await value.persistence.flushChatPersistence()
  value.chat.getState().removeForTrash('note-1')
  await value.persistence.flushChatPersistence()
  assert.equal(value.messages.length, 1)
  assert.equal(value.requests.some(row => row[0] === 'clear'), false)
})
