const test = require('node:test')
const assert = require('node:assert/strict')
const makeLoader = require('./helpers/loadTypescript.cjs')
const load = makeLoader({ '@/utils/apiBase': { apiUrl: path => '/api' + path } })
const { mappedNoteResource } = load('utils/noteResourceMapping.ts')
const { prepareDocsToExport } = load('pages/HomePage/utils/markdownExport.ts')
const original = 'http://127.0.0.1:8483/static/screenshots/source.png'
const map = (state, id = 'a'.repeat(64)) => ({ revision_id: 'revision', original, state,
  resource_id: state === 'ready' ? id : null, evidence: {} })

test('精确映射按修订隔离，缺图不回源，不猜相似名称', () => {
  assert.equal(mappedNoteResource(original, [map('ready')]), '/api/note-repository/resources/' + 'a'.repeat(64))
  assert.equal(mappedNoteResource(original, [map('source_missing')]), null)
  assert.equal(mappedNoteResource(original + '?different', [map('source_missing')]), original + '?different')
  assert.throws(() => mappedNoteResource(original, [map('ready', 'invalid')]))
})

test('Markdown导出不同版本的同原引用不串图；源缺图保留引用且零回源请求', async () => {
  const before = global.fetch, calls = []
  global.fetch = async url => { calls.push(url); return { ok: true, headers: new Headers({ 'content-type': 'image/png' }), arrayBuffer: async () => new Uint8Array([1, 2]).buffer } }
  try {
    const markdown = '![](' + original + ')'
    const result = await prepareDocsToExport([
      { title: 'a', markdown, resourceMaps: [map('ready')] },
      { title: 'b', markdown, resourceMaps: [map('ready', 'b'.repeat(64))] },
      { title: 'missing', markdown, resourceMaps: [map('source_missing')] },
    ], '')
    assert.deepEqual(calls.sort(), ['/api/note-repository/resources/' + 'a'.repeat(64), '/api/note-repository/resources/' + 'b'.repeat(64)])
    assert.equal(result.docs[2].markdown, markdown)
    assert.equal(result.docs[2].images.length, 0)
    assert.equal(result.failedCount, 1)
  } finally { global.fetch = before }
})
