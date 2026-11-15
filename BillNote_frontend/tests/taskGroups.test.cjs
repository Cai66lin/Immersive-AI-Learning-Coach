const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')()
const { buildGroups, resolveTaskDisplayTitle } = load('pages/HomePage/utils/taskGroups.ts')

function task(id, bv, page, title, status = 'SUCCESS') {
  return {
    id,
    status,
    audioMeta: { title },
    formData: { video_url: `https://www.bilibili.com/video/${bv}?p=${page}` },
  }
}

test('自动组可接纳跨 BV 任务，但组名只取原 BV 的公共前缀', () => {
  const tasks = [
    task('a1', 'BV123', 1, '课程全集 P1'),
    task('a2', 'BV123', 2, '课程全集 P2'),
    task('foreign', 'BV456', 1, '另一门课 P1', 'PENDING'),
  ]
  const assignments = { foreign: 'auto:BV123' }
  const groups = buildGroups({ tasks, groups: [], assignments })
  const group = groups.find(item => item.id === 'auto:BV123')
  assert.ok(group)
  assert.equal(group.name, '课程全集')
  assert.deepEqual(
    Array.from(group.members, item => item.task.id),
    ['a1', 'a2', 'foreign']
  )
  assert.equal(group.members.find(item => item.task.id === 'foreign').label, '另一门课 P1')
  assert.equal(resolveTaskDisplayTitle(tasks[2], tasks, assignments), '另一门课 P1')
})

test('原 BV 任务删除后，外来任务保留在有名称的自动组', () => {
  const tasks = [task('foreign', 'BV456', 1, '另一门课 P1')]
  const groups = buildGroups({
    tasks,
    groups: [{ id: 'auto:BV123', kind: 'auto', bv: 'BV123', fallbackName: '课程全集' }],
    assignments: { foreign: 'auto:BV123' },
  })
  assert.equal(groups.find(item => item.id === 'auto:BV123')?.name, '课程全集')
})

test('移到未分组显示完整标题；移回默认按自身 BV 自动归组', () => {
  const tasks = [task('a1', 'BV123', 1, '课程全集 P1'), task('a2', 'BV123', 2, '课程全集 P2')]
  const ungrouped = buildGroups({
    tasks,
    groups: [],
    assignments: { a1: '__ungrouped__' },
  })
  assert.equal(ungrouped.find(item => item.kind === 'ungrouped')?.members[0].label, '课程全集 P1')
  const restored = buildGroups({ tasks, groups: [], assignments: {} })
  assert.deepEqual(
    Array.from(restored.find(item => item.id === 'auto:BV123').members, item => item.task.id),
    ['a1', 'a2']
  )
})
