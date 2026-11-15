import { open as chooseDirectory } from '@tauri-apps/plugin-dialog'
import { invoke } from '@tauri-apps/api/core'
import { noteEditing } from '@/store/noteRepository/editing'
import { useNoteRepository } from '@/store/noteRepository'
import { noteRepository } from '@/services/noteRepository'
import { apiBase } from '@/utils/apiBase'
// 桌面端「导出 Markdown」共用纯逻辑：
// 解析 markdown 里的图片 → 下载 → 改写引用到统一子目录 assets/ → 交给 Rust 命令落盘。
// 单份导出(MarkdownViewer)与批量导出(History)共用本模块，避免两套实现。
// 说明：图片最终保存在 {md 所在目录}/assets/，因此 markdown 内引用统一写作 assets/xxx。
import type { KnowledgeNote, NoteResourceMap } from '@/services/noteRepository'
import { knowledgeLink, mapKnowledgeLinks, markdownTargets, rewriteMarkdownTargets } from '@/utils/knowledgeMarkdown'
import { mappedNoteResource } from '@/utils/noteResourceMapping'

// 与后端约定一致的图片子目录名（Rust 端写盘用同一个名字）
export const ASSETS_DIR = 'assets'

/** Rust 命令 save_markdown_export（单份）的返回结构 */
export interface MarkdownExportOutcome {
  md_path: string
  saved_count: number
  failed?: Array<{ filename: string; reason: string }>
}

/** Rust 命令 save_markdown_batch（批量）的返回结构 */
export interface BatchDocOutcome {
  md_name: string
  md_path?: string | null
  error?: string | null
  saved_count: number
  failed?: Array<{ filename: string; reason: string }>
}
export interface BatchExportOutcome {
  docs: BatchDocOutcome[]
}

// 清洗为合法文件名：控制字符逐字符替换为下划线（避免在正则中直接书写控制字符范围），
// Windows 非法字符 < > : "/ \ | ? * 一并替换，并去掉结尾的点/空格。
export function sanitizeFileName(name: string): string {
  let safe = ''
  for (const ch of name) {
    // 只保留可打印字符；控制字符替换为下划线
    safe += ch.charCodeAt(0) < 32 ? '_' : ch
  }
  const cleaned = safe
    .replace(/[<>:"/\\|?*]/g, '_')
    .replace(/[. ]+$/g, '')
    .slice(0, 100)
  return cleaned || 'note'
}

/**
 * 生成不与 existingNames 冲突的 .md 文件名（大小写不敏感）：
 * base 若不在集合中则原样返回；否则依次尝试 base 的 `-2/-3…` 形式。
 * 例如 base "note.md"、已有 {note.md, note-2.md} → 返回 note-3.md。
 */
export function uniqueMdName(base: string, existingNames: Iterable<string>): string {
  const taken = new Set([...existingNames].map(n => n.toLowerCase()))
  const lowerBase = base.toLowerCase()
  if (!taken.has(lowerBase)) return base

  const dot = base.lastIndexOf('.')
  const stem = dot > 0 ? base.slice(0, dot) : base
  const ext = dot > 0 ? base.slice(dot) : ''
  for (let n = 2; ; n++) {
    const candidate = `${stem}-${n}${ext}`
    if (!taken.has(candidate.toLowerCase())) return candidate
  }
}

// 与 MarkdownViewer 一致：去掉 /api、去掉尾部斜杠，得到后端基地址
export function getApiBaseURL(): string {
  return (String(import.meta.env.VITE_API_BASE_URL || '').replace('/api', '') || '').replace(
    /\/$/,
    ''
  )
}

// 多版本 markdown 数组时取最新一版正文（按 created_at 倒序，与预览一致）
export function pickLatestMarkdown(
  markdown: string | Array<{ content: string; created_at?: string }> | undefined
): string {
  if (typeof markdown === 'string') return markdown
  if (Array.isArray(markdown) && markdown.length > 0) {
    const latest = [...markdown].sort(
      (a, b) => new Date(b.created_at || 0).getTime() - new Date(a.created_at || 0).getTime()
    )[0]
    return latest?.content || ''
  }
  return ''
}

/** 一张待落盘的图片：纯文件名 + base64 数据（Rust 统一写入 assets/ 下） */
export interface AssetImage {
  filename: string
  data_base64: string
}

/** 一份准备好的导出文档：md 文件名 + 改写后的正文 + 它引用的图片 */
export interface PreparedDoc {
  md_name: string
  markdown: string
  images: AssetImage[]
  /** 该篇 markdown 中“下载失败”的图片最终绝对 URL 列表（md 里保留原链接），用于按篇归因 */
  failedImages: string[]
}

/** 导出图片下载阶段进度 */
export interface ExportProgress {
  /** 已处理的去重图片数 */
  done: number
  /** 需下载的去重图片总数 */
  total: number
  /** 成功下载张数 */
  ok: number
  /** 失败张数（404/超时/网络错误） */
  fail: number
}

/** 下载进度回调（每完成一张调用一次） */
export type ExportProgressCallback = (progress: ExportProgress) => void

/** 并发执行器：同一时刻最多 limit 个异步任务 */
async function mapLimit<T>(
  items: T[],
  limit: number,
  worker: (item: T) => Promise<void>
): Promise<void> {
  let next = 0
  const run = async () => {
    while (next < items.length) {
      const idx = next
      next += 1
      await worker(items[idx])
    }
  }
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, run))
}

