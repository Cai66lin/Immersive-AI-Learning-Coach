const test = require('node:test')
const assert = require('node:assert/strict')
const { sourceTask, storeFixture, formFixture, badge, makeLoader, modelStoreFixture } = require('./helpers/noteRegeneration.cjs')

test('实际原表单不把无运行的旧PENDING当作正在生成', async () => {
  const f = formFixture()
  f.render(); await f.flush()
  assert.equal(f.primary().props.disabled, false)
  assert.match(f.text(f.primary()), /重新生成/)
  assert.equal(f.store.getState().tasks[0].status, 'PENDING')
  assert.equal(f.requests.length, 0)
})

test('原表单和实际Store只向原ID提交一次，旧正文和来源标记保留', async () => {
  let finish
  const f = formFixture({ generate: () => new Promise(resolve => { finish = resolve }) })
  f.render(); await f.flush()
  const first = f.submit()
  const second = f.submit()
  assert.equal(f.requests.length, 1)
  assert.equal(f.requests[0].task_id, f.task.id)
  assert.deepEqual(f.store.getState().tasks[0].markdown, f.task.markdown)
  finish({ generation: 1, queue: { state: 'queued', paused: true, generation: 1 } })
  await Promise.all([first, second])
  f.render()
  assert.equal(f.primary().props.disabled, true)
  assert.equal(f.store.getState().tasks.length, 1)
  assert.equal(f.store.getState().tasks[0].repository.source.status, 'PENDING')
})

test('实际Store的独立重新生成调用也不能并发重入', async () => {
  let finish
  const f = storeFixture({ generate: () => new Promise(resolve => { finish = resolve }) })
  const first = f.store.getState().retryTask(f.task.id)
  const second = f.store.getState().retryTask(f.task.id)
  assert.equal(f.requests.length, 1)
  finish({ generation: 1, queue: { state: 'queued' } })
  await Promise.all([first, second])
  assert.deepEqual(f.store.getState().tasks[0].markdown, f.task.markdown)
})

test('真实排队运行及收费不确定仍禁止表单重新提交', async () => {
  for (const patch of [
    { queue: { state: 'queued' } },
    { status: 'RUNNING', repository: { ...sourceTask().repository, runId: 'new-run' } },
  ]) {
    const f = formFixture({ task: patch })
    f.render(); await f.flush()
    assert.equal(f.primary().props.disabled, true)
    await f.submit()
    assert.equal(f.requests.length, 0)
  }
})

test('不确定运行只开放明确确认入口，普通提交不隐式请求', async () => {
  const f = formFixture({ task: { status: 'PAUSED', repository: { ...sourceTask().repository, runId: 'uncertain-run', uncertain: true } } })
  f.render(); await f.flush()
  assert.equal(f.primary().props.disabled, false)
  assert.match(f.text(f.primary()), /确认后重新生成/)
  await f.submit()
  assert.equal(f.requests.length, 0)
})

test('失败不删除旧成果、分组或原来源状态，不自动追加请求', async () => {
  const f = storeFixture({ generate: async () => { throw new Error('仅合成请求失败') } })
  await f.store.getState().retryTask(f.task.id)
  assert.equal(f.requests.length, 1)
  assert.deepEqual(f.store.getState().tasks[0], f.task)
})

test('响应迟到不能将已由服务端读回的新成功状态降为PENDING', async () => {
  let finish
  const f = storeFixture({ generate: () => new Promise(resolve => { finish = resolve }) })
  const pending = f.store.getState().retryTask(f.task.id)
  const authoritative = { ...f.task, generation: 1, status: 'SUCCESS', markdown: [{ ver_id: 'new', content: '新合成正文' }],
    repository: { ...f.task.repository, runId: 'accepted-run', headRevisionId: 'new' } }
  f.store.setState({ tasks: [authoritative] })
  finish({ generation: 1, queue: { state: 'queued' } })
  await pending
  assert.deepEqual(f.store.getState().tasks[0], authoritative)
})

test('来源胶囊区别旧待处理与真正排队，不能伪装为已完成', () => {
  assert.equal(badge(sourceTask()), '来源待处理')
  assert.equal(badge(sourceTask({ queue: { state: 'queued' } })), '排队中')
  assert.equal(badge(sourceTask({ status: 'SUCCESS' })), '已完成')
})

