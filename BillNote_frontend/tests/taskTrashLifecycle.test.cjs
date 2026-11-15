const assert = require('node:assert/strict')
const test = require('node:test')
const fixture = require('./helpers/taskTrashFixture.cjs')
const makeLoader = require('./helpers/loadTypescript.cjs')
const target = [{ task_id: 'a', generation: 1 }]

test('先存完整快照，再移除并保存历史，最后确认；其他篇不变', async () => {
  const f = fixture()
  const [result] = await f.logic.recycleTasks(target)
  assert.equal(result.status, 'success')
  const snapshot = f.calls.find(row => row[0] === 'archive')[1]
  assert.equal(snapshot.task.markdown.length, 2)
  assert.equal(snapshot.chat.draft, '未发送')
  assert.equal(snapshot.reading.length, 1)
  assert.ok(f.calls.findIndex(row => row[0] === 'archive') < f.calls.findIndex(row => row[0] === 'removeReading'))
  assert.ok(f.calls.findLastIndex(row => row[0] === 'flushTasks') < f.calls.findIndex(row => row[0] === 'removed'))
  assert.deepEqual(f.store.getState().tasks.map(task => task.id), ['b'])
  assert.equal(f.chat.drafts.b, '保留')
})

test('快照保存失败绝不先移除阅读或历史', async () => {
  const f = fixture({ archiveFail: true })
  const [result] = await f.logic.recycleTasks(target)
  assert.equal(result.status, 'failed')
  assert.equal(f.store.getState().tasks.length, 2)
  assert.equal(f.reading.get('a').length, 1)
  assert.equal(f.calls.some(row => row[0] === 'removed'), false)
})

test('活动等待不移除；后续维护沿同一操作确认，不重建快照', async () => {
  const f = fixture({ state: 'waiting' })
  const [result] = await f.logic.recycleTasks(target)
  assert.equal(result.status, 'failed')
  assert.equal(f.store.getState().tasks.length, 2)
  await f.logic.maintainTrash()
  assert.equal(f.store.getState().tasks.length, 1)
  assert.equal(f.calls.filter(row => row[0] === 'archive').length, 1)
})

test('超限不淘汰旧项，不移除本次历史', async () => {
  const f = fixture({ state: 'capacity' })
  const [result] = await f.logic.recycleTasks(target)
  assert.match(result.message, /回收站已满/)
  assert.equal(f.store.getState().tasks.length, 2)
  assert.equal(f.calls.some(row => row[0] === 'removed'), false)
})

test('旧导入笔记未知代次与后台零代次兼容，但不接受已知新代次', async () => {
  const f = fixture()
  delete f.store.getState().tasks[0].generation
  const [result] = await f.logic.recycleTasks([{ task_id: 'a', generation: 0 }])
  assert.equal(result.status, 'success')
  const g = fixture()
  delete g.store.getState().tasks[0].generation
  const [denied] = await g.logic.recycleTasks([{ task_id: 'a', generation: 3 }])
  assert.equal(denied.status, 'failed')
  assert.equal(g.store.getState().tasks.length, 2)
})

test('前端保存失败不确认移除，重试维护只补同一操作', async () => {
  const f = fixture({ flushFail: true })
  const [result] = await f.logic.recycleTasks(target)
  assert.equal(result.status, 'failed')
  assert.equal(f.calls.some(row => row[0] === 'removed'), false)
  f.options.flushFail = false
  await f.logic.maintainTrash()
  assert.equal(f.calls.filter(row => row[0] === 'archive').length, 1)
  assert.equal(f.items[0].state, 'archived')
})

