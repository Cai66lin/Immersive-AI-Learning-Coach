import { useState } from 'react'
import { ChevronRight, Search } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { exportSelectionGroups, exportSelectionState, filterExportGroups, toggleExportSelection,
  type ExportGroup, type ExportNote } from './exportSelectionModel'

interface Props {
  notes: ExportNote[]
  groups: ExportGroup[]
  selected: string[]
  busy: boolean
  onSelect: (ids: string[]) => void
}

function SelectionCheckbox({ checked, mixed = false, ...props }: {
  checked: boolean
  mixed?: boolean
  disabled: boolean
  label: string
  scope: string
  onChange: (value: boolean) => void
}) {
  return <input type="checkbox" checked={checked} aria-checked={mixed ? 'mixed' : checked}
    aria-label={props.label} data-selection-scope={props.scope}
    className="mt-0.5 h-4 w-4 shrink-0 cursor-pointer accent-blue-600 disabled:cursor-not-allowed"
    disabled={props.disabled} ref={element => { if (element) element.indeterminate = mixed }}
    onChange={event => props.onChange(event.target.checked)} />
}

export default function ExportSelection({ notes, groups, selected, busy, onSelect }: Props) {
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const [searchCollapsed, setSearchCollapsed] = useState<Record<string, boolean>>({})
  const [onlySelected, setOnlySelected] = useState(false)
  const selectedIds = new Set(selected)
  const grouped = exportSelectionGroups(notes, groups)
  const visible = filterExportGroups(grouped, query, selectedIds, onlySelected)
  const matchingIds = [...new Set(visible.flatMap(group => group.members.map(note => note.id)))]
  const all = exportSelectionState(matchingIds, selectedIds)
  const searching = !!query.trim()
  const known = new Set(notes.map(note => note.id))
  const unavailable = [...selectedIds].filter(id => !known.has(id)).length
  const updateQuery = (value: string) => { setQuery(value); setSearchCollapsed({}) }

  return <section className="min-w-0 max-w-full space-y-3 rounded-lg border bg-white p-3 sm:p-4" aria-label="导出笔记分组树">
    <div className="space-y-2">
      <label htmlFor="export-note-search" className="block text-sm font-medium">搜索笔记或分组</label>
      <div className="relative min-w-0">
        <Search aria-hidden="true" className="pointer-events-none absolute top-2.5 left-3 h-4 w-4 text-neutral-400" />
        <input id="export-note-search" type="search" value={query} autoComplete="off"
          placeholder="输入标题、分组名或分P序号"
          className="h-10 w-full min-w-0 rounded-md border bg-white pr-3 pl-9 text-sm focus-visible:outline-2 focus-visible:outline-blue-500"
          onChange={event => updateQuery(event.target.value)}
          onKeyDown={event => { if (event.key === 'Escape') { event.preventDefault(); updateQuery('') } }} />
      </div>
      <p className="text-xs leading-5 text-neutral-500">搜索时，分组勾选只增减当前匹配项；其他已选笔记会保留。</p>
    </div>
    <div className="flex min-w-0 flex-wrap items-center justify-between gap-3 border-b pb-3">
      <label className="flex min-w-0 items-start gap-2 text-sm">
        <SelectionCheckbox {...all} disabled={busy || matchingIds.length === 0} label="全选当前匹配项" scope="all"
          onChange={checked => onSelect(toggleExportSelection(selected, matchingIds, checked))} />
        <span>全选当前匹配项</span>
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" size="sm" variant="outline" aria-pressed={onlySelected}
          onClick={() => setOnlySelected(value => !value)}>{onlySelected ? '返回全部' : '查看已选'}</Button>
        <Button type="button" size="sm" variant="ghost" disabled={busy || selectedIds.size === 0}
          onClick={() => onSelect([])}>清空选择</Button>
      </div>
    </div>
    <p role="status" aria-live="polite" className="text-sm text-neutral-600">匹配 {matchingIds.length} 篇 · 已选 {selectedIds.size} 篇笔记</p>
    {unavailable > 0 && <p role="alert" className="text-sm text-amber-800">有 {unavailable} 篇已选笔记暂不可用，请核对或清空选择。</p>}
    <div className="max-h-[28rem] min-w-0 overflow-x-hidden overflow-y-auto rounded-md border">
      <ul className="min-w-0 divide-y" aria-label="可选择的分组">
        {visible.map(group => {
          const ids = group.members.map(note => note.id)
          const state = exportSelectionState(ids, selectedIds)
          const total = exportSelectionState(group.ids, selectedIds)
          const open = searching ? !searchCollapsed[group.id] : !!expanded[group.id]
          const contentId = `export-group-${encodeURIComponent(group.id)}`
          return <li key={group.id} className="min-w-0" data-group-id={group.id}>
            <div className="flex min-w-0 items-start gap-3 bg-neutral-50 px-3 py-3">
              <SelectionCheckbox {...state} disabled={busy || ids.length === 0}
                label={`选择分组：${group.name}的当前匹配 ${ids.length} 篇`} scope={group.id}
                onChange={checked => onSelect(toggleExportSelection(selected, ids, checked))} />
              <button type="button" aria-expanded={open} aria-controls={contentId}
                className="flex min-w-0 flex-1 items-start gap-2 rounded text-left focus-visible:outline-2 focus-visible:outline-blue-500"
                onClick={() => searching ? setSearchCollapsed(value => ({ ...value, [group.id]: open })) :
                  setExpanded(value => ({ ...value, [group.id]: !open }))}>
                <ChevronRight aria-hidden="true" className={`mt-0.5 h-4 w-4 shrink-0 transition-transform ${open ? 'rotate-90' : ''}`} />
                <span className="min-w-0 flex-1">
                  <span className="line-clamp-2 text-sm font-medium break-words [overflow-wrap:anywhere]" title={group.name}>{group.name}</span>
                  <span className="mt-1 block text-xs text-neutral-500">匹配 {ids.length} / 共 {group.ids.length} 篇 · 已选 {total.count} 篇</span>
                </span>
              </button>
            </div>
            {open && <div id={contentId} className="min-w-0">
              {group.members.length === 0 && <p className="px-10 py-3 text-sm text-neutral-500">此分组暂无笔记。</p>}
              {group.members.map(note => <label key={note.id} data-note-id={note.id}
                className="flex min-w-0 cursor-pointer items-start gap-3 border-t px-3 py-3 pl-9 hover:bg-blue-50/50">
                <SelectionCheckbox checked={selectedIds.has(note.id)} disabled={busy}
                  label={`选择笔记：${note.fullTitle || note.title}（编号 ${note.id.slice(-8)}）`} scope={note.id}
                  onChange={checked => onSelect(toggleExportSelection(selected, [note.id], checked))} />
                <span className="min-w-0 flex-1 text-sm">
                  <span className="line-clamp-2 break-words [overflow-wrap:anywhere]" title={note.fullTitle || note.title}>{note.title}</span>
                  {note.hint && <span className="mt-1 block text-xs text-neutral-500">{note.hint}</span>}
                </span>
              </label>)}
            </div>}
          </li>
        })}
      </ul>
      {visible.length === 0 && <p className="px-4 py-10 text-center text-sm text-neutral-500">{searching ? '没有匹配的笔记或分组。' : onlySelected ? '尚未选择笔记。' : '暂无可选择的笔记。'}</p>}
    </div>
  </section>
}
