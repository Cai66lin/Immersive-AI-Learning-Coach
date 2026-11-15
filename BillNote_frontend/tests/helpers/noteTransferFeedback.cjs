/** 只使用合成操作与DOM替身记录滚动／焦点，不发送下载或其它真实请求。 */
const { fixture, nodes, text } = require('./noteTransferSettings.cjs')
const operation = (id, state = 'completed') => ({ id, kind: 'export', state, phase: state === 'completed' ? 'completed' : 'building',
  request: { profile: 'complete', note_ids: ['synthetic-note'] }, progress: { counts: { notes: 1, revisions: 2, resources: 1 } },
  result: state === 'completed' ? { bytes: 10600 } : null, error: null })

function feedbackFixture({ initial = [], reducedMotion = false, initialState = 'completed' } = {}) {
  const view = fixture(initial, {}, { matchMedia: query => ({ matches: reducedMotion && query === '(prefers-reduced-motion: reduce)' }) })
  let latest = null
  view.transfer.export = async (id, profile, ids) => {
    view.calls.push(['export', id, profile, ids])
    latest = operation(id, initialState)
    view.setOperations([latest, ...initial.filter(row => row.id !== id)])
    return latest
  }
  const create = async () => {
    view.tab('导出笔记')
    const pending = view.button('创建导出文件').props.onClick()
    view.render(); await pending; await view.flush()
    return latest
  }
  const finish = async () => {
    latest = { ...latest, state: 'completed', phase: 'completed', result: { bytes: 10600 } }
    view.setOperations([latest, ...initial.filter(row => row.id !== latest.id)])
    await view.tick()
    return latest
  }
  const records = async () => { view.button('查看操作记录').props.onClick(); view.render(); await view.flush() }
  return { ...view, create, finish, records, latest: () => latest, nodes, text }
}
module.exports = { feedbackFixture, operation, nodes, text }
