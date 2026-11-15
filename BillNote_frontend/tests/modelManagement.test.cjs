const test = require('node:test')
const assert = require('node:assert/strict')
const fixture = require('./helpers/modelManagement.cjs')
const { nodes, text } = fixture

test('供应商读取失败保留旧列表，既有调用方不会收到未处理拒绝', async () => {
  const makeLoader = require('./helpers/loadTypescript.cjs')
  const load = makeLoader({ '@/services/model.ts': { getProviderList: async () => { throw new Error('合成失败') } } })
  const store = load('store/providerStore/index.ts').useProviderStore
  store.setState({ provider: [{ id: 'synthetic', name: '合成原配置' }] })
  await store.getState().fetchProviderList()
  assert.equal(store.getState().provider[0].name, '合成原配置')
  assert.match(store.getState().error, /供应商目录读取失败/)
})

test('未填写新密钥时不发送空值覆盖原配置', async () => {
  const makeLoader = require('./helpers/loadTypescript.cjs')
  const calls = []
  const load = makeLoader({ '@/services/model.ts': { getProviderList: async () => [],
    updateProviderById: async value => calls.push(value) } })
  const store = load('store/providerStore/index.ts').useProviderStore
  store.setState({ provider: [{ id: 'synthetic', apiKey: '••••••••', baseUrl: 'https://synthetic.invalid' }] })
  await store.getState().updateProvider({ id: 'synthetic', apiKey: '', name: '合成名称' })
  assert.equal(calls[0].api_key, undefined)
})

test('切换供应商只读本地；明确刷新一次且失败保留旧列表', async () => {
  const calls = []
  let fail = false
  const props = { providerId: 'a', saved: [{ id: 1, model_name: '已存模型' }], selected: '', onSelect() {}, onSaved: async () => {} }
  const page = fixture('components/Form/modelForm/ModelSelector.tsx', { '@/services/model': {
    fetchModels: async id => { calls.push(id); return fail ? { models: [{ id: '参考模型' }], source: 'reference', error: 'failed' }
      : { models: [{ id: '远端模型' }], source: 'remote', remote_succeeded: true } },
    addModel: async () => {},
  } })
  page.render(props); await page.flush()
  assert.equal(calls.length, 0)
  const refresh = () => nodes(page.tree()).find(node => node.type === 'button' && /刷新模型/.test(text(node)))
  refresh().props.onClick(); refresh().props.onClick(); await page.flush()
  assert.equal(calls.length, 1)
  nodes(page.tree()).find(node => node.type === 'input').props.onFocus()
  await page.flush()
  assert.match(text(page.tree()), /远端模型/)
  fail = true
  refresh().props.onClick(); await page.flush()
  assert.match(text(page.tree()), /远端模型/)
  assert.match(text(page.tree()), /内置参考.*未验证/)
  assert.match(text(page.tree()), /模型列表刷新失败/)
  page.render({ ...props, providerId: 'b' }); await page.flush()
  assert.equal(calls.length, 2)
  assert.doesNotMatch(text(page.tree()), /远端模型/)
})

function editableSelector({ saved = [], selected = '', ...service } = {}) {
  const calls = []
  const props = { providerId: 'synthetic-a', saved, selected,
    onSelect(value) { props.selected = value }, onSaved: async () => {} }
  const page = fixture('components/Form/modelForm/ModelSelector.tsx', { '@/services/model': {
    fetchModels: async id => { calls.push(['refresh', id]); return { models: [], source: 'remote', remote_succeeded: true } },
    addModel: async value => { calls.push(['save', value]) }, ...service,
  } })
  page.render(props)
  const input = () => nodes(page.tree()).find(node => node.type === 'input' && node.props.role === 'combobox')
  const options = () => nodes(page.tree()).filter(node => node.props.role === 'option')
  const key = (value, extra = {}) => {
    let prevented = false
    input().props.onKeyDown({ key: value, preventDefault() { prevented = true }, nativeEvent: {}, ...extra })
    return prevented
  }
  return { page, props, calls, input, options, key }
}

test('模型选择只保留一个可编辑输入，选择和自定义共用值', async () => {
  const f = editableSelector()
  await f.page.flush()
  assert.equal(nodes(f.page.tree()).filter(node => node.type === 'input').length, 1)
  assert.equal(f.input().props['aria-label'], '选择模型')
  assert.match(f.input().props.placeholder, /选择或输入模型/)
  assert.doesNotMatch(text(f.page.tree()), /手填准确|备用/)
  f.input().props.onChange({ target: { value: 'synthetic-custom' } })
  await f.page.flush()
  assert.equal(f.input().props.value, 'synthetic-custom')
  assert.match(text(f.page.tree()), /自定义.*未验证/)
  assert.deepEqual(f.calls, [])
})

