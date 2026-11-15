const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const makeLoader = require('./helpers/loadTypescript.cjs')
const source = name => fs.readFileSync(path.join(__dirname, '../src', name), 'utf8')

function groupsTree(editing, callback, options = {}) {
  let hook = 0
  const noop = () => {}
  const button = Symbol('按钮')
  const trash = Symbol('回收图标')
  const jsx = (type, props) => ({ type, props })
  const state = { tasks: options.tasks || [], groups: [], assignments: {}, groupOrder: {}, moveTasks: noop,
    resetGroupOrder: noop, removeTask: noop, createGroup: noop, renameGroup: noop, deleteGroup: noop, assignTasks: noop }
  const store = selector => selector(state)
  store.getState = () => state
  const load = makeLoader({
    react: { useState: initial => {
      const position = hook++
      return [position === 1 ? options.search || '' : position === 2 ? editing : initial, noop]
    }, useMemo: fn => fn(), useLayoutEffect: noop, useRef: value => ({ current: value }) },
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'fragment' },
    'react-dom': { createPortal: value => value },
    '@/store/taskStore': { useTaskStore: store, UNGROUPED_ID: '__ungrouped__' },
    '@/store/taskStore/persistence': { flushTaskPersistence: async () => {} },
    '@/store/persistenceStatus': { assertPersistenceWritable: noop, persistenceBlocked: () => false },
    '@/hooks/usePersistenceStatus': { usePersistenceStatus: noop },
    '@/components/ui/button.tsx': { Button: button },
    '@/components/ui/checkbox.tsx': { Checkbox: '选择框' },
    'react-hot-toast': { toast: Object.assign(noop, { error: noop, success: noop }) },
    antd: { Modal: '弹窗', Select: '选择', Dropdown: '下拉', Input: '输入', Tooltip: '提示', Checkbox: '选择框' },
    'lucide-react': { Trash2: trash },
    '@/components/LazyImage.tsx': { __esModule: true, default: '合成图片' },
    '../hooks/useHistoryGestures': { useHistoryGestures: () => ({ visual: null, rootRef: { current: null } }) },
  })
  const component = load('pages/HomePage/components/NoteGroups.tsx').default
  const tree = component({ onSelect: noop, selectedId: null, selectedIds: new Set(), onToggleTask: noop,
    onToggleTasks: noop, onClearSelection: noop, onReplaceSelection: noop, onExportSelected: noop,
    selectedCount: 0, exportableCount: 0, failedTotal: 0, onOpenTrash: callback })
  const all = []
  const visit = node => {
    if (Array.isArray(node)) return node.forEach(visit)
    if (!node || typeof node !== 'object') return
    all.push(node)
    visit(node.props?.children)
  }
  visit(tree)
  return { tree, all, button, trash }
}

test('历史顶部保留一个放大标题，删除内部重复整行和多余高度', () => {
  const layout = source('layouts/HomeLayout.tsx')
  const history = source('pages/HomePage/components/History.tsx')
  assert.match(layout, /<h2 className="text-base font-medium text-neutral-900">生成历史<\/h2>/)
  assert.doesNotMatch(history, /<h2[^>]*>生成历史/)
  assert.doesNotMatch(history, /my-4 flex h-\[40px\]/)
  assert.match(layout, /middlePanelRef.current\?\.collapse\(\)/)
  assert.match(layout, /isNarrow \? 'hidden' : 'flex'/)
})

for (const editing of [false, true]) test(`${editing ? '编辑态末尾有图标描边入口' : '浏览态隐藏回收入口'}，不触发其他操作`, () => {
  let opens = 0
  const { tree, all, button, trash } = groupsTree(editing, () => { opens++ })
  assert.equal(tree.props['data-history-mode'], editing ? 'edit' : 'view')
  const found = all.filter(node => node.type === button && node.props['aria-label'] === '打开回收站')
  assert.equal(found.length, editing ? 1 : 0)
  if (!editing) { assert.equal(opens, 0); return }
  assert.equal(found[0].props.variant, 'outline')
  assert.ok(all.some(node => node.type === trash))
  found[0].props.onClick()
  assert.equal(opens, 1)
  const buttons = all.filter(node => node.type === button)
  if (editing) assert.equal(buttons.at(-1), found[0])
})

test('无记录时轻量无框空态填充操作下方剩余空间，不写死窗口高度', () => {
  const { tree, all } = groupsTree(false, () => {})
  const empty = all.find(node => node.props['data-history-empty'] === 'history')
  const list = all.find(node => node.props['data-history-list'] !== undefined)
  assert.ok(empty, '缺少真实空历史提示')
  assert.ok(list, '缺少可填充的列表区域')
  assert.match(tree.props.className, /min-h-full/)
  assert.match(list.props.className, /flex-1/)
  assert.match(list.props.className, /items-center justify-center/)
  assert.doesNotMatch(empty.props.className, /border|bg-neutral|h-\[/)
  assert.ok(all.some(node => node.props.children === '暂无记录'))
  assert.ok(source('pages/HomePage/components/History.tsx').includes('[&>[data-slot=scroll-area-viewport]>div]:h-full'), '历史局部高度链须贯通到列表')
})

const sampleTask = { id: '合成笔记', status: 'SUCCESS', createdAt: '2026-10-22T00:00:00Z',
  formData: { video_url: 'https://example.invalid/synthetic' }, audioMeta: { title: '合成课程', cover_url: '' }, markdown: [] }

test('搜索无匹配时区别于没有历史，不误删或隐藏原记录状态', () => {
  const { all } = groupsTree(false, () => {}, { tasks: [sampleTask], search: '不存在的标题' })
  assert.ok(all.some(node => node.props['data-history-empty'] === 'search'))
  assert.ok(all.some(node => node.props.children === '未找到匹配的笔记'))
  assert.equal(all.some(node => node.props.children === '暂无记录'), false)
})

test('有笔记时不渲染居中空态，保留列表与分组', () => {
  const { all } = groupsTree(false, () => {}, { tasks: [sampleTask] })
  assert.equal(all.some(node => node.props['data-history-empty'] !== undefined), false)
  assert.ok(all.some(node => node.props['data-history-group'] !== undefined))
  const list = all.find(node => node.props['data-history-list'] !== undefined)
  assert.ok(list)
  assert.doesNotMatch(list.props.className, /items-center justify-center/)
})

test('没有项目回调时不显示回收入口，生产语义不扩展', () => {
  const { all, button } = groupsTree(true)
  assert.equal(all.some(node => node.type === button && node.props['aria-label'] === '打开回收站'), false)
  const history = source('pages/HomePage/components/History.tsx')
  assert.match(history, /onOpenTrash=\{isProjectDesktop \? \(\) => setTrashOpen\(true\) : undefined\}/)
})