test('冷列表身份元数据令自动组标题在详情前后相同，不修改源名称或排序', () => {
  const load = makeLoader()
  const { projectNote } = load('store/noteRepository/projection.ts')
  const { buildGroups } = load('pages/HomePage/utils/taskGroups.ts')
  const metadata = page => ({ audio_meta: { title: `合成课程 P${page} 主题` }, form: { video_url: `https://www.bilibili.com/video/BVsynthetic?p=${page}`, platform: 'bilibili' } })
  const notes = [1, 10].map(page => ({ id: 'note-' + page, head: 'revision-' + page, metadata: metadata(page), run: null,
    provenance: { payload: { source_status: 'PENDING', title: metadata(page).audio_meta.title } } }))
  const tasks = notes.map(value => projectNote(value))
  const args = { tasks, groups: [{ id: 'auto:BVsynthetic', kind: 'auto', name: '原合成组名' }], assignments: {}, groupOrder: { 'auto:BVsynthetic': ['note-10', 'note-1'] } }
  const before = buildGroups(args)
  const details = { ...notes[1], revisions: [{ id: notes[1].head, ordinal: 1, payload: { ...metadata(10), markdown: '正文不得用于列表分组', model: {} } }] }
  const after = buildGroups({ ...args, tasks: [tasks[0], projectNote(notes[1], details)] })
  assert.deepEqual(before.map(group => group.members.map(value => value.label)), after.map(group => group.members.map(value => value.label)))
  assert.deepEqual(before[0].members.map(value => value.task.id), ['note-10', 'note-1'])
  assert.equal(before[0].name, '原合成组名')
  assert.equal(before[0].members.some(value => value.label.startsWith('合成课程')), false)
  assert.equal(notes[1].metadata.audio_meta.title, '合成课程 P10 主题')
})

test('旧模式的PENDING仍按原忙碌规则处理，未保存阻止生成', async () => {
  for (const options of [{ repository: false }, { saveBlocked: true }]) {
    const f = formFixture(options)
    f.render(); await f.flush()
    assert.equal(f.primary().props.disabled, true)
    await f.submit()
    assert.equal(f.requests.length, 0)
  }
})

test('提交期间即时反馈并阻止重入，切换当前笔记不会把回执写到另一篇', async () => {
  let finish
  const f = formFixture({ generate: () => new Promise(resolve => { finish = resolve }) })
  f.render(); await f.flush()
  const pending = f.submit()
  f.render()
  assert.match(f.text(f.primary()), /正在提交/)
  assert.equal(f.primary().props.disabled, true)
  const other = sourceTask({ id: 'other-note' })
  f.store.setState({ tasks: [f.task, other], currentTaskId: other.id })
  f.render()
  await f.submit()
  assert.equal(f.requests.length, 1)
  finish({ generation: 1, queue: { state: 'queued' } })
  await pending
  assert.deepEqual(f.store.getState().tasks[1], other)
  assert.equal(f.store.getState().currentTaskId, other.id)
  assert.equal(f.store.getState().tasks[0].generation, 1)
})

test('Store直接调用也保留真实忙碌和不确定门禁，投影不丢不确定标记', async () => {
  for (const patch of [{ queue: { state: 'queued', paused: true } },
    { status: 'PAUSED', repository: { ...sourceTask().repository, runId: 'new-run', uncertain: true } }]) {
    const f = storeFixture({ task: patch })
    await f.store.getState().retryTask(f.task.id)
    assert.equal(f.requests.length, 0)
    assert.deepEqual(f.store.getState().tasks[0], f.task)
  }
  const { projectNote } = makeLoader()('store/noteRepository/projection.ts')
  const value = projectNote({ id: 'uncertain-note', head: null, metadata: {},
    run: { id: 'uncertain-run', generation: 1, state: 'paused', uncertain: 1, request: {} } })
  assert.equal(value.repository.uncertain, true)
})

test('受理响应失联或不完整时保留旧成果，权威核对前不允许重复提交', async () => {
  for (const generate of [async () => { throw { code: -1, data: null } }, async () => ({ generation: 1 })]) {
    const f = storeFixture({ generate })
    await f.store.getState().retryTask(f.task.id)
    await f.store.getState().retryTask(f.task.id)
    assert.equal(f.requests.length, 1)
    assert.equal(f.store.getState().tasks[0].repository.uncertain, true)
    assert.deepEqual(f.store.getState().tasks[0].markdown, f.task.markdown)
    assert.equal(f.store.getState().tasks[0].repository.source.status, 'PENDING')
  }
})

test('实际表单与模型Store：手选后经历同篇轮询及迟到详情仍保留，切换篇才按身份重建', async () => {
  const models = modelStoreFixture()
  await models.store.getState().loadEnabledModels()
  const original = { ...sourceTask().formData, provider_id: models.shared.models[0].provider_id, model_name: 'original-model' }
  const f = formFixture({ modelFixture: models, task: { formData: original } })
  f.render(); await f.flush()
  f.modelSelect().props.onValueChange(models.key(1))
  for (let index = 0; index < 3; index++) {
    f.store.setState({ tasks: [{ ...f.task, formData: { ...original } }] })
    f.render(); await f.flush()
    assert.equal(f.values.model_name, models.key(1))
  }
  f.store.setState({ tasks: [{ ...f.task, formData: { ...original, extras: '仅合成迟到详情' } }] })
  f.render(); await f.flush()
  assert.equal(f.values.model_name, models.key(1))
  const other = sourceTask({ id: 'another-note', formData: original })
  f.store.setState({ tasks: [f.task, other], currentTaskId: other.id })
  f.render(); await f.flush()
  assert.equal(f.values.model_name, models.key(0))
  assert.equal(f.requests.length, 0)
})

