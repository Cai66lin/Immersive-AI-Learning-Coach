import { useState, useRef, useMemo, useEffect, memo, FC } from 'react'
import { readingSession, lastRevisionFor } from '@/store/noteRepository/readingSession'
import ReactMarkdown, { uriTransformer } from 'react-markdown'
import { Button } from '@/components/ui/button.tsx'
import { Copy, Download, ArrowRight, Play, ExternalLink } from 'lucide-react'
import { toast } from 'react-hot-toast'
// Lottie 错误组件；起别名避免遮蔽全局 Error 构造函数（导出逻辑里 new Error / instanceof Error 需要它）
import ErrorLottie from '@/components/Lottie/error.tsx'
import Loading from '@/components/Lottie/Loading.tsx'
import Idle from '@/components/Lottie/Idle.tsx'
import StepBar from '@/pages/HomePage/components/StepBar.tsx'
import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter'
import { atomDark as codeStyle } from 'react-syntax-highlighter/dist/esm/styles/prism'
import Zoom from 'react-medium-image-zoom'
import 'react-medium-image-zoom/dist/styles.css'
import gfm from 'remark-gfm'
import remarkBreaks from 'remark-breaks'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import rehypeSlug from 'rehype-slug'
import 'katex/dist/katex.min.css'
import 'github-markdown-css/github-markdown-light.css'
import { ScrollArea } from '@/components/ui/scroll-area.tsx'
import { useTaskStore } from '@/store/taskStore'
import { noteStyles } from '@/constant/note.ts'
import { MarkdownHeader } from '@/pages/HomePage/components/MarkdownHeader.tsx'
import TranscriptViewer from '@/pages/HomePage/components/transcriptViewer.tsx'
import MarkmapEditor from '@/pages/HomePage/components/MarkmapComponent.tsx'
import ChatPanel from '@/pages/HomePage/components/ChatPanel.tsx'
import VideoBanner from '@/pages/HomePage/components/VideoBanner.tsx'
import ScreenshotCompletionNotice from './ScreenshotCompletionNotice'
// 桌面端(Tauri)「导出 Markdown」用到的原生能力：系统对话框 + 调用 Rust 命令写盘
import { save as saveMarkdownDialog } from '@tauri-apps/plugin-dialog'
import { invoke } from '@tauri-apps/api/core'
import { sanitizeFileName, prepareDocsToExport, exportKnowledgeNotesToFolder, MarkdownExportOutcome } from '@/pages/HomePage/utils/markdownExport.ts'
import { resolveTaskDisplayTitle } from '@/pages/HomePage/utils/taskGroups'
import { latestVersion } from '../utils/taskNavigation'
import { useReadingPosition } from '../hooks/useReadingPosition'
import { flushReadingPositions } from '@/store/readingPosition'
import { useNavigationKeys, type NoteNavigation } from '../hooks/useNoteNavigation'
import NoteNavigationBar from './NoteNavigationBar'
import { isNoteRepository, useNoteRepository } from '@/store/noteRepository'
import { noteEditing } from '@/store/noteRepository/editing'
import MarkdownEditor from './MarkdownEditor'
import { knowledgeLink, remarkKnowledgeAnchors } from '@/utils/knowledgeMarkdown'
import { apiBase } from '@/utils/apiBase'
import { mappedNoteResource } from '@/utils/noteResourceMapping'
import type { NoteResourceMap } from '@/services/noteRepository'

interface VersionNote {
  resourceMaps?: NoteResourceMap[]
  ver_id: string
  content: string
  style: string
  model_name: string
  created_at?: string
}

interface MarkdownViewerProps {
  content?: string | VersionNote[]
  status: 'idle' | 'loading' | 'success' | 'failed'
  navigation?: NoteNavigation
}

