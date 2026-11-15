const test = require('node:test'), assert = require('node:assert/strict')
const fixture = require('./helpers/learningTeaching.cjs'), { nodes, text, button } = fixture

const md = '# 主题\n\n## 1 等待\n\n<a id="k-wait"></a>\n### 1.1 等待条件\n旧文\n'
test('目录定位只滚动正文容器，外层窗口保持位置', () => {
  const { scrollKnowledgeTarget } = require('./helpers/loadTypescript.cjs')()('store/learningAgentStore/presentation.ts')
  const pane = { scrollTop: 80, getBoundingClientRect: () => ({ top: 120 }), clientTop: 1 }
  const target = { getBoundingClientRect: () => ({ top: 320 }) }
  scrollKnowledgeTarget(target, pane)
  assert.equal(pane.scrollTop, 267)
})
test('实际知识渲染在课程和笔记库保留显式换行，普通内容沿原规则', { skip: !process.env.BILINOTE_LINEBREAK_RUNNER }, async () => {
  const { render } = require(process.env.BILINOTE_LINEBREAK_RUNNER)
  for (const newline of ['\n', '\r\n']) {
    const markdown = ['第一行', '第二行', '', '独立段落'].join(newline)
    for (const library of [false, true]) {
      const html = await render(markdown, true, library)
      assert.match(html, /第一行<br\s*\/?>(?:\r?\n)?第二行/)
      assert.match(html, /<p\b[^>]*>独立段落<\/p>/)
      assert.equal((await render(markdown, false, library)).includes('<br'), false)
    }
  }
})
test('真实换行解析保留代码、列表、表格、数学和稳定知识锚点', { skip: !process.env.BILINOTE_LINEBREAK_RUNNER }, async () => {
  const { render } = require(process.env.BILINOTE_LINEBREAK_RUNNER)
  const markdown = '<a id="k-wait"></a>\n### 1.1 等待\n\n- 第一项\n  说明甲\n  说明乙\n\n~~~python\nx = 1\ny = 2\n~~~\n\n| 参数 | 含义 |\n| --- | --- |\n| thread_id | 线程身份 |\n\n$ a + b $\n'
  for (const library of [false, true]) {
    const html = await render(markdown, true, library)
    assert.match(html, /id="k-wait"/)
    assert.match(html, /说明甲<br\s*\/?>(?:\r?\n)?说明乙/)
    assert.match(html, /<table\b/)
    assert.match(html, /class="katex"/)
    assert.ok(html.includes('x = 1\ny = 2'))
    assert.doesNotMatch(html, /x = 1<br/)
  }
})
test('标准解析器拆成段落的空知识锚点仍归入后继标题，代码和其他HTML保持', () => {
  const load = require('./helpers/loadTypescript.cjs')()
  const { remarkKnowledgeAnchors } = load('utils/knowledgeMarkdown.ts')
  const tree = { children: [
    { type: 'paragraph', children: [{ type: 'html', value: '<a id="k-wait">' }, { type: 'html', value: '</a>' }] },
    { type: 'heading', children: [] },
    { type: 'paragraph', children: [{ type: 'inlineCode', value: '<a id="example"></a>' }] },
    { type: 'heading', children: [] },
    { type: 'html', value: '<img src="https://remote.invalid/pixel">' },
  ] }
  remarkKnowledgeAnchors()(tree)
  assert.equal(tree.children[1].data.hProperties.id, 'k-wait')
  assert.equal(tree.children[0].value, '')
  assert.equal(tree.children[3].data, undefined)
  assert.match(tree.children[4].value, /remote.invalid/)
})
function viewDraft() {
  const submitted = [], writes = []
  let answer = {}
  const documents = ['one', 'two'].map((module_id, index) => ({ module_id, note_id: 'note-' + module_id,
    revision: 'proposal-' + module_id, expected_head: null, markdown: md + index, base_markdown: '',
    structure: { title: module_id, links: [] }, base_structure: { headings: [] }, changes: ['## 位置\n新增内容'],
    source_refs: [], examples: [], personal_errors: [], unit_ids: ['unit'] }))
  const draft = { course_id: 'synthetic-course', revision: 'draft-1', documents, published: [], disputes: [], outline: [] }
  const state = { editNotesDraft: value => writes.push(value) }
  const view = fixture('pages/LearningAgentPage/KnowledgeSummary.tsx', { './Content': { default: 'markdown' },
    '@/store/learningAgentStore': { useLearningAgentStore: Object.assign(() => state, { getState: () => state }) } })
  const props = () => ({ draft, answer, edit(value) { answer = value; view.render(props()) },
    submit(value) { submitted.push(value) }, disabled: false })
  view.render(props())
  return { view, draft, submitted, writes, answer: () => answer }
}

test('正文优先，切文档与查看方式保持两篇输入及所选发布范围', () => {
  const f = viewDraft()
  assert.equal(button(f.view, '正文').props['aria-pressed'], true)
  button(f.view, '编辑').props.onClick()
  let areas = nodes(f.view.tree()).filter(row => row.type === 'textarea')
  areas[0].props.onChange({ target: { value: md + '本人独有输入' } })
  button(f.view, 'two').props.onClick()
  assert.deepEqual(f.answer().selected_modules, undefined)
  areas = nodes(f.view.tree()).filter(row => row.type === 'textarea')
  areas[1].props.onChange({ target: { value: md + '第二篇输入' } })
  button(f.view, '正文').props.onClick()
  button(f.view, '确认所选更新').props.onClick()
  assert.deepEqual(f.submitted[0].documents.map(row => row.markdown), [md + '本人独有输入', md + '第二篇输入'])
  assert.equal(f.submitted[0].proposal_revision, 'draft-1')
})

test('同批关联优先预览本人待审稿，返回只改变查看状态', async () => {
  const f = viewDraft()
  const diff = nodes(f.view.tree()).find(row => row.type === 'markdown-diff')
  diff.props.onNoteLink('note-two', 'k-wait')
  f.view.render()
  assert.match(text(f.view.tree()), /two.*待确认/)
  button(f.view, '返回审阅').props.onClick()
  f.view.render()
  assert.equal(f.submitted.length, 0)
  assert.equal(f.writes.length, 0)
})

test('正文说明默认折叠，选中项独立于当前查看文档', () => {
  const f = viewDraft()
  const details = nodes(f.view.tree()).find(row => row.type === 'details' && text(row).includes('本次变更说明'))
  assert.notEqual(details.props.open, true)
  nodes(f.view.tree()).find(row => row.type === 'input' && row.props['aria-label'] === '选择one')
    .props.onChange({ target: { checked: false } })
  button(f.view, 'one').props.onClick()
  button(f.view, '确认所选更新').props.onClick()
  assert.deepEqual(f.submitted[0].documents.map(row => row.module_id), ['two'])
})

test('差异渲染失败保留两份可读正文及错误反馈', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const view = fixture('pages/LearningAgentPage/MarkdownDiff.tsx', {
    './Content': { __esModule: true, default: 'markdown' },
    'react-dom/server': { renderToStaticMarkup() { throw new Error('合成渲染故障') } },
  })
  t.after(view.unmount)
  view.render({ before: '原确认正文', after: '本人当前草稿', identity: 'synthetic-failure', onNoteLink() {} })
  await view.flush()
  t.mock.timers.tick(300); view.render()
  assert.match(text(view.tree()), /差异暂不可用/)
  assert.deepEqual(nodes(view.tree()).filter(row => row.type === 'markdown').map(row => row.props.text), ['原确认正文', '本人当前草稿'])
})
