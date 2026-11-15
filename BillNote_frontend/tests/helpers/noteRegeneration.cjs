/** 原表单、实际任务Store与状态胶囊的合成宿主，不访问真实配置。 */
const fs = require('node:fs')
const path = require('node:path')
const ts = require('typescript')
const makeLoader = require('./loadTypescript.cjs')
const componentFixture = require('./modelManagement.cjs')

const model = { id: 'model-synthetic', provider_id: 'provider-synthetic', model_name: 'model-synthetic' }
const modelKey = JSON.stringify([model.provider_id, model.model_name])
const sourceTask = (patch = {}) => ({ id: 'note-original-10', generation: 0, status: 'PENDING',
  repository: { headRevisionId: 'old-revision', runId: null, loaded: true,
    source: { status: 'PENDING', attribution: 'unknown', resumeReason: 'evidence_unavailable' } },
  markdown: [{ ver_id: 'old-revision', content: '仅合成旧正文' }],
  audioMeta: { title: '合成课程 P10 主题', video_id: 'BVsynthetic', platform: 'bilibili' },
  formData: { video_url: 'https://www.bilibili.com/video/BVsynthetic?p=10', platform: 'bilibili', quality: 'medium',
    model_name: model.model_name, provider_id: model.provider_id, style: 'minimal', format: [] }, ...patch })

function storeFixture(options = {}) {
  const requests = [], errors = []
  const toast = Object.assign(() => {}, { success() {}, error(value) { errors.push(value) } })
  const persistence = { assertPersistenceWritable() {}, getPersistenceStatus: () => ({ history: { read: 'ready' } }), registerPersistenceRetry() {} }
  const api = { generateNote: async body => { requests.push(structuredClone(body)); return options.generate
    ? options.generate(body) : { generation: 1, queue: { generation: 1, state: 'queued', paused: true } } }, delete_task: async () => ({}) }
  const load = makeLoader({
    'zustand/middleware': { persist: factory => factory },
    '@/services/note.ts': api,
    'react-hot-toast': toast,
    '@/store/chatStore': { useChatStore: { getState: () => ({ trashBlocked: {} }) } },
    '@/store/chatStore/persistence': { flushChatPersistence: async () => {} },
    '@/store/readingPosition': { flushReadingPositions: async () => {}, readingPositions: {} },
    './persistence': { taskStorage: {}, flushTaskPersistence: async () => {}, retryTaskPersistence: async () => {} },
    '../persistenceStatus': persistence,
    '@/utils/apiBase': { isProjectDesktop: options.projectDesktop !== false },
    '@/store/noteRepository': { isNoteRepository: options.repository !== false },
    '@/store/noteRepository/groups': { serverGroups: { enqueue() {}, flush: async () => {} } },
  })
  const store = load('store/taskStore/index.ts').useTaskStore
  const task = sourceTask(options.task)
  store.setState({ tasks: [task], currentTaskId: task.id, groups: [], assignments: {}, groupOrder: {} })
  return { store, task, requests, errors, api, load }
}

function modelStoreFixture(options = {}) {
  const shared = { providers: [
    { id: 'long-internal-provider-a', name: '供应商甲', enabled: 1 },
    { id: 'provider-b', name: '供应商乙', enabled: 1 },
    { id: 'provider-c', name: '供应商丙', enabled: 1 },
  ], models: [
    { id: 1, provider_id: 'long-internal-provider-a', model_name: 'original-model' },
    { id: 2, provider_id: 'provider-b', model_name: 'other-model' },
    { id: 3, provider_id: 'provider-c', model_name: 'original-model' },
  ], defaults: { generation: 1 } }
  const reads = [], saves = []
  const api = { getSharedModels: async () => { reads.push('local-directory'); return options.read
    ? options.read(shared, reads.length) : structuredClone(shared) },
    selectSharedModel: async (business, id) => { saves.push({ business, id }); return options.save
      ? options.save(shared) : structuredClone(shared) } }
  const load = makeLoader({ 'zustand/middleware': { devtools: factory => factory },
    '@/utils/apiBase': { isProjectDesktop: true }, '@/services/model': api })
  const store = load('store/modelStore/index.ts').useModelStore
  return { store, shared, reads, saves, api, load, key: index => JSON.stringify([shared.models[index].provider_id, shared.models[index].model_name]) }
}

