import { useEffect, useRef, useState } from 'react'
import { fetchModels, addModel, type StoredModel, type RemoteModel } from '@/services/model'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import toast from 'react-hot-toast'

interface ModelSelectorProps {
  providerId?: string
  saved: StoredModel[]
  selected: string
  onSelect: (name: string) => void
  onSaved: () => Promise<void>
  disabled?: boolean
  refreshDisabled?: boolean
}

/** 供应商切换只重置本地选择；远端读取只能由刷新按钮触发。 */
export function ModelSelector({
  providerId,
  saved,
  selected,
  onSelect,
  onSaved,
  disabled,
  refreshDisabled,
}: ModelSelectorProps) {
  const [remote, setRemote] = useState<RemoteModel[]>([])
  const [reference, setReference] = useState<RemoteModel[]>([])
  const [search, setSearch] = useState('')
  const [open, setOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)
  const [loading, setLoading] = useState(false)
  const [notice, setNotice] = useState('')
  const generation = useRef(0)
  const inFlight = useRef(false)
  const composing = useRef(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const current = ++generation.current
    inFlight.current = false
    setRemote([])
    setReference([])
    setSearch('')
    setOpen(false)
    setActiveIndex(-1)
    composing.current = false
    setNotice('')
    setLoading(false)
    return () => {
      generation.current = current + 1
    }
  }, [providerId])
  const options = new Map<string, string>()
  saved.forEach(row => options.set(row.model_name, '已保存'))
  remote.forEach(row => {
    if (!options.has(row.id)) options.set(row.id, '远端')
  })
  reference.forEach(row => {
    if (!options.has(row.id)) options.set(row.id, '内置参考 · 未验证')
  })
  const filtered = [...options].filter(([name]) =>
    search
      .trim()
      .toLowerCase()
      .split(/\s+/)
      .every(word => name.toLowerCase().includes(word))
  )
  const custom = !!selected.trim() && !options.has(selected.trim())
  const listId = 'provider-model-options'
  const close = () => {
    setOpen(false)
    setSearch('')
    setActiveIndex(-1)
  }
  const choose = (name: string) => {
    onSelect(name)
    close()
  }
  useEffect(() => {
    const list = listRef.current
    const item = list?.children[activeIndex] as HTMLElement | undefined
    if (!open || !list || !item) return
    // 仅滚动候选列表，不带动整个设置页面。
    if (item.offsetTop < list.scrollTop) list.scrollTop = item.offsetTop
    else if (item.offsetTop + item.offsetHeight > list.scrollTop + list.clientHeight)
      list.scrollTop = item.offsetTop + item.offsetHeight - list.clientHeight
  }, [open, activeIndex])
  const refresh = async () => {
    if (!providerId || disabled || refreshDisabled || loading || inFlight.current) return
    inFlight.current = true
    const current = generation.current
    setLoading(true)
    try {
      const result = await fetchModels(providerId)
      if (current !== generation.current) return
      const rows = Array.isArray(result.models) ? result.models : result.models.data || []
      if (result.error || result.source === 'reference' || result.remote_succeeded === false) {
        if (result.source === 'reference') setReference(rows)
        setNotice('模型列表刷新失败，可选择已有模型或输入模型名称。')
      } else {
        setRemote(rows)
        setReference([])
        setNotice('远端列表已刷新')
      }
    } catch {
      if (current === generation.current) setNotice('刷新失败，可直接输入模型名称。')
    } finally {
      if (current === generation.current) {
        inFlight.current = false
        setLoading(false)
      }
    }
  }
  const save = async () => {
    if (!providerId || !selected.trim() || disabled || loading || inFlight.current) return
    const current = generation.current
    inFlight.current = true
    setLoading(true)
    try {
      await addModel({ provider_id: providerId, model_name: selected.trim() })
      if (current !== generation.current) return
      await onSaved()
      if (current !== generation.current) return
      toast.success('模型已保存')
    } catch {
      if (current === generation.current) toast.error('模型保存失败，当前选择保留')
    } finally {
      if (current === generation.current) {
        inFlight.current = false
        setLoading(false)
      }
    }
  }
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <label htmlFor="provider-model-choice">选择模型</label>
        <Button
          type="button"
          variant="ghost"
          disabled={!providerId || disabled || refreshDisabled || loading}
          onClick={() => void refresh()}
        >
          {loading ? '处理中…' : '刷新模型'}
        </Button>
      </div>
      <div
        className="relative"
        onBlur={event => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) close()
        }}
      >
        <Input
          ref={inputRef}
          id="provider-model-choice"
          role="combobox"
          aria-label="选择模型"
          aria-autocomplete="list"
          aria-expanded={open}
          aria-controls={listId}
          aria-activedescendant={
            open && filtered[activeIndex] ? `${listId}-${activeIndex}` : undefined
          }
          autoComplete="off"
          placeholder="选择或输入模型名称"
          className="pr-10"
          value={selected}
          disabled={disabled || loading}
          onFocus={() => {
            setSearch('')
            setActiveIndex(-1)
            setOpen(true)
          }}
          onClick={() => {
            if (!open) {
              setSearch('')
              setActiveIndex(-1)
              setOpen(true)
            }
          }}
          onChange={event => {
            onSelect(event.target.value)
            setSearch(event.target.value)
            setActiveIndex(-1)
            setOpen(true)
          }}
          onCompositionStart={() => {
            composing.current = true
          }}
          onCompositionEnd={() => {
            composing.current = false
          }}
          onKeyDown={event => {
            if (
              composing.current ||
              event.nativeEvent.isComposing ||
              event.nativeEvent.keyCode === 229
            )
              return
            if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
              event.preventDefault()
              setOpen(true)
              if (filtered.length)
                setActiveIndex(previous => {
                  if (previous < 0) return event.key === 'ArrowDown' ? 0 : filtered.length - 1
                  return (
                    (previous + (event.key === 'ArrowDown' ? 1 : -1) + filtered.length) %
                    filtered.length
                  )
                })
            } else if (event.key === 'Enter') {
              event.preventDefault()
              if (open && filtered[activeIndex]) choose(filtered[activeIndex][0])
              else close()
            } else if (event.key === 'Escape') {
              event.preventDefault()
              close()
            } else if (event.key === 'Tab') close()
          }}
        />
        <button
          type="button"
          aria-label={open ? '收起模型列表' : '展开模型列表'}
          aria-controls={listId}
          aria-expanded={open}
          disabled={disabled || loading}
          className="absolute inset-y-0 right-0 flex w-10 items-center justify-center text-neutral-500 disabled:opacity-50"
          onMouseDown={event => event.preventDefault()}
          onClick={() => {
            inputRef.current?.focus()
            setSearch('')
            setActiveIndex(-1)
            setOpen(!open)
          }}
        >
          <span aria-hidden="true">▾</span>
        </button>
        {open && !disabled && !loading && (
          <div
            ref={listRef}
            id={listId}
            role="listbox"
            aria-label="可选模型"
            className="absolute top-full z-50 mt-1 max-h-60 w-full overflow-y-auto rounded-md border bg-white p-1 shadow-md dark:bg-neutral-900"
          >
            {filtered.map(([name, source], index) => (
              <button
                type="button"
                key={name}
                id={`${listId}-${index}`}
                role="option"
                aria-selected={index === activeIndex}
                tabIndex={-1}
                className={`flex w-full items-center justify-between gap-3 rounded px-3 py-2 text-left text-sm ${index === activeIndex ? 'bg-blue-50 dark:bg-neutral-800' : 'hover:bg-neutral-50 dark:hover:bg-neutral-800'}`}
                onMouseDown={event => event.preventDefault()}
                onMouseMove={() => setActiveIndex(index)}
                onClick={() => choose(name)}
              >
                <span className="min-w-0 break-all">{name}</span>
                <span className="shrink-0 text-xs text-neutral-500">{source}</span>
              </button>
            ))}
            {!filtered.length && (
              <p className="px-3 py-2 text-sm text-neutral-500">
                {selected.trim() ? '无匹配模型，可使用当前输入' : '暂无模型，可直接输入模型名称'}
              </p>
            )}
          </div>
        )}
      </div>
      {custom && <p className="text-xs text-neutral-500">自定义 · 未验证</p>}
      <div className="flex items-center gap-3">
        <Button
          type="button"
          disabled={
            !providerId ||
            !selected.trim() ||
            disabled ||
            loading ||
            saved.some(row => row.model_name === selected.trim())
          }
          onClick={() => void save()}
        >
          保存模型
        </Button>
        {refreshDisabled && (
          <span className="text-xs text-neutral-500">保存连接配置后可刷新模型</span>
        )}
      </div>
      {notice && (
        <p role="status" className="text-xs text-neutral-600">
          {notice}
        </p>
      )}
    </div>
  )
}
