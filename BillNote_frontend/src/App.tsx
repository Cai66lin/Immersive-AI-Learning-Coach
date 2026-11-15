import { noteEditing } from '@/store/noteRepository/editing'
import './App.css'
import toast from 'react-hot-toast'
import { readingSession, restoreReadingChoice } from '@/store/noteRepository/readingSession'
import { lazy, Suspense, useEffect, useRef } from 'react'
import {
  BrowserRouter,
  HashRouter,
  Navigate,
  Routes,
  Route,
  useLocation,
  useNavigate,
} from 'react-router-dom'
import { useLearningAgentStore } from '@/store/learningAgentStore'
import { isNoteRepository, useNoteRepository } from '@/store/noteRepository'
import { projectNote, projectGroups } from '@/store/noteRepository/projection'
import { useTaskStore } from '@/store/taskStore'
import { updatePersistenceStatus } from '@/store/persistenceStatus'
import { useTaskPolling } from '@/hooks/useTaskPolling.ts'
import { useCheckBackend } from '@/hooks/useCheckBackend.ts'
import { systemCheck } from '@/services/system.ts'
import BackendInitDialog from '@/components/BackendInitDialog'
import StartupBanner from '@/components/SystemDiagnostic/StartupBanner'
import BackendHealthIndicator from '@/components/BackendHealth/BackendHealthIndicator'
import PersistenceNotice from '@/components/PersistenceNotice'
import DesktopCloseGuard from '@/components/DesktopCloseGuard'
import TaskTrashCoordinator from '@/components/TaskTrashCoordinator'
import { isProjectDesktop, isDesktopWorkspace } from '@/utils/apiBase'
import Index from '@/pages/Index.tsx'
import { HomePage } from './pages/HomePage/Home.tsx'
import { serverGroups } from '@/store/noteRepository/groups'

// 非首屏页面使用 React.lazy 按需加载
const Onboarding = lazy(() => import('@/pages/Onboarding'))
const SettingPage = lazy(() => import('./pages/SettingPage/index.tsx'))
const LearningAgentPage = lazy(() => import('./pages/LearningAgentPage'))
const ProjectData = lazy(() => import('./pages/SettingPage/ProjectData'))
const LearningCoach = lazy(() => import('./pages/SettingPage/LearningCoach'))
const CourseMonitor = lazy(() => import('./pages/LearningAgentPage/CourseMonitor'))

function ProjectLearningRoute() {
  const location = useLocation()
  const navigate = useNavigate()
  const summaryQuery = new URLSearchParams(location.search)
  const summaryCourse = summaryQuery.get('knowledge_course')
  const opening = useRef(false)
  const activeLocation = useRef(location)
  activeLocation.current = location
  const openSummary = async (courseId: string, moduleId?: string) => {
    if (opening.current || returning.current.pending) return
    opening.current = true
    const origin = useLearningAgentStore.getState().course?.id
    const current = () => returning.current.mounted && activeLocation.current === location &&
      useLearningAgentStore.getState().course?.id === origin
    const notice = toast.loading('正在保存…')
    try {
      await noteEditing.settle()
      if (!current()) return
      if (!(await useLearningAgentStore.getState().save())) {
        if (!current()) return
        const state = useLearningAgentStore.getState(), write = state.pendingNotesWrite
        const retry = async () => {
          if (!current() || opening.current) return
          toast.dismiss('knowledge-open-retry')
          if (write) {
            if (write.courseId !== courseId || useLearningAgentStore.getState().pendingNotesWrite !== write) return
            opening.current = true
            const saving = toast.loading('正在完成原保存…')
            try {
              if (!(await useLearningAgentStore.getState().submitNotes(courseId))) {
                if (current()) toast.error('保存尚未完成，请在课程中继续处理。')
                return
              }
            } catch {
              if (current()) toast.error('保存结果待核对，请在课程中重试原保存。')
              return
            } finally { opening.current = false; toast.dismiss(saving) }
          }
          if (current()) await openSummary(courseId, moduleId)
        }
        toast(<div role="status"><p>{state.notesError || '保存尚未完成，请核对当前输入后重试。'}</p>
          {(!write || write.courseId === courseId) && <button type="button" onClick={() => void retry()}>
            {write ? '完成原保存' : '重试打开'}
          </button>}</div>, { id: 'knowledge-open-retry', duration: 10000 })
        return
      }
      if (!current()) return
      toast.loading('正在打开知识笔记…', { id: notice })
      const query = new URLSearchParams({ knowledge_course: courseId })
      if (moduleId) query.set('knowledge_module', moduleId)
      navigate(`/learning?${query}`, {
        state: { summaryReturn: location.pathname + location.search },
      })
    } catch {
      if (current()) toast.error('打开未完成，请核对保存状态后重试。')
    } finally { opening.current = false; toast.dismiss(notice) }
  }
  const closeSummary = async () => {
    await noteEditing.settle()
    if (!(await useLearningAgentStore.getState().saveNotesDraft())) return
    const path = (location.state as { summaryReturn?: string } | null)?.summaryReturn
    navigate(path?.startsWith('/') && !path.startsWith('//') ? path : '/learning', {
      replace: true,
    })
  }
  const returning = useRef({ pending: false, mounted: true })
  useEffect(() => {
    const lifecycle = returning.current
    lifecycle.mounted = true
    return () => {
      lifecycle.mounted = false
    }
  }, [])
  const back = async (path: string) => {
    if (returning.current.pending) return
    returning.current.pending = true
    try {
      await noteEditing.settle()
      if ((await useLearningAgentStore.getState().leave()) && returning.current.mounted)
        navigate(path)
    } finally {
      returning.current.pending = false
    }
  }
  return (
    <LearningAgentPage
      initialTaskIds={(location.state as { taskIds?: string[] } | null)?.taskIds}
      onReturn={() => void back('/')}
      summaryTarget={
        summaryCourse
          ? { courseId: summaryCourse, moduleId: summaryQuery.get('knowledge_module') || undefined,
            noteId: summaryQuery.get('knowledge_note') || undefined, anchor: summaryQuery.get('knowledge_anchor') || undefined }
          : undefined
      }
      onOpenSummary={(courseId, moduleId) => void openSummary(courseId, moduleId)}
      onCloseSummary={() => void closeSummary()}
    />
  )
}