// 带超时抓取图片字节，附带响应 Content-Type（供无扩展名时推断文件类型）
async function fetchImageWithTimeout(url: string) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 15000)
  try {
    const resp = await fetch(url, { signal: controller.signal })
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    return {
      bytes: await resp.arrayBuffer(),
      contentType: resp.headers.get('content-type') || '',
    }
  } finally {
    clearTimeout(timer)
  }
}

// ArrayBuffer -> base64（分块拼接避免调用栈溢出，Rust 端解码后写盘）
function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer)
  let binary = ''
  const chunkSize = 0x8000
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize))
  }
  return btoa(binary)
}

// 按 Content-Type 推断图片扩展名（兜底；正常截图 URL 自带 .jpg）
function extFromContentType(contentType: string): string {
  const map: Record<string, string> = {
    'image/jpeg': '.jpg',
    'image/png': '.png',
    'image/gif': '.gif',
    'image/webp': '.webp',
    'image/bmp': '.bmp',
    'image/svg+xml': '.svg',
  }
  return map[contentType.split(';')[0].trim().toLowerCase()] || ''
}

/** 把 markdown 里 src 补全为可下载的绝对 URL（规则与渲染组件一致） */
export function resolveImageUrl(src: string, baseURL: string): string {
  if (/^https?:\/\//i.test(src)) return src
  if (src.startsWith('/')) return baseURL + src
  return baseURL + '/' + src
}

/** 提取 markdown 中的图片引用 src（跳过 data: 内嵌图），保序去重 */
function extractImageSrcs(markdown: string): string[] {
  const srcs: string[] = []
  const imageRegex = /!\[[^\]]*\]\(([^)\s]+)\)/g
  let match: RegExpExecArray | null
  while ((match = imageRegex.exec(markdown)) !== null) {
    const src = match[1].trim()
    if (src.startsWith('data:')) continue
    if (!srcs.includes(src)) srcs.push(src)
  }
  return srcs
}

/**
 * 准备一批导出文档：把每份 markdown 的图片并发下载好（跨文档同一 URL 只下载一次），
 * 文件名全局唯一化，并把 markdown 引用改写为 assets/<filename>。
 * 下载失败的图片引用保留完整绝对 URL，并在返回值里累计失败数。
 * 下载阶段会通过 onProgress 回调实时进度（done/total/ok/fail），失败张数立即跳过，不阻塞整批。
 *
 * @returns docs 每份含 md_name(含 .md)、改写后的 markdown、它引用的图片
 */
