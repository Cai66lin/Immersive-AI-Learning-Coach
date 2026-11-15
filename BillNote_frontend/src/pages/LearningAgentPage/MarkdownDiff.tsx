import { useEffect, useRef, useState } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { diffChildren, diffHtml, parseHtmlToVNode } from '@chandq/html-diff'
import type { VNode } from '@chandq/html-diff'
import { knowledgeLink } from '@/utils/knowledgeMarkdown'
import Content from './Content'
import { scrollKnowledgeTarget } from '@/store/learningAgentStore/presentation'

function element(node: VNode, namespace?: string): Node {
  if (node.type === 'text') return document.createTextNode(node.text)
  if (node.type === 'root') {
    const result = document.createDocumentFragment()
    node.children.forEach(child => result.append(element(child)))
    return result
  }
  const ns = node.tagName === 'math' ? 'http://www.w3.org/1998/Math/MathML'
    : node.tagName === 'svg' ? 'http://www.w3.org/2000/svg' : namespace
  const result = ns ? document.createElementNS(ns, node.tagName) : document.createElement(node.tagName)
  Object.entries(node.attrs).forEach(([key, value]) => result.setAttribute(key, value))
  node.children.forEach(child => result.append(element(child, ns)))
  return result
}

function textHtml(value: string) {
  const holder = document.createElement('span')
  holder.textContent = value
  return holder.innerHTML
}

/** 匹配与段内差异交给现成引擎；双侧各自保留原属性、图片说明及稳定锚点。 */
function pair(before?: VNode, after?: VNode): [Node | null, Node | null] {
  if (!before || !after) {
    const value = element((before || after)!)
    if (value instanceof Element) value.setAttribute('data-shd-state', before ? 'removed' : 'added')
    else {
      const marker = document.createElement('span')
      marker.dataset.shdState = before ? 'removed' : 'added'
      marker.dataset.shdMarker = 'text'
      marker.append(value)
      return before ? [marker, null] : [null, marker]
    }
    return before ? [value, null] : [null, value]
  }
  if (before.type === 'text' && after.type === 'text') {
    const diff = diffHtml(`<span>${textHtml(before.text)}</span>`, `<span>${textHtml(after.text)}</span>`, { ignoreWhitespace: false }).fragment
    const project = (remove: string) => {
      const copy = diff.cloneNode(true) as DocumentFragment
      copy.querySelectorAll(`[data-shd-state="${remove}"]`).forEach(node => node.remove())
      const result = document.createDocumentFragment()
      result.append(...copy.firstElementChild!.childNodes)
      return result
    }
    return [project('added'), project('removed')]
  }
  if (before.type === 'element' && after.type === 'element' && before.tagName === after.tagName) {
    if (['math', 'svg'].includes(before.tagName)) {
      const left = element(before) as Element, right = element(after) as Element
      if (JSON.stringify(before) !== JSON.stringify(after)) {
        left.setAttribute('data-review-attributes', 'changed'); right.setAttribute('data-review-attributes', 'changed')
      }
      return [left, right]
    }
    const left = element({ ...before, children: [] }) as HTMLElement
    const right = element({ ...after, children: [] }) as HTMLElement
    if (JSON.stringify(before.attrs) !== JSON.stringify(after.attrs)) {
      left.dataset.reviewAttributes = 'changed'
      right.dataset.reviewAttributes = 'changed'
    }
    for (const patch of diffChildren(before.children, after.children)) {
      const [oldNode, newNode] = patch.status === 'merged' ? pair(patch.oldNode, patch.newNode)
        : patch.status === 'removed' ? pair(patch.node) : pair(undefined, patch.node)
      if (oldNode) left.append(oldNode)
      if (newNode) right.append(newNode)
    }
    return [left, right]
  }
  return [pair(before)[0], pair(undefined, after)[1]]
}

function markdownHtml(markdown: string) {
  // 仅序列化现有安全Markdown组件的输出，原始HTML及远程图片不进入差异树。
  const html = renderToStaticMarkup(<Content text={markdown} knowledge />)
  return new DOMParser().parseFromString(html, 'text/html').querySelector('.la-markdown')!.innerHTML
}

// eslint-disable-next-line react-refresh/only-export-components -- 同批浏览器保真检查复用实际投影入口。
export function diffColumns(before: string, after: string, prefix: string) {
  const tree = (value: string) => parseHtmlToVNode(markdownHtml(value), { ignoreWhitespace: false }).children
    .filter(node => node.type !== 'text' || node.text.trim())
  const columns = [document.createElement('div'), document.createElement('div')]
  for (const patch of diffChildren(tree(before), tree(after))) {
    const nodes = patch.status === 'merged' ? pair(patch.oldNode, patch.newNode)
      : patch.status === 'removed' ? pair(patch.node) : pair(undefined, patch.node)
    nodes.forEach((node, side) => {
      const block = document.createElement('div')
      block.className = 'la-diff-block'
      if (node) block.append(node)
      else { block.dataset.reviewPlaceholder = 'true'; block.setAttribute('aria-hidden', 'true') }
      columns[side].append(block)
    })
  }
  columns.forEach((column, side) => {
    column.querySelectorAll<HTMLElement>('[id]').forEach(node => {
      node.dataset.reviewAnchor = node.id
      node.id = `${prefix}-${side}-${node.id}`
    })
    column.querySelectorAll<HTMLAnchorElement>('a[href^="#"]').forEach(link => {
      link.dataset.reviewFragment = link.getAttribute('href')!.slice(1)
      link.setAttribute('href', `#${prefix}-${side}-${link.dataset.reviewFragment}`)
    })
  })
  return columns.map(column => column.innerHTML)
}

