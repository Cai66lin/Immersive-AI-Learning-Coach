import type { PersistStorage } from 'zustand/middleware'
import type { ChatMessage } from '@/store/chatStore'
import type { SavedChat } from '@/store/chatStore/persistence'
import { noteRepository } from '@/services/noteRepository'
import { useNoteRepository } from './index'
import { serverAttachments } from './attachments'
import { createTaskWriteQueue } from '@/store/taskStore/persistence'
import { updatePersistenceStatus } from '@/store/persistenceStatus'

const sent = new Set<string>()
const loaded = new Set<string>()
const conversations = new Map<string, string>()
const draftRevisions = new Map<string, string>()
const savedDrafts = new Map<string, { text: string; excluded: string[] }>()
let latest: SavedChat = { chatHistory: {}, drafts: {} }
const key = (noteId: string, revisionId: string) => JSON.stringify([noteId, revisionId])

export function bindChatMessage(noteId: string, message: ChatMessage): ChatMessage {
  const revisionId = useNoteRepository.getState().notes[noteId]?.head
  if (!revisionId) throw new Error('请等待笔记版本保存完成后再提问。')
  const identity = key(noteId, revisionId)
  let conversationId = conversations.get(identity)
  if (!conversationId) { conversationId = crypto.randomUUID(); conversations.set(identity, conversationId) }
  return { ...message, id: message.id || crypto.randomUUID(), revisionId, conversationId }
}

export function bindChatDraft(noteId: string) {
  const revisionId = useNoteRepository.getState().notes[noteId]?.head
  if (!revisionId) throw new Error('笔记版本待确认，问答草稿尚未保存。')
  draftRevisions.set(noteId, revisionId)
}

const queue = createTaskWriteQueue({ pauseOnError: true, onChange: (write, error) => {
  updatePersistenceStatus('chat', { write, message: write === 'error' ? '问答保存待确认：' + (error instanceof Error ? error.message : '保存失败') : '' })
} })

async function commit() {
  const state = latest
  const notes = new Set([...Object.keys(state.chatHistory), ...Object.keys(state.drafts)])
  for (const noteId of notes) {
    const messages = state.chatHistory[noteId] ?? []
    const text = state.drafts[noteId] ?? ''
    if (!loaded.has(noteId)) {
      if (messages.length || text) throw new Error('问答历史尚未读取，未覆盖服务端资料')
      continue
    }
    for (const message of messages) {
      if (!message.id || !message.revisionId || !message.conversationId) throw new Error('问答消息缺少稳定修订身份')
      if (sent.has(message.id)) continue
      const saved = await useNoteRepository.getState().save('chat-message:' + message.id, () => noteRepository.message(noteId, {
        revision_id: message.revisionId!, conversation_id: message.conversationId!, message_id: message.id!,
        payload: { role: message.role, content: message.content, sources: message.sources ?? [],
          knowledge_token: message.knowledge_token, request_id: message.requestId,
          context_eligible: message.contextEligible !== false },
      }))
      if (!saved) throw new Error('问答消息保存未确认')
      sent.add(message.id)
    }
    const revisionId = draftRevisions.get(noteId)
    if (!revisionId) continue
    const identity = key(noteId, revisionId)
    const previous = savedDrafts.get(identity) ?? { text: '', excluded: [] }
    const excluded = [...new Set([...previous.excluded, ...messages.filter(message => message.revisionId === revisionId && message.contextEligible === false)
      .map(message => message.id!)])].sort()
    const value = { text, excluded }
    if (JSON.stringify(previous) === JSON.stringify(value)) continue
    const saved = await useNoteRepository.getState().save('chat-draft:' + identity,
      () => serverAttachments.write('drafts', noteId, revisionId, 'chat', value))
    if (!saved) throw new Error('问答草稿保存未确认')
    savedDrafts.set(identity, value)
  }
}

export async function loadServerChat(noteId: string) {
  await queue.flush()
  const revisionId = useNoteRepository.getState().notes[noteId]?.head
  if (!revisionId) throw new Error('笔记修订尚不可用')
  try {
    const result = await noteRepository.attachments(noteId)
    const revisions = new Map(result.conversations.map(value => [value.id, value.revision_id]))
    for (const conversation of result.conversations)
      conversations.set(key(noteId, conversation.revision_id), conversation.id)
    for (const draft of result.drafts.filter(value => value.kind === 'chat')) {
      const value = draft.value as { text?: unknown; excluded?: unknown }
      if (!value || typeof value.text !== 'string' || (value.excluded !== undefined && (!Array.isArray(value.excluded) || value.excluded.some(id => typeof id !== 'string'))))
        throw new Error('问答草稿格式无法核验')
      savedDrafts.set(key(noteId, draft.revision_id), { text: value.text, excluded: value.excluded as string[] ?? [] })
    }
    const messages: ChatMessage[] = result.messages.map(row => {
      const revision = revisions.get(row.conversation_id)
      const value = row.payload
      if (!revision || (value.role !== 'user' && value.role !== 'assistant') || typeof value.content !== 'string')
        throw new Error('问答消息格式无法核验')
      sent.add(row.id)
      const excluded = savedDrafts.get(key(noteId, revision))?.excluded ?? []
      return { id: row.id, conversationId: row.conversation_id, revisionId: revision, role: value.role, content: value.content,
        sources: value.sources as ChatMessage['sources'], knowledge_token: value.knowledge_token as string | undefined,
        requestId: value.request_id as string | undefined, contextEligible: value.context_eligible !== false && !excluded.includes(row.id) }
    })
    loaded.add(noteId)
    draftRevisions.set(noteId, revisionId)
    updatePersistenceStatus('chat', { read: 'ready', message: '' })
    return { messages, draft: savedDrafts.get(key(noteId, revisionId))?.text ?? '', revisionId }
  } catch (error) {
    updatePersistenceStatus('chat', { read: 'error', message: '问答记录读取失败，请刷新。' })
    throw error
  }
}

export const serverChatStorage: PersistStorage<SavedChat> = {
  getItem: () => null,
  setItem: (_name, value) => { latest = value.state; void queue.enqueue(commit) },
  removeItem: () => { throw new Error('新格式问答不能通过删除浏览器键清空') },
}
export const flushServerChat = () => queue.flush()
export const retryServerChat = () => queue.retry()

export async function clearServerChat(noteId: string) {
  await queue.flush()
  const operationId = crypto.randomUUID()
  const saved = await useNoteRepository.getState().save('clear-chat:' + noteId, () => noteRepository.clearChat(noteId, operationId))
  if (!saved) throw new Error('问答清空结果待确认，请刷新状态。')
  serverAttachments.invalidate('drafts', noteId)
  for (const [identity, value] of savedDrafts) if ((JSON.parse(identity) as string[])[0] === noteId)
    savedDrafts.set(identity, { ...value, excluded: [] })
  for (const identity of conversations.keys()) if ((JSON.parse(identity) as string[])[0] === noteId) conversations.delete(identity)
}