export async function prepareDocsToExport(
  sourceItems: Array<{ title: string; markdown: string; resourceMaps?: NoteResourceMap[] }>,
  baseURL: string,
  onProgress?: ExportProgressCallback,
  knowledge = false
): Promise<{ docs: PreparedDoc[]; failedCount: number }> {
  const images = (markdown: string) => knowledge
    ? [...new Set(markdownTargets(markdown).filter(row => row.image).map(row => row.target))] : extractImageSrcs(markdown)
  const rewrite = (markdown: string, replacements: Map<string, string>) => knowledge
    ? rewriteMarkdownTargets(markdown, row => row.image ? replacements.get(row.target) ?? row.target : row.target)
    : [...replacements].reduce((body, [src, target]) => body.split(src).join(target), markdown)
  if (knowledge && sourceItems.some(item => images(item.markdown).some(src => !/^\/api\/note-repository\/resources\/[a-f0-9]{64}$/.test(src))))
    throw new Error('知识配图必须使用已保存的受管资源')
  const items = sourceItems.map(item => {
    const replacements = new Map<string, string>()
    const missing: string[] = []
    for (const src of images(item.markdown)) {
      const mapped = mappedNoteResource(src, item.resourceMaps)
      if (mapped === null) missing.push(src)
      else if (mapped !== src) replacements.set(src, mapped)
    }
    return { ...item, markdown: rewrite(item.markdown, replacements), missing }
  })
  // 每份原始 markdown 里出现的 src 列表（用于逐份改写）
  const perDocSrcs: string[][] = items.map(item => images(item.markdown).filter(src => !item.missing.includes(src)))

  // 需要下载的去重图片 URL（同一张被多篇引用只下载一次）
  const uniqueSrcs: string[] = []
  perDocSrcs.forEach(list =>
    list.forEach(src => {
      if (!uniqueSrcs.includes(src)) uniqueSrcs.push(src)
    })
  )

  // 全局下载缓存：原始 src → { 分配的文件名, base64 }；失败则为 null（引用改绝对 URL）
  const cache = new Map<
    string,
    { filename: string; data_base64: string } | null
  >()
  const usedNames = new Set<string>()
  const downloadFailSrcs = new Set<string>()

  const ensureDownloaded = async (src: string) => {
    if (cache.has(src)) return cache.get(src)

    const url = resolveImageUrl(src, baseURL)
    try {
      const { bytes, contentType } = await fetchImageWithTimeout(url)
      let filename = sanitizeFileName(decodeURIComponent(src.split(/[/\\]/).pop() || 'image'))
      if (!/\.[a-zA-Z0-9]{1,6}$/.test(filename)) {
        filename = `${filename}${extFromContentType(contentType) || '.png'}`
      }
      // 全局唯一化：不同图片撞名时追加 -2/-3…
      let unique = filename
      for (let n = 2; usedNames.has(unique); n++) {
        const stem = filename.replace(/\.[^.]*$/, '')
        const ext = filename.match(/\.[^.]*$/)?.[0] || ''
        unique = `${stem}-${n}${ext}`
      }
      usedNames.add(unique)
      const entry = { filename: unique, data_base64: arrayBufferToBase64(bytes) }
      cache.set(src, entry)
      return entry
    } catch (err) {
      console.warn('导出时图片下载失败，引用保留为完整地址：', url, err)
      cache.set(src, null)
      downloadFailSrcs.add(src)
      return null
    }
  }

  // 并发下载全部去重图片；每完成一张即回调一次进度（失败也立即计 fail 继续，不拖慢整批）
  let ok = 0
  let fail = 0
  let done = 0
  await mapLimit(uniqueSrcs, 6, async src => {
    await ensureDownloaded(src)
    if (cache.get(src)) ok += 1
    else fail += 1
    done += 1
    onProgress?.({ done, total: uniqueSrcs.length, ok, fail })
  })

  // 逐份准备
  const docs: PreparedDoc[] = []
  for (let i = 0; i < items.length; i++) {
    const item = items[i]
    const srcs = perDocSrcs[i]
    const images: AssetImage[] = []
    // 生成阶段缺图也必须计为导出失败，不能因正文没有图片链接而伪装完整成功。
    const failedImages: string[] = [...item.missing, ...[...item.markdown.matchAll(/<!--bilinote-missing:[a-f0-9]+-->\[截图暂缺（([^）]+)）\]/g)]
      .map(match => `原片截图暂缺（${match[1]}）`)]
    // 本份用于改写的映射：src -> assets/<filename> 或失败时的绝对 URL
    const replaceMap = new Map<string, string>()
    for (const src of srcs) {
      const entry = cache.get(src) ?? (await ensureDownloaded(src))
      if (entry) {
        images.push(entry)
        replaceMap.set(src, `${ASSETS_DIR}/${entry.filename}`)
      } else {
        const abs = resolveImageUrl(src, baseURL)
        replaceMap.set(src, abs)
        failedImages.push(abs)
      }
    }

    const newContent = rewrite(item.markdown, replaceMap)

    docs.push({
      md_name: `${sanitizeFileName(item.title)}.md`,
      markdown: newContent,
      images,
      failedImages,
    })
  }

  return { docs, failedCount: items.reduce((total, item) => total + item.missing.length, 0) + downloadFailSrcs.size + docs.reduce((total, doc) =>
    total + doc.failedImages.filter(image => image.startsWith('原片截图暂缺（')).length, 0) }
}

