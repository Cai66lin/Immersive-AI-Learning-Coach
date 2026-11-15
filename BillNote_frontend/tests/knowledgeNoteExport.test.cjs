const test = require('node:test'), assert = require('node:assert/strict')
const load = require('./helpers/loadTypescript.cjs')({ '@/utils/noteResourceMapping': { mappedNoteResource: value => value } })
const { prepareKnowledgeToExport } = load('pages/HomePage/utils/markdownExport.ts')
const document = (id, anchor, extra = '') => ({ note_id: id, markdown: `# 同名模块\n\n<a id="${anchor}"></a>\n### 1.1 知识\n${extra}`,
  structure: { title: '同名模块', anchors: [anchor] } })

test('互引文档重名时产生唯一文件名，正文只改导出副本的链接', async () => {
  const first = document('a', 'k-a', '[B](bilinote://note/b#k-b)'), second = document('b', 'k-b', '[A](bilinote://note/a#k-a)')
  const original = first.markdown
  const result = await prepareKnowledgeToExport([first, second], 'http://synthetic')
  assert.equal(result.docs[0].md_name, '同名模块.md')
  assert.equal(result.docs[1].md_name, '同名模块-2.md')
  assert.ok(result.docs[0].markdown.includes(encodeURI('同名模块-2.md') + '#k-b'))
  assert.equal(first.markdown, original)
  assert.equal(result.failedCount, 0)
})

test('引用闭包不完整时在任何资源下载之前停止', async () => {
  await assert.rejects(prepareKnowledgeToExport([document('a', 'k-a', '[缺失](bilinote://note/b#k-b)')], 'http://synthetic'), /引用文档或章节缺失/)
  await assert.rejects(prepareKnowledgeToExport([document('a', 'k-a'), document('a', 'k-b')], 'http://synthetic'), /身份重复/)
})

test('示例代码中的知识地址按原文保留', async () => {
  const example = '\n```md\n[示例](bilinote://note/example#k-example)\n```\n`[行内](bilinote://note/example#k-example)`'
  const result = await prepareKnowledgeToExport([document('a', 'k-a', example)], 'http://synthetic')
  assert.ok(result.docs[0].markdown.includes(example))
})

test('引用式受管配图完整导出，代码中的同址与外网图片均不读取或改写', async () => {
  const resource = '/api/note-repository/resources/' + 'a'.repeat(64)
  const example = `\n\`\`\`md\n![代码](${resource})\n![外址](https://example.invalid/x.png)\n\`\`\`\n`
  const body = document('a', 'k-a', `![配图][image]\n\n[image]: ${resource}\n${example}`)
  const original = global.fetch, calls = []
  global.fetch = async url => { calls.push(String(url)); return new Response(new Uint8Array([1, 2]), { headers: { 'content-type': 'image/png' } }) }
  try {
    const result = await prepareKnowledgeToExport([body], 'http://synthetic')
    assert.equal(result.docs[0].images.length, 1)
    assert.match(result.docs[0].markdown, /\[image\]: assets\//)
    assert.ok(result.docs[0].markdown.includes(example))
    assert.deepEqual(calls, ['http://synthetic' + resource])
  } finally { global.fetch = original }
})

test('引用式知识链接也改为离线路径，实际外网图片在下载前拒绝', async () => {
  const result = await prepareKnowledgeToExport([document('a', 'k-a', '[B][related]\n\n[related]: bilinote://note/b#k-b'), document('b', 'k-b')], 'http://synthetic')
  assert.doesNotMatch(result.docs[0].markdown, /bilinote:\/\/note/)
  await assert.rejects(prepareKnowledgeToExport([document('a', 'k-a', '![外图](https://example.invalid/x.png)')], 'http://synthetic'), /受管/)
})


test('重复定义及Unicode引用导出真正首定义的知识和配图', async () => {
  const first = '/api/note-repository/resources/' + 'a'.repeat(64), later = '/api/note-repository/resources/' + 'b'.repeat(64)
  const example = `\n\`\`\`md\n![代码][image]\n[image]: ${later}\n\`\`\`\n`
  const body = document('a', 'k-a', `[B][Straße]\n![配图][ϴ]\n\n[STRASSE]: bilinote://note/b#k-b\n[Straße]: https://example.invalid/later\n[Θ]: ${first}\n[ϴ]: ${later}\n` + example)
  const previous = global.fetch, calls = []
  global.fetch = async url => { calls.push(String(url)); return new Response(new Uint8Array([1]), { headers: { 'content-type': 'image/png' } }) }
  try {
    const result = await prepareKnowledgeToExport([body, document('b', 'k-b')], 'http://synthetic')
    assert.deepEqual(calls, ['http://synthetic' + first])
    assert.match(result.docs[0].markdown, /\[Θ\]: assets\//)
    assert.ok(result.docs[0].markdown.includes(`[ϴ]: ${later}`))
    assert.ok(result.docs[0].markdown.includes(encodeURI(result.docs[1].md_name) + '#k-b'))
    assert.ok(result.docs[0].markdown.endsWith(example))
    assert.equal(result.failedCount, 0)
  } finally { global.fetch = previous }
  await assert.rejects(prepareKnowledgeToExport([body], 'http://synthetic'), /引用文档或章节缺失/)
})
