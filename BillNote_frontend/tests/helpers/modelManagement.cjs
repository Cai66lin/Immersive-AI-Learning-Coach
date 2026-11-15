/** 合成组件钩子宿主；不启动浏览器、服务或访问真实配置。 */
const makeLoader = require('./loadTypescript.cjs')

module.exports = function fixture(source, overrides = {}, exportName) {
  const store = overrides['@/store/learningAgentStore']?.useLearningAgentStore
  if (store && !store.getState) store.getState = () => store()
  const states = [], effects = [], refs = [], callbacks = []
  let cursor = 0, component, props = {}, tree
  const jsx = (type, values) => ({ type, props: values || {} })
  const react = {
    useState(initial) {
      const key = cursor++
      if (!(key in states)) states[key] = typeof initial === 'function' ? initial() : initial
      return [states[key], value => { states[key] = typeof value === 'function' ? value(states[key]) : value }]
    },
    useRef(initial) { const key = cursor++; return refs[key] ||= { current: initial } },
    useCallback(callback, deps) {
      const key = cursor++, old = callbacks[key]
      if (!old || deps.some((value, index) => value !== old.deps[index])) callbacks[key] = { deps, callback }
      return callbacks[key].callback
    },
    useMemo(callback, deps) {
      const key = cursor++, old = callbacks[key]
      if (!old || deps.some((value, index) => value !== old.deps[index])) callbacks[key] = { deps, value: callback() }
      return callbacks[key].value
    },
    useSyncExternalStore(_subscribe, snapshot) { cursor++; return snapshot() },
    useEffect(callback, deps) {
      const key = cursor++, old = effects[key]
      if (!old || !deps || deps.some((value, index) => value !== old.deps[index])) {
        old?.cleanup?.()
        effects[key] = { deps, callback, pending: true }
      }
    },
  }
  const load = makeLoader({ react, 'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'fragment' },
    '@/components/ui/button': { Button: 'button' }, '@/components/ui/input': { Input: 'input' },
    '@/components/ui/select': Object.fromEntries(['Select', 'SelectContent', 'SelectItem', 'SelectTrigger', 'SelectValue'].map(name => [name, name])),
    'react-router-dom': { useNavigate: () => () => {}, useLocation: () => ({ pathname: '/learning', search: '', state: null }) },
    './KnowledgeSummaryReader.tsx': { default: 'summary-reader' },
    './MarkdownDiff': { __esModule: true, default: 'markdown-diff' },
    './CourseMonitor': { CourseMonitorEntry: 'monitor-entry' },
    '@/components/ui/dialog': Object.fromEntries(['Dialog', 'DialogContent', 'DialogDescription', 'DialogTitle'].map(name => [name, name])),
    'react-hot-toast': { success() {}, error() {} }, ...overrides })
  component = load(source)
  component = exportName ? component[exportName] : component.default || component.ModelSelector
  const render = (value = props) => { props = value; cursor = 0; tree = component(props); return tree }
  const flush = async () => {
    for (let index = 0; index < 6; index++) {
      for (const effect of effects) if (effect?.pending) { effect.pending = false; effect.cleanup = effect.callback() }
      await new Promise(resolve => setImmediate(resolve))
      render()
    }
    return tree
  }
  return { render, flush, tree: () => tree, unmount: () => { for (const effect of effects) effect?.cleanup?.() } }
}
module.exports.nodes = function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(module.exports.nodes)
  if (!tree || typeof tree !== 'object') return []
  return [tree, ...module.exports.nodes(tree.props?.children)]
}
module.exports.text = function text(tree) {
  if (Array.isArray(tree)) return tree.map(module.exports.text).join(' ')
  if (tree == null || typeof tree === 'boolean') return ''
  return typeof tree === 'object' ? module.exports.text(tree.props?.children) : String(tree)
}
