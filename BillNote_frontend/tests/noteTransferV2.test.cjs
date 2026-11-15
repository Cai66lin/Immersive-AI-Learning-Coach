const test = require('node:test')
const assert = require('node:assert/strict')
const { fixture, nodes, publicText } = require('./helpers/noteTransferSettings.cjs')
const ready = token => ({ id: 'v2', kind: 'import', state: 'ready', phase: 'awaiting_confirmation', request: {},
  progress: { confirmation_token: token, package_format: 'bilinote-notes-zip-v2', conflicts: [],
    source_summary: { source_missing: 2, resume_unverified: 3 } }, result: null, error: null })

test('新服务只在明确发布时传确认令牌，现有v1请求不暗加新字段', async () => {
  const calls = []
  const load = require('./helpers/loadTypescript.cjs')({
    '@/utils/apiBase': { apiUrl: value => value },
    './noteRepository': { repositoryRequest: () => { throw new Error('未授权请求') },
      repositoryJson: async (...args) => { calls.push(args) } },
  })
  const { noteTransfer } = load('services/noteTransfer.ts')
  assert.deepEqual(calls, [])
  await noteTransfer.publish('v2', { selected: 'local' }, 'review-token')
  assert.deepEqual(calls[0][2], { confirmed: true, decisions: { selected: 'local' }, confirmation_token: 'review-token' })
  await noteTransfer.publish('v1', {})
  assert.deepEqual(calls[1][2], { confirmed: true, decisions: {} })
})

test('v2预检展示源缺项与只读归属，显式确认携带原令牌，仅提交一次', async () => {
  const view = fixture([ready('token-1')])
  const calls = []
  view.transfer.publish = async (...args) => { calls.push(args) }
  view.render(); await view.flush()
  assert.match(publicText(view.tree()), /已核实源缺图.*2/)
  const check = view.checkbox('已核对内容与差异')
  check.props.onChange({ target: { checked: true } }); view.render()
  const button = view.button('确认导入')
  const first = button.props.onClick(), second = button.props.onClick()
  await Promise.all([first, second]); await view.flush()
  assert.deepEqual(calls, [['v2', {}, 'token-1']])
})

test('离开重进不沿用确认，预检令牌变化使旧勾选失效且无自动发布', async () => {
  const view = fixture([ready('token-1')])
  view.render(); await view.flush()
  view.checkbox('已核对内容与差异').props.onChange({ target: { checked: true } }); view.render()
  assert.equal(view.button('确认导入').props.disabled, false)
  view.setOperations([ready('token-2')])
  view.tab('操作记录')
  view.button('刷新记录').props.onClick(); await view.flush()
  view.tab('导入笔记')
  assert.equal(view.button('确认导入').props.disabled, true)
  assert.equal(view.calls.filter(item => item === 'publish').length, 0)
})

test('清理标记只在读取清单、明确勾选并点击后发生，不恢复正文', async () => {
  const view = fixture()
  const markers = [{ source_id: 's', task_id: 't', note_id: 'n', sequence: 1 }]
  let reads = 0, writes = 0
  view.repository.sourceDeletions = async () => { reads++; return { markers: writes ? [] : markers } }
  view.repository.clearSourceDeletion = async marker => { assert.deepEqual(marker, markers[0]); writes++ }
  view.render(); await view.flush(); view.tab('操作记录')
  assert.equal(reads, 0)
  await view.button('读取标记清单').props.onClick(); await view.flush()
  assert.equal(view.button('清理此标记').props.disabled, true)
  view.checkbox('允许再次导入此来源').props.onChange({ target: { checked: true } }); view.render()
  await view.button('清理此标记').props.onClick(); await view.flush()
  assert.equal(writes, 1)
  assert.equal(reads, 2)
})
