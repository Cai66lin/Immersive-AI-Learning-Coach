const test = require('node:test'), assert = require('node:assert/strict')
const loadTypescript = require('./helpers/loadTypescript.cjs')

class RequestError extends Error { constructor(category) { super(category); this.category = category } }
function fixture() {
  const saved = new Map(), receipts = new Map(), calls = []
  let head = 'head-1', body = '原文', failure = '', draftFailure = false, beforeSave, draftTarget = ''
  const attachments = {
    read: async (_family, _note, revision) => structuredClone(saved.get(revision)),
    write: async (_family, _note, revision, _kind, value) => {
      if (draftFailure || revision === draftTarget) throw new Error('合成草稿失败')
      saved.set(revision, structuredClone(value)); return { saved: true, version: 1 }
    },
  }
  const client = {
    attachments: async () => ({ drafts: [...saved].map(([revision_id, value]) => ({ revision_id, kind: 'markdown', value })) }),
    revise: async (_id, command) => {
      calls.push(structuredClone(command))
      if (receipts.has(command.operation_id)) return receipts.get(command.operation_id)
      if (command.expected_head !== head) throw new RequestError('revision_changed')
      await beforeSave?.()
      head = 'revision:' + command.operation_id; body = command.restore_revision ? '历史原文' : command.markdown
      const result = { saved: true, revision_id: head }
      receipts.set(command.operation_id, result)
      if (failure) { const value = failure; failure = ''; throw new RequestError(value) }
      return result
    },
    detail: async () => ({ head, revisions: [{ id: head, payload: { markdown: body } }] }),
  }
  const load = loadTypescript({ '@/services/noteRepository': { noteRepository: client, RepositoryRequestError: RequestError },
    './attachments': { serverAttachments: attachments } })
  const create = load('store/noteRepository/editing.ts').createNoteEditing
  return { create: () => create(client, attachments), saved, calls,
    responseLost: () => { failure = 'transport_unknown' }, failDraft: () => { draftFailure = true },
    failDraftAt: revision => { draftTarget = revision },
    beforeSave: callback => { beforeSave = callback }, head: () => head,
    detail: client.detail, externalRevision: () => { head = 'external-head'; body = '另一处已保存的正文' } }
}

test('正文草稿、确认保存与历史恢复共用真实编辑入口', async () => {
  const f = fixture(), editing = f.create()
  await editing.open('note', 'head-1', '原文'); editing.change('note', '完整内容 ReAct')
  await editing.saveDraft('note')
  assert.equal(f.saved.get('head-1').markdown, '完整内容 ReAct')
  await editing.publish('note')
  assert.equal(editing.snapshot('note').markdown, '完整内容 ReAct')
  await editing.publish('note', 'history-1')
  assert.equal(editing.snapshot('note').markdown, '历史原文')
})

test('已审阅的关联文档与冻结依赖沿同一保存意图提交，继续编辑则需重新核对', async () => {
  const f = fixture(), editing = f.create()
  await editing.open('note', 'head-1', '原文')
  const preview = { markdown: '# 重排正文', related: [{ note_id: 'other', expected_head: 'other-head', markdown: '更新关联编号' }],
    dependencies: { note: 'head-1', other: 'other-head' } }
  editing.applyPreview('note', preview)
  await editing.publish('note')
  assert.deepEqual(f.calls[0].related, preview.related)
  assert.deepEqual(f.calls[0].dependencies, preview.dependencies)
  editing.change('note', '# 本人继续修改')
  assert.equal(editing.snapshot('note').preview, undefined)
})

test('冲突换基线在新草稿落盘失败后重开，仍恢复本人原输入和待完成意图', async () => {
  const f = fixture(), editing = f.create()
  await editing.open('note', 'head-1', '原文'); editing.change('note', '本人独有的条件')
  f.externalRevision(); await assert.rejects(editing.publish('note'), /revision_changed/)
  f.failDraftAt('external-head'); await assert.rejects(editing.rebase('note', 'external-head'))
  const reopened = f.create(); await reopened.open('note', f.head(), '另一处已保存的正文')
  assert.equal(reopened.snapshot('note').markdown, '本人独有的条件')
  assert.equal(reopened.snapshot('note').error, 'revision_changed')
  f.failDraftAt(''); await reopened.rebase('note', 'external-head')
  const after = f.create(); await after.open('note', f.head(), '另一处已保存的正文')
  assert.equal(after.snapshot('note').markdown, '本人独有的条件')
  assert.equal(after.snapshot('note').baseHead, 'external-head')
})

test('响应丢失并重开后复用同一发布身份', async () => {
  const f = fixture(), editing = f.create()
  await editing.open('note', 'head-1', '原文'); editing.change('note', '本人保存')
  f.responseLost(); await assert.rejects(editing.publish('note'), /transport_unknown/)
  const reopened = f.create()
  await reopened.open('note', f.head(), '已发布正文')
  await reopened.publish('note')
  assert.equal(f.calls[0].operation_id, f.calls[1].operation_id)
  assert.equal(reopened.snapshot('note').markdown, '本人保存')
})