test('恢复全部版本／聊天／阅读并保留现有相对顺序，未完成保持暂停', async () => {
  const f = fixture()
  f.store.getState().tasks[0].status = 'RUNNING'
  await f.logic.recycleTasks(target)
  await f.logic.restoreTrash(f.items[0], 'g')
  const task = f.store.getState().tasks.find(row => row.id === 'a')
  assert.equal(task.status, 'PAUSED')
  assert.equal(task.markdown.length, 2)
  assert.deepEqual(f.store.getState().groupOrder.g, ['a', 'b'])
  assert.equal(f.chat.drafts.a, '未发送')
  assert.equal(f.reading.get('a').length, 1)
  assert.ok(f.calls.findIndex(row => row[0] === 'restoreReading') < f.calls.findIndex(row => row[0] === 'restored'))
})

test('已有同ID新内容时不覆盖，原分组缺失不暗中选归属', async () => {
  const f = fixture()
  await f.logic.recycleTasks(target)
  f.store.setState({ groups: [], assignments: {}, groupOrder: {} })
  await assert.rejects(f.logic.restoreTrash(f.items[0]), /原分组不存在/)
  const changed = f.task('a'); changed.markdown = '后来新写入'
  f.store.setState({ tasks: [...f.store.getState().tasks, changed] })
  await assert.rejects(f.logic.restoreTrash(f.items[0], '__ungrouped__'), /目标笔记已存在/)
  assert.equal(f.store.getState().tasks.at(-1).markdown, '后来新写入')
})

test('引用清单包括全部版本，但不携带正文或外部域名伪截图', () => {
  const f = fixture()
  f.store.getState().tasks[0].markdown.push({ content: '![](https://evil.test/static/screenshots/evil.png)' })
  const refs = f.logic.taskTrashReferences()
  assert.deepEqual(refs.tasks[0].images, ['/static/screenshots/old.jpg'])
  assert.equal(JSON.stringify(refs).includes('旧正文'), false)
})

test('退出开始后不新增回收，原读写错误阻止清理', async () => {
  const f = fixture()
  f.logic.setTaskTrashClosing(true)
  await assert.rejects(f.logic.recycleTasks(target), /正在保存退出/)
  assert.equal(f.calls.length, 0)
  f.logic.setTaskTrashClosing(false)
  f.saved.reading.write = 'error'
  await assert.rejects(f.logic.maintainTrash(), /重试保存/)
})

test('阅读删除后显式恢复可重新保存，旧异步读取不能覆盖新位置', async () => {
  const load = makeLoader()
  const { createReadingRepository, readingKey } = load('store/readingPosition/index.ts')
  const data = new Map()
  let finishRead
  const repository = createReadingRepository({ get: () => new Promise(resolve => { finishRead = resolve }), set: async (key, value) => data.set(key, value), keys: async () => [...data.keys()], remove: async keys => keys.forEach(key => data.delete(key)) })
  const key = readingKey('a', 'markdown', 'v1')
  const loading = repository.load(key)
  await repository.removeTask('a')
  const value = { schema: 1, progress: .7, atEnd: false }
  await repository.restoreTask('a', [{ key, value }])
  finishRead({ schema: 1, progress: .1, atEnd: false })
  assert.deepEqual(await loading, value)
  assert.deepEqual(data.get(key), value)
})

test('回收阻止迟到聊天与草稿，恢复不保留旧请求身份', () => {
  const load = makeLoader({ './persistence': { chatStorage: { getItem() { return null }, setItem() {} }, flushChatPersistence() {} } })
  const { useChatStore } = load('store/chatStore/index.ts')
  const state = useChatStore.getState()
  state.setDraft('a', '原草稿')
  const request = state.beginRequest('a')
  state.blockForTrash('a', true)
  state.removeForTrash('a')
  state.addMessage('a', { role: 'assistant', content: '迟到' })
  state.restoreDraft('a', '迟到草稿')
  assert.equal(state.isRequestCurrent('a', request), false)
  assert.deepEqual(useChatStore.getState().chatHistory.a, undefined)
  state.restoreFromTrash('a', { messages: [{ role: 'user', content: '原历史' }], draft: '原草稿' })
  state.blockForTrash('a', false)
  assert.equal(state.isRequestCurrent('a', request), false)
  assert.equal(useChatStore.getState().drafts.a, '原草稿')
})
