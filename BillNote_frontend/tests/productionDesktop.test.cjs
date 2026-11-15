const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')

test('生产构建规格逐项核公开输入，生成计划保留真实发布门禁', () => {
  const { fs, path, root, run, literal, fixture } = require('./helpers/projectTools.cjs')
  const crypto = require('node:crypto'), temporary = fixture()
  const required = ['backend/main.py', 'backend/BiliNoteBackend.spec', 'backend/langgraph.production.json',
    'backend/requirements-learning-release.lock', 'BillNote_frontend/package.json',
    'BillNote_frontend/src-tauri/tauri.conf.json', 'tools/prepare-learning-runtime.py']
  const files = required.map(name => {
    const file = path.join(temporary, name)
    fs.mkdirSync(path.dirname(file), { recursive: true })
    const bytes = Buffer.from(name.endsWith('tauri.conf.json') ? JSON.stringify({ productName: 'BiliNote',
      version: '2.5.0', identifier: 'com.jefferyhuang.bilinote' }) : '合成公开源码')
    fs.writeFileSync(file, bytes)
    return { path: name, bytes: bytes.length, sha256: crypto.createHash('sha256').update(bytes).digest('hex') }
  })
  const manifest = path.join(temporary, 'source.json')
  fs.writeFileSync(manifest, JSON.stringify({ format: 'bilinote-production-source-v1', version: '2.5.0', sourceCommit: 'a'.repeat(40), files }))
  const result = JSON.parse(run(`. ${literal(path.join(root, 'tools/production-release.ps1'))}
    $m=Get-Content -LiteralPath ${literal(manifest)} -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
    Get-ProductionBuildPlan ${literal(temporary)} $m | ConvertTo-Json -Depth 8`))
  assert.equal(result.installerEnabled, false)
  assert.ok(result.desktop.includes('--offline'))
  assert.ok(result.desktop.includes('--no-bundle'))
  fs.appendFileSync(path.join(temporary, 'backend/main.py'), '变化')
  assert.throws(() => run(`. ${literal(path.join(root, 'tools/production-release.ps1'))}
    $m=Get-Content -LiteralPath ${literal(manifest)} -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
    Get-ProductionBuildPlan ${literal(temporary)} $m`), /摘要已变化/)
})

test('安装版、项目版和普通Web保持各自API及桌面功能身份', () => {
  const production = makeLoader({}, { VITE_BILINOTE_PROFILE: 'production', VITE_BILINOTE_DESKTOP: 'production' })('utils/apiBase.ts')
  assert.equal(production.isDesktopWorkspace, true)
  assert.equal(production.isProjectDesktop, false)
  assert.equal(production.apiUrl('/learning-agent/health'), 'http://127.0.0.1:8483/api/learning-agent/health')
  const project = makeLoader({}, { VITE_BILINOTE_PROFILE: 'development' })('utils/apiBase.ts')
  assert.equal(project.isDesktopWorkspace, true)
  assert.equal(project.apiUrl('learning-agent/health'), 'http://127.0.0.1:8484/api/learning-agent/health')
  const web = makeLoader({}, {})('utils/apiBase.ts')
  assert.equal(web.isDesktopWorkspace, false)
  assert.equal(web.apiUrl('learning-agent/health'), '/api/learning-agent/health')
})

test('未知或冲突的桌面身份不会回退旧库', () => {
  assert.throws(() => makeLoader({}, { VITE_BILINOTE_DESKTOP: 'unknown' })('utils/apiBase.ts'), /配置无效/)
  assert.throws(() => makeLoader({}, { VITE_BILINOTE_PROFILE: 'development', VITE_BILINOTE_DESKTOP: 'production' })('utils/apiBase.ts'), /身份冲突/)
})

test('正式构建固定生产身份与仓库模式并跳过用户环境文件', () => {
  let envReads = 0
  const load = makeLoader({
    vite: { defineConfig: value => value, loadEnv: () => { envReads++; return { VITE_APP_VERSION: 'unexpected' } } },
    '@vitejs/plugin-react': { __esModule: true, default: () => ({}) },
    '@tailwindcss/vite': { __esModule: true, default: () => ({}) },
  })
  const configure = load('../vite.config.ts').default
  const production = configure({ mode: 'tauri' })
  assert.equal(envReads, 0)
  assert.equal(production.envDir, false)
  assert.equal(production.define['import.meta.env.VITE_BILINOTE_DESKTOP'], '"production"')
  assert.equal(production.define['import.meta.env.VITE_BILINOTE_NOTE_STORAGE'], '"repository-v1"')
  assert.equal(production.define.__APP_VERSION__, '"2.5.0"')
  configure({ mode: 'development' })
  assert.equal(envReads, 1)
})