function formFixture(options = {}) {
  const current = storeFixture(options)
  const values = { ...current.task.formData, model_name: modelKey }
  const form = { control: {}, getValues: () => values, reset: value => Object.assign(values, value),
    setValue: (key, value) => { values[key] = value }, handleSubmit: submit => () => submit({ ...values }) }
  const proxy = selector => selector ? selector(current.store.getState()) : current.store.getState()
  proxy.getState = current.store.getState
  const localModelReads = []
  const models = { modelList: [model], selectedModel: modelKey, runtimeById: {}, loadRuntime: async () => {}, loadEnabledModels() { localModelReads.push('directory') }, setSelectedModel() {}, showFeatureHint: false, setShowFeatureHint() {} }
  const modelState = () => options.modelFixture?.store.getState() || models
  const useModels = selector => selector ? selector(modelState()) : modelState()
  useModels.getState = modelState
  const ui = (modulePath, names) => [modulePath, Object.fromEntries(names.map(name => [name, name === 'Button' ? 'button' : name]))]
  const overrides = Object.fromEntries([
    ui('@/components/ui/form.tsx', ['Form', 'FormControl', 'FormField', 'FormItem', 'FormLabel', 'FormMessage']),
    ui('@/components/ui/alert.tsx', ['Alert', 'AlertDescription']),
    ui('@/components/ui/tooltip.tsx', ['Tooltip', 'TooltipContent', 'TooltipProvider', 'TooltipTrigger']),
    ui('@/components/ui/checkbox.tsx', ['Checkbox']), ui('@/components/ui/scroll-area.tsx', ['ScrollArea']),
    ui('@/components/ui/button.tsx', ['Button']), ui('@/components/ui/input.tsx', ['Input']),
    ui('@/components/ui/textarea.tsx', ['Textarea']),
    ui('@/components/ui/dialog', ['Dialog', 'DialogContent', 'DialogHeader', 'DialogTitle', 'DialogDescription', 'DialogFooter']),
    ui('@/components/ui/select.tsx', ['Select', 'SelectContent', 'SelectItem', 'SelectTrigger', 'SelectValue']),
  ])
  Object.assign(overrides, {
    'react-hook-form': { useForm: () => form, useWatch: ({ name }) => name === undefined ? values : values[name] },
    'react-router-dom': { useNavigate: () => () => {} },
    'lucide-react': { Info: 'Info', Loader2: 'Loader2', Plus: 'Plus' },
    '@/services/note.ts': current.api,
    '@/store/taskStore': { useTaskStore: proxy }, '@/store/modelStore': { useModelStore: useModels },
    '@/store/noteRepository': { isNoteRepository: options.repository !== false },
    '@/hooks/usePersistenceStatus': { usePersistenceStatus() {} },
    '@/store/persistenceStatus': { persistenceBlocked: () => !!options.saveBlocked },
    '@/utils/apiBase': { isProjectDesktop: options.projectDesktop !== false },
    '@/services/model': options.modelFixture?.api || { selectSharedModel: async () => {} },
    '@/services/model.ts': { fetchModels: async () => [] },
    '@/services/upload.ts': { uploadFile: async () => { throw new Error('不应上传') } },
    './TaskQueueControls': { default: 'TaskQueueControls' },
    '@/constant/note.ts': { noteStyles: [], noteFormats: [], videoPlatforms: [] },
    'react-hot-toast': Object.assign(() => {}, { error() {}, success() {} }),
  })
  const component = componentFixture('pages/HomePage/components/NoteForm.tsx', overrides)
  function nodes(tree) {
    if (Array.isArray(tree)) return tree.flatMap(item => nodes(item))
    if (!tree || typeof tree !== 'object') return []
    if (typeof tree.type === 'function' && tree.type.name === 'FormButton') return nodes(tree.type(tree.props))
    return [tree, ...nodes(tree.props?.children)]
  }
  const render = () => component.render()
  const modelTree = () => nodes(component.tree()).find(node => node.type === 'FormField' && node.props.name === 'model_name')
    ?.props.render({ field: { value: values.model_name, onChange: value => { values.model_name = value }, name: 'model_name' } })
  return { ...current, render, tree: () => component.tree(), flush: component.flush, values, nodes, localModelReads,
    primary: () => nodes(component.tree()).find(node => node.type === 'button' && node.props.type === 'submit'),
    submit: () => nodes(component.tree()).find(node => node.type === 'form').props.onSubmit(),
    modelSelect: () => componentFixture.nodes(modelTree()).find(node => node.type === 'Select'),
    modelOptions: () => componentFixture.nodes(modelTree()).filter(node => node.type === 'SelectItem'),
    selectedText: () => componentFixture.text(componentFixture.nodes(modelTree()).find(node => node.type === 'SelectValue')),
    modelText: () => componentFixture.text(modelTree()), text: componentFixture.text }
}

function badge(task) {
  const filename = path.join(__dirname, '../../src/pages/HomePage/components/NoteGroups.tsx')
  const text = fs.readFileSync(filename, 'utf8')
  const tree = ts.createSourceFile(filename, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  let expression
  function visit(node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(tree) === 'statusBadge') expression = node.initializer.getText(tree)
    ts.forEachChild(node, visit)
  }
  visit(tree)
  if (!expression) throw new Error('状态胶囊未找到')
  const compiled = ts.transpileModule(`const Tooltip = 'tooltip'; export const statusBadge = ${expression}`, {
    fileName: 'badge.tsx', compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  }).outputText
  const controls = makeLoader()('pages/HomePage/utils/taskControl.ts')
  const jsx = (type, props) => ({ type, props: props || {} })
  const mod = { exports: {} }
  new Function('require', 'module', 'exports', 'isSourceOnlyTask', compiled)(() => ({ jsx, jsxs: jsx }), mod, mod.exports, controls.isSourceOnlyTask)
  return componentFixture.text(mod.exports.statusBadge(task))
}

module.exports = { sourceTask, storeFixture, formFixture, badge, makeLoader, modelStoreFixture }
