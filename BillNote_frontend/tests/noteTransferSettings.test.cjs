const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const { component, fixture, nodes, text, publicText } = require('./helpers/noteTransferSettings.cjs')
const source = value => readFileSync(path.join(__dirname, '../src', value), 'utf8')
const operation = (state, changes = {}) => ({ id: 'synthetic-import', kind: 'import', state, phase: 'awaiting_confirmation', request: {},
  progress: { counts: { notes: 2, revisions: 4, groups: 2, resources: 1 }, archive_sha256: 'synthetic' }, result: null, error: null, ...changes })

test('首次确认立即显示等待，受理准备期间只核对同一操作而不再发布', async () => {
  const view = fixture([operation('ready')])
  let accepted
  view.transfer.publish = async () => { view.calls.push('publish'); return new Promise(resolve => { accepted = resolve }) }
  view.render(); await view.flush()
  view.checkbox('已核对内容与差异').props.onChange({ target: { checked: true } });view.render()
  const publish = view.button('确认导入').props.onClick
  const running = publish();view.render()
  await publish()
  assert.match(publicText(view.tree()), /正在提交导入确认/)
  assert.equal(view.calls.filter(value => value === 'publish').length, 1)
  const working = operation('working', { phase: 'preparing_publication' })
  view.setOperations([working]);accepted(working)
  await running;await view.flush()
  assert.match(publicText(view.tree()), /正在准备保存导入资料/)
  await view.tick()
  assert.equal(view.calls.filter(value => value === 'publish').length, 1)
  view.setOperations([operation('completed', { phase: 'completed', result: { saved: true } })])
  await view.tick();assert.match(publicText(view.tree()), /导入完成/)
  view.unmount()
})

test('项目设置侧栏独立入口，生产菜单不增加项目资料功能', () => {
  for (const project of [true, false]) {
    const view = component('pages/SettingPage/Menu.tsx', { '@/utils/apiBase': { isProjectDesktop: project } })
    view.render()
    const entries = nodes(view.tree()).filter(item => item.type === 'a' && item.props.to === '/settings/data')
    assert.equal(entries.length, project ? 1 : 0)
    if (project) assert.equal(text(entries[0]), '笔记导入导出')
  }
  const app = source('App.tsx'), model = source('pages/SettingPage/Model.tsx')
  assert.match(app, /<Route path="data" element={<ProjectData\s*\/>}\s*\/>/)
  assert.match(app, /<Navigate to="\/settings\/data" replace\s*\/>/)
  assert.doesNotMatch(model, /项目资料导入|\/project-data/)
})

test('页面留在设置内容区，默认导入且主线不展示技术编号或英文阶段', async () => {
  const view = fixture([operation('ready')])
  view.render(); await view.flush()
  assert.equal(nodes(view.tree()).find(item => item.props?.role === 'tab' && item.props['aria-selected']).props.children.includes('导入笔记'), true)
  assert.equal(nodes(view.tree()).some(item => item.props?.className?.includes('overflow-y-auto')), true)
  assert.match(publicText(view.tree()), /选择文件.*核对内容.*确认导入/)
  assert.doesNotMatch(publicText(view.tree()), /synthetic-import|awaiting_confirmation|后端统一仓库是唯一权威|ZIP64/)
  assert.equal(nodes(view.tree()).some(item => item.type === 'a' && item.props.to === '/learning'), false)
  assert.deepEqual(view.calls, ['list'])
})

test('选文件不发送请求，明确检查后只走一次创建上传预检且不会发布', async () => {
  const view = fixture()
  view.render(); await view.flush()
  const input = nodes(view.tree()).find(item => item.type === 'input' && item.props.type === 'file')
  input.props.onChange({ target: { files: [{ name: '合成.zip', size: 1024 }] } }); view.render()
  assert.deepEqual(view.calls, ['list'])
  const pending = view.button('检查资料包').props.onClick()
  view.render()
  assert.equal(view.button('正在检查…').props.disabled, true)
  await pending; await view.flush()
  assert.equal(view.calls.filter(item => item === 'createImport').length, 1)
  assert.equal(view.calls.filter(item => item === 'upload').length, 1)
  assert.equal(view.calls.filter(item => item === 'validate').length, 1)
  assert.equal(view.calls.includes('publish'), false)
  assert.equal(view.button('确认导入').props.disabled, true)
})

