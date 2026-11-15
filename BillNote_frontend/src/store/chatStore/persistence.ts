import type { PersistStorage } from 'zustand/middleware'
import type { ChatMessage } from './index'
import toast from 'react-hot-toast'
import { persistenceErrorMessage, updatePersistenceStatus } from '../persistenceStatus'
import { isProjectDesktop } from '@/utils/apiBase'
import { isNoteRepository } from '@/store/noteRepository'
import { serverChatStorage, flushServerChat } from '@/store/noteRepository/chat'

export interface SavedChat {
  chatHistory: Record<string, ChatMessage[]>
  drafts: Record<string, string>
}

/** 草稿合并写入，聊天消息变化立即保存；忙碌状态不写入。 */
export function createBufferedChatStorage(
  storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>,
  onError: (error: unknown) => void,
  report = false
) {
  let pending: { name: string; value: { state: SavedChat; version?: number } } | undefined
  let previous: SavedChat | undefined
  let loaded = false
  let readError: unknown
  let writeFailed = false
  let timer: ReturnType<typeof setTimeout> | undefined
  const flush = () => {
    clearTimeout(timer)
    timer = undefined
    if (!loaded) throw readError ?? new Error('聊天存储尚未读取，未覆盖原数据')
    if (!pending) return
    try {
      storage.setItem(pending.name, JSON.stringify(pending.value))
      pending = undefined
      writeFailed = false
      if (report) updatePersistenceStatus('chat', { write: 'saved', message: '' })
    } catch (error) {
      writeFailed = true
      if (report) updatePersistenceStatus('chat', { write: 'error', message: persistenceErrorMessage(error) })
      onError(error)
      throw error
    }
  }
  const safelyFlush = () => { try { flush() } catch { /* 显式确认仍由flush抛出，状态保留错误。 */ } }
  const adapter: PersistStorage<SavedChat> = {
    getItem(name) {
      if (loaded && writeFailed && pending) throw new Error('草稿尚未保存，请先重试保存；未覆盖当前会话')
      try {
        const raw = storage.getItem(name)
        const value = raw == null ? null : JSON.parse(raw)
        if (value !== null && (!value || typeof value !== 'object' || !value.state || typeof value.state !== 'object' || Array.isArray(value.state))) throw new Error('问答记录格式异常，请检查存储状态。')
        previous = value?.state
        loaded = true
        readError = undefined
        if (report) updatePersistenceStatus('chat', { read: 'ready', message: '' })
        return value
      } catch (error) {
        loaded = false
        readError = error
        if (report) updatePersistenceStatus('chat', { read: 'error', message: persistenceErrorMessage(error) })
        onError(error)
        throw error
      }
    },
    setItem(name, value) {
      if (!loaded) return
      if (
        previous?.chatHistory === value.state.chatHistory &&
        previous?.drafts === value.state.drafts
      )
        return
      const immediate = previous
        ? previous.chatHistory !== value.state.chatHistory
        : Object.keys(value.state.chatHistory).length > 0
      previous = value.state
      pending = { name, value }
      clearTimeout(timer)
      if (writeFailed) return
      if (report) updatePersistenceStatus('chat', { write: 'pending' })
      if (immediate) safelyFlush()
      else timer = setTimeout(safelyFlush, 500)
    },
    removeItem(name) {
      if (!loaded) throw readError ?? new Error('聊天存储尚未读取')
      storage.removeItem(name)
    },
  }
  return { adapter, flush }
}

let warned = false
const buffered = createBufferedChatStorage(
  {
    getItem: name => (typeof localStorage === 'undefined' ? null : localStorage.getItem(isProjectDesktop ? 'project:' + name : name)),
    setItem: (name, value) => {
      if (typeof localStorage !== 'undefined') localStorage.setItem(isProjectDesktop ? 'project:' + name : name, value)
    },
    removeItem: name => {
      if (typeof localStorage !== 'undefined') localStorage.removeItem(isProjectDesktop ? 'project:' + name : name)
    },
  },
  error => {
    console.error('问答草稿或聊天记录保存失败：', error)
    if (!warned) {
      warned = true
      toast.error('本地聊天存储不可用，草稿暂存于当前会话；请检查存储空间')
    }
  }, true
)
export const chatStorage = isNoteRepository ? serverChatStorage : buffered.adapter
export const flushChatPersistence = isNoteRepository ? flushServerChat : buffered.flush
if (typeof window !== 'undefined') {
  const safelyFlush = () => { try { void Promise.resolve(flushChatPersistence()).catch(() => {}) } catch { /* 状态提示保留未保存信息。 */ } }
  window.addEventListener('pagehide', safelyFlush)
  window.addEventListener('blur', safelyFlush)
}
