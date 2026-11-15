const test = require('node:test'), assert = require('node:assert/strict')
const load = require('./helpers/loadTypescript.cjs')()
const { knowledgeSections, arrangeKnowledge, knowledgeLink, remarkKnowledgeAnchors } = load('utils/knowledgeMarkdown.ts')
const body = '# 课程知识\n\n## 目录\n\n旧目录\n\n## 1 原理\n\n上位知识说明。\n\n<a id="k-a"></a>\n### 1.1 Alpha\n\n示例 A 及限定。\n\n<a id="k-b"></a>\n### 1.2 Beta\n\n示例 B。\n'

test('移动知识块保留各自原文和稳定锚点，同步编号目录', () => {
  const result = arrangeKnowledge(body, 'k-b', 'up')
  assert.match(result, /### 1.1 Beta[\s\S]*示例 B[\s\S]*### 1.2 Alpha[\s\S]*示例 A 及限定/)
  assert.match(result, /\[1.1 Beta\]\(#k-b\)/)
  assert.equal(knowledgeSections(result).find(row => row.anchor === 'k-a').number, '1.2')
})

test('目录前的章节锚点、引用式快捷标签和CRLF代码在重排后保留', () => {
  const original = body.replace('## 1 原理', '<a id="chapter-one"></a>\n## 1 原理') +
    '\n[1.1 Alpha]: #k-a\n\n[1.1 Alpha]\n\n```md\n[1.1 Alpha]\n```\n'
  const result = arrangeKnowledge(original.replace(/\n/g, '\r\n'), 'k-b', 'up')
  assert.ok(result.includes('<a id="chapter-one"></a>\r\n## 1 原理'))
  assert.ok(result.includes('[1.2 Alpha](#k-a)'))
  assert.ok(result.includes('```md\r\n[1.1 Alpha]\r\n```'))
  assert.equal(/(?<!\r)\n/.test(result), false)
})

test('重排同步带知识身份的正文编号引用，代码示例保持原文', () => {
  const example = '\n`[1.1 Alpha](#k-a)`\n'
  const result = arrangeKnowledge(body + '\n具体见[1.1 Alpha](#k-a)。\n' + example, 'k-b', 'up')
  assert.match(result, /具体见\[1.2 Alpha\]\(#k-a\)/)
  assert.ok(result.includes(example))
})

test('升降层级采用三级显示，逻辑关系用编号表达', () => {
  const nested = arrangeKnowledge(body, 'k-b', 'indent')
  assert.match(nested, /### 1.1.1 Beta/)
  assert.doesNotMatch(nested, /^####/m)
  assert.match(arrangeKnowledge(nested, 'k-b', 'outdent'), /### 1.2 Beta/)
  assert.throws(() => arrangeKnowledge(body, 'k-a', 'indent'))
})

test('代码中的标题和锚点保留为示例，不参与目录', () => {
  const example = body + '\n```md\n<a id="fake"></a>\n### 5.1 示例代码\n```'
  assert.equal(knowledgeSections(example).filter(row => row.number).length, 3)
  assert.match(arrangeKnowledge(example, 'k-b', 'up'), /### 5.1 示例代码/)
})

test('移动末节时全篇出处章节保留原位', () => {
  const sources = '\n## 出处\n\n完整来源。\n'
  const result = arrangeKnowledge(body + sources, 'k-b', 'up')
  assert.ok(result.indexOf('## 出处') > result.indexOf('### 1.2 Alpha'))
  assert.match(result, /## 出处\n\n完整来源/)
})

test('稳定跨文档地址严格限制身份和锚点', () => {
  assert.deepEqual(knowledgeLink('bilinote://note/note-1#k-a'), { noteId: 'note-1', anchor: 'k-a' })
  for (const invalid of ['javascript:alert(1)', 'bilinote://note/../private#k-a', 'bilinote://note/note-1?key=x#k-a'])
    assert.equal(knowledgeLink(invalid), null)
})

test('渲染只放行精确空锚点，不解释任意HTML', () => {
  const safe = { type: 'root', children: [{ type: 'html', value: '<a id="k-a"></a>' }, { type: 'heading' }] }
  remarkKnowledgeAnchors()(safe)
  assert.equal(safe.children[1].data.hProperties.id, 'k-a')
  const unsafe = { type: 'root', children: [{ type: 'html', value: '<a id="k-a" onclick="bad()"></a>' }, { type: 'heading' }] }
  remarkKnowledgeAnchors()(unsafe)
  assert.equal(unsafe.children[1].data, undefined)
})


test('没有稳定链接的编号引用单列核对，代码和已定位引用不混入', () => {
  const { knowledgeReferenceWarnings } = load('utils/knowledgeMarkdown.ts')
  const result = knowledgeReferenceWarnings(body + '\n具体见1.1节。\n`具体见2.3节`\n参见[1.2 Beta](#k-b)。')
  assert.equal(result.length, 1)
  assert.match(result[0], /1\.1/)
})


test('引用标签按阅读器归一化并保留首定义，实际改写不触及后定义及代码', () => {
  const { markdownTargets, mapKnowledgeLinks } = load('utils/knowledgeMarkdown.ts')
  for (const [label, definition] of [['ref', 'REF'], ['Straße', 'STRASSE'], ['ϴ', 'Θ']]) {
    const example = '\n```md\n[B][ref]\n[ref]: bilinote://note/example#k-example\n```\n'
    const original = `[B][${label}]\n\n[${definition}]: bilinote://note/b#k-b\n[${label}]: https://example.invalid/later\n` + example
    assert.deepEqual(markdownTargets(original).map(row => row.target), ['bilinote://note/b#k-b'])
    const changed = mapKnowledgeLinks(original, () => 'B.md#k-b')
    assert.ok(changed.includes(`[${definition}]: B.md#k-b`))
    assert.ok(changed.includes(`[${label}]: https://example.invalid/later`))
    assert.ok(changed.endsWith(example))
  }
  assert.deepEqual(markdownTargets('[B][label\u00a0A]\n\n[label A]: bilinote://note/b#k-b'), [])
})