test('保存期间的新输入保留为新草稿', async () => {
  const f = fixture(), editing = f.create()
  await editing.open('note', 'head-1', '原文'); editing.change('note', '先保存')
  f.beforeSave(() => editing.change('note', '继续编辑的内容'))
  await editing.publish('note')
  assert.equal(editing.snapshot('note').markdown, '继续编辑的内容')
  assert.equal(f.saved.get(f.head()).markdown, '继续编辑的内容')
})

test('草稿持久失败时拦住后续发布和关闭', async () => {
  const f = fixture(), editing = f.create()
  await editing.open('note', 'head-1', '原文'); editing.change('note', '保留本人输入')
  f.failDraft()
  await assert.rejects(editing.publish('note'))
  await assert.rejects(editing.settle())
  assert.equal(f.calls.length, 0)
  assert.equal(editing.snapshot('note').markdown, '保留本人输入')
})

test('切换笔记后读取各自保存的草稿', async () => {
  const f = fixture(), editing = f.create()
  await editing.open('note', 'head-1', '原文'); editing.change('note', '暂存内容'); await editing.settle()
  const reopened = f.create(); await reopened.open('note', 'head-1', '原文')
  assert.equal(reopened.snapshot('note').markdown, '暂存内容')
})

function editor(f) {
  const ui = require('./helpers/modelManagement.cjs'), editing = f.create(), calls = []
  const view = ui('pages/HomePage/components/MarkdownEditor.tsx', {
    '@/store/noteRepository/editing': { noteEditing: editing },
    '@/store/noteRepository': { useNoteRepository: { getState: () => ({ refresh: async () => {}, load: f.detail }) } },
  })
  view.render({ noteId: 'note', head: 'head-1', markdown: '原文', onSaved: id => calls.push(id), onClose: () => calls.push('close') })
  return { view, editing, calls, ui }
}

test('共享编辑组件保存正文，并在草稿失败时保留输入与页面', async () => {
  const f = fixture(), e = editor(f); await e.view.flush()
  e.ui.nodes(e.view.tree()).find(row => row.type === 'textarea').props.onChange({ target: { value: '本人完整编辑' } })
  e.view.render()
  e.ui.nodes(e.view.tree()).find(row => row.type === 'button' && e.ui.text(row) === '保存正文').props.onClick()
  await e.view.flush()
  assert.equal(e.calls[0], f.head())
  e.editing.change('note', '尚未保存'); f.failDraft(); e.view.render()
  e.ui.nodes(e.view.tree()).find(row => row.type === 'button' && e.ui.text(row) === '返回阅读').props.onClick()
  await e.view.flush()
  assert.equal(e.calls.includes('close'), false)
  assert.equal(e.editing.snapshot('note').markdown, '尚未保存')
  e.view.unmount()
})

test('共享编辑冲突先展示当前正文，本人对照后才能沿新基线保留输入', async () => {
  const f = fixture(), e = editor(f); await e.view.flush()
  e.editing.change('note', '保留本人独有条件'); f.externalRevision(); e.view.render()
  const click = name => e.ui.nodes(e.view.tree()).find(row => row.type === 'button' && e.ui.text(row) === name).props.onClick()
  click('保存正文'); await e.view.flush()
  assert.equal(e.editing.snapshot('note').baseHead, 'head-1')
  await click('对照当前已保存正文'); e.view.render()
  assert.match(e.ui.text(e.view.tree()), /另一处已保存的正文/)
  await click('已对照，保留输入继续编辑'); await e.view.flush()
  assert.equal(e.editing.snapshot('note').baseHead, 'external-head')
  assert.equal(e.editing.snapshot('note').markdown, '保留本人独有条件')
  e.view.unmount()
})


test('知识正文的未定位编号引用须核对，继续改文后重新核对', async () => {
  const f = fixture(), e = editor(f); await e.view.flush()
  const content = '# 知识\n\n## 1 原理\n\n<a id="k-a"></a>\n### 1.1 判断\n具体见1.2节。'
  e.editing.change('note', content)
  e.view.render({ noteId: 'note', head: 'head-1', markdown: '原文', knowledge: true, onSaved: () => {}, onClose: () => {} })
  const save = () => e.ui.nodes(e.view.tree()).find(row => row.type === 'button' && e.ui.text(row) === '保存正文')
  assert.equal(save().props.disabled, true)
  e.ui.nodes(e.view.tree()).find(row => row.type === 'input' && row.props.type === 'checkbox').props.onChange({ target: { checked: true } })
  e.view.render(); assert.equal(save().props.disabled, false)
  e.ui.nodes(e.view.tree()).find(row => row.type === 'textarea').props.onChange({ target: { value: content + '新增内容' } })
  e.view.render(); assert.equal(save().props.disabled, true)
  e.view.unmount()
})
