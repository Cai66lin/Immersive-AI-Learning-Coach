const assert = require('node:assert/strict')
const test = require('node:test')
const load = require('./helpers/loadTypescript.cjs')({ '@/utils/apiBase': { apiUrl: path => '/api' + path } })

// 仅替换构建时环境对象，执行真实导出纯逻辑；此测试没有图片下载请求。
const mod = { exports: load('pages/HomePage/utils/markdownExport.ts') }

test('没有可下载图片链接的缺图占位也计入导出失败，正文仍然保留', async () => {
  const markdown = '保留正文 <!--bilinote-missing:abc123-->[截图暂缺（00:02）]'
  const result = await mod.exports.prepareDocsToExport([{ title: 'P29', markdown }], '')
  assert.equal(result.failedCount, 1)
  assert.equal(result.docs[0].markdown, markdown)
  assert.equal(result.docs[0].md_name, 'P29.md')
  assert.deepEqual(result.docs[0].failedImages, ['原片截图暂缺（00:02）'])
  assert.equal(result.docs[0].images.length, 0)
})