test('同一输入框筛选并选择已有模型，无隐式刷新或保存', async () => {
  const f = editableSelector({ saved: [{ model_name: 'alpha-model' }, { model_name: 'beta-model' }] })
  await f.page.flush()
  f.input().props.onFocus(); await f.page.flush()
  assert.equal(f.options().length, 2)
  f.input().props.onChange({ target: { value: 'beta' } }); await f.page.flush()
  assert.equal(f.options().length, 1)
  assert.match(text(f.options()[0]), /beta-model.*已保存/)
  f.options()[0].props.onClick(); await f.page.flush()
  assert.equal(f.input().props.value, 'beta-model')
  assert.equal(f.input().props['aria-expanded'], false)
  assert.deepEqual(f.calls, [])
})

test('无匹配与失焦保留自定义模型，回车不隐式保存', async () => {
  const f = editableSelector()
  await f.page.flush()
  f.input().props.onChange({ target: { value: ' custom-model ' } }); await f.page.flush()
  assert.equal(f.options().length, 0)
  assert.match(text(f.page.tree()), /无匹配模型/)
  assert.equal(f.key('Enter'), true); await f.page.flush()
  assert.equal(f.input().props.value, ' custom-model ')
  assert.deepEqual(f.calls, [])
  const container = nodes(f.page.tree()).find(node => node.props.onBlur)
  container.props.onBlur({ currentTarget: { contains: () => false }, relatedTarget: null })
  await f.page.flush()
  assert.equal(f.input().props.value, ' custom-model ')
  const save = nodes(f.page.tree()).find(node => node.type === 'button' && text(node) === '保存模型')
  save.props.onClick(); await f.page.flush()
  assert.deepEqual(f.calls, [['save', { provider_id: 'synthetic-a', model_name: 'custom-model' }]])
})

test('方向键和回车仅确认候选，Esc与Tab收起不清空输入', async () => {
  const f = editableSelector({ saved: [{ model_name: 'first' }, { model_name: 'second' }] })
  await f.page.flush()
  assert.equal(f.key('ArrowDown'), true); await f.page.flush()
  assert.equal(f.input().props['aria-expanded'], true)
  assert.equal(f.options()[0].props['aria-selected'], true)
  f.key('ArrowDown'); await f.page.flush()
  assert.equal(f.options()[1].props['aria-selected'], true)
  f.key('ArrowUp'); await f.page.flush()
  f.key('Enter'); await f.page.flush()
  assert.equal(f.input().props.value, 'first')
  f.input().props.onFocus(); await f.page.flush()
  f.key('Escape'); await f.page.flush()
  assert.equal(f.input().props['aria-expanded'], false)
  f.input().props.onFocus(); await f.page.flush()
  assert.equal(f.key('Tab'), false); await f.page.flush()
  assert.equal(f.input().props['aria-expanded'], false)
  assert.equal(f.input().props.value, 'first')
  assert.deepEqual(f.calls, [])
})

test('中文输入法确认不被当作下拉选择或保存', async () => {
  const f = editableSelector({ saved: [{ model_name: '中文模型' }] })
  await f.page.flush()
  f.input().props.onFocus(); await f.page.flush()
  f.input().props.onCompositionStart()
  assert.equal(f.key('Enter'), false)
  assert.equal(f.key('ArrowDown', { nativeEvent: { isComposing: true } }), false)
  await f.page.flush()
  assert.equal(f.input().props['aria-expanded'], true)
  assert.equal(f.input().props.value, '')
  f.input().props.onCompositionEnd()
  f.key('ArrowDown'); await f.page.flush()
  f.key('Enter'); await f.page.flush()
  assert.equal(f.input().props.value, '中文模型')
  assert.deepEqual(f.calls, [])
})

test('展开按钮和候选内焦点切换不清空输入或隐式操作', async () => {
  const f = editableSelector({ selected: 'saved-model', saved: [{ model_name: 'saved-model' }] })
  await f.page.flush()
  const toggle = () => nodes(f.page.tree()).find(node => node.type === 'button' && /模型列表/.test(node.props['aria-label'] || ''))
  toggle().props.onClick(); await f.page.flush()
  assert.equal(f.input().props['aria-expanded'], true)
  const container = nodes(f.page.tree()).find(node => node.props.onBlur)
  container.props.onBlur({ currentTarget: { contains: () => true }, relatedTarget: {} })
  await f.page.flush()
  assert.equal(f.input().props['aria-expanded'], true)
  let prevented = false
  f.options()[0].props.onMouseDown({ preventDefault() { prevented = true } })
  assert.equal(prevented, true)
  toggle().props.onClick(); await f.page.flush()
  assert.equal(f.input().props['aria-expanded'], false)
  assert.equal(f.input().props.value, 'saved-model')
  assert.deepEqual(f.calls, [])
})

