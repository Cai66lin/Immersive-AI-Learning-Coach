const test = require('node:test')
const assert = require('node:assert/strict')
const { selectionFixture, nodes, text, pure } = require('./helpers/noteExportSelection.cjs')
const { fixture } = require('./helpers/noteTransferSettings.cjs')

const notes = [
  { id: 'note-a1', title: '第一课', fullTitle: '合成教程 第一课', searchText: '合成教程 第一课 P1' },
  { id: 'note-a2', title: '第二课', fullTitle: '合成教程 第二课', searchText: '合成教程 第二课 P2' },
  { id: 'note-b1', title: '另一篇', searchText: '另一篇 P3' },
]
const groups = [{ id: 'group-a', name: '课程A', ids: ['note-a1', 'note-a2'] },
  { id: 'group-b', name: '课程B', ids: ['note-b1'] }]

test('空白标题优先回退已有来源，未完成项保留且输入元数据不改写', () => {
  const source = {
    first: { id: 'first', head: null, metadata: { audio_meta: { title: ' \t ' } }, provenance: { payload: { title: '已有来源标题' } } },
    second: { id: 'second', head: null, metadata: { form: { video_url: 'https://synthetic/BV123?p=28' } } },
    third: { id: 'third-12345678', head: null, metadata: {} },
  }
  const before = structuredClone(source)
  const result = pure().exportNoteRows(source, [], [])
  assert.deepEqual(result.map(row => row.title), ['已有来源标题', 'P28', '未命名笔记'])
  assert.match(result[2].hint, /12345678/)
  assert.ok(result.every(row => row.title.trim() && row.hint.includes('尚无已保存成果')))
  assert.deepEqual(source, before)
})

test('组内展示名复用已有去前缀结果，完整标题仍可搜索和查看', () => {
  const title = '完整课程 P7 本节主题'
  const task = { id: 'note', audioMeta: { title }, formData: {} }
  const result = pure().exportNoteRows({ note: { id: 'note', head: 'revision', metadata: { audio_meta: { title } } } },
    [task], [{ id: 'group', name: '完整课程', members: [{ task, label: 'P7 本节主题' }] }])
  assert.equal(result[0].title, 'P7 本节主题')
  assert.equal(result[0].fullTitle, title)
  assert.match(result[0].searchText, /完整课程/)
})

test('沿用既有组内顺序与稳定ID，不将尚未同步归属的笔记猜入其他组', () => {
  const result = pure().exportSelectionGroups(notes, [{ id: 'group', name: '组', ids: ['note-a2', 'note-a1', 'note-a2'] }])
  assert.deepEqual(result[0].members.map(row => row.id), ['note-a2', 'note-a1'])
  assert.equal(result[1].name, '分组信息待同步')
  assert.deepEqual(result[1].members.map(row => row.id), ['note-b1'])
})

test('默认折叠；展开只改变显示，不自动勾选或提交', () => {
  const view = selectionFixture({ notes, groups })
  assert.equal(nodes(view.tree()).filter(row => row.props?.['data-note-id']).length, 0)
  view.expand('group-a')
  assert.equal(nodes(view.tree()).filter(row => row.props?.['data-note-id']).length, 2)
  assert.deepEqual(view.selected(), [])
  assert.deepEqual(view.changes, [])
})

test('仅匹配组选增减可见搜索范围，隐藏项与跨组已选保持', () => {
  const view = selectionFixture({ notes, groups, selected: ['note-a2', 'note-b1'] })
  view.search('P1')
  assert.equal(nodes(view.tree()).filter(row => row.props?.['data-note-id']).length, 1)
  view.toggle('group-a', true)
  assert.deepEqual(view.selected(), ['note-a2', 'note-b1', 'note-a1'])
  view.toggle('group-a', false)
  assert.deepEqual(view.selected(), ['note-a2', 'note-b1'])
  assert.match(text(view.group('group-a')), /匹配 1 \/ 共 2 篇 · 已选 1 篇/)
})

