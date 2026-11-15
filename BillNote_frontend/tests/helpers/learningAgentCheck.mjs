/** 只读类型／源码范围检查；报告只含诊断，不读取实际学习数据。 */
import ts from 'typescript'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')
if (!process.env.BILINOTE_LEARNING_REPORT_DIR) throw new Error('必须显式指定本批检查报告目录')
const reports = path.resolve(process.env.BILINOTE_LEARNING_REPORT_DIR)
const config = ts.readConfigFile(path.join(root, 'tsconfig.app.json'), ts.sys.readFile)
const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, root)
const options = {
  ...parsed.options,
  incremental: false,
  noEmit: true,
  target: ts.ScriptTarget.ES2022,
  lib: ['lib.es2022.d.ts', 'lib.dom.d.ts', 'lib.dom.iterable.d.ts'],
}
const roots = parsed.fileNames
const program = ts.createProgram(roots, options)
const describe = item => ({
  file: item.file ? path.relative(root, item.file.fileName).replaceAll('\\', '/') : '',
  code: item.code,
  message: ts.flattenDiagnosticMessageText(item.messageText, '\n'),
  line:
    item.file && item.start != null
      ? item.file.getLineAndCharacterOfPosition(item.start).line + 1
      : null,
})
const diagnostics = ts.getPreEmitDiagnostics(program).map(describe)
const own = diagnostics.filter(item => !item.file.startsWith('node_modules/'))
let baseline = null,
  added = diagnostics
if (process.env.BILINOTE_LEARNING_BASELINE) {
  const previous = path.resolve(process.env.BILINOTE_LEARNING_BASELINE)
  const newFiles = new Set([
    'src/components/WorkspaceNavigation.tsx',
    'src/pages/LearningAgentPage/historySources.ts',
    'src/pages/LearningAgentPage/HistorySourceSelector.tsx',
    'src/pages/LearningAgentPage/CourseFramework.tsx',
  ])
  const host = ts.createCompilerHost(options),
    read = host.getSourceFile
  host.getSourceFile = (file, language, error, fresh) => {
    const relative = path.relative(root, file).replaceAll('\\', '/')
    const original = path.join(previous, relative)
    if (!relative.startsWith('../') && fs.existsSync(original) && fs.statSync(original).isFile())
      return ts.createSourceFile(file, fs.readFileSync(original, 'utf8'), language, true)
    return read(file, language, error, fresh)
  }
  baseline = ts
    .getPreEmitDiagnostics(
      ts.createProgram(
        roots.filter(file => !newFiles.has(path.relative(root, file).replaceAll('\\', '/'))),
        options,
        host
      )
    )
    .map(describe)
  const key = item => JSON.stringify([item.file, item.code, item.message])
  const counts = new Map()
  baseline.forEach(item => counts.set(key(item), (counts.get(key(item)) || 0) + 1))
  added = diagnostics.filter(item => {
    const remaining = counts.get(key(item)) || 0
    if (!remaining) return true
    counts.set(key(item), remaining - 1)
    return false
  })
}
fs.writeFileSync(
  path.join(reports, 'frontend-types.json'),
  JSON.stringify(
    {
      own,
      dependencies: diagnostics.filter(item => item.file.startsWith('node_modules/')),
      baseline,
      added,
    },
    null,
    2
  ),
  'utf8'
)
console.log(
  JSON.stringify({
    ownDiagnostics: own.length,
    dependencyDiagnostics: diagnostics.length - own.length,
    baselineCount: baseline?.length ?? null,
    addedCount: added.length,
  })
)
if (added.length) process.exitCode = 1
