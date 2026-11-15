const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')

test('实际服务模块加载不联网，读取协议与旧包裹拦截器分开', async context => {
  const requests = [], original = global.fetch
  global.fetch = async (url, options) => {
    requests.push([url, options])
    return { ok: true, json: async () => ({ enabled: true }) }
  }
  context.after(() => { global.fetch = original })
  const load = makeLoader({ '@/utils/apiBase': { apiUrl: path => 'http://synthetic/api' + path } })
  const { noteRepository } = load('services/noteRepository.ts')
  assert.equal(requests.length, 0)
  assert.deepEqual(await noteRepository.status(), { enabled: true })
  assert.equal(requests.length, 1)
  assert.equal(requests[0][1].credentials, 'omit')
})
test('网络保存失败只返回不确定分类，不隐藏重试或回显参数', async context => {
  const requests = [], original = global.fetch
  global.fetch = async (_url, options) => { requests.push(options); throw new Error('不得展示的模拟错误原文') }
  context.after(() => { global.fetch = original })
  const load = makeLoader({ '@/utils/apiBase': { apiUrl: path => path } })
  const { noteRepository } = load('services/noteRepository.ts')
  await assert.rejects(noteRepository.attachment('note-1', 'drafts', {
    operation_id: 'write-1', revision_id: 'revision-1', kind: 'chat', value: { text: '合成草稿' }, expected_version: 0,
  }), error => error.category === 'transport_unknown' && error.uncertain === true && !error.message.includes('原文'))
  assert.equal(requests.length, 1)
})
test('ZIP上传直接发送File二进制，不读取成base64或巨大JSON', async context => {
  const requests = [], original = global.fetch
  global.fetch = async (_url, options) => { requests.push(options); return { ok: true, json: async () => ({ state: 'ready' }) } }
  context.after(() => { global.fetch = original })
  const load = makeLoader({ '@/utils/apiBase': { apiUrl: path => path } })
  const { noteTransfer } = load('services/noteTransfer.ts')
  const file = new Blob(['synthetic-zip'], { type: 'application/zip' })
  await noteTransfer.upload('import-1', file)
  assert.equal(requests.length, 1)
  assert.equal(requests[0].body, file)
  assert.equal(requests[0].headers['Content-Type'], 'application/zip')
})
test('稳定修订投影不会把活动代次或较新分支冒充当前头', () => {
  const load = makeLoader()
  const { projectNote } = load('store/noteRepository/projection.ts')
  const payload = text => ({ markdown: text, transcript: {}, audio_meta: {}, source: {}, completion: {}, model: {}, form: {} })
  const note = { id: 'note-1', head: 'old-head', created: 1, updated: 1, metadata: {}, run: { id: 'run-2', generation: 2, state: 'failed', request: {} } }
  const task = projectNote(note, { revisions: [
    { id: 'new-branch', ordinal: 2, created: 2, payload: payload('保留分支，不自动切头') },
    { id: 'old-head', ordinal: 1, created: 1, payload: payload('已有成果') },
  ] })
  assert.equal(task.repository.headRevisionId, 'old-head')
  assert.equal(task.status, 'FAILED')
  assert.equal(task.markdown.find(row => row.ver_id === task.repository.headRevisionId).content, '已有成果')
})