test('切换供应商后迟到刷新不能覆盖新供应商输入或列表', async () => {
  let finish
  const f = editableSelector({ fetchModels: () => new Promise(resolve => { finish = resolve }) })
  await f.page.flush()
  const refresh = nodes(f.page.tree()).find(node => node.type === 'button' && /刷新模型/.test(text(node)))
  refresh.props.onClick(); await f.page.flush()
  f.props.providerId = 'synthetic-b'; f.props.selected = ''
  f.page.render(f.props); await f.page.flush()
  f.input().props.onChange({ target: { value: 'new-custom' } }); await f.page.flush()
  finish({ models: [{ id: 'old-model' }], source: 'remote', remote_succeeded: true })
  await f.page.flush()
  assert.equal(f.input().props.value, 'new-custom')
  assert.doesNotMatch(text(f.page.tree()), /old-model|远端列表已刷新/)
})

test('保存失败保留输入且连点只请求一次', async () => {
  let saves = 0
  const f = editableSelector({ selected: 'synthetic-custom', addModel: async () => { saves++; throw new Error('合成失败') } })
  await f.page.flush()
  const save = nodes(f.page.tree()).find(node => node.type === 'button' && text(node) === '保存模型')
  save.props.onClick(); save.props.onClick(); await f.page.flush()
  assert.equal(saves, 1)
  assert.equal(f.input().props.value, 'synthetic-custom')
})

test('当前界面及相关注释统一称模型，不保留型号文案', () => {
  const fs = require('node:fs'), path = require('node:path')
  for (const file of ['src/components/Form/modelForm/ModelSelector.tsx', 'src/components/Form/modelForm/Form.tsx',
    'src/pages/SettingPage/LearningModelRoutes.tsx', '../backend/app/services/model.py']) {
    assert.doesNotMatch(fs.readFileSync(path.resolve(__dirname, '..', file), 'utf8'), /型号/)
  }
})

test('综合测试使用当前新密钥与明确所选模型，不默认首项、不保存', async () => {
  const calls = [], saves = []
  const store = { loadProviderById: async () => ({ name: '合成供应商', baseUrl: 'https://synthetic.invalid', apiKey: '••••••••', keyConfigured: true }),
    updateProvider: async value => saves.push(value), addNewProvider: async value => saves.push(value) }
  const page = fixture('components/Form/modelForm/Form.tsx', {
    'react-router-dom': { useParams: () => ({ id: 'synthetic' }), useNavigate: () => () => {} },
    '@/store/providerStore': { useProviderStore: selector => selector ? selector(store) : store },
    '@/utils/apiBase': { isProjectDesktop: true }, './ModelSelector': { ModelSelector: 'selector' },
    '@/services/model': { fetchEnableModelById: async () => [{ id: 1, model_name: '不应默认测首项' }], deleteModelById: async () => {},
      testConnection: async value => { calls.push(value); return { passed: true, response: 'passed', tools: 'passed', elapsed_ms: 1, requests: 1 } } },
  })
  page.render(); await page.flush()
  assert.equal(calls.length, 0)
  const password = () => nodes(page.tree()).find(node => node.type === 'input' && node.props.type === 'password')
  assert.equal(password().props.placeholder, '••••••••••••')
  assert.equal(password().props.value, '')
  password().props.onChange({ target: { value: 'synthetic-new-key' } })
  nodes(page.tree()).find(node => node.type === 'selector').props.onSelect('准确所选模型')
  await page.flush()
  const previous = global.confirm
  global.confirm = () => true
  try {
    const button = nodes(page.tree()).find(node => node.type === 'button' && /综合测试/.test(text(node)))
    button.props.onClick(); button.props.onClick(); await page.flush()
  }
  finally { global.confirm = previous }
  assert.equal(calls.length, 1)
  assert.equal(calls[0].model, '准确所选模型')
  assert.equal(calls[0].api_key, 'synthetic-new-key')
  assert.equal(saves.length, 0)
  assert.match(text(page.tree()), /综合测试通过/)
  nodes(page.tree()).find(node => node.type === 'selector').props.onSelect('另一模型')
  await page.flush()
  assert.doesNotMatch(text(page.tree()), /综合测试通过/)
  assert.equal(calls.length, 1)
})

