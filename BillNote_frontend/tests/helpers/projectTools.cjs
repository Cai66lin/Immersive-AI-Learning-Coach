const fs = require('node:fs')
const path = require('node:path')
const { spawnSync } = require('node:child_process')
const root = path.resolve(__dirname, '../../..')
if (!process.env.BILINOTE_PROJECT_TEST_ROOT) throw new Error('必须显式指定合成测试根')
const batch = path.resolve(process.env.BILINOTE_PROJECT_TEST_ROOT)
const planning = path.join(root, '.planning/learning-agent-implementation-20261019-001')
const relative = path.relative(planning, batch)
if (!relative || relative.startsWith('..') || path.isAbsolute(relative) ||
    !relative.split(path.sep).includes('fixtures')) throw new Error('合成测试根越界')
for (let cursor = batch; cursor !== planning; cursor = path.dirname(cursor)) {
  try {
    if (fs.lstatSync(cursor).isSymbolicLink()) throw new Error('合成测试根含重解析路径')
  } catch (error) {
    if (error.code !== 'ENOENT') throw error
  }
}
function run(body) {
  const result = spawnSync('D:/software/PowerShell/7/pwsh.exe', ['-NoProfile', '-NonInteractive', '-Command', `$ErrorActionPreference='Stop'\n${body}`],
    { cwd: root, encoding: 'utf8', timeout: 30000 })
  if (result.status !== 0) throw new Error(result.stderr || result.stdout || `退出码${result.status}`)
  return result.stdout.trim()
}
function fixture() {
  fs.mkdirSync(path.join(batch, 'tmp'), { recursive: true })
  return fs.mkdtempSync(path.join(batch, 'tmp/tools-'))
}
const literal = value => `'${value.replaceAll("'", "''")}'`
module.exports = { fs, path, root, batch, run, fixture, literal }