test('发布有明确确认及双击保护，完成后可直接查看笔记', async () => {
  const view = fixture([operation('ready')])
  view.render(); await view.flush()
  view.checkbox('已核对内容与差异').props.onChange({ target: { checked: true } }); view.render()
  const publish = view.button('确认导入').props.onClick
  await Promise.all([publish(), publish()]); await view.flush()
  assert.equal(view.calls.filter(item => item === 'publish').length, 1)
  assert.match(publicText(view.tree()), /导入完成/)
  assert.equal(nodes(view.tree()).some(item => item.type === 'a' && item.props.to === '/' && text(item) === '查看导入笔记'), true)
})

test('取消记录不冒称仍待确认、不恢复发布，清理只在操作记录详情', async () => {
  const view = fixture([operation('cancelled')])
  view.render(); await view.flush()
  assert.match(publicText(view.tree()), /导入已取消/)
  assert.doesNotMatch(publicText(view.tree()), /等待确认|awaiting_confirmation/)
  assert.equal(view.button('确认导入'), undefined)
  assert.equal(view.button('清理本次操作文件'), undefined)
  view.tab('操作记录')
  assert.equal(view.button('清理本次操作文件').props.disabled, true)
  assert.match(text(view.tree()), /删除本次资料包和临时文件/)
  assert.deepEqual(view.calls, ['list'])
})

test('等待、失败、中断、取消和完成均有中文结果与可用下一步', async () => {
  for (const state of ['queued', 'working', 'uploading', 'ready', 'publishing', 'completed', 'cancelling', 'cancelled', 'failed', 'interrupted']) {
    const view = fixture([operation(state)])
    view.render(); await view.flush()
    assert.equal(nodes(view.tree()).some(item => item.props?.role === 'status'), true, state)
    assert.doesNotMatch(publicText(view.tree()), /awaiting_confirmation|synthetic-import/, state)
    assert.equal(view.calls.some(item => ['publish', 'validate', 'cancel', 'cleanup'].includes(item)), false, state)
    if (state === 'publishing') assert.equal(view.button('取消导入'), undefined)
    view.unmount()
  }
})

test('传输结果不确定后不自动重发，提示查状态而不是后台已停止', async () => {
  const view = fixture([operation('ready')])
  view.transfer.publish = async () => { view.calls.push('publish'); throw new view.ErrorType('transport_unknown', true) }
  view.render(); await view.flush()
  view.checkbox('已核对内容与差异').props.onChange({ target: { checked: true } }); view.render()
  await view.button('确认导入').props.onClick(); await view.flush()
  assert.match(publicText(view.tree()), /结果待确认/)
  assert.equal(view.calls.filter(item => item === 'publish').length, 1)
})

test('离开重进只读取同一持久操作，不重建不重放上传或发布', async () => {
  const first = fixture([operation('ready')]); first.render(); await first.flush(); first.unmount()
  const next = fixture([operation('ready')]); next.render(); await next.flush()
  assert.deepEqual(next.calls, ['list'])
  assert.equal(next.button('确认导入').props.disabled, true)
})

test('分区可用方向键切换并转移焦点，切换本身没有写请求', async () => {
  const view = fixture(); view.render(); await view.flush()
  const selected = nodes(view.tree()).find(item => item.props?.role === 'tab' && item.props['aria-selected'])
  let prevented = false
  selected.props.onKeyDown({ key: 'ArrowRight', preventDefault: () => { prevented = true } }); view.render()
  assert.equal(prevented, true)
  assert.match(text(view.focused()), /导出笔记/)
  assert.equal(nodes(view.tree()).find(item => item.props?.role === 'tab' && item.props['aria-selected']).props.id, 'transfer-tab-export')
  assert.deepEqual(view.calls, ['list'])
})

