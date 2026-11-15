const test = require('node:test')
const assert = require('node:assert/strict')
const { feedbackFixture, operation, nodes, text } = require('./helpers/noteTransferFeedback.cjs')

test('本次明确导出完成仅滚动一次并高亮，不抢键盘焦点或追加请求', async () => {
  const view = feedbackFixture()
  view.render(); await view.flush()
  const initialFocus = view.focusCalls().length
  const item = await view.create()
  assert.equal(view.scrolls().length, 1)
  assert.equal(view.scrolls()[0].options.behavior, 'smooth')
  assert.equal(view.scrolls()[0].node.props['data-export-result'], item.id)
  assert.equal(view.focusCalls().length, initialFocus)
  assert.equal(nodes(view.tree()).find(node => node.props?.['data-export-result'] === item.id).props['data-highlighted'], true)
  const calls = [...view.calls]
  await view.flush(); await view.tick()
  assert.equal(view.scrolls().length, 1)
  assert.deepEqual(view.calls, calls)
  await view.expireTimeouts()
  assert.equal(nodes(view.tree()).find(node => node.props?.['data-export-result'] === item.id).props['data-highlighted'], false)
  view.unmount()
})

test('下载点击提供发起反馈，保留原链接且不伪造保存成功或补发请求', async () => {
  const view = feedbackFixture()
  view.render(); await view.flush(); await view.create()
  const download = nodes(view.tree()).find(node => node.type === 'a' && text(node) === '下载导出文件')
  const calls = [...view.calls]
  assert.equal(download.props.href, 'http://synthetic/' + view.latest().id)
  download.props.onClick(); view.render()
  assert.match(text(view.tree()), /已发起下载.*下载记录/)
  assert.doesNotMatch(text(view.tree()), /已经保存到本机|下载已成功完成/)
  assert.deepEqual(view.calls, calls)
  view.unmount()
})

test('后台延迟完成仍停留导出页时只定位本次操作，旧操作完成不串选', async () => {
  const view = feedbackFixture({ initialState: 'working' })
  view.render(); await view.flush()
  const first = await view.create()
  const second = await view.create()
  assert.notEqual(first.id, second.id)
  view.setOperations([{ ...first, state: 'completed', phase: 'completed' }, second])
  await view.tick()
  assert.equal(view.scrolls().length, 0)
  await view.finish()
  assert.equal(view.scrolls().length, 1)
  assert.equal(view.scrolls()[0].node.props['data-export-result'], second.id)
  view.unmount()
})

test('查看操作记录按同ID定位并聚焦标题，保留摘要且不展开清理详情', async () => {
  const view = feedbackFixture({ initial: [operation('synthetic-other')] })
  view.render(); await view.flush(); const item = await view.create()
  const calls = [...view.calls]
  await view.records()
  const lastScroll = view.scrolls().at(-1)
  assert.equal(lastScroll.node.props['data-operation-id'], item.id)
  assert.equal(view.focused().props['data-operation-heading'], item.id)
  assert.deepEqual(view.focusCalls().at(-1).options, { preventScroll: true })
  const card = nodes(view.tree()).find(node => node.props?.['data-operation-id'] === item.id)
  assert.equal(card.props['data-highlighted'], true)
  assert.equal(nodes(card).find(node => node.type === 'details').props.open, undefined)
  assert.deepEqual(view.calls, calls)
  await view.flush()
  assert.equal(view.scrolls().length, 2)
  view.unmount()
})

test('减少动画时仍定位，但使用无动画滚动', async () => {
  const view = feedbackFixture({ reducedMotion: true })
  view.render(); await view.flush(); await view.create(); await view.records()
  assert.deepEqual(view.scrolls().map(value => value.options.behavior), ['auto', 'auto'])
  view.unmount()
})

test('仅恢复既有完成记录或普通点击记录标签不自动滚动或移动焦点', async () => {
  const view = feedbackFixture({ initial: [operation('synthetic-existing')] })
  view.render(); await view.flush()
  view.tab('导出笔记'); await view.flush()
  view.tab('操作记录'); await view.flush()
  assert.deepEqual(view.scrolls(), [])
  assert.deepEqual(view.focusCalls(), [])
  assert.deepEqual(view.calls, ['list'])
  view.unmount()
})

test('完成前离开导出页，迟到完成不拉回，重进也不补跳', async () => {
  const view = feedbackFixture({ initialState: 'working' })
  view.render(); await view.flush(); await view.create()
  view.tab('操作记录'); await view.flush()
  await view.finish()
  assert.deepEqual(view.scrolls(), [])
  view.tab('导出笔记'); await view.flush()
  assert.deepEqual(view.scrolls(), [])
  view.unmount()
})

test('目标记录暂不在列表时明确提示，不定位其它记录或额外读取', async () => {
  const view = feedbackFixture({ initial: [operation('synthetic-other')], initialState: 'working' })
  view.render(); await view.flush(); await view.create()
  view.setOperations([operation('synthetic-other')])
  // 保留已生成页面上的明确目标点击，再让列表变更，不用名字猜身份。
  const onRecords = view.button('查看操作记录').props.onClick
  await view.tick(); onRecords(); view.render(); await view.flush()
  assert.match(text(view.tree()), /对应操作记录.*暂不可见/)
  assert.equal(view.scrolls().length, 0)
  assert.equal(view.focusCalls().length, 0)
  assert.equal(view.calls.some(call => Array.isArray(call) && call[0] !== 'export'), false)
  view.unmount()
})

