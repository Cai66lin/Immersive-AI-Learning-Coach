const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const ts = require('typescript')

/** 检查单行自适应的渲染约束；实际宽度和悬停由独立浏览器验收覆盖。 */
const source = ts.createSourceFile(
  'NoteGroups.tsx',
  fs.readFileSync(path.join(__dirname, '../src/pages/HomePage/components/NoteGroups.tsx'), 'utf8'),
  ts.ScriptTarget.Latest,
  true,
  ts.ScriptKind.TSX
)

const titles = []
function visit(node) {
  if (
    ts.isJsxElement(node) &&
    node.openingElement.attributes.properties.some(
      attr => ts.isJsxAttribute(attr) && attr.name.getText(source) === 'data-history-title'
    )
  )
    titles.push(node)
  ts.forEachChild(node, visit)
}
visit(source)

test('任务标题保留完整显示名称，不再固定截取十字，悬停也使用该名称', () => {
  assert.equal(titles.length, 1)
  const title = titles[0]
  const content = title.children.filter(ts.isJsxExpression)
  assert.equal(content.length, 1)
  assert.equal(content[0].expression.getText(source), 'label')
  assert.equal(title.parent.openingElement.tagName.getText(source), 'Tooltip')
  const tooltipTitle = title.parent.openingElement.attributes.properties.find(
    attr => ts.isJsxAttribute(attr) && attr.name.getText(source) === 'title'
  )
  assert.equal(tooltipTitle.initializer.expression.getText(source), 'label')
})

test('任务标题占用可收缩的剩余空间，超出时单行省略而不是换行', () => {
  const className = titles[0].openingElement.attributes.properties.find(
    attr => ts.isJsxAttribute(attr) && attr.name.getText(source) === 'className'
  )
  const classes = new Set(className.initializer.text.split(/\s+/))
  for (const name of ['w-0', 'min-w-0', 'flex-1', 'truncate']) assert.ok(classes.has(name), name)
  assert.ok(!classes.has('break-words'))
  assert.ok(![...classes].some(name => name.startsWith('line-clamp-')))
})