// 桌面端首启引导守卫：未完成 onboarding 时强制跳到 /onboarding
function OnboardingGuard({ children }: { children: React.ReactNode }) {
  const isTauri = typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window
  // 项目版已有统一配置／导入入口，不重复进入生产版密钥与转写向导。
  if (isProjectDesktop || !isTauri) return <>{children}</>
  if (localStorage.getItem('bilinote-onboarded') !== '1')
    return <Navigate to="/onboarding" replace />
  return <>{children}</>
}
const Model = lazy(() => import('@/pages/SettingPage/Model.tsx'))
const ProviderForm = lazy(() => import('@/components/Form/modelForm/Form.tsx'))
const AboutPage = lazy(() => import('@/pages/SettingPage/about.tsx'))
const Monitor = lazy(() => import('@/pages/SettingPage/Monitor.tsx'))
const Downloader = lazy(() => import('@/pages/SettingPage/Downloader.tsx'))
const DownloaderForm = lazy(() => import('@/components/Form/DownloaderForm/Form.tsx'))
const TranscriberPage = lazy(() => import('@/pages/SettingPage/transcriber.tsx'))
const NotFoundPage = lazy(() => import('@/pages/NotFoundPage'))

function App() {
  const { loading, initialized, failed, lastError, retry } = useCheckBackend()
  useTaskPolling(3000, initialized) // 后端就绪后，仅活动任务定时同步。
  useEffect(() => {
    if (!isNoteRepository || !initialized) return
    let requested = ''
    let restored = false
    let disposed = false
    let selectionEpoch = 0
    let lastSelected: string | null = useTaskStore.getState().currentTaskId
    const restore = async () => {
      const state = useNoteRepository.getState()
      if (restored || state.phase !== 'ready') return
      restored = true
      if (useTaskStore.getState().currentTaskId) return
      const epoch = selectionEpoch
      try {
        await restoreReadingChoice(readingSession, {
          exists: id => !!useNoteRepository.getState().notes[id],
          load: state.load,
          current: () =>
            !disposed && epoch === selectionEpoch && !useTaskStore.getState().currentTaskId,
          select: id => useTaskStore.setState({ currentTaskId: id }),
        })
      } catch (error) {
        if (!disposed && epoch === selectionEpoch)
          toast.error(error instanceof Error ? error.message : '上次阅读暂未恢复')
      }
    }
    let previous: unknown[] = []
    const loadSelected = () => {
      const state = useNoteRepository.getState()
      const id = useTaskStore.getState().currentTaskId
      if (!id || !state.notes[id] || state.phase !== 'ready') {
        requested = ''
        return
      }
      const key = id + ':' + state.notes[id].head
      if (!state.details[id] && requested !== key) {
        requested = key
        void state.load(id)
      }
    }
    const synchronize = () => {
      const state = useNoteRepository.getState()
      updatePersistenceStatus('history', {
        read: state.phase === 'ready' ? 'ready' : state.phase === 'error' ? 'error' : 'loading',
        write: Object.keys(state.failedWrites).length
          ? 'error'
          : state.pendingWrites
            ? 'writing'
            : 'saved',
        message:
          state.error ||
          (Object.keys(state.failedWrites).length ? '笔记保存待确认，请重试保存' : ''),
      })
      if (state.phase !== 'ready') return
      const inputs = [state.notes, state.details, state.groups, state.memberships]
      if (inputs.every((value, index) => value === previous[index])) return
      previous = inputs
      const current = useTaskStore.getState().currentTaskId
      // 仅保留本会话尚未获服务器身份的创建草稿；它们不进入服务端快照或导出。
      const drafts = useTaskStore
        .getState()
        .tasks.filter(task => !task.repository && !state.notes[task.id])
      useTaskStore.setState({
        tasks: [
          ...Object.values(state.notes).map(note => projectNote(note, state.details[note.id])),
          ...drafts,
        ],
        ...(!serverGroups.pending() ? projectGroups(state.groups, state.memberships) : {}),
        currentTaskId:
          current && (state.notes[current] || drafts.some(task => task.id === current))
            ? current
            : null,
      })
      loadSelected()
      void restore()
    }
    const offRepository = useNoteRepository.subscribe(synchronize)
    const offTasks = useTaskStore.subscribe(() => {
      const selected = useTaskStore.getState().currentTaskId
      if (selected !== lastSelected) {
        selectionEpoch++
        lastSelected = selected
      }
      loadSelected()
    })
    synchronize()
    return () => {
      disposed = true
      offRepository()
      offTasks()
    }
  }, [initialized])

  // 在后端初始化完成后执行系统检查
  useEffect(() => {
    if (initialized) {
      systemCheck()
      if (isNoteRepository) void useNoteRepository.getState().refresh()
    }
  }, [initialized])

  // 如果后端还未初始化，显示初始化对话框（loading 或 failed 都展示，由 dialog 内部决定渲染哪一态）
  if (!initialized) {
    return (
      <>
        <StartupBanner />
        <PersistenceNotice />
        <DesktopCloseGuard />
        <BackendInitDialog open={loading} failed={failed} lastError={lastError} onRetry={retry} />
      </>
    )
  }

  // 桌面端使用 HashRouter 避免刷新 404；Web 端继续使用 BrowserRouter
  const isTauri = typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window
  const Router = isTauri ? HashRouter : BrowserRouter

  // 后端已初始化，渲染主应用
  return (
    <>
      <StartupBanner />
      <PersistenceNotice />
      <DesktopCloseGuard />
      <BackendHealthIndicator />
      {isDesktopWorkspace && <TaskTrashCoordinator />}
      <Router>
        {isDesktopWorkspace && <Suspense fallback={null}><CourseMonitor /></Suspense>}
        <Suspense
          fallback={<div className="flex h-screen items-center justify-center">加载中…</div>}
        >
          <Routes>
            <Route path="/onboarding" element={<Onboarding />} />
            <Route
              path="/learning"
              element={
                <OnboardingGuard>
                  {isDesktopWorkspace ? <ProjectLearningRoute /> : <NotFoundPage />}
                </OnboardingGuard>
              }
            />
            {isDesktopWorkspace && (
              <Route
                path="/project-data"
                element={
                  <OnboardingGuard>
                    <Navigate to="/settings/data" replace />
                  </OnboardingGuard>
                }
              />
            )}
            <Route
              path="/"
              element={
                <OnboardingGuard>
                  <Index />
                </OnboardingGuard>
              }
            >
              <Route index element={<HomePage />} />
              <Route path="settings" element={<SettingPage />}>
                <Route index element={<Navigate to="model" replace />} />
                <Route path="model" element={<Model />}>
                  <Route path="new" element={<ProviderForm isCreate />} />
                  <Route path=":id" element={<ProviderForm />} />
                </Route>
                <Route path="download" element={<Downloader />}>
                  <Route path=":id" element={<DownloaderForm />} />
                </Route>
                <Route path="transcriber" element={<TranscriberPage />} />
                {isDesktopWorkspace && <Route path="data" element={<ProjectData />} />}
                {isDesktopWorkspace && <Route path="learning-coach" element={<LearningCoach />} />}
                <Route path="monitor" element={<Monitor />}></Route>
                <Route path="about" element={<AboutPage />}></Route>
                <Route path="*" element={<NotFoundPage />} />
              </Route>
              <Route path="*" element={<NotFoundPage />} />
            </Route>
          </Routes>
        </Suspense>
      </Router>
    </>
  )
}

export default App
