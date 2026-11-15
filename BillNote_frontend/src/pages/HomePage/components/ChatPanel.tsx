import { useState, useEffect, useCallback, useMemo, type ReactNode } from 'react'
import { Bubble, Sender } from '@ant-design/x'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Loader2, Trash2, ChevronDown, ChevronUp, BookOpen, UserRound, Bot, Maximize2, Minimize2 } from 'lucide-react'
import { toast } from 'react-hot-toast'
import { useChatStore, type ChatMessage } from '@/store/chatStore'
import { flushChatPersistence } from '@/store/chatStore/persistence'
import { assertPersistenceWritable, persistenceBlocked } from '@/store/persistenceStatus'
import { usePersistenceStatus } from '@/hooks/usePersistenceStatus'
import { useTaskStore } from '@/store/taskStore'
import { askQuestion, type ChatSource } from '@/services/chat'
import { useChatIndexStatus, chatTaskVersionHint, canAcceptKnowledgeReply } from '@/hooks/useChatIndexStatus'
import { isDesktopWorkspace } from '@/utils/apiBase'
import { getSharedModels, selectSharedModel, type SharedModels } from '@/services/model'
import { isNoteRepository, useNoteRepository } from '@/store/noteRepository'
import { loadServerChat } from '@/store/noteRepository/chat'

type ChatMode = 'half' | 'full'
const EMPTY_MESSAGES: readonly ChatMessage[] = []

interface ChatBubbleItem {
  key: string
  role: 'user' | 'ai'
  content: string
  footer?: ReactNode
  loading?: boolean
}

interface ChatPanelProps {
  taskId: string
  mode: ChatMode
  onModeChange: (mode: ChatMode) => void
}

