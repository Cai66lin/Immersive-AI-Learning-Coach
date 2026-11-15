const test = require('node:test'), assert = require('node:assert/strict')
const { fixture } = require('./helpers/modelRuntimeSettings.cjs')
test('预算和能力分开：未知资料不展示为默认真实上限', async () => {
  const f = fixture(); f.view.render(); await f.view.flush()
  f.nodes(f.view.tree()).find(row => row.props['aria-label'] === '运行参数模型').props.onChange({ target: { value: '1' } }); await f.view.flush()
  assert.match(f.text(f.view.tree()), /模型能力资料/)
  assert.match(f.text(f.view.tree()), /未知/)
  assert.equal(f.nodes(f.view.tree()).find(row => row.props['aria-label'] === '覆盖请求输出预算').props.placeholder, '20000')
  assert.equal(f.calls.filter(row => row[0] === 'override').length, 0)
})
test('全局保存有立即反馈，双击只提交一次', async () => {
  const f = fixture(); f.view.render(); await f.view.flush()
  const button = f.nodes(f.view.tree()).find(row => row.type === 'button' && f.text(row) === '保存统一默认')
  button.props.onClick(); button.props.onClick(); f.view.render()
  assert.match(f.text(f.view.tree()), /正在保存/)
  assert.equal(f.calls.filter(row => row[0] === 'defaults').length, 1)
  f.gate.resolve(); await f.view.flush(); assert.match(f.text(f.view.tree()), /已保存/)
})
test('逐字段恢复继承发送明确reset，不将留空误作清空全部覆盖', async () => {
  const f = fixture(); const previous = global.confirm; global.confirm = () => true
  try {
    f.view.render(); await f.view.flush()
    f.nodes(f.view.tree()).find(row => row.props['aria-label'] === '运行参数模型').props.onChange({ target: { value: '1' } }); await f.view.flush()
    const buttons = f.nodes(f.view.tree()).filter(row => row.type === 'button' && f.text(row) === '恢复继承')
    buttons[1].props.onClick(); await f.view.flush()
    assert.deepEqual(f.calls.find(row => row[0] === 'override'), ['override', 1, {}, { reset_fields: ['request_output_tokens'] }])
  } finally { global.confirm = previous }
})