test('卸载清理高亮计时器，迟到操作不触发滚动', async () => {
  const view = feedbackFixture()
  view.render(); await view.flush(); await view.create()
  assert.equal(view.pendingTimeouts(), 1)
  view.unmount()
  assert.equal(view.pendingTimeouts(), 0)
  assert.equal(view.scrolls().length, 1)
})

test('组件已卸载时，迟到请求结果不调用DOM定位', async () => {
  const view = feedbackFixture()
  view.render(); await view.flush(); view.tab('导出笔记')
  let release
  view.transfer.export = async () => new Promise(resolve => { release = resolve })
  const pending = view.button('创建导出文件').props.onClick()
  view.render(); view.unmount(); release()
  await pending
  assert.equal(view.scrolls().length, 0)
  assert.equal(view.focusCalls().length, 0)
  assert.equal(view.pendingTimeouts(), 0)
})

const downloadResult = view => {
  const link = nodes(view.tree()).find(node => node.type === 'a' && text(node) === '下载导出文件')
  assert.ok(link)
  link.props.onClick(); view.render()
}
const resultCard = (view, id) => nodes(view.tree()).find(node => node.props?.['data-export-result'] === id)

test('下载后29秒仍显示结果，30秒收起整卡片且不取消或清理操作', async () => {
  const view = feedbackFixture()
  view.render(); await view.flush(); const item = await view.create()
  downloadResult(view); await view.flush()
  const calls = [...view.calls]
  await view.advanceTime(29000)
  assert.ok(resultCard(view, item.id))
  await view.advanceTime(1000)
  assert.equal(resultCard(view, item.id), undefined)
  assert.equal(nodes(view.tree()).some(node => node.type === 'a' && text(node) === '下载导出文件'), false)
  assert.deepEqual(view.calls, calls)
  view.unmount()
})

test('再次点击下载从最新点击重新计时，原30秒到期不提前收起', async () => {
  const view = feedbackFixture()
  view.render(); await view.flush(); const item = await view.create()
  downloadResult(view); await view.flush(); await view.advanceTime(20000)
  downloadResult(view); await view.flush()
  await view.advanceTime(10000)
  assert.ok(resultCard(view, item.id))
  await view.advanceTime(19000)
  assert.ok(resultCard(view, item.id))
  await view.advanceTime(1000)
  assert.equal(resultCard(view, item.id), undefined)
  assert.equal(view.calls.filter(value => Array.isArray(value) && value[0] === 'export').length, 1)
  view.unmount()
})

test('前一个操作倒计时到期不收起当前新操作', async () => {
  const view = feedbackFixture()
  view.render(); await view.flush(); const first = await view.create()
  downloadResult(view); await view.flush(); await view.advanceTime(10000)
  const second = await view.create()
  assert.notEqual(first.id, second.id)
  await view.advanceTime(20000)
  assert.ok(resultCard(view, second.id))
  view.unmount()
})

test('重开不自动恢复完成卡片，操作记录仍保留且可主动重新查看', async () => {
  const item = operation('synthetic-saved-completed')
  const view = feedbackFixture({ initial: [item] })
  view.render(); await view.flush(); view.tab('导出笔记'); await view.flush()
  assert.equal(resultCard(view, item.id), undefined)
  view.tab('操作记录'); await view.flush()
  assert.ok(nodes(view.tree()).some(node => node.props?.['data-operation-id'] === item.id))
  view.button('查看进度').props.onClick(); view.render(); await view.flush()
  assert.ok(resultCard(view, item.id))
  view.unmount()
})

test('到期收起后从记录主动查看可重开卡片，不继承之前计时', async () => {
  const view = feedbackFixture()
  view.render(); await view.flush(); const item = await view.create()
  downloadResult(view); await view.flush(); await view.advanceTime(30000)
  assert.equal(resultCard(view, item.id), undefined)
  view.tab('操作记录'); await view.flush()
  view.button('查看进度').props.onClick(); view.render(); await view.flush()
  assert.ok(resultCard(view, item.id))
  await view.advanceTime(31000)
  assert.ok(resultCard(view, item.id))
  view.unmount()
})

test('倒计时未完先从记录主动查看，旧计时也不隐藏重新打开的卡片', async () => {
  const view = feedbackFixture()
  view.render(); await view.flush(); const item = await view.create()
  downloadResult(view); await view.flush(); await view.advanceTime(10000)
  await view.records()
  view.button('查看进度').props.onClick(); view.render(); await view.flush()
  await view.advanceTime(21000)
  assert.ok(resultCard(view, item.id))
  view.unmount()
})

test('恢复记录时尚未完成的导出仍展示，但不自动恢复调用', async () => {
  const view = feedbackFixture({ initial: [operation('synthetic-completed'), operation('synthetic-working', 'working')] })
  view.render(); await view.flush(); view.tab('导出笔记'); await view.flush()
  assert.ok(resultCard(view, 'synthetic-working'))
  assert.equal(view.calls.some(value => Array.isArray(value) && value[0] === 'export'), false)
  view.unmount()
})

test('下载后卸载取消30秒计时，不新增持久化或清理请求', async () => {
  const view = feedbackFixture()
  view.render(); await view.flush(); await view.create()
  downloadResult(view); await view.flush()
  const calls = [...view.calls]
  assert.equal(view.pendingTimeouts(), 2)
  view.unmount()
  assert.equal(view.pendingTimeouts(), 0)
  assert.deepEqual(view.calls, calls)
})
