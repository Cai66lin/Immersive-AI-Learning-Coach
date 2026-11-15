const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')

function fixture(overrides = {}) {
  const requests = [], receipts = new Map()
  let version = 0, current
  class ErrorType extends Error { constructor(category) { super(category); this.category = category } }
  const client = {
    attachments: async () => ({ reading: current ? [{ revision_id: 'revision-1', kind: 'markdown', version, value: current }] : [], drafts: [] }),
    attachment: async (_id, _family, request) => {
      requests.push(structuredClone(request))
      if (receipts.has(request.operation_id)) return receipts.get(request.operation_id)
      if (request.expected_version !== version) throw new ErrorType('attachment_changed')
      version++
      current = request.value
      const result = { saved: true, version }
      receipts.set(request.operation_id, result)
      return result
    }, ...overrides,
  }
  const load = makeLoader({ '@/services/noteRepository': { noteRepository: client, RepositoryRequestError: ErrorType } })
  return { ledger: load('store/noteRepository/attachments.ts').createServerAttachments(client), client, requests }
}
test('阅读写入先取得具体修订基线，服务端确认后才推进版本', async () => {
  const { ledger, requests } = fixture()
  await ledger.write('reading', 'note-1', 'revision-1', 'markdown', { anchor: 'a' })
  await ledger.write('reading', 'note-1', 'revision-1', 'markdown', { anchor: 'b' })
  assert.equal(requests[0].expected_version, 0)
  assert.equal(requests[1].expected_version, 1)
  assert.equal(requests[0].revision_id, 'revision-1')
  assert.equal(ledger.hasPending(), false)
})
test('未取得具体修订时不保存，更不会写旧浏览器库', async () => {
  const { ledger, requests } = fixture()
  await assert.rejects(ledger.write('reading', 'note-1', '', 'markdown', {}), /revision_unavailable/)
  assert.equal(requests.length, 0)
})
test('断线不自动补发，明确重试沿用同操作身份而不重复变更版本', async () => {
  const { ledger, client, requests } = fixture()
  const original = client.attachment
  let disconnected = true
  client.attachment = async (...args) => {
    const result = await original(...args)
    if (disconnected) { disconnected = false; throw new Error('response-lost') }
    return result
  }
  await assert.rejects(ledger.write('reading', 'note-1', 'revision-1', 'markdown', { anchor: 'a' }))
  assert.equal(requests.length, 1)
  assert.equal(ledger.hasPending(), true)
  await ledger.write('reading', 'note-1', 'revision-1', 'markdown', { anchor: 'a' })
  assert.equal(requests.length, 2)
  assert.equal(requests[0].operation_id, requests[1].operation_id)
  assert.equal(ledger.hasPending(), false)
})
test('明确重试时先确认前次不确定写入，再以新版本保存更新的位置', async () => {
  const { ledger, client, requests } = fixture()
  const original = client.attachment
  let disconnected = true
  client.attachment = async (...args) => {
    const result = await original(...args)
    if (disconnected) { disconnected = false; throw new Error('response-lost') }
    return result
  }
  await assert.rejects(ledger.write('reading', 'note-1', 'revision-1', 'markdown', { anchor: 'a' }))
  await ledger.write('reading', 'note-1', 'revision-1', 'markdown', { anchor: 'b' })
  assert.equal(requests.length, 3)
  assert.equal(requests[0].operation_id, requests[1].operation_id)
  assert.notEqual(requests[1].operation_id, requests[2].operation_id)
  assert.equal(requests[2].expected_version, 1)
})
