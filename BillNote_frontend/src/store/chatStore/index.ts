import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { ChatSource } from '@/services/chat'
import { chatStorage, flushChatPersistence } from './persistence'
import { getPersistenceStatus, persistenceBlocked, registerPersistenceRetry } from '../persistenceStatus'
import { isNoteRepository } from '@/store/noteRepository'
import { bindChatMessage, bindChatDraft, clearServerChat, retryServerChat } from '@/store/noteRepository/chat'

const flushSafely = () => { try { void Promise.resolve(flushChatPersistence()).catch(() => {}) } catch { /* 全局保存状态和显式刷新保留错误。 */ } }

export interface ChatMessage {
  id?: string
  revisionId?: string
  conversationId?: string
  role: 'user' | 'assistant'
  content: string
  sources?: ChatSource[]
  knowledge_token?: string
  requestId?: string
  contextEligible?: boolean
}

interface ChatState {
  trashBlocked: Record<string, boolean>
  blockForTrash: (taskId: string, blocked: boolean) => void
  removeForTrash: (taskId: string) => void
  restoreFromTrash: (taskId: string, value: { messages: ChatMessage[]; draft: string }) => void
  chatHistory: Record<string, ChatMessage[]>
  drafts: Record<string, string>
  pending: Record<string, string>
  knowledge: Record<string, { token: string | null; ready: boolean }>
  setKnowledge: (taskId: string, token: string | null, ready: boolean) => void
  getMessagesForKnowledge: (taskId: string, token: string) => ChatMessage[]
  invalidateQuestion: (taskId: string, requestId: string) => void
  setDraft: (taskId: string, value: string) => void
  removeDraft: (taskId: string) => void
  beginRequest: (taskId: string) => string | null
  isRequestCurrent: (taskId: string, requestId: string) => boolean
  finishRequest: (taskId: string, requestId: string) => void
  restoreDraft: (taskId: string, value: string) => void
  addMessage: (taskId: string, msg: ChatMessage) => void
  clearChat: (taskId: string) => void | Promise<void>
  getMessages: (taskId: string) => ChatMessage[]
}

export const useChatStore = create<ChatState>()(
  persist(
    (set, get) => ({
      trashBlocked: {},
      blockForTrash: (taskId, blocked) => set(state => ({ trashBlocked: { ...state.trashBlocked, [taskId]: blocked } })),
      removeForTrash: taskId => {
        get().blockForTrash(taskId, true)
        if (isNoteRepository) {
          // 回收仅隐藏本地缓存；权威附属资料由同一后端事务保留，不当成清空聊天。
          set(state => {
            const chatHistory = { ...state.chatHistory }, drafts = { ...state.drafts }, pending = { ...state.pending }
            delete chatHistory[taskId]; delete drafts[taskId]; delete pending[taskId]
            return { chatHistory, drafts, pending }
          })
          return
        }
        get().removeDraft(taskId)
        get().clearChat(taskId)
        flushChatPersistence()
      },
      restoreFromTrash: (taskId, value) => {
        set(state => ({ chatHistory: { ...state.chatHistory, [taskId]: value.messages }, drafts: { ...state.drafts, [taskId]: value.draft } }))
        flushChatPersistence()
      },
      chatHistory: {},
      drafts: {},
      pending: {},
      knowledge: {},
      setKnowledge: (taskId, token, ready) => set(state => ({
        knowledge: { ...state.knowledge, [taskId]: { token, ready } },
      })),
      getMessagesForKnowledge: (taskId, token) => (get().chatHistory[taskId] || [])
        .filter(message => message.knowledge_token === token && message.contextEligible !== false),
      invalidateQuestion: (taskId, requestId) => set(state => ({
        chatHistory: { ...state.chatHistory, [taskId]: (state.chatHistory[taskId] || []).map(message =>
          message.requestId === requestId ? { ...message, contextEligible: false } : message) },
      })),
      setDraft: (taskId, value) => { if (!get().trashBlocked[taskId]) {
        if (isNoteRepository) bindChatDraft(taskId)
        set(state => ({ drafts: { ...state.drafts, [taskId]: value } }))
      } },
      removeDraft: taskId => {
        set(state => {
          const drafts = { ...state.drafts }
          const pending = { ...state.pending }
          const knowledge = { ...state.knowledge }
          delete drafts[taskId]
          delete pending[taskId]
          delete knowledge[taskId]
          return { drafts, pending, knowledge }
        })
        flushSafely()
      },
      beginRequest: taskId => {
        if (get().trashBlocked[taskId]) return null
        if (persistenceBlocked()) return null
        if (get().pending[taskId]) return null
        const requestId = `${Date.now()}-${Math.random()}`
        set(state => ({
          pending: { ...state.pending, [taskId]: requestId },
          drafts: { ...state.drafts, [taskId]: '' },
        }))
        flushSafely()
        return requestId
      },
      isRequestCurrent: (taskId, requestId) => !get().trashBlocked[taskId] && get().pending[taskId] === requestId,
      finishRequest: (taskId, requestId) => {
        if (!get().isRequestCurrent(taskId, requestId)) return
        set(state => {
          const pending = { ...state.pending }
          delete pending[taskId]
          return { pending }
        })
      },
      restoreDraft: (taskId, value) => {
        if (get().trashBlocked[taskId]) return
        if (!get().drafts[taskId]) {
          get().setDraft(taskId, value)
          flushSafely()
        }
      },

      addMessage: (taskId, msg) => {
        if (get().trashBlocked[taskId]) return
        if (isNoteRepository) msg = bindChatMessage(taskId, msg)
        set(state => ({
          chatHistory: {
            ...state.chatHistory,
            [taskId]: [...(state.chatHistory[taskId] || []), msg],
          },
        }))
      },

      clearChat: taskId => {
        const clear = (): void => { set(state => {
          const rest = { ...state.chatHistory }
          delete rest[taskId]
          const pending = { ...state.pending }
          if (isNoteRepository) delete pending[taskId]
          return { chatHistory: rest, pending }
        }) }
        if (isNoteRepository) return clearServerChat(taskId).then(clear)
        else clear()
      },

      getMessages: taskId => get().chatHistory[taskId] || [],
    }),
    {
      name: 'bilinote-chat-storage',
      storage: chatStorage,
      partialize: state => ({ chatHistory: state.chatHistory, drafts: state.drafts }),
    }
  )
)

registerPersistenceRetry('chat', async () => {
  if (isNoteRepository) { await retryServerChat(); return }
  if (getPersistenceStatus().chat.read === 'error') await useChatStore.persist.rehydrate()
  if (getPersistenceStatus().chat.read !== 'ready') throw new Error('聊天存储重新读取仍失败')
  flushChatPersistence()
})
