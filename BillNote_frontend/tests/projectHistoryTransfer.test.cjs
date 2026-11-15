const test = require('node:test')
const assert = require('node:assert/strict')
const fixture = require('./helpers/projectHistoryTransfer.cjs')

test('打开资料页不隐式采集、导入、加载模型或生成', () => {
  const f = fixture()
  assert.deepEqual(f.calls, [])
  assert.match(f.text(), /完整生成历史/)
})

test('源缺图范围必须在页内明确接受，确认不隐式导入且重核失效', async () => {
  const f = fixture({ gaps: true })
  await f.click('核对本机资料包')
  assert.match(f.text(), /源缺图\s+1\s+张/)
  assert.match(f.text(), /synthetic-missing.png/)
  const disabled = f.nodes().find(node => node.type === 'button' && node.props.disabled && String(node.props.children) === '确认导入到空项目')
  assert.ok(disabled)
  const checkbox = f.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox')
  checkbox.props.onChange({ target: { checked: true } })
  await f.flush()
  assert.deepEqual(f.calls, ['inspect'])
  await f.click('核对本机资料包')
  assert.equal(f.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.checked, false)
  f.nodes().find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } })
  await f.flush()
  await f.click('确认导入到空项目')
  assert.match(f.text(), /现有资料已迁入，含源缺图清单/)
  assert.equal(f.state().tasks[0].historyTransfer.imageGaps[0].reason, 'source_not_found')
  assert.equal(f.calls.filter(value => value === 'activate').length, 1)
})

test('明确核对后才导入，阅读与历史保存完成才确认后台', async () => {
  const f = fixture()
  await f.click('核对本机资料包')
  assert.deepEqual(f.calls, ['inspect'])
  await f.click('确认导入到空项目')
  assert.deepEqual(f.calls, [
    'inspect',
    'activate',
    'reading',
    'flush-reading',
    'set-history',
    'flush-history',
    'backend-ack',
  ])
  assert.equal(f.state().tasks[0].status, 'PAUSED')
  assert.equal(f.state().tasks[0].markdown[0].content, '旧成果')
  assert.match(f.text(), /保持暂停/)
})

test('项目已有历史不调用激活，不覆盖本地记录', async () => {
  const f = fixture({ existing: true })
  await f.click('核对本机资料包')
  await f.click('确认导入到空项目')
  assert.deepEqual(f.calls, ['inspect'])
  assert.equal(f.state().tasks[0].id, 'existing')
})

test('前端保存失败不确认后台，原包和当前成果保留后可重试', async () => {
  const f = fixture({ failFlush: true })
  await f.click('核对本机资料包')
  await f.click('确认导入到空项目')
  assert.ok(!f.calls.includes('backend-ack'))
  assert.equal(f.state().tasks[0].id, 'a')
  f.options.failFlush = false
  await f.click('确认导入到空项目')
  assert.equal(f.calls.filter(item => item === 'backend-ack').length, 1)
})

test('选项目模型本身不保存，明确确认映射才请求且不继续', async () => {
  const f = fixture()
  await f.click('核对本机资料包')
  const select = f.nodes().find(node => node.type === 'select')
  select.props.onChange({ target: { value: 'project-model' } })
  await f.flush()
  assert.deepEqual(f.calls, ['inspect'])
  await f.click('确认映射，保持暂停')
  assert.deepEqual(f.calls, ['inspect', ['bind', 'a', 2, 'project-model']])
})
