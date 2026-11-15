import request from '@/utils/request'

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  knowledge_token?: string
}

export interface ChatSource {
  text: string
  source_type: 'markdown' | 'transcript' | 'meta'
  knowledge_token?: string
  section_title?: string
  start_time?: number
  end_time?: number
}

export interface AskResponse {
  answer: string
  sources: ChatSource[]
  knowledge_token: string
}

export type IndexStatus = 'idle' | 'indexing' | 'indexed' | 'failed' | 'stale' | 'unavailable'

export interface ChatStatusResponse {
  indexed: boolean
  status: IndexStatus
  knowledge_token: string | null
  reason?: string
}

export const indexTask = async (taskId: string, retry = false): Promise<ChatStatusResponse> => {
  return await request.post('/chat/index', { task_id: taskId, retry })
}

export const askQuestion = async (data: {
  task_id: string
  question: string
  history: ChatMessage[]
  provider_id: string
  model_name: string
  knowledge_token: string
  note_revision_id?: string
  conversation_id?: string
  assistant_message_id?: string
  request_id?: string
}): Promise<AskResponse> => {
  return await request.post('/chat/ask', data, { timeout: 60000 })
}

export const getChatStatus = async (taskId: string): Promise<ChatStatusResponse> => {
  return await request.get(`/chat/status?task_id=${taskId}`)
}
