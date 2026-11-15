const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')

/** 在隔离模块缓存内加载纯逻辑或注入测试依赖，不改变应用真实数据。 */
module.exports = function makeLoader(overrides = {}, environment = {}) {
  const api = overrides['@/utils/apiBase']
  if (api && !Object.hasOwn(api, 'isDesktopWorkspace')) overrides = {
    ...overrides, '@/utils/apiBase': { ...api, isDesktopWorkspace: !!api.isProjectDesktop },
  }
  const cache = new Map()
  const root = path.join(__dirname, '../../src')
  function load(file) {
    const resolved = path.resolve(file)
    if (cache.has(resolved)) return cache.get(resolved).exports
    const mod = { exports: {} }
    cache.set(resolved, mod)
    const source = fs.readFileSync(resolved, 'utf8')
    const compiled = ts.transpileModule(source, {
      transformers: { before: [context => file => {
        const visit = node => {
          if (ts.isMetaProperty(node) && node.keywordToken === ts.SyntaxKind.ImportKeyword) {
            return ts.factory.createObjectLiteralExpression([
              ts.factory.createPropertyAssignment('env', ts.factory.createCallExpression(
                ts.factory.createPropertyAccessExpression(ts.factory.createIdentifier('JSON'), 'parse'), undefined,
                [ts.factory.createStringLiteral(JSON.stringify(environment))])),
              ts.factory.createPropertyAssignment('url', ts.factory.createStringLiteral(
                require('node:url').pathToFileURL(resolved).href)),
            ])
          }
          return ts.visitEachChild(node, visit, context)
        }
        return ts.visitNode(file, visit)
      }] },
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        esModuleInterop: true,
        jsx: ts.JsxEmit.ReactJSX,
      },
    }).outputText
    const localRequire = name => {
      if (Object.hasOwn(overrides, name)) return overrides[name]
      if (name.endsWith('.css')) return {}
      if (name.startsWith('@/') || name.startsWith('.')) {
        let target = name.startsWith('@/')
          ? path.join(root, name.slice(2))
          : path.resolve(path.dirname(resolved), name)
        if (!fs.existsSync(target)) target = ['.ts', '.tsx', '.js'].map(suffix => target + suffix).find(file => fs.existsSync(file)) || target + '.ts'
        if (fs.statSync(target).isDirectory()) target = path.join(target, 'index.ts')
        return load(target)
      }
      return require(name)
    }
    new Function('require', 'module', 'exports', compiled)(localRequire, mod, mod.exports)
    return mod.exports
  }
  return relative => load(path.join(root, relative))
}
