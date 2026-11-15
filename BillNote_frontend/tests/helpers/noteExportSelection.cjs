/** 使用既有合成组件宿主，保留真实树与纯选择函数，不读取仓库或发请求。 */
const { component, nodes, text } = require('./noteTransferSettings.cjs')
const makeLoader = require('./loadTypescript.cjs')

function selectionFixture({ notes = [], groups = [], selected = [], busy = false } = {}) {
  const changes = []
  let current = [...selected], currentNotes = notes
  const view = component('components/noteTransfer/ExportSelection.tsx')
  const props = () => ({ notes: currentNotes, groups, selected: current, busy,
    onSelect(ids) { current = ids; changes.push([...ids]) } })
  const render = () => view.render(props())
  const search = value => { nodes(view.tree()).find(row => row.type === 'input' && row.props.type === 'search').props.onChange({ target: { value } }); render() }
  const scope = value => nodes(view.tree()).find(row => row.type === 'input' && row.props['data-selection-scope'] === value)
  const toggle = (value, checked) => { scope(value).props.onChange({ target: { checked } }); render() }
  const group = id => nodes(view.tree()).find(row => row.props?.['data-group-id'] === id)
  const expand = id => { nodes(group(id)).find(row => row.type === 'button' && 'aria-expanded' in row.props).props.onClick(); render() }
  const button = label => nodes(view.tree()).find(row => row.type === 'button' && text(row).trim() === label)
  render()
  return { ...view, render, search, scope, toggle, group, expand, button, changes, selected: () => [...current],
    setNotes(value) { currentNotes = value; render() } }
}

module.exports = { selectionFixture, nodes, text: value => text(value).replace(/\s+/g, ' ').trim(),
  pure: () => makeLoader({})('components/noteTransfer/exportSelectionModel.ts') }
