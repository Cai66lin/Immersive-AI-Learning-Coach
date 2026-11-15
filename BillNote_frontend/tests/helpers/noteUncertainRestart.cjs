/** 使用实际表单和Store的合成宿主，不读取真实配置或发送网络。 */
const { formFixture, sourceTask } = require('./noteRegeneration.cjs')

function fixture(options = {}) {
  const f = formFixture({ ...options, task: { generation: 1, status: 'PAUSED',
    queue: { generation: 1, state: 'queued', paused: true },
    repository: { ...sourceTask().repository, runId: 'uncertain-run', uncertain: true }, ...options.task },
    generate: options.generate || (async () => ({ task_id: 'note-original-10', generation: 2, run_id: 'accepted-new-run',
      queue: { generation: 2, state: 'queued', paused: true } })) })
  f.dialog = () => f.nodes(f.tree()).find(node => node.type === 'Dialog' && node.props.open)
  f.action = text => f.nodes(f.dialog()).find(node => node.type === 'button' && f.text(node).includes(text))
  f.open = async () => { f.render(); await f.flush(); await f.submit(); f.render(); await f.flush() }
  f.confirm = () => f.action('确认重新生成').props.onClick()
  f.cancel = () => f.action('取消').props.onClick()
  return f
}

module.exports = { fixture }