/** 输入已由主后端按授权冻结闭包；稳定笔记链接仅在导出副本改为相对路径。 */
export async function prepareKnowledgeToExport(documents: KnowledgeNote[], baseURL: string) {
  const names = new Map<string, string>()
  for (const document of documents) {
    if (names.has(document.note_id)) throw new Error('导出文档身份重复')
    names.set(document.note_id, uniqueMdName(`${sanitizeFileName(document.structure.title)}.md`, names.values()))
  }
  const items = documents.map(document => {
    const markdown = mapKnowledgeLinks(document.markdown, address => {
      const target = knowledgeLink(address)
      const destination = target && documents.find(row => row.note_id === target.noteId)
      if (!target || !destination || !destination.structure.anchors.includes(target.anchor))
        throw new Error('引用文档或章节缺失，请先核对引用')
      const file = encodeURIComponent(names.get(target.noteId)!).replace(/[!'()*]/g, character =>
        '%' + character.charCodeAt(0).toString(16).toUpperCase())
      return `${file}#${target.anchor}`
    })
    return { title: document.structure.title, markdown }
  })
  const prepared = await prepareDocsToExport(items, baseURL, undefined, true)
  prepared.docs.forEach((doc, index) => { doc.md_name = names.get(documents[index].note_id)! })
  return prepared
}

export async function exportKnowledgeNotesToFolder(courseId: string, selection: { note_id?: string; revision_id?: string } = {}) {
  await noteEditing.settle()
  await useNoteRepository.getState().refresh()
  const exported = await noteRepository.knowledgeExport(courseId,
    Object.keys(useNoteRepository.getState().notes), selection)
  if (!exported.documents.length) throw new Error('课程尚无已确认知识正文')
  const parent = await chooseDirectory({ directory: true, multiple: false, title: '选择知识笔记导出位置' })
  if (!parent || Array.isArray(parent)) return null
  const prepared = await prepareKnowledgeToExport(exported.documents, apiBase.replace(/\/api\/?$/, ''))
  if (prepared.failedCount) throw new Error('必要图片尚未完整取得，请核对资源后再导出')
  const folder = `${parent}/知识笔记-${crypto.randomUUID()}`
  const images = new Set<string>()
  let completed = 0
  try {
    for (const document of prepared.docs) {
      const required = document.images.filter(image => !images.has(image.filename))
      const saved = await invoke<MarkdownExportOutcome>('save_markdown_export', {
        mdPath: `${folder}/${document.md_name}`, markdown: document.markdown, images: required,
      })
      if (saved.failed?.length) throw new Error('必要图片保存未完成')
      required.forEach(image => images.add(image.filename))
      completed++
    }
  } catch {
    throw new Error(`已保存 ${completed} / ${prepared.docs.length} 篇，保留在 ${folder}；请核对保存位置后重试导出。`)
  }
  return { folder, documents: completed, images: images.size }
}