test('模型下拉仅展开读取本地目录，收起不读取，手选仅保存一次明确默认', async () => {
  const models = modelStoreFixture()
  await models.store.getState().loadEnabledModels()
  const f = formFixture({ modelFixture: models })
  f.render(); await f.flush()
  const before = models.reads.length
  await f.modelSelect().props.onOpenChange(true)
  f.render(); await f.flush()
  assert.equal(models.reads.length, before + 1)
  f.modelSelect().props.onValueChange(models.key(1))
  await f.modelSelect().props.onOpenChange(false)
  f.render(); await f.flush()
  assert.equal(models.reads.length, before + 1)
  assert.deepEqual(models.saves, [{ business: 'generation', id: 2 }])
  assert.equal(f.requests.length, 0)
})

test('真实模型名作为选中展示，同名选项用供应商展示名区分且不暴露内部ID', async () => {
  const models = modelStoreFixture()
  await models.store.getState().loadEnabledModels()
  const f = formFixture({ modelFixture: models })
  f.render(); await f.flush()
  f.modelSelect().props.onValueChange(models.key(0))
  f.render()
  const labels = f.modelOptions().map(f.text)
  assert.ok(labels[0].includes('original-model') && labels[0].includes('供应商甲'))
  assert.ok(labels[2].includes('供应商丙'))
  assert.equal(labels.some(value => value.includes('long-internal-provider-a') || value.includes('provider-c')), false)
  assert.equal(f.selectedText(), 'original-model')
  assert.equal(f.modelOptions()[0].props.value, models.key(0))
  assert.equal(f.modelOptions()[2].props.value, models.key(2))
})

test('模型已不可用时明确提示且拒绝生成，不把同名另一供应商当作替代', async () => {
  const models = modelStoreFixture()
  await models.store.getState().loadEnabledModels()
  const f = formFixture({ modelFixture: models })
  f.render(); await f.flush()
  f.modelSelect().props.onValueChange(models.key(0))
  models.shared.models = models.shared.models.filter(row => row.id !== 1)
  await models.store.getState().loadEnabledModels()
  f.render(); await f.flush()
  assert.equal(f.modelSelect().props.value, '')
  assert.match(f.modelText(), /不可用|重新选择/)
  await f.submit()
  assert.equal(f.requests.length, 0)
})

test('轮询后原ID提交仍使用手选供应商与原模型标识，不沿旧版本模型发送', async () => {
  const models = modelStoreFixture()
  await models.store.getState().loadEnabledModels()
  const f = formFixture({ modelFixture: models })
  f.render(); await f.flush()
  f.modelSelect().props.onValueChange(models.key(1))
  f.store.setState({ tasks: [{ ...f.task, formData: { ...f.task.formData } }] })
  f.render(); await f.flush()
  await f.submit()
  assert.equal(f.requests.length, 1)
  assert.equal(f.requests[0].task_id, f.task.id)
  assert.equal(f.requests[0].provider_id, 'provider-b')
  assert.equal(f.requests[0].model_name, 'other-model')
})

test('跨篇迟到的旧下拉选择不能改写新篇或保存错误默认', async () => {
  const models = modelStoreFixture()
  await models.store.getState().loadEnabledModels()
  const f = formFixture({ modelFixture: models })
  f.render(); await f.flush()
  const previous = f.modelSelect().props.onValueChange
  const other = sourceTask({ id: 'different-note' })
  f.store.setState({ tasks: [f.task, other], currentTaskId: other.id })
  f.render(); await f.flush()
  const before = f.values.model_name
  previous(models.key(1))
  assert.equal(f.values.model_name, before)
  assert.deepEqual(models.saves, [])
  assert.equal(f.requests.length, 0)
})

test('明确默认保存失败不撤销表单选择，也不自动补发保存或生成', async () => {
  const models = modelStoreFixture({ save: async () => { throw new Error('仅合成保存失败') } })
  await models.store.getState().loadEnabledModels()
  const f = formFixture({ modelFixture: models })
  f.render(); await f.flush()
  f.modelSelect().props.onValueChange(models.key(1))
  await f.flush()
  f.store.setState({ tasks: [{ ...f.task, formData: { ...f.task.formData } }] })
  f.render(); await f.flush()
  assert.equal(f.values.model_name, models.key(1))
  assert.equal(models.saves.length, 1)
  assert.equal(f.requests.length, 0)
})

test('生产旧模式保留原名称值与下拉开合读取行为，不保存项目默认', async () => {
  const f = formFixture({ repository: false, projectDesktop: false, task: { status: 'SUCCESS' } })
  f.render(); await f.flush()
  const before = f.localModelReads.length
  f.modelSelect().props.onOpenChange(true)
  f.modelSelect().props.onOpenChange(false)
  assert.equal(f.localModelReads.length, before + 2)
  assert.equal(f.modelOptions()[0].props.value, f.task.formData.model_name)
  assert.equal(f.values.model_name, f.task.formData.model_name)
  assert.equal(f.requests.length, 0)
})