const steps = [
  { label: '解析链接', key: 'PARSING' },
  { label: '下载音频', key: 'DOWNLOADING' },
  { label: '转写文字', key: 'TRANSCRIBING' },
  { label: '总结内容', key: 'SUMMARIZING' },
  { label: '保存完成', key: 'SUCCESS' },
]

const remarkPlugins = [gfm, remarkMath, remarkKnowledgeAnchors]
const knowledgeRemarkPlugins = [...remarkPlugins, remarkBreaks]
const rehypePlugins = [rehypeKatex, rehypeSlug]

/**
 * 构建 ReactMarkdown components 对象，baseURL 用于修正图片路径。
 * 使用函数 + useMemo 避免每次渲染都创建新的函数实例。
 */
function createMarkdownComponents(baseURL: string, maps?: NoteResourceMap[], openNote?: (noteId: string, anchor: string) => void, knowledge = false) {
  return {
    h1: ({ children, ...props }: any) => (
      <h1
        className="text-primary my-6 scroll-m-20 text-3xl font-extrabold tracking-tight lg:text-4xl"
        {...props}
      >
        {children}
      </h1>
    ),
    h2: ({ children, ...props }: any) => (
      <h2
        className="text-primary mt-10 mb-4 scroll-m-20 border-b pb-2 text-2xl font-semibold tracking-tight first:mt-0"
        {...props}
      >
        {children}
      </h2>
    ),
    h3: ({ children, ...props }: any) => (
      <h3
        className="text-primary mt-8 mb-4 scroll-m-20 text-xl font-semibold tracking-tight"
        {...props}
      >
        {children}
      </h3>
    ),
    h4: ({ children, ...props }: any) => (
      <h4
        className="text-primary mt-6 mb-2 scroll-m-20 text-lg font-semibold tracking-tight"
        {...props}
      >
        {children}
      </h4>
    ),
    p: ({ children, ...props }: any) => (
      <p className="leading-7 [&:not(:first-child)]:mt-6" {...props}>
        {children}
      </p>
    ),
    a: ({ href, children, ...props }: any) => {
      const knowledge = typeof href === 'string' ? knowledgeLink(href) : null
      if (knowledge) return <a {...props} href={href} className="text-primary underline" onClick={event => {
        event.preventDefault(); openNote?.(knowledge.noteId, knowledge.anchor)
      }}>{children}</a>
      const isOriginLink =
        typeof children[0] === 'string' &&
        (children[0] as string).startsWith('原片 @')

      if (isOriginLink) {
        const timeMatch = (children[0] as string).match(/原片 @ (\d{2}:\d{2})/)
        const timeText = timeMatch ? timeMatch[1] : '原片'

        return (
          <span className="origin-link my-2 inline-flex">
            <a
              href={href}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 rounded-full bg-blue-50 px-3 py-1 text-sm font-medium text-blue-700 transition-colors hover:bg-blue-100"
              {...props}
            >
              <Play className="h-3.5 w-3.5" />
              <span>原片（{timeText}）</span>
            </a>
          </span>
        )
      }

      // 处理笔记内部锚点链接（如目录跳转）
      if (href?.startsWith('#')) {
        const handleAnchorClick = (e: React.MouseEvent) => {
          e.preventDefault()
          const id = decodeURIComponent(href.slice(1))

          // 1. 优先精确匹配 id
          let target = document.getElementById(id)

          // 2. 精确失败时按 heading 文本模糊匹配
          // LLM 生成的目录锚点可能和 heading 实际文本不完全一致
          //（例如 heading 带 *Content-[00:00]* 后缀，目录链接里没有）
          if (!target) {
            const normalize = (s: string) =>
              s.replace(/[-：:\s*\[\]]/g, '').toLowerCase()
            const search = normalize(id)
            const headings = document.querySelectorAll('h1, h2, h3, h4, h5, h6')
            for (const h of headings) {
              const text = h.textContent || ''
              if (normalize(text).includes(search) || search.includes(normalize(text))) {
                target = h
                break
              }
            }
          }

          if (target) {
            target.scrollIntoView({ behavior: 'smooth', block: 'start' })
          } else {
            toast.error('未找到对应章节')
          }
        }

        return (
          <a
            href={href}
            onClick={handleAnchorClick}
            className="text-primary hover:text-primary/80 inline-flex items-center gap-0.5 font-medium underline underline-offset-4"
            {...props}
          >
            {children}
          </a>
        )
      }

      return (
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          className="text-primary hover:text-primary/80 inline-flex items-center gap-0.5 font-medium underline underline-offset-4"
          {...props}
        >
          {children}
          {href?.startsWith('http') && (
            <ExternalLink className="ml-0.5 inline-block h-3 w-3" />
          )}
        </a>
      )
    },
    img: ({ node, ...props }: any) => {
      let src = mappedNoteResource(String(props.src ?? ''), maps)
      if (src === null) return <span role="note" className="text-sm text-amber-700">源配图缺失</span>
      if (knowledge) {
        try {
          const target = new URL(src, baseURL), origin = new URL(baseURL)
          if (target.origin !== origin.origin || target.username || target.password || target.search || target.hash ||
              !/^\/api\/note-repository\/resources\/[a-f0-9]{64}$/.test(target.pathname)) throw new Error('image')
          src = target.href
        } catch { return <span role="note" className="text-sm text-amber-700">配图待授权保存</span> }
      }
      if (src.startsWith('/')) {
        src = baseURL + src
      }
      props.src = src

      return (
        <div className="my-8 flex justify-center">
          <Zoom>
            <img
              {...props}
              className="max-w-full cursor-zoom-in rounded-lg object-cover shadow-md transition-all hover:shadow-lg"
              style={{ maxHeight: '500px' }}
            />
          </Zoom>
        </div>
      )
    },
    strong: ({ children, ...props }: any) => (
      <strong className="text-primary font-bold" {...props}>
        {children}
      </strong>
    ),
    li: ({ children, ...props }: any) => {
      const rawText = String(children)
      const isFakeHeading = /^(\*\*.+\*\*)$/.test(rawText.trim())

      if (isFakeHeading) {
        return (
          <div className="text-primary my-4 text-lg font-bold">{children}</div>
        )
      }

      return (
        <li className="my-1" {...props}>
          {children}
        </li>
      )
    },
    ul: ({ children, ...props }: any) => (
      <ul className="my-6 ml-6 list-disc [&>li]:mt-2" {...props}>
        {children}
      </ul>
    ),
    ol: ({ children, ...props }: any) => (
      <ol className="my-6 ml-6 list-decimal [&>li]:mt-2" {...props}>
        {children}
      </ol>
    ),
    blockquote: ({ children, ...props }: any) => (
      <blockquote
        className="border-primary/20 text-muted-foreground mt-6 border-l-4 pl-4 italic"
        {...props}
      >
        {children}
      </blockquote>
    ),
    code: ({ inline, className, children, ...props }: any) => {
      const match = /language-(\w+)/.exec(className || '')
      const codeContent = String(children).replace(/\n$/, '')

      if (!inline && match) {
        return (
          <div className="group bg-muted relative my-6 overflow-x-auto rounded-lg border shadow-sm">
            <div className="bg-muted text-muted-foreground flex items-center justify-between px-4 py-1.5 text-sm font-medium">
              <div>{match[1].toUpperCase()}</div>
              <button
                onClick={() => {
                  navigator.clipboard.writeText(codeContent)
                  toast.success('代码已复制')
                }}
                className="bg-background/80 hover:bg-background flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium transition-colors"
              >
                <Copy className="h-3.5 w-3.5" />
                复制
              </button>
            </div>
            <SyntaxHighlighter
              style={codeStyle}
              language={match[1]}
              PreTag="div"
              className="!bg-muted !m-0 !p-0"
              customStyle={{
                margin: 0,
                padding: '1rem',
                background: 'transparent',
                fontSize: '0.9rem',
                // 长代码行随宽度软换行、超长 token 断字，完整显示、不撑出横向滚动
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-word',
                overflowWrap: 'anywhere',
              }}
              {...props}
            >
              {codeContent}
            </SyntaxHighlighter>
          </div>
        )
      }

      return (
        <code
          className="bg-muted relative rounded px-[0.3rem] py-[0.2rem] font-mono text-sm [overflow-wrap:anywhere]"
          {...props}
        >
          {children}
        </code>
      )
    },
    table: ({ children, ...props }: any) => (
      <div className="my-6 w-full overflow-auto">
        {/* 覆盖 github-markdown-css 的 .markdown-body table{display:block;width:max-content}：
            表格压缩到预览可用宽度，单元格内长文本可断行，完整显示无需横向滚动 */}
        <table
          className="text-sm"
          style={{
            display: 'table',
            width: '100%',
            borderCollapse: 'collapse',
            overflowWrap: 'anywhere',
          }}
          {...props}
        >
          {children}
        </table>
      </div>
    ),
    th: ({ children, ...props }: any) => (
      <th
        className="border-muted-foreground/20 border px-4 py-2 text-left font-medium [&[align=center]]:text-center [&[align=right]]:text-right"
        {...props}
      >
        {children}
      </th>
    ),
    td: ({ children, ...props }: any) => (
      <td
        className="border-muted-foreground/20 border px-4 py-2 text-left [&[align=center]]:text-center [&[align=right]]:text-right"
        {...props}
      >
        {children}
      </td>
    ),
    hr: ({ ...props }: any) => (
      <hr className="border-muted-foreground/20 my-8" {...props} />
    ),
  }
}