test('组复选框三态准确，空搜索整组选与取消保持其他分组', () => {
  const view = selectionFixture({ notes, groups, selected: ['note-a1', 'note-b1'] })
  assert.equal(view.scope('group-a').props['aria-checked'], 'mixed')
  view.toggle('group-a', true)
  assert.equal(view.scope('group-a').props.checked, true)
  view.toggle('group-a', false)
  assert.deepEqual(view.selected(), ['note-b1'])
})

test('全选当前匹配项去重且不移除隐藏已选', () => {
  const view = selectionFixture({ notes, groups, selected: ['note-b1'] })
  view.search('第一课'); view.toggle('all', true)
  assert.deepEqual(view.selected(), ['note-b1', 'note-a1'])
  view.toggle('all', true)
  assert.deepEqual(view.selected(), ['note-b1', 'note-a1'])
  view.toggle('all', false)
  assert.deepEqual(view.selected(), ['note-b1'])
})

test('搜索自动展开命中组，清空后恢复先前展开，折叠不清空选择', () => {
  const view = selectionFixture({ notes, groups, selected: ['note-b1'] })
  view.expand('group-a'); view.search('另一篇')
  assert.equal(nodes(view.group('group-b')).find(row => 'aria-expanded' in row.props).props['aria-expanded'], true)
  view.expand('group-b')
  assert.equal(nodes(view.group('group-b')).find(row => 'aria-expanded' in row.props).props['aria-expanded'], false)
  view.search('')
  assert.equal(nodes(view.group('group-a')).find(row => 'aria-expanded' in row.props).props['aria-expanded'], true)
  assert.equal(nodes(view.group('group-b')).find(row => 'aria-expanded' in row.props).props['aria-expanded'], false)
  assert.deepEqual(view.selected(), ['note-b1'])
})

test('搜索可匹配分组名，查看已选与清空均为明确的本地操作', () => {
  const view = selectionFixture({ notes, groups, selected: ['note-a2', 'note-b1'] })
  view.search('课程A')
  assert.equal(nodes(view.tree()).filter(row => row.props?.['data-note-id']).length, 2)
  view.button('查看已选').props.onClick(); view.render()
  assert.deepEqual(nodes(view.tree()).filter(row => row.props?.['data-note-id']).map(row => row.props['data-note-id']), ['note-a2'])
  view.button('清空选择').props.onClick(); view.render()
  assert.deepEqual(view.selected(), [])
  view.button('返回全部').props.onClick(); view.search('')
  assert.match(text(view.tree()), /已选 0 篇笔记/)
})

test('无匹配和失效已选有明确提示，不自动清空或替换身份', () => {
  const view = selectionFixture({ notes, groups, selected: ['note-a1'] })
  view.search('无此主题')
  assert.match(text(view.tree()), /没有匹配的笔记或分组/)
  assert.equal(view.scope('all').props.disabled, true)
  assert.deepEqual(view.selected(), ['note-a1'])
  view.search(''); view.setNotes(notes.filter(row => row.id !== 'note-a1'))
  assert.match(text(view.tree()), /1 篇已选笔记暂不可用/)
  assert.deepEqual(view.selected(), ['note-a1'])
})

test('同名笔记按ID独立选择，繁长名称与统一控件保留可访问名称', () => {
  const title = '很长的合成名称'.repeat(60)
  const value = [{ id: 'first', title }, { id: 'second', title }]
  const view = selectionFixture({ notes: value, groups: [{ id: 'long', name: title, ids: ['first', 'second'] }] })
  view.expand('long'); view.toggle('second', true)
  assert.deepEqual(view.selected(), ['second'])
  for (const row of nodes(view.tree()).filter(row => row.type === 'input' && row.props.type === 'checkbox')) {
    assert.match(row.props.className, /h-4 w-4 shrink-0/)
    assert.ok(row.props['aria-label'])
  }
  assert.ok(nodes(view.tree()).some(row => row.props?.title === title && row.props.className.includes('line-clamp-2')))
  assert.ok(nodes(view.tree()).some(row => row.props?.className?.includes('overflow-x-hidden')))
})

