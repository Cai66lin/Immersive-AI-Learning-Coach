/** 对比本批公开基线的类型诊断；不构建、不访问运行数据。 */
import ts from 'typescript'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')
const project = path.resolve(root, '..')
const batch = path.join(project, '.planning/learning-agent-implementation-20261019-001/unified-model-management-20261022-001')
const reports = path.join(batch, 'reports')
const baseline = JSON.parse(fs.readFileSync(path.join(batch, 'source-baseline.json'), 'utf8')).文件
const original = new Map(baseline.filter(row => row.path.startsWith('BillNote_frontend/')).map(row => [
  path.resolve(project, row.path).toLowerCase(), path.join(batch, 'baseline', row.path),
]))
const config = ts.readConfigFile(path.join(root, 'tsconfig.app.json'), ts.sys.readFile)
const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, root)
const added = new Set(['src/pages/SettingPage/LearningModelRoutes.tsx'].map(value => path.resolve(root, value).toLowerCase()))
function check(previous) {
  const options = { ...parsed.options, incremental: false, noEmit: true }
  const host = ts.createCompilerHost(options)
  const read = host.readFile
  if (previous) host.readFile = file => read(original.get(path.resolve(file).toLowerCase()) || file)
  const roots = previous ? parsed.fileNames.filter(file => !added.has(path.resolve(file).toLowerCase())) : parsed.fileNames
  const program = ts.createProgram(roots, options, host)
  return ts.getPreEmitDiagnostics(program).map(item => ({
    file: item.file ? path.relative(root, item.file.fileName).replaceAll('\\', '/') : '', code: item.code,
    message: ts.flattenDiagnosticMessageText(item.messageText, '\n'),
    line: item.file && item.start != null ? item.file.getLineAndCharacterOfPosition(item.start).line + 1 : null,
  }))
}
const before = check(true), after = check(false)
const signature = item => JSON.stringify([item.file, item.code, item.message])
const known = new Set(before.map(signature))
const addedDiagnostics = after.filter(item => !known.has(signature(item)))
const result = { baseline: before, current: after, added: addedDiagnostics,
  baselineCount: before.length, currentCount: after.length, addedCount: addedDiagnostics.length }
fs.mkdirSync(reports, { recursive: true })
fs.writeFileSync(path.join(reports, 'frontend-types.json'), JSON.stringify(result, null, 2), 'utf8')
console.log(JSON.stringify({ 基线诊断: before.length, 当前诊断: after.length, 新增诊断: addedDiagnostics.length }))
if (addedDiagnostics.length) { console.log(addedDiagnostics); process.exitCode = 1 }