// ========== 桌面端「导出 Markdown」 ==========
// 图片下载与引用改写(assets/)共用逻辑见 utils/markdownExport.ts；
// 这里是单份导出主流程：另存为对话框 → 准备文档 → Rust 写盘 → toast 反馈。
async function exportMarkdownSingleToFile(content: string, title: string, baseURL: string, resourceMaps?: NoteResourceMap[]) {
  try {
    const mdPath = await saveMarkdownDialog({
      defaultPath: `${sanitizeFileName(title)}.md`,
      filters: [{ name: 'Markdown', extensions: ['md'] }],
    })
    if (!mdPath) {
      toast('已取消导出')
      return
    }
    const { docs, failedCount } = await prepareDocsToExport(
      [{ title, markdown: content, resourceMaps }],
      baseURL
    )
    const doc = docs[0]
    const outcome = await invoke<MarkdownExportOutcome>('save_markdown_export', {
      mdPath,
      markdown: doc.markdown,
      images: doc.images,
    })
    const rustFailed = outcome.failed?.length ?? 0
    const totalFailed = failedCount + rustFailed
    const savedPath = outcome.md_path || mdPath
    if (totalFailed > 0) {
      toast.success(
        `已导出：${savedPath}（图片 ${outcome.saved_count} 张成功，${totalFailed} 张失败）`,
        { duration: 6000 }
      )
    } else {
      toast.success(`导出成功：${savedPath}（含 ${outcome.saved_count} 张图片）`, {
        duration: 6000,
      })
    }
  } catch (err) {
    console.error('导出 Markdown 失败：', err)
    toast.error(`导出失败：${err instanceof Error ? err.message : String(err)}`)
  }
}


