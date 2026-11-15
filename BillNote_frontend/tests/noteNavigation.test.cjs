const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')()
const { resolveNavigation, isReadable, latestVersion, navigationDirection } = load('pages/HomePage/utils/taskNavigation.ts')
const { buildGroups } = load('pages/HomePage/utils/taskGroups.ts')
const task = (id, title = id, status = 'SUCCESS', markdown = '正文') => ({ id, status, markdown, audioMeta: { title }, formData: { video_url: '' } })
const group = (...tasks) => [{ id: 'g', name: '组', kind: 'manual', members: tasks.map(task => ({ task, label: task.id })) }]

test('只导航完成且最新版本可读的笔记；首尾不循环', () => {
  const groups = group(task('a'), task('pending', '', 'PENDING'), task('empty', '', 'SUCCESS', ''), task('b'), task('c'))
  assert.equal(resolveNavigation(groups, 'a', '').previous, undefined)
  assert.equal(resolveNavigation(groups, 'a', '').next.task.id, 'b')
  assert.equal(resolveNavigation(groups, 'c', '').next, undefined)
  assert.equal(resolveNavigation(groups, 'pending', '').next, undefined)
  assert.equal(isReadable(task('v', '', 'SUCCESS', [{ content: '旧正文', created_at: '2020-01-01' }, { content: '', created_at: '2026-01-01' }])), false)
  assert.equal(latestVersion([{ ver_id: 'new', created_at: '2026-01-01' }, { ver_id: 'old', created_at: '2020-01-01' }]).ver_id, 'new')
})

test('搜索不匹配的当前项仍按完整组位置找最近匹配项，不跨组', () => {
  const groups = group(task('a', '匹配一'), task('hidden'), task('b', '匹配二'), task('c'))
  groups.push(...group(task('other', '匹配其他')))
  const nav = resolveNavigation(groups, 'hidden', '匹配')
  assert.equal(nav.previous.task.id, 'a')
  assert.equal(nav.next.task.id, 'b')
  assert.equal(nav.position, null)
  assert.equal(nav.total, 2)
  assert.equal(resolveNavigation(groups, 'c', '匹配').next, undefined)
})

test('新仓库按已加载的准确当前修订导航，不改暂停或失败状态', () => {
  const notes = ['PAUSED', 'PENDING', 'FAILED'].map((status, index) => ({
    ...task(String(index), String(index), status, [
      { ver_id: 'head', content: '已提交正文', created_at: '2020-01-01' },
      { ver_id: 'other', content: '', created_at: '2026-01-01' },
    ]),
    repository: { loaded: true, headRevisionId: 'head', runId: null },
  }))
  const before = JSON.stringify(notes)
  assert.ok(notes.every(isReadable))
  const nav = resolveNavigation(group(...notes), '1', '')
  assert.equal(nav.previous.task.id, '0')
  assert.equal(nav.next.task.id, '2')
  assert.equal(JSON.stringify(notes), before)
})

test('新仓库未加载、缺头、错头或空正文不可导航，不能按时间或成功标记猜测', () => {
  const base = {
    ...task('a', '', 'SUCCESS', [{ ver_id: 'head', content: '正文' }]),
    repository: { loaded: true, headRevisionId: 'head', runId: null },
  }
  for (const repository of [
    { ...base.repository, loaded: false },
    { ...base.repository, headRevisionId: null },
    { ...base.repository, headRevisionId: 'unknown' },
  ]) assert.equal(isReadable({ ...base, repository }), false)
  for (const content of ['', '  ', 'loading', 'empty'])
    assert.equal(isReadable({ ...base, markdown: [{ ver_id: 'head', content }] }), false)
  assert.equal(isReadable({ ...base, markdown: '无法核对修订的正文' }), false)
})

test('实际分组和用户排序决定前后篇，未分组也支持', () => {
  const tasks = [task('a'), task('b'), task('c')]
  const groups = buildGroups({ tasks, groups: [{ id: 'g', name: '组', kind: 'manual' }], assignments: { a: 'g', b: 'g' }, groupOrder: { g: ['b', 'a'] } })
  assert.equal(resolveNavigation(groups, 'b', '').next.task.id, 'a')
  assert.equal(resolveNavigation(groups, 'a', '').next, undefined)
  assert.equal(resolveNavigation(groups, 'c', '').total, 1)
})

test('只拦截 Alt 上下，输入、组字、重复或已处理事件不劫持', () => {
  const event = { key: 'ArrowDown', altKey: true, target: { closest: () => null } }
  assert.equal(navigationDirection(event), 'next')
  for (const extra of [{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { isComposing: true }, { defaultPrevented: true }, { repeat: true }, { altKey: false }, { target: { closest: () => ({}) } }]) {
    assert.equal(navigationDirection({ ...event, ...extra }), null)
  }
})
