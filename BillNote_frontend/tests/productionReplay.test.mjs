import assert from 'node:assert/strict'
import test from 'node:test'
import {
  assembleReplay,
  makeReplaySeed,
  routeProductionReplay,
} from './helpers/productionReplay.mjs'

function fixture() {
  const version = {
    ver_id: 'example-version',
    generation: 2,
    resultRevision: 1,
    content: '旧合成正文',
    style: '',
    model_name: '',
    created_at: '2026-10-17',
  }
  const task = {
    id: 'example-1',
    status: 'SUCCESS',
    generation: 2,
    resultRevision: 1,
    resultToken: '1:10',
    markdown: [version],
    transcript: { full_text: '旧转录' },
    audioMeta: { title: '合成名称' },
    formData: {},
  }
  const baseline = {
    tasks: [task, { id: 'example-2', status: 'PAUSED', markdown: '保留正文' }],
    groups: [{ id: 'group-1', kind: 'manual', name: '合成分组' }],
    currentTaskId: 'example-1',
    assignments: { 'example-1': 'group-1' },
    groupOrder: { 'group-1': ['example-1'] },
  }
  const record = {
    id: task.id,
    token: '2:20',
    status: { status: 'SUCCESS' },
    result: {
      generation: 2,
      result_revision: 2,
      markdown: '新的合成正文',
      transcript: { full_text: '新的合成转录' },
      audio_meta: { title: '新的合成名称' },
    },
  }
  const replay = assembleReplay(baseline, [record])
  const seed = makeReplaySeed(baseline, [task.id])
  return { baseline, seed, ...replay, record }
}

test('副本只移除既定结果标记，不改原历史及正文／版本／布局', () => {
  const data = fixture()
  assert.equal(data.baseline.tasks[0].resultToken, '1:10')
  assert.equal(Object.hasOwn(data.seed.tasks[0], 'resultToken'), false)
  const normalized = structuredClone(data.baseline)
  delete normalized.tasks[0].resultToken
  assert.deepEqual(data.seed, normalized)
  assert.throws(() => makeReplaySeed(data.baseline, ['outside']))
  assert.throws(() => makeReplaySeed(data.baseline, ['example-1', 'example-1']))
})

test('回放保留真实输入内容与文件标记，拒绝结果归属或代次冲突', () => {
  const data = fixture()
  assert.equal(data.results['example-1'].result, data.record.result)
  assert.equal(data.snapshots[0].result_token, '2:20')
  assert.throws(() => assembleReplay(data.baseline, [data.record, data.record]))
  assert.throws(() => assembleReplay(data.baseline, [{ ...data.record, id: 'outside' }]))
  assert.throws(() =>
    assembleReplay(
      data.baseline,
      [data.record],
      [{ id: 'example-1', cancelled: false, state: 'succeeded', generation: 3 }]
    )
  )
})

test('端点仅回放已知任务，业务写操作和未知接口始终拒绝', () => {
  const data = fixture()
  const rows = routeProductionReplay(data, 'POST', '/__startup/api/tasks/state_snapshot', {
    tasks: [{ task_id: 'example-2' }, { task_id: 'example-1' }],
  }).data.results
  assert.equal(rows[0].status, 'PAUSED')
  assert.equal(rows[1].result_token, '2:20')
  for (const [method, pathname, body] of [
    ['POST', '/__startup/api/generate_note', {}],
    ['POST', '/__startup/api/tasks/resume', {}],
    ['GET', '/__startup/api/task_status/outside'],
    ['GET', '/__startup/api/task_status/../example-1'],
    ['POST', '/__startup/api/tasks/state_snapshot', { tasks: [{ task_id: 'outside' }] }],
    [
      'POST',
      '/__startup/api/tasks/state_snapshot',
      { tasks: Array(101).fill({ task_id: 'example-1' }) },
    ],
  ])
    assert.throws(() => routeProductionReplay(data, method, pathname, body))
})

test('独立末态检查正文／旧版本／分组／磁盘，结果只含固定统计', () => {
  const data = fixture()
  const memory = structuredClone(data.baseline)
  const task = memory.tasks[0]
  Object.assign(task, {
    resultToken: '2:20',
    resultRevision: 2,
    completion: null,
    transcript: data.record.result.transcript,
    audioMeta: data.record.result.audio_meta,
  })
  Object.assign(task.markdown[0], {
    content: data.record.result.markdown,
    resultRevision: 2,
    completion: null,
  })
  const checked = routeProductionReplay(data, 'POST', '/__startup/verify', {
    memory,
    persisted: structuredClone(memory),
  })
  assert.equal(checked.passed, true)
  assert.equal(JSON.stringify(checked).includes('新的合成正文'), false)
  const corrupted = structuredClone(memory)
  corrupted.tasks[0].markdown[0].content = '故意破坏'
  const failed = routeProductionReplay(data, 'POST', '/__startup/verify', {
    memory,
    persisted: corrupted,
  })
  assert.equal(failed.passed, false)
  assert.equal(failed.disk.mismatches.body, 1)
  assert.equal(failed.memoryMatchesPersistence, false)
})
