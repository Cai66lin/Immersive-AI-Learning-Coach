/** 项目新库入口只核对合成依赖与公开配置，不读本机历史、模型或课程。 */
const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const makeLoader = require('./helpers/loadTypescript.cjs')
const source = value => readFileSync(path.join(__dirname, '..', value), 'utf8')

test('项目构建固定新格式，普通构建未被加入新标记', () => {
  assert.match(source('vite.project.config.ts'), /'import.meta.env.VITE_BILINOTE_NOTE_STORAGE': JSON.stringify\('repository-v1'\)/)
  assert.doesNotMatch(source('vite.config.ts'), /VITE_BILINOTE_NOTE_STORAGE/)
  assert.equal(JSON.parse(source('package.json')).scripts.build, 'vite build')
})

test('原生只给主后端新标记，Agent仍使用原共用环境及端口', () => {
  const native = source('src-tauri/src/project_runtime.rs')
  const agent = native.slice(native.indexOf('let agent = owned::Process::spawn'), native.indexOf('let backend_environment ='))
  assert.match(agent, /&agent_dir, &environment/)
  assert.doesNotMatch(agent, /backend_environment|BILINOTE_NOTE_STORAGE/)
  assert.match(native, /&backend_dir, &backend_environment/)
  assert.match(native, /result.push\(\("BILINOTE_NOTE_STORAGE", "repository-v1".into\(\)\)\)/)
  assert.match(native, /!available\(8484\) \|\| !available\(2024\)/)
})

test('前端遇旧后端或协议不匹配明确停止，不查询历史或回填旧浏览器库', async () => {
  for (const status of [{ enabled: false }, { enabled: true, authority: 'browser', format: 'bilinote-note-repository-v1' },
    { enabled: true, authority: 'backend', format: 'unknown' }]) {
    const calls = []
    class ErrorType extends Error { constructor(category) { super(category); this.category = category } }
    const load = makeLoader({ '@/services/noteRepository': { RepositoryRequestError: ErrorType,
      noteRepository: { status: async () => { calls.push('status'); return status }, list: async () => { throw new Error('权威不匹配不得继续') } } } },
    { VITE_BILINOTE_NOTE_STORAGE: 'repository-v1' })
    const state = load('store/noteRepository/index.ts').useNoteRepository
    assert.equal(await state.getState().refresh(), false)
    assert.equal(state.getState().phase, 'error')
    assert.equal(state.getState().error, 'authority_mismatch')
    assert.deepEqual(calls, ['status'])
    assert.deepEqual(state.getState().notes, {})
  }
})

test('新格式持久缓存不打开旧IDB，也不删除旧键或直接接受旧历史JSON', async () => {
  const forbidden = () => { throw new Error('不得访问旧历史') }
  const load = makeLoader({
    'idb-keyval': { get: forbidden, set: forbidden, del: forbidden, createStore: forbidden },
    '@/utils/apiBase': { isProjectDesktop: true },
    '@/store/noteRepository': { isNoteRepository: true, useNoteRepository: { getState: () => ({ phase: 'ready', settled: () => true }) } },
    '@/store/noteRepository/groups': { serverGroups: { flush: async () => {}, retry: async () => {} } },
  })
  const storage = load('store/taskStore/persistence.ts')
  assert.equal(await storage.taskStorage.getItem('task-storage'), null)
  await storage.taskStorage.setItem('task-storage', { state: { tasks: [] } })
  await storage.taskStorage.removeItem('task-storage')
  await storage.flushTaskPersistence()
  await assert.rejects(storage.saveTaskStorage('task-storage', '{}'), /请通过笔记库保存历史记录/)
})

test('普通模式保持禁用新库，未知标记不静默回退', async () => {
  const backend = { status: async () => { throw new Error('普通模式不应查询新库') } }
  const load = makeLoader({ '@/services/noteRepository': { noteRepository: backend, RepositoryRequestError: Error } })
  const state = load('store/noteRepository/index.ts')
  assert.equal(state.isNoteRepository, false)
  assert.equal(await state.useNoteRepository.getState().refresh(), false)
  const invalid = makeLoader({}, { VITE_BILINOTE_NOTE_STORAGE: 'unknown' })
  assert.throws(() => invalid('store/noteRepository/index.ts'), /笔记存储配置无效/)
})

test('新资料入口使用统一设置容器，旧入口只重定向而非第二份界面', () => {
  const app = source('src/App.tsx'), panel = source('src/components/NoteTransferPanel.tsx')
  assert.match(app, /<Navigate to="\/settings\/data" replace\s*\/>/)
  assert.equal((app.match(/element={<ProjectData\s*\/>}/g) || []).length, 1)
  assert.match(panel, /h-full min-h-0 overflow-y-auto/)
  assert.doesNotMatch(panel, /to="\/learning"|返回生成与阅读/)
})
