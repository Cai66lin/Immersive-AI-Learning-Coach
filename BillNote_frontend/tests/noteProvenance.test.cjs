const test = require('node:test')
const assert = require('node:assert/strict')
const load = require('./helpers/loadTypescript.cjs')()
const { projectNote } = load('store/noteRepository/projection.ts')
const { isReadable } = load('pages/HomePage/utils/taskNavigation.ts')
const { canControlTask } = load('pages/HomePage/utils/taskControl.ts')
const note = { id: 'origin', head: 'revision', metadata: {}, run: null, created: 0, updated: 0, sequence: 1,
  provenance: { source_id: 'source', task_id: 'task', snapshot_id: 'snapshot', payload: { source_status: 'PENDING', source_generation: 0, title: '原题名', resume_reason: 'evidence_unavailable' } } }
const detail = { ...note, revisions: [{ id: 'revision', ordinal: 1, created: 0, resource_maps: [],
  payload: { markdown: '旧成果', form: {}, model: {}, source: {}, audio_meta: {}, transcript: {}, completion: {} } }],
  provenance: { ...note.provenance, details: { transcript: { full_text: '任务级转写' }, form: { video_url: 'https://example.test' } } } }

test('已有旧成果保留原状态与未知归属，可阅读但不能当作原任务已成功或可续作', () => {
  const task = projectNote(note, detail)
  assert.equal(task.status, 'PENDING')
  assert.equal(task.audioMeta.title, '原题名')
  assert.equal(task.transcript.full_text, '任务级转写')
  assert.equal(task.markdown[0].created_at, '')
  assert.equal(isReadable(task), true)
  for (const action of ['resume', 'pause', 'cancel']) assert.equal(canControlTask(task, action), false)
})

test('无正文历史不投影虚假成功，旧来源不覆盖后来真实新运行状态', () => {
  assert.equal(projectNote({ ...note, head: null }).status, 'PENDING')
  assert.equal(projectNote({ ...note, run: { id: 'run', generation: 1, state: 'failed', request: {} } }).status, 'FAILED')
})
