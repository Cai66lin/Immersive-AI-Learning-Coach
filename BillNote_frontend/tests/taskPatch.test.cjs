const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')({ uuid: { v4: () => '合成版本' } })
const { applyTaskContentPatch, applyTaskSyncPatches } = load('store/taskStore/taskPatch.ts')

function task(id = '合成') {
  return { id, status: 'SUCCESS', generation: 2, resultRevision: 3, resultToken: '旧标记',
    markdown: [{ ver_id: '版本身份', generation: 2, resultRevision: 3, content: '旧正文' }],
    formData: { style: '详细', model_name: '合成模型' }, audioMeta: { title: '合成标题' } }
}

test('相同字段与旧代次不产生新任务，旧修订不推进标记', () => {
  const current = task()
  assert.equal(applyTaskContentPatch(current, { status: 'SUCCESS' }), current)
  assert.equal(applyTaskContentPatch(current, { generation: 1, markdown: '过期', resultToken: '错误标记' }), current)
  assert.equal(applyTaskContentPatch(current, { generation: 2, resultRevision: 2,
    markdown: '过期修订', resultToken: '错误标记' }), current)
  assert.equal(applyTaskContentPatch(current, { generation: 2, resultRevision: 3,
    markdown: '同修订的不一致正文', resultToken: '错误标记' }), current)
})

test('同代次补图只修订原版本，旧版本身份保持', () => {
  const current = task()
  const revised = applyTaskContentPatch(current, { generation: 2, resultRevision: 4,
    markdown: '修订正文', resultToken: '新标记' })
  assert.equal(revised.markdown.length, 1)
  assert.equal(revised.markdown[0].ver_id, '版本身份')
  assert.equal(revised.markdown[0].content, '修订正文')
  assert.equal(revised.resultToken, '新标记')
  assert.equal(current.markdown[0].content, '旧正文')
})

test('同修订相同正文仍补齐全文携带的转录和来源，不只更新标记', () => {
  const current = task()
  const transcript = { full_text: '完整转录' }
  const audioMeta = { title: '完整来源' }
  const next = applyTaskContentPatch(current, { generation: 2, resultRevision: 3,
    markdown: '旧正文', transcript, audioMeta, resultToken: '新标记' })
  assert.equal(next.markdown[0].ver_id, '版本身份')
  assert.equal(next.transcript, transcript)
  assert.equal(next.audioMeta, audioMeta)
  assert.equal(next.resultToken, '新标记')
  assert.equal(applyTaskContentPatch({ ...current, resultRevision: 4 }, {
    generation: 2, resultRevision: 3, markdown: '旧正文', resultToken: '错误标记',
  }).resultRevision, 4)
})

test('新代次追加版本，旧字符串正文仍保留兼容版本', () => {
  const current = { ...task(), markdown: '旧字符串' }
  const next = applyTaskContentPatch(current, { generation: 3, resultRevision: 1, markdown: '新正文' })
  assert.equal(next.markdown.length, 2)
  assert.equal(next.markdown[0].generation, 3)
  assert.equal(next.markdown[1].content, '旧字符串')
})

test('旧无代次版本相同正文只补身份字段，不重复追加', () => {
  const current = { ...task(), markdown: [{ ver_id: '旧身份', content: '旧正文' }] }
  const next = applyTaskContentPatch(current, { generation: 2, resultRevision: 3,
    markdown: '旧正文', resultToken: '新标记' })
  assert.equal(next.markdown.length, 1)
  assert.equal(next.markdown[0].ver_id, '旧身份')
  assert.equal(next.markdown[0].generation, 2)
})

test('请求前引用保护：在途控制变更、删除和控制锁均拒绝旧补丁', () => {
  const expected = task()
  const patch = { id: expected.id, expected, data: { status: 'RUNNING' } }
  const afterControl = { ...expected, status: 'PAUSED' }
  const controlled = [afterControl]
  assert.equal(applyTaskSyncPatches(controlled, [patch]), controlled)
  const removed = []
  assert.equal(applyTaskSyncPatches(removed, [patch]), removed)
  const locked = [expected]
  assert.equal(applyTaskSyncPatches(locked, [patch], () => true), locked)
})

test('一批只变换一次任务数组，未变化任务引用保持，不修改来源数组', () => {
  const first = task('一')
  const second = task('二')
  const third = task('三')
  const tasks = [first, second, third]
  const updated = applyTaskSyncPatches(tasks, [first, second].map(expected => ({
    id: expected.id, expected, data: { status: 'PAUSED' },
  })))
  assert.notEqual(updated, tasks)
  assert.equal(updated[0].status, 'PAUSED')
  assert.equal(updated[1].status, 'PAUSED')
  assert.equal(updated[2], third)
  assert.equal(first.status, 'SUCCESS')
  assert.equal(applyTaskSyncPatches(tasks, [{ id: first.id, expected: first, data: { status: 'SUCCESS' } }]), tasks)
})