test('大量合成笔记仍能搜索唯一条目，默认不展开全部笔记行', () => {
  const many = Array.from({ length: 1500 }, (_, index) => ({ id: `large-${index}`, title: `章节 ${index}`, searchText: `唯一码-${index}-结束` }))
  const list = Array.from({ length: 10 }, (_, index) => ({ id: `g-${index}`, name: `分组${index}`, ids: many.slice(index * 150, index * 150 + 150).map(row => row.id) }))
  const view = selectionFixture({ notes: many, groups: list })
  assert.equal(nodes(view.tree()).filter(row => row.props?.['data-note-id']).length, 0)
  view.search('唯一码-1137-结束')
  assert.deepEqual(nodes(view.tree()).filter(row => row.props?.['data-note-id']).map(row => row.props['data-note-id']), ['large-1137'])
  view.toggle('all', true)
  assert.deepEqual(view.selected(), ['large-1137'])
})

test('搜索输入的回车不提交，Escape清空搜索并保留已选', () => {
  const view = selectionFixture({ notes, groups, selected: ['note-a2'] })
  view.search('P1')
  const input = nodes(view.tree()).find(row => row.type === 'input' && row.props.type === 'search')
  input.props.onKeyDown({ key: 'Enter', preventDefault() {} }); view.render()
  assert.deepEqual(view.changes, [])
  let prevented = false
  input.props.onKeyDown({ key: 'Escape', preventDefault() { prevented = true } }); view.render()
  assert.equal(prevented, true)
  assert.deepEqual(view.selected(), ['note-a2'])
  assert.equal(nodes(view.tree()).find(row => row.type === 'input' && row.props.type === 'search').props.value, '')
})

test('空分组显示且不可勾选，忙碌时选择及清空保持禁用', () => {
  const empty = selectionFixture({ notes: [], groups: [{ id: 'empty', name: '空组', ids: [] }] })
  assert.equal(empty.scope('empty').props.disabled, true)
  empty.expand('empty'); assert.match(text(empty.tree()), /此分组暂无笔记/)
  const busy = selectionFixture({ notes, groups, selected: ['note-a1'], busy: true })
  assert.equal(busy.scope('all').props.disabled, true)
  assert.equal(busy.scope('group-a').props.disabled, true)
  assert.equal(busy.button('清空选择').props.disabled, true)
})

test('真实资料面板接树后，搜索展开选择不触发导出，明确按钮才提交精确ID', async () => {
  const view = fixture([], { synthetic: { id: 'synthetic', head: 'revision', metadata: { audio_meta: { title: '' } }, provenance: { payload: { title: '合成来源标题' } } } })
  view.render(); await view.flush(); view.tab('导出笔记')
  const label = nodes(view.tree()).find(row => row.type === 'label' && text(row).trim() === '选择笔记或分组')
  nodes(label).find(row => row.type === 'input').props.onChange(); view.render()
  nodes(view.tree()).find(row => row.type === 'input' && row.props.type === 'search').props.onChange({ target: { value: '合成来源' } }); view.render()
  assert.match(text(view.tree()), /合成来源标题/)
  nodes(view.tree()).find(row => row.type === 'input' && row.props['data-selection-scope'] === 'all').props.onChange({ target: { checked: true } }); view.render()
  assert.deepEqual(view.calls, ['list'])
  await view.button('创建导出文件').props.onClick(); await view.flush()
  const writes = view.calls.filter(row => Array.isArray(row) && row[0] === 'export')
  assert.equal(writes.length, 1)
  assert.equal(writes[0][2], 'complete')
  assert.deepEqual(writes[0][3], ['synthetic'])
})
