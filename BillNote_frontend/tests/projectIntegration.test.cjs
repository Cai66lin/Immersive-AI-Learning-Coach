const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const loader = require('./helpers/loadTypescript.cjs')

test('项目与发布配置保持独立，固定入口不是安装包输入', () => {
  const config = JSON.parse(readFileSync(path.join(__dirname, '../src-tauri/tauri.project.conf.json'), 'utf8'))
  assert.equal(config.bundle.active, false)
  assert.deepEqual(config.build.features, ['project-desktop'])
  const input = readFileSync(path.join(__dirname, '../../tools/BiliNote_full_setup.iss'), 'utf8')
  assert.match(input, /#error.*正式发布门禁/)
})

test('项目API固定8484，生产默认仍为/api，外部env不能覆盖项目端口', () => {
  const project = loader({}, { VITE_BILINOTE_PROFILE: 'development', VITE_API_BASE_URL: 'http://synthetic.invalid' })('utils/apiBase.ts')
  assert.equal(project.apiUrl('learning-agent/health'), 'http://127.0.0.1:8484/api/learning-agent/health')
  assert.equal(loader()('utils/apiBase.ts').apiBase, '/api')
  assert.equal(loader({}, { VITE_API_BASE_URL: 'http://synthetic.invalid/api' })('utils/apiBase.ts').apiBase, 'http://synthetic.invalid/api')
})

test('同名模型按供应商明确选择，单独名称歧义时拒绝猜测', () => {
  const { modelIdentity, resolveModel } = loader()('utils/modelIdentity.ts')
  const a = { id: 1, provider_id: 'a', model_name: 'same' }, b = { id: 2, provider_id: 'b', model_name: 'same' }
  assert.notEqual(modelIdentity(a), modelIdentity(b))
  assert.equal(resolveModel([a, b], 'same'), undefined)
  assert.equal(resolveModel([a, b], modelIdentity(b)), b)
  assert.equal(resolveModel([a, b], 'same', 'a'), a)
})

test('友好模型展示名称不改变供应商身份，目录装配不发起模型请求', async () => {
  const { modelStoreFixture } = require('./helpers/noteRegeneration.cjs')
  const f = modelStoreFixture()
  await f.store.getState().loadEnabledModels()
  const models = f.store.getState().modelList
  assert.equal(models[0].provider_id, 'long-internal-provider-a')
  assert.equal(models[0].provider_name, '供应商甲')
  const { resolveModel } = loader()('utils/modelIdentity.ts')
  assert.equal(resolveModel(models, f.key(2)).provider_id, 'provider-c')
  assert.equal(resolveModel(models, 'original-model'), undefined)
  assert.deepEqual(f.reads, ['local-directory'])
  assert.deepEqual(f.saves, [])
})

test('学习只冻结所选有效正文和版本，不改原生成供应商', () => {
  const { learningNotes } = loader()('utils/projectData.ts')
  const tasks = [{ id: 'a', status: 'SUCCESS', markdown: [{ ver_id: 'a1', content: '旧版' }, { ver_id: 'a2', content: '完整新版' }], formData: { provider_id: 'old' } }]
  const before = JSON.stringify(tasks)
  assert.deepEqual(learningNotes(tasks, [{ id: 'a', title: '合成标题' }]), [{ task_id: 'a', title: '合成标题', content: '完整新版', version: 'a2' }])
  assert.equal(JSON.stringify(tasks), before)
  assert.throws(() => learningNotes(tasks, [{ id: 'unknown', title: '不存在' }]))
})

test('项目Vite不加载生产env且只从主入口构建，不打包独立Demo入口', () => {
  const source = readFileSync(path.join(__dirname, '../vite.project.config.ts'), 'utf8')
  assert.match(source, /envFile:\s*false/)
  assert.match(source, /input:\s*path\.join\(root, 'index.html'\)/)
  assert.doesNotMatch(source, /learningAgentLive\.html|learningLive\.html/)
  assert.match(source, /'import.meta.env.VITE_BILINOTE_NOTE_STORAGE': JSON.stringify\('repository-v1'\)/)
})

test('项目主入口不重复进入生产首启向导，生产桌面仍保留原守卫', () => {
  const source = readFileSync(path.join(__dirname, '../src/App.tsx'), 'utf8')
  assert.match(source, /if \(isProjectDesktop \|\| !isTauri\) return/)
  assert.match(source, /localStorage\.getItem\('bilinote-onboarded'\)/)
  assert.match(source, /path="\/project-data"/)
  assert.match(source, /<Navigate to="\/settings\/data" replace\s*\/>/)
  assert.match(source, /isProjectDesktop && <Route path="data" element={<ProjectData\s*\/>}/)
})

test('退出准备保存后不清空展示，退出期间阻止新增收费动作', async () => {
  const calls = []
  const api = { health: async () => ({ service: 'bilinote-learning-agent', protocol: 4 }), settings: async () => ({}), catalogue: async () => ({ items: [] }), courses: async () => ({ items: [] }),
    saveDraft: async () => { calls.push('save') }, action: async () => { calls.push('pause'); return {} }, create: async () => { calls.push('create') } }
  const module = loader({ '@/services/learningAgent': { learningAgent: api, AgentRequestError: Error, watchRun: async () => {} } })('store/learningAgentStore/index.ts')
  const course = { id: 'synthetic', revision: 1, status: 'paused', activity: { id: 'a' } }
  module.useLearningAgentStore.setState({ course })
  await module.prepareLearningAgentClose()
  assert.equal(module.useLearningAgentStore.getState().course, course)
  await module.useLearningAgentStore.getState().createCourse(['synthetic'], true)
  assert.deepEqual(calls, [])
  module.setLearningAgentClosing(false)
})
