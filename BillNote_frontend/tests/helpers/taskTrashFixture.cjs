const makeLoader = require('./loadTypescript.cjs')
const { webcrypto } = require('node:crypto')

module.exports = function fixture(options = {}) {
  global.window = { dispatchEvent() {} }
  global.crypto ||= webcrypto
  const calls = []
  const task = id => ({ id, generation: 1, status: 'SUCCESS', markdown: [{ ver_id: 'one', content: '旧正文 ![](/static/screenshots/old.jpg)' }, { ver_id: 'two', content: '新正文' }], audioMeta: { title: id, video_id: 'BV-' + id }, formData: { video_url: 'https://example.test/' + id } })
  let state = { tasks: ['a', 'b'].map(task), groups: [{ id: 'g', kind: 'manual', name: '原组' }], assignments: { a: 'g', b: 'g' }, groupOrder: { g: ['a', 'b'] }, currentTaskId: 'a' }
  const store = { getState: () => state, setState: patch => { state = { ...state, ...patch } } }
  const chat = { chatHistory: { a: [{ role: 'user', content: '原问题' }], b: [{ role: 'assistant', content: '别的聊天' }] }, drafts: { a: '未发送', b: '保留' }, trashBlocked: {},
    blockForTrash(id, blocked) { this.trashBlocked[id] = blocked }, removeForTrash(id) { delete this.chatHistory[id]; delete this.drafts[id] },
    restoreFromTrash(id, value) { this.chatHistory[id] = value.messages; this.drafts[id] = value.draft } }
  const reading = new Map([['a', [{ key: '["a","markdown","one"]', value: { schema: 1, progress: .4 } }]]])
  const items = []
  const snapshots = new Map()
  const api = {
    listTaskTrash: async () => ({ items, logical_bytes: 0, quota_bytes: 1e9 }),
    archiveTask: async (snapshot, refs) => {
      calls.push(['archive', structuredClone(snapshot), refs])
      if (options.archiveFail) throw new Error('恢复快照保存失败')
      snapshots.set(snapshot.operation_id, snapshot)
      const item = { id: snapshot.operation_id, task_id: snapshot.task.id, generation: snapshot.task.generation, state: options.state || 'archive_ready' }
      items.push(item)
      return item
    },
    settleTaskTrash: async id => { const item = items.find(row => row.id === id); item.state = options.settleState || 'archive_ready'; return item },
    commitTaskRemoval: async (id, refs) => { calls.push(['removed', id, refs]); const item = items.find(row => row.id === id); item.state = 'archived'; return item },
    maintainTaskTrash: async () => ({ items }),
    restoreTaskTrash: async id => ({ ...items.find(row => row.id === id), snapshot: snapshots.get(id) }),
    commitTaskRestore: async id => { calls.push(['restored', id]); items.find(row => row.id === id).state = 'restored' },
    purgeTaskTrash: async id => ({ ...items.find(row => row.id === id), state: 'purged' }),
  }
  const saved = { history: { read: 'ready', write: 'saved' }, reading: { read: 'ready', write: 'saved' }, chat: { read: 'ready', write: 'saved' }, closing: false }
  const readingAPI = { flushReadingPositions: async () => calls.push(['flushReading']), readingPositions: {
    snapshotTask: async id => reading.get(id) || [], removeTask: async id => { calls.push(['removeReading', id]); reading.delete(id) },
    restoreTask: async (id, rows) => { reading.set(id, rows); calls.push(['restoreReading', id]) } } }
  const load = makeLoader({
    './index': { useTaskStore: store, UNGROUPED_ID: '__ungrouped__' },
    '../chatStore': { useChatStore: { getState: () => chat } },
    '../readingPosition': readingAPI,
    '@/store/readingPosition': readingAPI,
    './persistence': { flushTaskPersistence: async () => { calls.push(['flushTasks']); if (options.flushFail && calls.some(row => row[0] === 'removeReading')) throw new Error('历史保存失败') } },
    '../chatStore/persistence': { flushChatPersistence: () => calls.push(['flushChat']) },
    '../persistenceStatus': { getPersistenceStatus: () => saved },
    '@/pages/HomePage/utils/taskControl': { lockTaskActions: () => () => {} },
    '@/services/taskTrash': api,
  })
  return { logic: load('store/taskStore/taskTrash.ts'), store, chat, reading, items, snapshots, calls, options, saved, task }
}