test('单个工具失败只作提示，保存不依赖通过状态', () => {
  const fs = require('node:fs'), path = require('node:path')
  const form = fs.readFileSync(path.join(__dirname, '../src/components/Form/modelForm/Form.tsx'), 'utf8')
  assert.match(form, /部分失败/)
  assert.match(form, /未验证/)
  const saveButton = form.slice(form.indexOf('<Button type="submit"'), form.indexOf('</form>'))
  assert.doesNotMatch(saveButton, /test\?\.|test\.passed/)
  assert.doesNotMatch(form, /models\[0\]/)
})

test('切换供应商未读成功时禁止把上一项表单保存到新供应商', async () => {
  const saves = []
  let id = 'first'
  const store = { loadProviderById: async requested => {
    if (requested !== 'first') throw new Error('合成读取失败')
    return { name: '原供应商', baseUrl: 'https://synthetic.invalid', apiKey: '••••••••' }
  }, updateProvider: async value => saves.push(value) }
  const page = fixture('components/Form/modelForm/Form.tsx', {
    'react-router-dom': { useParams: () => ({ id }), useNavigate: () => () => {} },
    '@/store/providerStore': { useProviderStore: selector => selector ? selector(store) : store },
    '@/utils/apiBase': { isProjectDesktop: true }, './ModelSelector': { ModelSelector: 'selector' },
    '@/services/model': { fetchEnableModelById: async () => [] },
  })
  page.render(); await page.flush()
  id = 'unread'
  page.render(); await page.flush()
  const button = nodes(page.tree()).find(node => node.type === 'button' && node.props.type === 'submit')
  assert.equal(button.props.disabled, true)
  nodes(page.tree()).find(node => node.type === 'form').props.onSubmit({ preventDefault() {} })
  await page.flush()
  assert.equal(saves.length, 0)
})
test('实际模型Store：迟到读取不能覆盖新选择，较早请求也不能覆盖较新列表', async () => {
  const { modelStoreFixture } = require('./helpers/noteRegeneration.cjs')
  let finish
  const f = modelStoreFixture({ read: (shared, count) => count === 1 ? structuredClone(shared)
    : new Promise(resolve => { finish = resolve }) })
  await f.store.getState().loadEnabledModels()
  const pending = f.store.getState().loadEnabledModels()
  f.store.getState().setSelectedModel(f.key(1))
  finish(structuredClone(f.shared))
  await pending
  assert.equal(f.store.getState().selectedModel, f.key(1))
  const waiting = []
  const later = modelStoreFixture({ read: () => new Promise(resolve => waiting.push(resolve)) })
  const first = later.store.getState().loadEnabledModels()
  const second = later.store.getState().loadEnabledModels()
  waiting[1]({ ...structuredClone(later.shared), models: [later.shared.models[1]], defaults: { generation: 2 } })
  await second
  waiting[0](structuredClone(later.shared))
  await first
  assert.deepEqual(later.store.getState().modelList.map(row => row.id), ['2'])
  assert.equal(later.store.getState().selectedModel, later.key(1))
})

test('本地模型列表读取失败保留已有选择与候选，不创建测试或远端刷新', async () => {
  const { modelStoreFixture } = require('./helpers/noteRegeneration.cjs')
  const f = modelStoreFixture({ read: (shared, count) => {
    if (count > 1) throw new Error('合成本地目录暂不可读')
    return structuredClone(shared)
  } })
  await f.store.getState().loadEnabledModels()
  f.store.getState().setSelectedModel(f.key(1))
  const old = f.store.getState().modelList
  await f.store.getState().loadEnabledModels()
  assert.equal(f.store.getState().modelList, old)
  assert.equal(f.store.getState().selectedModel, f.key(1))
  assert.deepEqual(f.saves, [])
})

test('清空模型Store后旧在途列表不可重新填回；移除已选模型不自动换默认', async () => {
  const { modelStoreFixture } = require('./helpers/noteRegeneration.cjs')
  let finish
  const f = modelStoreFixture({ read: (shared, count) => count === 1 ? structuredClone(shared)
    : new Promise(resolve => { finish = resolve }) })
  await f.store.getState().loadEnabledModels()
  const pending = f.store.getState().loadEnabledModels()
  f.store.getState().clearModels()
  finish(structuredClone(f.shared))
  await pending
  assert.deepEqual(f.store.getState().modelList, [])
  assert.equal(f.store.getState().selectedModel, '')
  const removed = modelStoreFixture()
  await removed.store.getState().loadEnabledModels()
  removed.store.getState().setSelectedModel(removed.key(1))
  removed.shared.models = removed.shared.models.filter(row => row.id !== 2)
  await removed.store.getState().loadEnabledModels()
  assert.equal(removed.store.getState().selectedModel, '')
})

