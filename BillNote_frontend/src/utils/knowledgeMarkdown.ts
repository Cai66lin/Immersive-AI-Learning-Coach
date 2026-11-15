/** 编号属于阅读结构；锚点属于知识身份，重排时始终保留。 */
export interface KnowledgeSection {
  line: number; start: number; level: number; depth: number; number: string; title: string; anchor: string
}

export function knowledgeLink(value: string) {
  const match = /^bilinote:\/\/note\/([A-Za-z0-9_:.-]{1,200})#([A-Za-z][A-Za-z0-9_-]{0,127})$/.exec(value)
  return match ? { noteId: match[1], anchor: match[2] } : null
}

interface MarkdownTarget {
  image: boolean; target: string; label: string; start: number; end: number; labelStart: number; labelEnd: number
  linkStart: number; linkEnd: number; reference: boolean
}

function visibleMarkdown(markdown: string) {
  let fence = '', length = 0
  return markdown.split('\n').map(line => {
    const marker = /^ {0,3}(`{3,}|~{3,})/.exec(line)
    if (marker) {
      if (!fence) { fence = marker[1][0]; length = marker[1].length }
      else if (marker[1][0] === fence && marker[1].length >= length && !line.slice(marker[0].length).trim()) fence = ''
      return line.replace(/[^\r]/g, ' ')
    }
    return fence || /^(?: {4}|\t)/.test(line) ? line.replace(/[^\r]/g, ' ') :
      line.replace(/(`+)[^`]*?\1/g, match => ' '.repeat(match.length))
  }).join('\n')
}

/** 图片与知识引用共用原文位置，代码示例不参与依赖或下载。 */
export function markdownTargets(markdown: string): MarkdownTarget[] {
  const lines = visibleMarkdown(markdown).split('\n'), definitions = new Map<string, { target: string; start: number; end: number }>()
  // 与现用阅读器保持相同的空白及Unicode标签规则。
  const normalize = (value: string) => value.replace(/[ \t\r\n]+/g, ' ').replace(/^ | $/g, '').toLowerCase().toUpperCase()
  let offset = 0
  for (const line of lines) {
    const match = /^ {0,3}\[([^\]]+)\]:\s*(?:<([^>\n]+)>|([^\s]+))/.exec(line)
    if (match) {
      const target = match[2] ?? match[3], start = offset + match[0].lastIndexOf(target)
      const key = normalize(match[1])
      if (key && !definitions.has(key)) definitions.set(key, { target, start, end: start + target.length })
    }
    offset += line.length + 1
  }
  const result: MarkdownTarget[] = []
  offset = 0
  for (const line of lines) {
    if (!/^ {0,3}\[[^\]]+\]:/.test(line)) {
      const occupied: [number, number][] = []
      for (const match of line.matchAll(/(!?)\[([^\]\n]*)\]\(\s*(?:<([^>\n]+)>|((?:\\.|[^\s()]|\([^()\n]*\))+))(?:\s+["'][^\n]*["'])?\s*\)/g)) {
        const target = match[3] ?? match[4], start = offset + match.index! + match[0].indexOf(target, match[0].indexOf('](') + 2)
        const labelStart = offset + match.index! + match[1].length + 1
        occupied.push([match.index!, match.index! + match[0].length])
        result.push({ image: !!match[1], label: match[2], target, start, end: start + target.length,
          linkStart: offset + match.index!, linkEnd: offset + match.index! + match[0].length, reference: false,
          labelStart, labelEnd: labelStart + match[2].length })
      }
      for (const match of line.matchAll(/(!?)\[([^\]\n]+)\](?:\[([^\]\n]*)\])?/g)) {
        if (occupied.some(([start, end]) => start <= match.index! && match.index! < end)) continue
        const target = definitions.get(normalize(match[3] || match[2]))
        const labelStart = offset + match.index! + match[1].length + 1
        if (target) result.push({ ...target, image: !!match[1], label: match[2], labelStart, labelEnd: labelStart + match[2].length,
          linkStart: offset + match.index!, linkEnd: offset + match.index! + match[0].length, reference: true })
      }
    }
    offset += line.length + 1
  }
  return result
}

export function rewriteMarkdownTargets(markdown: string, replace: (value: MarkdownTarget) => string) {
  const changes = new Map<number, { end: number; value: string }>()
  for (const target of markdownTargets(markdown)) changes.set(target.start, { end: target.end, value: replace(target) })
  for (const [start, change] of [...changes].sort(([a], [b]) => b - a))
    markdown = markdown.slice(0, start) + change.value + markdown.slice(change.end)
  return markdown
}

export function knowledgeReferenceWarnings(markdown: string) {
  const visible = visibleMarkdown(markdown), targets = markdownTargets(markdown)
  return [...visible.matchAll(/(?:具体见|参见|参考|参照|见|第)\s*(\d+(?:\.\d+)+)\s*(?:小节|节|章)/g)]
    .filter(match => !targets.some(row => row.labelStart <= match.index! && match.index! < row.labelEnd))
    .map(match => `请核对纯编号引用“${match[0]}”对应的知识位置`)
}

export function knowledgeSections(markdown: string): KnowledgeSection[] {
  const lines = markdown.split(/\r?\n/), result: KnowledgeSection[] = []
  let fence = '', fenceLength = 0, anchor = '', anchorLine = -1
  lines.forEach((line, index) => {
    const marker = /^ {0,3}(`{3,}|~{3,})/.exec(line)
    if (marker) {
      if (!fence) { fence = marker[1][0]; fenceLength = marker[1].length }
      else if (marker[1][0] === fence && marker[1].length >= fenceLength && !line.slice(marker[0].length).trim()) fence = ''
      return
    }
    if (fence || /^(?: {4}|\t)/.test(line)) return
    const explicit = /^<a id="([A-Za-z][A-Za-z0-9_-]{0,127})"><\/a>$/.exec(line.trim())
    if (explicit) { anchor = explicit[1]; anchorLine = index; return }
    const heading = /^(#{1,3})\s+(\d+(?:\.\d+)*)[.、]?\s+(.+?)\s*#*$/.exec(line)
    if (heading) result.push({ line: index, start: anchor ? anchorLine : index,
      level: heading[1].length, depth: heading[2].split('.').length,
      number: heading[2], title: heading[3], anchor })
    else {
      const boundary = /^(##)\s+(.+?)\s*#*$/.exec(line)
      if (boundary) result.push({ line: index, start: anchor ? anchorLine : index,
        level: 2, depth: 1, number: '', title: boundary[2], anchor })
    }
    if (line.trim()) { anchor = ''; anchorLine = -1 }
  })
  return result
}

interface MarkdownNode {
  type?: string; value?: string; children?: MarkdownNode[]
  data?: { hProperties?: Record<string, string> }
}

/** 只识别精确的空锚点，任意 HTML 仍交由原渲染防护处理。 */
export function remarkKnowledgeAnchors() {
  return (tree: unknown) => {
    const visit = (node: MarkdownNode) => {
      node.children?.forEach((child, index, children) => {
        if (child.type === 'html' || child.type === 'paragraph') {
          const value = child.type === 'paragraph' && child.children?.every(row => row.type === 'html' || row.type === 'text')
            ? child.children.map(row => row.value ?? '').join('') : child.value ?? ''
          const anchor = /^<a id="([A-Za-z][A-Za-z0-9_-]{0,127})"><\/a>\s*$/.exec(value)
          const next = children[index + 1]
          if (anchor && next?.type === 'heading') {
            next.data = { ...next.data, hProperties: { ...next.data?.hProperties, id: anchor[1] } }
            child.type = 'html'
            child.value = ''
            delete child.children
          }
        }
        visit(child)
      })
    }
    if (tree && typeof tree === 'object') visit(tree as MarkdownNode)
  }
}

export function arrangeKnowledge(markdown: string, anchor: string, action: 'up' | 'down' | 'indent' | 'outdent') {
  const original = knowledgeSections(markdown), selected = original.find(row => row.anchor === anchor)
  if (!selected) throw new Error('请选择有稳定锚点的知识小节')
  const lines = markdown.split(/\r?\n/)
  const endOf = (section: KnowledgeSection) => original.find(row => row.start > section.start && row.depth <= section.depth)?.start ?? lines.length
  const end = endOf(selected)
  const parent = selected.number.split('.').slice(0, -1).join('.')
  const siblings = original.filter(row => row.depth === selected.depth && row.number.split('.').slice(0, -1).join('.') === parent)
  const position = siblings.indexOf(selected)
  if (action === 'up' || action === 'down') {
    const other = siblings[position + (action === 'up' ? -1 : 1)]
    if (!other) throw new Error('已到同层目录边界')
    const before = action === 'up' ? other : selected, after = action === 'up' ? selected : other
    const afterEnd = endOf(after)
    const middle = lines.slice(endOf(before), after.start)
    lines.splice(before.start, afterEnd - before.start, ...lines.slice(after.start, afterEnd),
      ...middle, ...lines.slice(before.start, endOf(before)))
  } else {
    const previous = siblings[position - 1]
    const owner = original.find(row => row.number === parent)
    if ((action === 'indent' && !previous) || (action === 'outdent' && (!owner || selected.depth <= 2)))
      throw new Error(action === 'indent' ? '先选择同层前面的知识小节' : '知识小节已在章节首层')
    const delta = action === 'indent' ? 1 : -1
    const block = lines.slice(selected.start, end)
    for (const row of original.filter(row => row.start >= selected.start && row.start < end)) {
      const parts = row.number.split('.')
      if (delta > 0) parts.splice(selected.depth - 1, 0, previous.number.split('.').at(-1)!)
      else parts.splice(selected.depth - 2, 1)
      block[row.line - selected.start] = `${'#'.repeat(row.level)} ${parts.join('.')} ${row.title}`
    }
    const ownerEnd = owner ? endOf(owner) : 0
    lines.splice(selected.start, end - selected.start)
    const insert = action === 'outdent' ? ownerEnd - (end - selected.start) : selected.start
    lines.splice(insert, 0, ...block)
  }
  let result = lines.join('\n')
  const ordered = knowledgeSections(result).filter(row => row.number), counters: number[] = [], updatedLines = result.split('\n')
  for (const row of ordered) {
    if (row.depth > counters.length + 1) throw new Error('目录存在缺失的上位章节')
    counters.length = row.depth
    counters[row.depth - 1] = (counters[row.depth - 1] ?? 0) + 1
    updatedLines[row.line] = `${'#'.repeat(row.level)} ${counters.join('.')} ${row.title}`
  }
  result = updatedLines.join('\n')
  const final = knowledgeSections(result).filter(row => row.number)
  const directory = final.map(row => `${'  '.repeat(row.depth - 1)}- ${row.anchor
    ? `[${row.number} ${row.title}](#${row.anchor})` : `${row.number} ${row.title}`}`).join('\n')
  const content = result.split('\n'), toc = content.findIndex(line => line.trim() === '## 目录')
  if (toc >= 0) {
    let end = content.findIndex((line, index) => index > toc && /^##\s/.test(line))
    if (end < 0) end = content.length
    if (/^<a id="[A-Za-z][A-Za-z0-9_-]*"><\/a>$/.test(content[end - 1]?.trim() || '')) end--
    content.splice(toc + 1, end - toc - 1, '', ...directory.split('\n'), '')
    result = content.join('\n')
  }
  const replacements = markdownTargets(result).filter(row => !row.image && row.target.startsWith('#')).map(row => {
    const target = final.find(section => section.anchor === row.target.slice(1))
    return { ...row, text: target ? row.label.replace(/^\d+(?:\.\d+)+(?=\s|节|$)/, target.number) : row.label }
  })
  for (const row of replacements.sort((a, b) => b.labelStart - a.labelStart)) {
    if (row.text === row.label) continue
    if (row.reference) result = result.slice(0, row.linkStart) + `[${row.text}](${row.target})` + result.slice(row.linkEnd)
    else result = result.slice(0, row.labelStart) + row.text + result.slice(row.labelEnd)
  }
  return markdown.includes('\r\n') ? result.replace(/\n/g, '\r\n') : result
}

export function mapKnowledgeLinks(markdown: string, replace: (address: string) => string) {
  return rewriteMarkdownTargets(markdown, target => !target.image && target.target.startsWith('bilinote://')
    ? replace(target.target) : target.target)
}