export default function MarkdownDiff({ before, after, identity, onNoteLink }: {
  before: string; after: string; identity: string; onNoteLink: (noteId: string, anchor: string) => void
}) {
  const [result, setResult] = useState<{ identity: string; before: string; after: string; html: string[]; error?: boolean } | null>(null)
  const [linked, link] = useState(true), [side, chooseSide] = useState(1)
  const [linkError, setLinkError] = useState('')
  useEffect(() => setLinkError(''), [identity])
  const panes = useRef<(HTMLDivElement | null)[]>([null, null])
  const positions = useRef([0, 0])
  const syncing = useRef(false)
  useEffect(() => {
    const timer = setTimeout(() => {
      positions.current = panes.current.map(pane => pane?.scrollTop || 0)
      try { setResult({ identity, before, after, html: diffColumns(before, after, 'review-' + encodeURIComponent(identity)) }) }
      catch { setResult({ identity, before, after, html: [], error: true }) }
    }, 300)
    return () => clearTimeout(timer)
  }, [before, after, identity])
  const visible = result?.identity === identity && result.before === before ? result : null
  useEffect(() => {
    const [left, right] = panes.current
    if (!left || !right || !visible || visible.error) return
    const align = () => {
      const l = Array.from(left.querySelectorAll<HTMLElement>(':scope > div > .la-diff-block'))
      const r = Array.from(right.querySelectorAll<HTMLElement>(':scope > div > .la-diff-block'))
      l.forEach((node, index) => { node.style.minHeight = ''; if (r[index]) r[index].style.minHeight = '' })
      l.forEach((node, index) => {
        if (!r[index]) return
        const height = Math.max(node.getBoundingClientRect().height, r[index].getBoundingClientRect().height)
        node.style.minHeight = r[index].style.minHeight = `${height}px`
      })
    }
    align()
    panes.current.forEach((pane, index) => { if (pane) pane.scrollTop = positions.current[index] })
    const observer = new ResizeObserver(align)
    observer.observe(left); observer.observe(right)
    left.addEventListener('load', align, true); right.addEventListener('load', align, true)
    return () => { observer.disconnect(); left.removeEventListener('load', align, true); right.removeEventListener('load', align, true) }
  }, [visible])
  const first = !before.trim(), deleted = !after.trim()
  return <section className={`la-diff ${first || deleted ? 'la-diff-single' : ''}`} aria-label="正文变更对照">
    <div className="la-diff-toolbar">
      <span>{first ? '首次成篇' : deleted ? '本次移除全文' : '红色为删减，绿色为新增'}</span>
      {!first && !deleted && <>
        <label className="la-diff-link"><input type="checkbox" checked={linked} onChange={event => link(event.target.checked)} />联动滚动</label>
        <div className="la-diff-switch" aria-label="窄窗口正文选择">
          {['已有正文', '拟保存正文'].map((title, index) => <button key={title} type="button" aria-pressed={side === index}
            onClick={() => { positions.current = panes.current.map(pane => pane?.scrollTop || 0); chooseSide(index) }}>{title}</button>)}
        </div>
      </>}
      {visible && visible.after !== after && <span role="status">差异更新中…</span>}
      {visible?.error && <span role="status">差异暂不可用，请核对两份正文。</span>}
      {linkError && <span role="status">{linkError}</span>}
    </div>
    <div className="la-diff-columns">
      {[before, after].map((markdown, index) => (first && index === 0) || (deleted && index === 1) ? null :
        <section key={index} className={`la-diff-column ${side === index ? 'la-diff-current' : ''}`}>
          <h3>{index === 0 ? '已有正文' : '拟保存正文'}</h3>
          <div ref={value => { panes.current[index] = value }} tabIndex={0} className="la-markdown la-diff-pane"
            data-markdown-pane aria-label={index === 0 ? '已有正文内容' : '拟保存正文内容'}
            onScroll={event => {
              positions.current[index] = event.currentTarget.scrollTop
              if (!linked || syncing.current) return
              const other = panes.current[1 - index]
              if (other) { syncing.current = true; other.scrollTop = event.currentTarget.scrollTop; requestAnimationFrame(() => { syncing.current = false }) }
            }}
            onClick={event => {
              const link = (event.target as Element).closest<HTMLAnchorElement>('a')
              if (!link || !event.currentTarget.contains(link)) return
              const note = knowledgeLink(link.getAttribute('href') || '')
              if (note && !event.defaultPrevented) { event.preventDefault(); onNoteLink(note.noteId, note.anchor) }
              const href = link.getAttribute('href') || ''
              const anchor = link.dataset.reviewFragment || (href.startsWith('#') ? href.slice(1) : '')
              if (anchor) {
                event.preventDefault()
                const target = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('[id]')).find(row => row.dataset.reviewAnchor === anchor || row.id === anchor)
                if (target) { setLinkError(''); scrollKnowledgeTarget(target, event.currentTarget) }
                else setLinkError('章节位置已变化，请核对这条引用')
              }
            }}>
            {visible && !visible.error ? <div dangerouslySetInnerHTML={{ __html: visible.html[index] }} />
              : <Content text={markdown} knowledge onNoteLink={onNoteLink} />}
          </div>
        </section>)}
    </div>
  </section>
}
