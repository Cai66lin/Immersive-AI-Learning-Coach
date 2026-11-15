const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const fixture = require('./helpers/modelManagement.cjs')
const source = file => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8')

test('笔记／学习一级切换仅项目启用，导航本身不调用模型', () => {
  let calls = 0
  const f = fixture('components/WorkspaceNavigation.tsx', { '@/utils/apiBase': { isProjectDesktop: true } })
  const tree = f.render({ current: 'notes', onSwitch: () => calls++ })
  assert.equal(calls, 0)
  fixture.nodes(tree).find(node => node.type === 'button' && fixture.text(node) === '学习教练').props.onClick()
  assert.equal(calls, 1)
  const production = fixture('components/WorkspaceNavigation.tsx', { '@/utils/apiBase': { isProjectDesktop: false } })
  assert.equal(production.render({ current: 'notes', onSwitch() {} }), null)
})
test('历史快捷动作只预选任务，进入时不再先写入来源副本', () => {
  const home = source('pages/HomePage/Home.tsx')
  assert.match(home, /taskIds:/)
  assert.ok(!home.includes('freezeProjectSources'))
  assert.ok(!source('pages/SettingPage/Model.tsx').includes('to="/learning"'))
})
test('来源与模型分开确认，框架使用保存草稿的统一动作通道', () => {
  const page = source('pages/LearningAgentPage/index.tsx')
  assert.match(page, /createSelectedCourse/)
  assert.match(page, /selectedHistorySources/)
  assert.match(page, /CourseFramework/)
  assert.match(page, /active.kind !== 'framework'/)
  assert.match(page, /sourceBusy/)
})

async function pageFixture(freeze) {
  const handlers = {}, previousWindow = global.window
  global.window = { scrollY: 1000, addEventListener: (name, callback) => { handlers[name] = callback }, removeEventListener() {} }
  const calls = [], history = { tasks: [{ id: 'a', status: 'SUCCESS', markdown: '合成正文',
    audioMeta: { title: '合成笔记' }, formData: { video_url: '' } }], groups: [], assignments: {}, groupOrder: {} }
  const state = { course: null, busy: false, settings: { mode: 'mock' }, health: {}, courses: [], catalogue: [], error: '', draftState: 'saved',
    boot: async () => {}, refresh: async () => {}, leave: async () => true, edit() {}, action: async () => {},
    createCourse: async (...args) => calls.push(args) }
  const useLearningAgentStore = Object.assign(() => state, { getState: () => state })
  const useTaskStore = Object.assign(selector => selector(history), { getState: () => history })
  const f = fixture('pages/LearningAgentPage/index.tsx', {
    '@/utils/apiBase': { isProjectDesktop: true, apiUrl: value => value },
    '@/store/taskStore': { useTaskStore }, '@/store/learningAgentStore': { useLearningAgentStore },
    '@/services/learningAgent': { learningAgent: {} }, '@/services/projectData': { freezeProjectSources: freeze },
    '@/components/WorkspaceNavigation': 'workspace-navigation', './Activity': 'activity', './Content': 'content',
    './ModelPanel': 'model-panel', './Reviews': 'reviews', './CourseFramework': 'course-framework', './CourseModelPlan': 'course-model-plan',
    './HistorySourceSelector': 'source-selector', './learning-agent.css': {},
  })
  f.render({ initialTaskIds: ['a'], onReturn() {} })
  await f.flush()
  fixture.nodes(f.tree()).find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } })
  f.render()
  const create = () => fixture.nodes(f.tree()).find(node => node.type === 'button' && fixture.text(node).includes('新建课程')).props.onClick()
  return { ...f, create, calls, history, handlers, cleanup: () => { global.window = previousWindow } }
}

test('明确确认后才冻结，冻结等待中的双击不会创建两门课', async () => {
  let release, freezes = 0
  const waiting = new Promise(resolve => { release = resolve })
  const f = await pageFixture(async () => { freezes++; return waiting })
  try {
    assert.equal(freezes, 0)
    f.create(); f.create()
    assert.equal(freezes, 1)
    release({ items: [{ id: 'frozen' }] })
    await f.flush()
    assert.deepEqual(f.calls, [[['frozen'], true]])
  } finally { f.cleanup() }
})

test('冻结期间离开页面，迟到来源结果不能再开始模型引导', async () => {
  let release
  const waiting = new Promise(resolve => { release = resolve })
  const f = await pageFixture(async () => waiting)
  try {
    f.create(); f.handlers.pagehide()
    release({ items: [{ id: 'frozen' }] })
    await f.flush()
    assert.equal(f.calls.length, 0)
  } finally { f.cleanup() }
})

test('冻结期间笔记变化则停止，保留选择而不提交旧范围', async () => {
  let release
  const waiting = new Promise(resolve => { release = resolve })
  const f = await pageFixture(async () => waiting)
  try {
    f.create(); f.history.tasks[0].markdown = '变化后的合成正文'
    release({ items: [{ id: 'frozen' }] })
    await f.flush()
    assert.equal(f.calls.length, 0)
    assert.match(fixture.text(f.tree()), /所选笔记不可用/)
    assert.deepEqual(fixture.nodes(f.tree()).find(node => node.type === 'source-selector').props.selected, ['a'])
  } finally { f.cleanup() }
})
