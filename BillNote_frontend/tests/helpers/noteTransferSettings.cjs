/** 仅用合成操作和接口替身验资料界面，不启动服务、浏览器或访问真实仓库。 */
const makeLoader = require('./loadTypescript.cjs')
const { nodes, text } = require('./modelManagement.cjs')

function component(source, overrides = {}, platform = {}) {
  const states = [], effects = [], refs = [], timers = new Map(), timeouts = new Map(), scrolls = [], focusCalls = []
  let cursor = 0, tree, props = {}, focused = null, timerSequence = 0, clock = 0
  const windowStub = { setInterval: callback => { const key = ++timerSequence; timers.set(key, callback); return key }, clearInterval: key => timers.delete(key),
    setTimeout: (callback, delay = 0) => { const key = ++timerSequence; timeouts.set(key, { callback, due: clock + delay }); return key }, clearTimeout: key => timeouts.delete(key), ...platform }
  const within = callback => {
    const previous = global.window
    global.window = windowStub
    try { return callback() } finally { if (previous === undefined) delete global.window; else global.window = previous }
  }
  const jsx = (type, values = {}) => {
    if (typeof type === 'function') return type(values)
    const node = { type, props: values }
    const target = { focus: options => { focused = node; focusCalls.push({ node, options }) }, click: () => {},
      scrollIntoView: options => { scrolls.push({ node, options }) } }
    if (typeof values.ref === 'function') values.ref(target)
    else if (values.ref) values.ref.current = target
    return node
  }
  const react = {
    useState(initial) { const key = cursor++; if (!(key in states)) states[key] = typeof initial === 'function' ? initial() : initial; return [states[key], value => { states[key] = typeof value === 'function' ? value(states[key]) : value }] },
    useRef(initial) { const key = cursor++; return refs[key] ||= { current: initial } },
    useEffect(callback, deps) { const key = cursor++, old = effects[key]; if (!old || !deps || deps.some((value, index) => value !== old.deps[index])) { old?.cleanup?.(); effects[key] = { deps, callback, pending: true } } },
  }
  const icons = new Proxy({}, { get: (_, name) => name === '__esModule' ? true : 'svg' })
  const load = makeLoader({ react, 'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'fragment' },
    'lucide-react': icons, 'react-router-dom': { Link: 'a', Outlet: 'outlet' },
    '@/components/ui/button': { Button: 'button' }, '@/components/ui/input': { Input: 'input' },
    '@/pages/SettingPage/components/menuBar.tsx': ({ menuItem }) => jsx('a', { to: menuItem.path, children: menuItem.name }),
    ...overrides })
  const module = load(source), renderComponent = module.default
  const render = (value = props) => within(() => { props = value; cursor = 0; tree = renderComponent(props); return tree })
  const flush = async () => {
    for (let index = 0; index < 8; index++) {
      within(() => { for (const effect of effects) if (effect?.pending) { effect.pending = false; effect.cleanup = effect.callback() } })
      await new Promise(resolve => setImmediate(resolve))
      render()
    }
    return tree
  }
  return { render, flush, tree: () => tree, focused: () => focused, scrolls: () => [...scrolls], focusCalls: () => [...focusCalls],
    pendingTimeouts: () => timeouts.size, expireTimeouts: async () => { within(() => { const pending = [...timeouts.values()]; timeouts.clear(); pending.forEach(item => item.callback()) }); await flush() },
    advanceTime: async milliseconds => {
      const end = clock + milliseconds
      while (true) {
        const next = [...timeouts.entries()].filter(([, item]) => item.due <= end).sort((a, b) => a[1].due - b[1].due)[0]
        if (!next) break
        clock = next[1].due; timeouts.delete(next[0]); within(next[1].callback); await flush()
      }
      clock = end; await flush()
    },
    tick: async () => { within(() => { for (const callback of timers.values()) callback() }); await flush() },
    unmount: () => within(() => { for (const effect of effects) effect?.cleanup?.() }) }
}

function fixture(initial = [], notes = {}, platform = {}) {
  const calls = [], actions = []
  let operations = initial
  class ErrorType extends Error { constructor(category, uncertain = false) { super(category); this.category = category; this.uncertain = uncertain } }
  const transfer = {
    list: async () => { calls.push('list'); return { operations } },
    publish: async id => { calls.push('publish'); operations = operations.map(item => item.id === id ? { ...item, state: 'completed', result: { saved: true } } : item); return operations.find(item => item.id === id) },
    cancel: async id => { calls.push('cancel'); operations = operations.map(item => item.id === id ? { ...item, state: 'cancelled' } : item) },
    cleanup: async () => { calls.push('cleanup') },
    export: async (id, profile, noteIds) => { calls.push(['export', id, profile, noteIds]) },
    createImport: async id => { calls.push('createImport'); operations = [{ id, kind: 'import', state: 'ready', phase: 'created', request: {}, progress: {}, result: null, error: null }, ...operations] },
    upload: async id => { calls.push('upload'); operations = operations.map(item => item.id === id ? { ...item, state: 'ready', phase: 'uploaded', progress: { archive_sha256: 'synthetic' } } : item); return operations.find(item => item.id === id) },
    validate: async id => { calls.push('validate'); operations = operations.map(item => item.id === id ? { ...item, state: 'ready', phase: 'awaiting_confirmation', progress: { ...item.progress, counts: { notes: 2, revisions: 4, groups: 2, resources: 1 } } } : item) },
    downloadUrl: id => 'http://synthetic/' + id,
  }
  const state = { notes, groups: [], memberships: [], phase: 'ready', refresh: async () => { calls.push('refresh') } }
  const repository = { uploads: async () => ({ uploads: [] }), resumePlan: async (id, body) => { calls.push(['resume', id, body]) } }
  const models = { getSharedModels: async () => { calls.push('models'); return { providers: [{ id: 'local', name: '合成本机配置' }], models: [{ id: 7, provider_id: 'local', model_name: 'synthetic', revision: 'revision-1' }] } } }
  const useRepository = select => select(state)
  useRepository.getState = () => state
  const view = component('components/NoteTransferPanel.tsx', {
    '@/services/noteTransfer': { noteTransfer: transfer },
    '@/services/noteRepository': { RepositoryRequestError: ErrorType, noteRepository: repository },
    '@/services/model': models, '@/store/noteRepository': { useNoteRepository: useRepository },
    '@/store/taskStore': { useTaskStore: select => select({ tasks: [], groups: [], assignments: {}, groupOrder: {} }) },
  }, platform)
  const button = label => nodes(view.tree()).find(item => item.type === 'button' && text(item).trim() === label)
  const checkbox = phrase => {
    const label = nodes(view.tree()).find(item => item.type === 'label' && text(item).includes(phrase))
    return nodes(label).find(item => item.type === 'input' && item.props.type === 'checkbox')
  }
  const tab = label => { const item = nodes(view.tree()).find(row => row.props?.role === 'tab' && text(row).trim() === label); item.props.onClick(); view.render(); return item }
  return { ...view, calls, actions, transfer, repository, models, state, ErrorType, button, checkbox, tab, setOperations: value => { operations = value } }
}

const publicText = tree => {
  if (Array.isArray(tree)) return tree.map(publicText).join(' ')
  if (!tree || typeof tree !== 'object') return text(tree)
  return tree.type === 'details' ? '' : publicText(tree.props?.children)
}
module.exports = { component, fixture, nodes, text, publicText }