function SourceBadges({ sources }: { sources: ChatSource[] }) {
  const [expanded, setExpanded] = useState(false)

  if (!sources || sources.length === 0) return null

  return (
    <div className="mt-1.5">
      <button
        onClick={() => setExpanded(!expanded)}
        className="flex items-center gap-1 text-xs text-neutral-400 hover:text-neutral-600"
      >
        <BookOpen className="h-3 w-3" />
        <span>引用来源 ({sources.length})</span>
        {expanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
      </button>
      {expanded && (
        <div className="mt-1 flex flex-wrap gap-1">
          {sources.map((s, i) => (
            <Badge key={i} variant="outline" className="text-xs font-normal">
              {s.source_type === 'markdown'
                ? s.section_title || '笔记'
                : s.source_type === 'meta' ? '视频信息'
                : `${(s.start_time ?? 0).toFixed(0)}s ~ ${(s.end_time ?? 0).toFixed(0)}s`}
            </Badge>
          ))}
        </div>
      )}
    </div>
  )
}

export default function ChatPanel({ taskId, mode, onModeChange }: ChatPanelProps) {
  const [modelChoices, setModelChoices] = useState<SharedModels | null>(null)
  const [modelSelection, setModelSelection] = useState('')
  useEffect(() => {
    if (!isDesktopWorkspace) return
    let active = true
    void getSharedModels().then(value => {
      if (!active) return
      setModelChoices(value)
      setModelSelection(value.defaults.chat == null ? '' : String(value.defaults.chat))
    }).catch(() => toast.error('项目问答模型暂时无法读取'))
    return () => { active = false }
  }, [taskId])
  usePersistenceStatus()
  const saveBlocked = persistenceBlocked()
  const flushSafely = () => { try { void Promise.resolve(flushChatPersistence()).catch(() => {}) } catch { /* 不因存储故障破坏浏览，显式退出仍会收到失败。 */ } }
  const input = useChatStore(state => state.drafts[taskId] || '')
  const loading = useChatStore(state => !!state.pending[taskId])
  const trashBlocked = useChatStore(state => !!state.trashBlocked[taskId])
  const setDraft = useChatStore(state => state.setDraft)
  const setInput = (value: string) => setDraft(taskId, value)

  const messages = useChatStore(state => state.chatHistory[taskId]) ?? EMPTY_MESSAGES
  const addMessage = useChatStore(state => state.addMessage)
  const clearChat = useChatStore(state => state.clearChat)

  const tasks = useTaskStore(state => state.tasks)
  const currentTask = useMemo(
    () => tasks.find(t => t.id === taskId) ?? null,
    [tasks, taskId],
  )
  const headRevision = currentTask?.repository?.headRevisionId ?? null
  const [loadedRevision, setLoadedRevision] = useState<string | null>(null)
  const historyReady = !isNoteRepository || (!!headRevision && loadedRevision === headRevision)
  useEffect(() => {
    if (!isNoteRepository || !headRevision) return
    let active = true
    void loadServerChat(taskId).then(result => {
      if (!active || useNoteRepository.getState().notes[taskId]?.head !== result.revisionId) return
      useChatStore.setState(state => ({ chatHistory: { ...state.chatHistory, [taskId]: result.messages },
        drafts: { ...state.drafts, [taskId]: result.draft } }))
      setLoadedRevision(result.revisionId)
    }).catch(() => toast.error('问答历史尚未读取，未使用旧浏览器副本覆盖'))
    return () => { active = false }
  }, [taskId, headRevision])
  const versionHint = isNoteRepository ? headRevision ?? '' : chatTaskVersionHint(currentTask)
  const { status: indexStatus, knowledge_token: knowledgeToken, retry, refresh } = useChatIndexStatus(taskId, versionHint)
  useEffect(() => () => { try { void Promise.resolve(flushChatPersistence()).catch(() => {}) } catch { /* 保存错误由全局提示保留。 */ } }, [taskId])

  const handleSend = useCallback(
    async (value: string) => {
      if (persistenceBlocked()) { toast.error('请先恢复本地保存，再提交新问题'); return }
      if (!historyReady) { toast.error('请先等待读取此修订的问答资料'); return }
      const question = value.trim()
      if (!question || loading || indexStatus !== 'indexed' || !knowledgeToken) return

      const selected = modelChoices?.models.find(row => String(row.id) === modelSelection)
      const providerId = isDesktopWorkspace ? selected?.provider_id : currentTask?.formData?.provider_id
      const modelName = isDesktopWorkspace ? selected?.model_name : currentTask?.formData?.model_name
      if (!providerId || !modelName) {
        toast.error(isDesktopWorkspace ? '请先在设置中选择问答模型。' : '无法获取模型配置，请确认任务已完成')
        return
      }

      const requestId = useChatStore.getState().beginRequest(taskId)
      if (!requestId) return
      const stillOwned = () => useTaskStore.getState().tasks.some(task => task.id === taskId)
        && useChatStore.getState().isRequestCurrent(taskId, requestId)
      const history = useChatStore.getState().getMessagesForKnowledge(taskId, knowledgeToken)
        .map(message => ({ role: message.role, content: message.content, knowledge_token: message.knowledge_token }))
      addMessage(taskId, { role: 'user', content: question, knowledge_token: knowledgeToken, requestId })
      const userMessage = useChatStore.getState().chatHistory[taskId]?.find(message => message.requestId === requestId && message.role === 'user')
      const assistantId = isNoteRepository ? crypto.randomUUID() : undefined

      const rejectStaleAnswer = () => {
        useChatStore.getState().invalidateQuestion(taskId, requestId)
        useChatStore.getState().setKnowledge(taskId, null, false)
        useChatStore.getState().restoreDraft(taskId, value)
        toast.error('笔记版本已更新，请等待索引就绪后重新提问。')
        if (useTaskStore.getState().currentTaskId === taskId) void refresh()
      }

      try {
        await flushChatPersistence()
        const res = await askQuestion({
          task_id: taskId,
          question,
          history,
          provider_id: providerId,
          model_name: modelName,
          knowledge_token: knowledgeToken,
          ...(isNoteRepository ? { note_revision_id: userMessage?.revisionId, conversation_id: userMessage?.conversationId,
            assistant_message_id: assistantId, request_id: requestId } : {}),
        })
        if (!stillOwned()) return
        const liveTask = useTaskStore.getState().tasks.find(task => task.id === taskId)
        if ((isNoteRepository ? liveTask?.repository?.headRevisionId ?? '' : chatTaskVersionHint(liveTask)) !== versionHint || !canAcceptKnowledgeReply(
          knowledgeToken, res.knowledge_token, useChatStore.getState().knowledge[taskId])) {
          rejectStaleAnswer()
          return
        }
        addMessage(taskId, {
          id: assistantId,
          revisionId: userMessage?.revisionId,
          conversationId: userMessage?.conversationId,
          requestId: isNoteRepository ? requestId : undefined,
          role: 'assistant',
          content: res.answer,
          sources: res.sources,
          knowledge_token: res.knowledge_token,
        })
        await flushChatPersistence()
      } catch (error) {
        if (stillOwned()) {
          if ((error as { data?: { reason?: string } })?.data?.reason === 'answer_save_uncertain') {
            toast.error('回答保存待确认，请刷新问答记录。')
            return
          }
          if ((error as { code?: number })?.code === 409) {
            rejectStaleAnswer()
            return
          }
          useChatStore.getState().restoreDraft(taskId, value)
          toast.error('问答请求失败，请查看当前问题后重试。')
        }
      } finally {
        useChatStore.getState().finishRequest(taskId, requestId)
      }
    },
    [loading, taskId, currentTask, addMessage, indexStatus, knowledgeToken, versionHint, refresh, modelChoices, modelSelection, historyReady],
  )

  // 转换为 Bubble.List 的数据格式
  const bubbleItems = useMemo(() => {
    const items: ChatBubbleItem[] = messages.map((msg, i) => ({
      key: `msg-${i}`,
      role: msg.role === 'user' ? ('user' as const) : ('ai' as const),
      content: msg.content,
      footer: (
        <>
          {(!msg.knowledge_token || msg.knowledge_token !== knowledgeToken || msg.contextEligible === false) && (
            <p className="mt-1 text-xs text-neutral-400">
              {msg.contextEligible === false ? '已失效的提问'
                : !msg.knowledge_token ? '历史版本待核对'
                : knowledgeToken ? '历史问答记录' : '知识版本待核验'}
            </p>
          )}
          {msg.role === 'assistant' && msg.sources && <SourceBadges sources={msg.sources} />}
        </>
      ),
    }))

    if (loading) {
      items.push({
        key: 'loading',
        role: 'ai' as const,
        content: '思考中...',
        loading: true,
      })
    }

    return items
  }, [messages, loading, knowledgeToken])

  // Bubble 角色配置
  const roles = useMemo(
    () => ({
      user: {
        placement: 'end' as const,
        avatar: (
          <div className="flex h-7 w-7 items-center justify-center rounded-full bg-blue-500 text-white">
            <UserRound className="h-4 w-4" />
          </div>
        ),
        variant: 'filled' as const,
        styles: { content: { background: '#3b82f6', color: '#fff' } },
      },
      ai: {
        placement: 'start' as const,
        avatar: (
          <div className="flex h-7 w-7 items-center justify-center rounded-full bg-neutral-500 text-white">
            <Bot className="h-4 w-4" />
          </div>
        ),
        variant: 'outlined' as const,
        contentRender: (content: unknown) => (
          <div className="markdown-body prose prose-sm max-w-none prose-p:my-1 prose-li:my-0.5 prose-headings:my-2">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>
              {typeof content === 'string' ? content : String(content)}
            </ReactMarkdown>
          </div>
        ),
      },
    }),
    [],
  )

  return (
    <div className="flex h-full flex-col border-l">
      {trashBlocked && <div role="status" className="bg-amber-50 px-3 py-2 text-sm text-amber-800">正在回收这篇笔记，问答已暂停。</div>}
      {isNoteRepository && <div role="status" className="px-3 py-2 text-xs text-neutral-500">{historyReady ? '问答绑定此笔记当前已发布修订，消息与草稿保存在统一仓库。' : '正在读取当前发布修订的问答资料…'}</div>}
      {/* 头部 */}
      <div className="flex items-center justify-between border-b px-3 py-2">
        <span className="text-sm font-medium">AI 问答</span>
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="sm"
            className="h-7 px-2 text-neutral-400 hover:text-neutral-600"
            onClick={() => onModeChange(mode === 'half' ? 'full' : 'half')}
            title={mode === 'half' ? '全屏' : '半屏'}
          >
            {mode === 'half' ? (
              <Maximize2 className="h-3.5 w-3.5" />
            ) : (
              <Minimize2 className="h-3.5 w-3.5" />
            )}
          </Button>
          {messages.length > 0 && (
            <Button
              variant="ghost"
              size="sm"
              className="h-7 px-2 text-neutral-400 hover:text-red-500"
              disabled={saveBlocked || trashBlocked}
              onClick={async () => {
                try { assertPersistenceWritable(); await clearChat(taskId); await flushChatPersistence(); toast.success('聊天记录已清空并保存') }
                catch { toast.error('聊天改动尚未保存，请勿直接关闭应用') }
              }}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
          )}
        </div>
      </div>

      <div className="border-b px-3 py-2 text-xs text-neutral-500" aria-live="polite">
        {isDesktopWorkspace && <label className="mb-2 flex items-center gap-2">问答模型
          <select aria-label="项目问答模型" value={modelSelection} disabled={loading} onChange={event => {
            const value = event.target.value
            setModelSelection(value)
            if (value) void selectSharedModel('chat', Number(value)).catch(() => toast.error('问答模型选择尚未保存'))
          }}><option value="">请选择问答模型</option>
            {modelChoices?.models.filter(row => modelChoices.providers.some(provider => provider.id === row.provider_id && provider.enabled)).map(row =>
              <option key={row.id} value={String(row.id)}>{modelChoices.providers.find(provider => provider.id === row.provider_id)?.name} · {row.model_name}</option>)}
          </select></label>}
        <p>基于笔记最新版本回答。</p>
        {indexStatus !== 'indexed' && (
          <div className="mt-1 flex items-center gap-2">
            {(indexStatus === null || indexStatus === 'indexing' || indexStatus === 'idle') && <Loader2 className="h-3 w-3 animate-spin" />}
            <span>{indexStatus === 'failed' ? '索引或状态查询失败，请重试'
              : indexStatus === 'unavailable' ? '本代尚无有效结果，不能使用上一代笔记问答'
              : indexStatus === 'stale' ? '索引已过期，当前不能提问'
              : '正在准备当前版本索引…首次使用可能需要准备Embedding模型'}</span>
            {(indexStatus === 'failed' || indexStatus === 'stale' || indexStatus === 'unavailable') && (
              <Button size="sm" variant="outline" onClick={() => void retry()}>
                {indexStatus === 'unavailable' ? '重新检查' : '重新索引'}
              </Button>
            )}
          </div>
        )}
      </div>

      {/* 消息列表 */}
      <div className="flex-1 overflow-hidden">
        {messages.length === 0 && !loading ? (
          <div className="flex h-full items-center justify-center text-center text-sm text-neutral-400">
            <div>
              <p>针对笔记内容提问</p>
              <p className="mt-1 text-xs">例如：这个视频的核心观点是什么？</p>
            </div>
          </div>
        ) : (
          <Bubble.List
            items={bubbleItems}
            role={roles}
            style={{ height: '100%' }}
          />
        )}
      </div>

      {/* 输入区域 */}
      <div className="border-t px-3 py-2" onBlur={flushSafely}>
        <Sender
          value={input}
          onChange={setInput}
          onSubmit={handleSend}
          loading={loading}
          disabled={saveBlocked || trashBlocked || !historyReady || indexStatus !== 'indexed' || !knowledgeToken}
          placeholder="输入你的问题..."
        />
      </div>
    </div>
  )
}
