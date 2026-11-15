import { useState } from 'react'
import type { HistorySourceRow } from './historySources'

export default function HistorySourceSelector({
  rows,
  selected,
  change,
  disabled,
}: {
  rows: HistorySourceRow[]
  selected: string[]
  change: (ids: string[]) => void
  disabled: boolean
}) {
  const [search, setSearch] = useState('')
  const names = [...new Map(rows.map(row => [row.groupId, row.groupName])).entries()]
  const unavailable = selected.filter(
    id => !rows.some(row => row.id === id && row.available)
  ).length
  const toggle = (ids: string[]) =>
    change(
      ids.every(id => selected.includes(id))
        ? selected.filter(id => !ids.includes(id))
        : [...new Set([...selected, ...ids])]
    )
  return (
    <section aria-label="生成历史来源选择" className="la-history-sources">
      <div className="la-row">
        <h2>从生成历史选择笔记</h2>
        <button type="button" disabled={disabled} onClick={() => change([])}>
          清除选择
        </button>
      </div>
      <input
        aria-label="筛选历史笔记"
        placeholder="搜索分组或笔记"
        value={search}
        onChange={event => setSearch(event.target.value)}
      />
      <p className="la-selection-count">
        已选 {selected.length} 篇
        {unavailable > 0 && ` · ${unavailable} 篇不可用，请取消选择或完成后再试`}
      </p>
      {!rows.length && <p>暂无可选笔记，请先生成笔记。</p>}
      {names.map(([groupId, name]) => {
        const group = rows.filter(row => row.groupId === groupId)
        const visible = group.filter(row =>
          `${name} ${row.title}`.toLocaleLowerCase().includes(search.toLocaleLowerCase())
        )
        if (!visible.length) return null
        return (
          <details key={groupId} open={!!search || group.some(row => selected.includes(row.id))}>
            <summary>
              {name} · {group.filter(row => selected.includes(row.id)).length}/{group.length}
            </summary>
            <button
              type="button"
              disabled={disabled}
              onClick={() => toggle(group.map(row => row.id))}
            >
              {group.every(row => selected.includes(row.id)) ? '取消本组' : '选择整组'}
            </button>
            {visible.map(row => (
              <label key={row.id} className="la-check">
                <input
                  type="checkbox"
                  checked={selected.includes(row.id)}
                  disabled={disabled || (!row.available && !selected.includes(row.id))}
                  onChange={() => toggle([row.id])}
                />
                <span>
                  {row.title}
                  {!row.available && <small role="note">{row.reason}</small>}
                  {row.notice && <small role="note">{row.notice}</small>}
                </span>
              </label>
            ))}
          </details>
        )
      })}
    </section>
  )
}