test('导出下载与危险清理分离，明确操作才能构建文件', async () => {
  const view = fixture([operation('completed', { kind: 'export', phase: 'completed', result: { bytes: 2048 } })])
  view.render(); await view.flush(); view.tab('操作记录')
  view.button('查看进度').props.onClick(); view.render()
  assert.equal(view.button('清理本次操作文件'), undefined)
  assert.equal(nodes(view.tree()).some(item => item.type === 'a' && item.props.download), true)
  assert.equal(view.calls.some(item => Array.isArray(item) && item[0] === 'export'), false)
  await view.button('创建导出文件').props.onClick(); await view.flush()
  assert.equal(view.calls.filter(item => Array.isArray(item) && item[0] === 'export').length, 1)
})

test('改变差异选择必须重新确认，不隐式覆盖本地资料', async () => {
  const view = fixture([operation('ready', { progress: { conflicts: [{ key: 'reading:1', family: 'reading', blocking: false, choices: ['local', 'incoming'] }] } })])
  view.render(); await view.flush()
  view.checkbox('已核对内容与差异').props.onChange({ target: { checked: true } }); view.render()
  assert.equal(view.button('确认导入').props.disabled, false)
  const select = nodes(view.tree()).find(item => item.type === 'select')
  assert.equal(select.props.value, 'local')
  select.props.onChange({ target: { value: 'incoming' } }); view.render()
  assert.equal(view.button('确认导入').props.disabled, true)
  assert.equal(view.calls.includes('publish'), false)
})

test('结果不确定时禁用重复确认，刷新只读且原始原因仅在详情', async () => {
  const view = fixture([operation('ready')])
  view.transfer.publish = async () => { view.calls.push('publish'); throw new view.ErrorType('transport_unknown', true) }
  view.render(); await view.flush()
  view.checkbox('已核对内容与差异').props.onChange({ target: { checked: true } }); view.render()
  await view.button('确认导入').props.onClick(); await view.flush()
  assert.equal(view.button('确认导入').props.disabled, true)
  assert.doesNotMatch(publicText(view.tree()), /transport_unknown/)
  assert.match(text(view.tree()), /transport_unknown/)
  view.tab('操作记录'); await view.button('刷新记录').props.onClick(); await view.flush()
  assert.equal(view.calls.filter(item => item === 'publish').length, 1)
  assert.equal(view.calls.includes('cleanup'), false)
})

test('仓库未就绪不创建导入导出操作，不向旧存储回退', async () => {
  const view = fixture(); view.state.phase = 'error'; view.render(); await view.flush()
  nodes(view.tree()).find(item => item.type === 'input' && item.props.type === 'file').props.onChange({ target: { files: [{ name: '合成.zip', size: 1024 }] } }); view.render()
  assert.equal(view.button('检查资料包').props.disabled, true)
  await view.button('检查资料包').props.onClick(); view.tab('导出笔记')
  assert.equal(view.button('创建导出文件').props.disabled, true)
  await view.button('创建导出文件').props.onClick()
  assert.deepEqual(view.calls, ['list'])
})

test('查看导入笔记只刷新权威缓存，不创建索引或调用模型', async () => {
  const view = fixture([operation('completed', { result: { saved: true } })]); view.render(); await view.flush()
  await nodes(view.tree()).find(item => item.type === 'a' && text(item) === '查看导入笔记').props.onClick()
  assert.deepEqual(view.calls, ['list', 'refresh'])
})

test('选择其他资料包只重置本地界面，不清理或取消旧记录', async () => {
  const view = fixture([operation('cancelled')]); view.render(); await view.flush()
  view.button('选择其他资料包').props.onClick(); view.render()
  assert.ok(view.button('检查资料包'))
  assert.equal(view.button('确认导入'), undefined)
  assert.deepEqual(view.calls, ['list'])
})
