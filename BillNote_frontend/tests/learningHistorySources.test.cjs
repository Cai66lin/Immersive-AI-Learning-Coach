const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')
const { historySourceRows, selectedHistorySources } = makeLoader()('pages/LearningAgentPage/historySources.ts')
const task = (id, status = 'SUCCESS', content = '合成正文', url = '') => ({ id, status, markdown: content,
  audioMeta: { title: `课程 ${id}` }, formData: { video_url: url } })

test('来源复用历史自动合集，不将未手工归属的多P笔记误归未分组', () => {
  const rows = historySourceRows([task('a', 'SUCCESS', '正文', 'https://www.bilibili.com/video/BV123456?p=1'),
    task('b', 'SUCCESS', '正文', 'https://www.bilibili.com/video/BV123456?p=2')], [], {})
  assert.equal(rows[0].groupId, rows[1].groupId)
  assert.match(rows[0].groupId, /^auto:/)
})
test('跨手工分组选择不改原分组和排序', () => {
  const groups = [{ id: 'g1', name: '基础', kind: 'manual' }, { id: 'g2', name: '应用', kind: 'manual' }]
  const assignments = { a: 'g1', b: 'g2' }, before = JSON.stringify(assignments)
  const rows = historySourceRows([task('a'), task('b')], groups, assignments)
  assert.equal(new Set(rows.map(row => row.groupId)).size, 2)
  assert.deepEqual(selectedHistorySources(rows, ['b', 'a']).map(row => row.id), ['b', 'a'])
  assert.equal(JSON.stringify(assignments), before)
})
test('不可用和缺失项不静默过滤后声称整组可用', () => {
  const rows = historySourceRows([task('a'), task('b', 'PENDING'), task('c', 'SUCCESS', '')], [], {})
  assert.match(rows.find(row => row.id === 'b').reason, /尚未完成/)
  assert.throws(() => selectedHistorySources(rows, ['a', 'b']))
  assert.throws(() => selectedHistorySources(rows, ['a', 'missing']))
  assert.throws(() => selectedHistorySources(rows, ['a', 'a']))
  assert.equal(rows.find(row => row.id === 'c').available, false)
})
test('元数据视图不复制正文或转录', () => {
  const rows = historySourceRows([task('a', 'SUCCESS', '不得进入来源选择器的正文')], [], {})
  assert.ok(!JSON.stringify(rows).includes('不得进入'))
})

test('整组按钮保留不可用项并提示，不暗中只选成功项', () => {
  const fixture = require('./helpers/modelManagement.cjs')
  const chosen = [], f = fixture('pages/LearningAgentPage/HistorySourceSelector.tsx')
  const rows = [{ id: 'a', title: '可用', groupId: 'g', groupName: '合成组', available: true, reason: '' },
    { id: 'b', title: '等待', groupId: 'g', groupName: '合成组', available: false, reason: '任务尚未完成' }]
  let tree = f.render({ rows, selected: [], change: value => chosen.push(value), disabled: false })
  fixture.nodes(tree).find(node => node.type === 'button' && fixture.text(node) === '选择整组').props.onClick()
  assert.deepEqual(chosen, [['a', 'b']])
  tree = f.render({ rows, selected: chosen[0], change: value => chosen.push(value), disabled: false })
  assert.match(fixture.text(tree), /1 篇不可用/)
  assert.match(fixture.text(tree), /任务尚未完成/)
})