const MarkdownViewer: FC<MarkdownViewerProps> = memo(({ status, navigation }) => {
  const [copied, setCopied] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [editing, setEditing] = useState<string | null>(null)
  const [pendingAnchor, setPendingAnchor] = useState<{ noteId: string; anchor: string } | null>(null)
  // 确保baseURL没有尾部斜杠
  const baseURL = isNoteRepository ? apiBase.replace(/\/api\/?$/, '') : (String(import.meta.env.VITE_API_BASE_URL || '').replace('/api','') || '').replace(/\/$/, '')
  const getCurrentTask = useTaskStore.getState().getCurrentTask
  const currentTask = useTaskStore(state => state.getCurrentTask())
  const allTasks = useTaskStore(state => state.tasks)
  const assignments = useTaskStore(state => state.assignments)
  const taskStatus = currentTask?.status || 'PENDING'
  const retryTask = useTaskStore.getState().retryTask
  const isMultiVersion = Array.isArray(currentTask?.markdown)
  const owner = isNoteRepository ? currentTask?.id || '' : `${currentTask?.id || ''}:${taskStatus}`
  const [selection, setSelection] = useState({ owner, verId: isNoteRepository ? lastRevisionFor(owner) : '' })
  // 在渲染新笔记的子组件前重置选择，防止旧正文与新笔记 ID 混合落盘。
  if (selection.owner !== owner) setSelection({ owner, verId: isNoteRepository ? lastRevisionFor(owner) : '' })
  const displayedVersion = Array.isArray(currentTask?.markdown)
    ? (selection.owner === owner && currentTask.markdown.find(version => version.ver_id === selection.verId)) ||
      (currentTask.repository?.headRevisionId ? currentTask.markdown.find(version => version.ver_id === currentTask.repository?.headRevisionId) : latestVersion(currentTask.markdown))
    : undefined
  const currentVerId = displayedVersion?.ver_id || ''
  useEffect(() => {
    if (!isNoteRepository || !currentTask?.repository?.loaded || !currentVerId) return
    try { readingSession.save(owner, currentVerId) }
    catch { toast.error('本机最后阅读选择尚未保存，请重试保存后退出') }
  }, [owner, currentVerId, currentTask?.repository?.loaded])
  const selectedContent = typeof currentTask?.markdown === 'string' ? currentTask.markdown : displayedVersion?.content || ''
  const repositoryDetails = useNoteRepository(state => state.details)
  const knowledgeMetadata = currentTask ? repositoryDetails[currentTask.id]?.revisions
    .find(row => row.id === currentVerId)?.payload.source.knowledge as { course_id?: string } | undefined : undefined
  const modelName = displayedVersion?.model_name || currentTask?.formData.model_name || ''
  const style = displayedVersion?.style || currentTask?.formData.style || ''
  const createTime = displayedVersion?.created_at || currentTask?.createdAt
  const setCurrentVerId = (verId: string) => {
    void flushReadingPositions().catch(error => console.error('版本切换的位置尚未保存：', error))
    setSelection({ owner, verId })
  }
  const [showTranscribe, setShowTranscribe] = useState(false)
  const [showChat, setShowChat] = useState<false | 'half' | 'full'>(false)
  const [viewMode, setViewMode] = useState<'map' | 'preview'>('preview')
  const svgRef = useRef<SVGSVGElement>(null)
  const reading = useReadingPosition({ taskId: currentTask?.id,
    version: currentVerId || `legacy:${currentTask?.generation || 0}`,
    kind: 'markdown', content: selectedContent,
    enabled: status === 'success' && (String(taskStatus) === 'SUCCESS' || !!currentTask?.repository?.headRevisionId) && viewMode === 'preview' && showChat !== 'full',
  })
  useNavigationKeys(navigation, exporting || editing === currentTask?.id)
  useEffect(() => {
    if (!pendingAnchor || currentTask?.id !== pendingAnchor.noteId) return
    const target = document.getElementById(pendingAnchor.anchor)
    if (target) { target.scrollIntoView({ block: 'start' }); setPendingAnchor(null) }
  }, [pendingAnchor, currentTask?.id, selectedContent])

  // 缓存 ReactMarkdown components，仅在 baseURL 变化时重建
  const isKnowledge = !!knowledgeMetadata
  const markdownComponents = useMemo(() => createMarkdownComponents(baseURL, displayedVersion?.resourceMaps, (noteId, anchor) => {
    void (async () => {
      await noteEditing.settle()
      await flushReadingPositions()
      await useNoteRepository.getState().refresh()
      const detail = await useNoteRepository.getState().load(noteId)
      if (!detail?.head) throw new Error('引用知识暂不可用')
      useTaskStore.getState().setCurrentTask(noteId)
      setSelection({ owner: noteId, verId: detail.head })
      setPendingAnchor({ noteId, anchor })
    })().catch(() => toast.error('引用打开未完成，请核对保存状态后重试'))
  }, isKnowledge), [baseURL, displayedVersion?.resourceMaps, isKnowledge])

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(selectedContent)
      setCopied(true)
      toast.success('已复制到剪贴板')
      setTimeout(() => setCopied(false), 2000)
    } catch (e) {
      toast.error('复制失败')
    }
  }
  const alertButton = {
    id: 'alert',
    title: '测试警告',
    content: '⚠️',
    onClick: () => alert('你点击了自定义按钮！'),
  }
  const exportButton = {
    id: 'export',
    title: '导出思维导图',
    content: '⤓',
    onClick: () => {
      const svgEl = svgRef.current
      if (!svgEl) return
      // 同上面的序列化逻辑
      const serializer = new XMLSerializer()
      const source = serializer.serializeToString(svgEl)
      const blob = new Blob(['<?xml version="1.0" encoding="UTF-8"?>', source], {
        type: 'image/svg+xml;charset=utf-8',
      })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = 'mindmap.svg'
      a.click()
      URL.revokeObjectURL(url)
    },
  }
  // 导出 Markdown：桌面端(Tauri)图片随 .md 存同一目录；Web 保持原下载并补充反馈提示
  const handleDownload = async () => {
    if (exporting) return
    setExporting(true)
    const task = getCurrentTask()
    // 文件名与生成历史列表显示一致（自动合集团内去前缀）
    const name = task ? resolveTaskDisplayTitle(task, allTasks, assignments) : 'note'
    if (knowledgeMetadata?.course_id && task) {
      try {
        const result = await exportKnowledgeNotesToFolder(knowledgeMetadata.course_id, { note_id: task.id, revision_id: currentVerId })
        if (result) toast.success(`已导出 ${result.documents} 篇及 ${result.images} 张配图：${result.folder}`)
      } catch (error) { toast.error(error instanceof Error ? error.message : '知识笔记导出未完成') }
      finally { setExporting(false) }
      return
    }
    if (import.meta.env.VITE_PLATFORM === 'tauri') {
      await exportMarkdownSingleToFile(selectedContent, name, baseURL, displayedVersion?.resourceMaps)
      setExporting(false)
      return
    }
    try {
      const blob = new Blob([selectedContent], { type: 'text/markdown;charset=utf-8' })
      const link = document.createElement('a')
      link.href = URL.createObjectURL(blob)
      link.download = `${name}.md`
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
      toast.success(`已开始下载：${name}.md`)
    } catch (e) {
      console.error('导出 Markdown 失败：', e)
      toast.error('导出失败，请稍后重试')
    } finally {
      setExporting(false)
    }
  }

  if (currentTask?.repository?.source && currentTask.repository.loaded && !currentTask.repository.headRevisionId) {
    return <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-neutral-600" role="status">
      <p>这条历史记录暂无笔记正文。</p>
      <p className="text-sm">原状态：{currentTask.repository.source.status} · 暂无可恢复的生成任务。</p>
    </div>
  }
  if (currentTask?.historyTransfer && !(typeof currentTask.markdown === 'string'
    ? currentTask.markdown.trim() : currentTask.markdown?.some(version => version.content.trim()))) {
    return <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-neutral-600" role="status">
      <p>这条历史记录暂无笔记成果。</p>
      {!!currentTask.historyTransfer.imageGaps?.length && <p className="text-sm">源配图缺失，详情见项目资料。</p>}
      <p className="text-sm">原状态：{currentTask.historyTransfer.sourceStatus} · 可到项目资料页核对续作条件。</p>
    </div>
  }

  if (status === 'loading') {
    return (
      <div className="flex h-full min-h-0 w-full flex-col items-center justify-center space-y-4 text-neutral-500">
        <StepBar steps={steps} currentStep={taskStatus} />
        <Loading className="h-5 w-5" />
        <div className="text-center text-sm">
          <p className="text-lg font-bold">正在生成笔记，请稍候…</p>
          <p className="mt-2 text-xs text-neutral-500">这可能需要几秒钟时间，取决于视频长度</p>
        </div>
      </div>
    )
  }

  if (status === 'idle') {
    return (
      <div className="flex h-full min-h-0 w-full flex-col items-center justify-center space-y-3 text-neutral-500">
        <Idle />
        <div className="text-center">
          <p className="text-lg font-bold">输入视频链接并点击"生成笔记"</p>
          <p className="mt-2 text-xs text-neutral-500">支持哔哩哔哩、YouTube 、抖音等视频平台</p>
        </div>
      </div>
    )
  }

  if (status === 'failed' && !isMultiVersion) {
    return (
      <div className="flex h-full min-h-0 w-full flex-col items-center justify-center gap-4 space-y-3">
        <ErrorLottie />
        <div className="text-center">
          <p className="text-lg font-bold text-red-500">笔记生成失败</p>
          <p className="mt-2 mb-2 text-xs text-red-400">请检查后台或稍后再试</p>

          <Button onClick={() => currentTask && retryTask(currentTask.id)} size="lg">
            重试
          </Button>
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-hidden">
      {currentTask?.repository?.source?.attribution === 'unknown' && <p role="note" className="border-b px-4 py-2 text-sm text-neutral-500">
        原状态：{currentTask.repository.source.status} · 当前显示迁入的历史版本。
      </p>}
      {!!currentTask?.historyTransfer?.imageGaps?.length && (
        <details className="px-4 py-2 text-sm text-amber-800">
          <summary>迁入时有 {currentTask.historyTransfer.imageGaps.length} 张源缺图</summary>
          {currentTask.historyTransfer.imageGaps.map(gap => <p className="break-all" key={gap.path}>{gap.path}</p>)}
        </details>
      )}
      {currentTask?.historyTransfer && currentTask.status !== 'SUCCESS' && (
        <p className="px-4 py-2 text-sm text-amber-800" role="status">
          正在查看已有成果 · 当前任务待完成
        </p>
      )}
      <MarkdownHeader
        navigation={navigation && <NoteNavigationBar navigation={navigation} busy={exporting || editing === currentTask?.id} />}
        editorControls={isNoteRepository && currentTask?.repository?.loaded && currentTask.repository.headRevisionId && <>
          <Button variant="ghost" size="sm" disabled={exporting} onClick={() => setEditing(currentTask.id)}>编辑正文</Button>
          {currentVerId !== currentTask.repository.headRevisionId && <Button variant="outline" size="sm" onClick={() => {
            const noteId = currentTask.id, head = currentTask.repository!.headRevisionId!
            void (async () => {
              await noteEditing.open(noteId, head, selectedContent)
              const revision = await noteEditing.publish(noteId, currentVerId)
              await useNoteRepository.getState().refresh()
              await useNoteRepository.getState().load(noteId)
              if (getCurrentTask()?.id === noteId) setSelection({ owner: noteId, verId: revision })
              toast.success('已保存为新的当前修订')
            })().catch(() => toast.error('版本恢复尚未完成，请保留当前页面重试'))
          }}>将此版本保存为当前正文</Button>}
        </>}
        currentTask={currentTask}
        isMultiVersion={isMultiVersion}
        currentVerId={currentVerId}
        setCurrentVerId={setCurrentVerId}
        modelName={modelName}
        style={style}
        noteStyles={noteStyles}
        onCopy={handleCopy}
        onDownload={handleDownload}
        createAt={createTime}
        showTranscribe={showTranscribe}
        setShowTranscribe={setShowTranscribe}
        showChat={showChat}
        setShowChat={setShowChat}
        viewMode={viewMode}
        setViewMode={setViewMode}
      />

      {currentTask && <ScreenshotCompletionNotice taskId={currentTask.id}
        completion={isMultiVersion ? displayedVersion?.completion : currentTask.completion}
        repair={currentTask.repair}
        current={!isMultiVersion || displayedVersion?.generation === currentTask.generation} />}
      {editing === currentTask?.id && currentTask?.repository?.headRevisionId ? <MarkdownEditor
        key={currentTask.id} noteId={currentTask.id} head={currentTask.repository.headRevisionId}
        markdown={selectedContent} knowledge={!!knowledgeMetadata} onClose={() => setEditing(null)}
        onSaved={revision => {
          if (getCurrentTask()?.id === currentTask.id) {
            setSelection({ owner: currentTask.id, verId: revision }); setEditing(null)
          }
        }} /> : viewMode === 'map' ? (
        <div className="flex w-full flex-1 overflow-hidden bg-white">
          <div className={'w-full'}>
            <MarkmapEditor
              value={selectedContent}
              onChange={() => {}}
              height="100%" // 根据需求可以设定百分比或固定高度
              title={currentTask?.audioMeta?.title || '思维导图'}
            />
          </div>
        </div>
      ) : (
        <div className="flex flex-1 overflow-hidden bg-white py-2">
          {selectedContent && selectedContent !== 'loading' && selectedContent !== 'empty' ? (
            <>
              {showChat === 'full' && currentTask ? (
                <div className="h-full w-full">
                  <ChatPanel taskId={currentTask.id} mode="full" onModeChange={setShowChat} />
                </div>
              ) : (
              <>
              <ScrollArea className="min-w-0 flex-1" scrollbars={['vertical', 'horizontal']}
                viewportRef={reading.viewportRef} viewportProps={reading.viewportProps}>
                <div className="px-2">
                  <VideoBanner
                    audioMeta={currentTask?.audioMeta}
                    videoUrl={currentTask?.formData?.video_url}
                  />
                </div>
                <div data-reading-root className={'markdown-body w-full px-2 [overflow-wrap:anywhere]'}>
                  <ReactMarkdown
                    transformLinkUri={value => knowledgeLink(value) ? value : uriTransformer(value)}
                    remarkPlugins={isKnowledge ? knowledgeRemarkPlugins : remarkPlugins}
                    rehypePlugins={rehypePlugins}
                    components={markdownComponents}
                  >
                    {selectedContent.replace(/^>\s*来源链接：[^\n]*\n*/m, '')}
                  </ReactMarkdown>
                </div>
              </ScrollArea>
              {showTranscribe && (
                <div className={'ml-2 w-2/4'}>
                  <TranscriptViewer />
                </div>
              )}
              {/* 侧边问答模式：markdown + ChatPanel 各占一半 */}
              {showChat === 'half' && currentTask && (
                <div className="ml-2 h-full w-1/2 shrink-0">
                  <ChatPanel taskId={currentTask.id} mode="half" onModeChange={setShowChat} />
                </div>
              )}
              </>
              )}
            </>
          ) : (
            <div className="flex h-full w-full items-center justify-center">
              <div className="w-[300px] flex-col justify-items-center">
                <div className="bg-primary-light mb-4 flex h-16 w-16 items-center justify-center rounded-full">
                  <ArrowRight className="text-primary h-8 w-8" />
                </div>
                <p className="mb-2 text-neutral-600">输入视频链接并点击"生成笔记"按钮</p>
                <p className="text-xs text-neutral-500">支持哔哩哔哩、YouTube等视频网站</p>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
})

MarkdownViewer.displayName = 'MarkdownViewer'

export default MarkdownViewer
