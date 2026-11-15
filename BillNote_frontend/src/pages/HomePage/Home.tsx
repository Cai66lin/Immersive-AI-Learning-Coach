import { noteEditing } from '@/store/noteRepository/editing'
import { FC, useCallback, useEffect, useState } from 'react'
import HomeLayout from '@/layouts/HomeLayout.tsx'
import NoteForm from '@/pages/HomePage/components/NoteForm.tsx'
import MarkdownViewer from '@/pages/HomePage/components/MarkdownViewer.tsx'
import { useTaskStore } from '@/store/taskStore'
import History from '@/pages/HomePage/components/History.tsx'
import { useNoteNavigation, type HistoryNavigationContext } from './hooks/useNoteNavigation'
import { useNavigate } from 'react-router-dom'
import { isDesktopWorkspace } from '@/utils/apiBase'
import { flushReadingPositions } from '@/store/readingPosition'
import type { LearningCandidate } from '@/store/learningAgentStore/types'
import toast from 'react-hot-toast'
type ViewStatus = 'idle' | 'loading' | 'success' | 'failed'
export const HomePage: FC = () => {
  const navigate = useNavigate()
  const [navigationContext, setNavigationContext] = useState<HistoryNavigationContext>({
    search: '',
    blocked: false,
  })
  const updateNavigationContext = useCallback((next: HistoryNavigationContext) => {
    setNavigationContext(previous =>
      previous.search === next.search && previous.blocked === next.blocked ? previous : next
    )
  }, [])
  const navigation = useNoteNavigation(navigationContext)
  const tasks = useTaskStore(state => state.tasks)
  const currentTaskId = useTaskStore(state => state.currentTaskId)

  const currentTask = tasks.find(t => t.id === currentTaskId)
  const startLearning = async (learning: LearningCandidate) => {
    try {
      await noteEditing.settle()
      await flushReadingPositions()
      navigate('/learning', { state: { taskIds: learning.courses.map(item => item.id) } })
    } catch {
      toast.error('学习来源或阅读位置尚未保存，请保留当前页面并重试')
    }
  }

  const [status, setStatus] = useState<ViewStatus>('idle')

  useEffect(() => {
    if (!currentTask) {
      setStatus('idle')
    } else if (
      currentTask.status === 'SUCCESS' ||
      (currentTask.repository?.headRevisionId && currentTask.repository.loaded) ||
      (isDesktopWorkspace &&
        currentTask.projectImported &&
        (typeof currentTask.markdown === 'string'
          ? currentTask.markdown.trim()
          : currentTask.markdown?.some(version => version.content.trim())))
    ) {
      setStatus('success')
    } else if (currentTask.status === 'FAILED') {
      setStatus('failed')
    } else {
      // PENDING、PARSING、DOWNLOADING、TRANSCRIBING、SUMMARIZING 等所有进行中状态
      setStatus('loading')
    }
  }, [currentTask, currentTask?.status])

  // useEffect( () => {
  //     get_task_status('d4e87938-c066-48a0-bbd5-9bec40d53354').then(res=>{
  //         console.log('res1',res)
  //         setContent(res.data.result.markdown)
  //     })
  // }, [tasks]);
  return (
    <HomeLayout
      onLearning={
        isDesktopWorkspace
          ? () => {
              void noteEditing.settle().then(() => flushReadingPositions())
                .then(() => navigate('/learning'))
                .catch(() => toast.error('阅读位置尚未保存，请稍后重试'))
            }
          : undefined
      }
      NoteForm={<NoteForm />}
      Preview={<MarkdownViewer status={status} navigation={navigation} />}
      History={
        <History
          onNavigationContextChange={updateNavigationContext}
          onStartLearning={isDesktopWorkspace ? learning => void startLearning(learning) : undefined}
        />
      }
    />
  )
}
