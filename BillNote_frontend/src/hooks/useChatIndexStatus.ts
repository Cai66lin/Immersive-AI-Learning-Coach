import { useCallback, useEffect, useRef, useState } from 'react'
import { getChatStatus, indexTask, type ChatStatusResponse } from '@/services/chat'
import { useChatStore } from '@/store/chatStore'

type Observation = Omit<ChatStatusResponse, 'status'> & { taskId: string; hint: string; status: ChatStatusResponse['status'] | null }
type Api = { status: typeof getChatStatus; index: typeof indexTask }
type Clock = { set: (callback: () => void, delay: number) => ReturnType<typeof setTimeout>; clear: (timer: ReturnType<typeof setTimeout>) => void }

/** 这些字段只触发重新观察，不能当作后端知识版本。 */
export function chatTaskVersionHint(task?: { generation?: number; resultRevision?: number; resultToken?: string | null; status?: string } | null) {
  return JSON.stringify([task?.generation, task?.resultRevision, task?.resultToken, task?.status])
}

export function canAcceptKnowledgeReply(requestToken: string, responseToken: string,
  current: { token: string | null; ready: boolean } | undefined) {
  return !!requestToken && responseToken === requestToken && current?.ready === true && current.token === requestToken
}

/** 同一观察器始终串行；重试恢复观察，结束后不接收迟到回调。 */
export function createChatIndexObserver(taskId: string, api: Api,
  onChange: (state: ChatStatusResponse) => void,
  clock: Clock = { set: setTimeout, clear: clearTimeout }) {
  let stopped = false
  let running = false
  let queued = false
  let retryRequested = false
  let submittedToken: string | null | undefined
  let timer: ReturnType<typeof setTimeout> | undefined
  const clear = () => { if (timer !== undefined) clock.clear(timer); timer = undefined }
  const validate = (state: ChatStatusResponse) => {
    if (!['idle', 'indexing', 'indexed', 'stale', 'failed', 'unavailable'].includes(state.status)
      || (state.status === 'indexed' && (!state.indexed || !state.knowledge_token))) {
      throw new Error('索引状态协议无效')
    }
    return state
  }
  const run = async () => {
    if (stopped) return
    clear()
    if (running) { queued = true; return }
    running = true
    let pollAgain = false
    try {
      if (retryRequested) {
        retryRequested = false
        validate(await api.index(taskId, true))
        if (stopped) return
      }
      let state = validate(await api.status(taskId))
      if (stopped) return
      if ((state.status === 'idle' || state.status === 'stale') && submittedToken !== state.knowledge_token) {
        submittedToken = state.knowledge_token
        state = validate(await api.index(taskId, false))
        if (stopped) return
      }
      onChange(state)
      pollAgain = state.status === 'indexing'
    } catch {
      if (!stopped) onChange({ status: 'failed', indexed: false, knowledge_token: null, reason: 'observation_failed' })
    } finally {
      running = false
      if (!stopped) {
        if (queued) { queued = false; void run() }
        else if (pollAgain) timer = clock.set(() => { timer = undefined; void run() }, 2000)
      }
    }
  }
  return {
    start: run,
    refresh: run,
    retry: () => { retryRequested = true; submittedToken = undefined; return run() },
    stop: () => { stopped = true; queued = false; clear() },
  }
}

export function useChatIndexStatus(taskId: string, hint: string) {
  const [state, setState] = useState<Observation>({ taskId, hint, status: null, indexed: false, knowledge_token: null })
  const observer = useRef<ReturnType<typeof createChatIndexObserver> | null>(null)
  useEffect(() => {
    useChatStore.getState().setKnowledge(taskId, null, false)
    const current = createChatIndexObserver(taskId, { status: getChatStatus, index: indexTask }, next => {
      useChatStore.getState().setKnowledge(taskId, next.knowledge_token, next.status === 'indexed' && next.indexed)
      setState({ ...next, taskId, hint })
    })
    observer.current = current
    if (taskId) void current.start()
    return () => { current.stop(); if (observer.current === current) observer.current = null }
  }, [taskId, hint])
  const refresh = useCallback(() => {
    useChatStore.getState().setKnowledge(taskId, null, false)
    setState({ taskId, hint, status: null, indexed: false, knowledge_token: null })
    return observer.current?.refresh()
  }, [taskId, hint])
  const retry = useCallback(() => {
    useChatStore.getState().setKnowledge(taskId, null, false)
    setState({ taskId, hint, status: null, indexed: false, knowledge_token: null })
    return observer.current?.retry()
  }, [taskId, hint])
  const effective = state.taskId === taskId && state.hint === hint
    ? state : { taskId, hint, status: null, indexed: false, knowledge_token: null }
  return { ...effective, retry, refresh }
}
