import React, { FC, useEffect, useRef, useState } from 'react'
import {
  SlidersHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  History as HistoryIcon,
} from 'lucide-react'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip.tsx'

import { Link } from 'react-router-dom'
import { ResizablePanel, ResizablePanelGroup, ResizableHandle } from '@/components/ui/resizable'
import { ScrollArea } from '@/components/ui/scroll-area.tsx'
import type { ImperativePanelHandle } from 'react-resizable-panels'
import logo from '@/assets/icon.svg'
import WorkspaceNavigation from '@/components/WorkspaceNavigation'

interface IProps {
  NoteForm: React.ReactNode
  Preview: React.ReactNode
  History: React.ReactNode
  onLearning?: () => void
}

const HomeLayout: FC<IProps> = ({ NoteForm, Preview, History, onLearning }) => {
  const [, setShowSettings] = useState(false)
  const [isLeftCollapsed, setIsLeftCollapsed] = useState(false)
  const [isMiddleCollapsed, setIsMiddleCollapsed] = useState(false)
  const [isNarrow, setIsNarrow] = useState(
    () => typeof window !== 'undefined' && window.matchMedia('(max-width: 1279px)').matches
  )
  const [portraitTab, setPortraitTab] = useState<'form' | 'history'>('form')
  const [portraitCollapsed, setPortraitCollapsed] = useState(false)
  const [portraitTopHeight, setPortraitTopHeight] = useState(42)
  const leftPanelRef = useRef<ImperativePanelHandle>(null)
  const middlePanelRef = useRef<ImperativePanelHandle>(null)
  const portraitBodyRef = useRef<HTMLDivElement>(null)
  const dragStartRef = useRef<{ y: number; height: number; top: number } | null>(null)

  useEffect(() => {
    const media = window.matchMedia('(max-width: 1279px)')
    const update = () => setIsNarrow(media.matches)
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])

  const selectPortraitTab = (tab: 'form' | 'history') => {
    setPortraitTab(tab)
    setPortraitCollapsed(false)
  }

  const finishDragging = (event: React.PointerEvent<HTMLDivElement>) => {
    dragStartRef.current = null
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
  }

  return (
    <div className="flex h-screen min-h-0 flex-col overflow-hidden">
      {onLearning && <WorkspaceNavigation current="notes" onSwitch={onLearning} />}
      {isNarrow && (
        <div className="flex h-11 shrink-0 items-center gap-2 border-b border-neutral-200 bg-white px-3">
          <button
            type="button"
            aria-pressed={!portraitCollapsed && portraitTab === 'form'}
            onClick={() => selectPortraitTab('form')}
            className={`rounded px-3 py-1.5 text-sm ${!portraitCollapsed && portraitTab === 'form' ? 'bg-primary text-white' : 'text-neutral-600 hover:bg-neutral-100'}`}
          >
            创建任务
          </button>
          <button
            type="button"
            aria-pressed={!portraitCollapsed && portraitTab === 'history'}
            onClick={() => selectPortraitTab('history')}
            className={`rounded px-3 py-1.5 text-sm ${!portraitCollapsed && portraitTab === 'history' ? 'bg-primary text-white' : 'text-neutral-600 hover:bg-neutral-100'}`}
          >
            生成历史
          </button>
          <button
            type="button"
            onClick={() => setPortraitCollapsed(value => !value)}
            className="ml-auto rounded px-2 py-1.5 text-sm text-neutral-600 hover:bg-neutral-100"
          >
            {portraitCollapsed ? '展开面板' : '收起面板'}
          </button>
        </div>
      )}
      <div ref={portraitBodyRef} className="min-h-0 flex-1">
        <ResizablePanelGroup
          direction="horizontal"
          className="home-layout-panels h-full w-full"
          style={{ '--home-top-height': `${portraitTopHeight}%` } as React.CSSProperties}
        >
          {/* 左边表单 */}
          <ResizablePanel
            ref={leftPanelRef}
            className={`home-portrait-top ${portraitCollapsed || portraitTab !== 'form' ? 'home-portrait-hidden' : ''}`}
            defaultSize={23}
            minSize={10}
            maxSize={35}
            collapsible
            collapsedSize={0}
            onCollapse={() => setIsLeftCollapsed(true)}
            onExpand={() => setIsLeftCollapsed(false)}
          >
            <aside className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden border-r border-neutral-200 bg-white">
              <header className="flex h-16 items-center justify-between px-6">
                <div className="flex items-center gap-2">
                  <div className="flex h-10 w-10 items-center justify-center overflow-hidden rounded-2xl">
                    <img src={logo} alt="logo" className="h-full w-full object-contain" />
                  </div>
                  <div className="text-2xl font-bold text-gray-800">BiliNote</div>
                </div>
                <div className="flex items-center gap-1">
                  {!isNarrow && (
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <button
                            onClick={() => leftPanelRef.current?.collapse()}
                            className="text-muted-foreground hover:text-primary cursor-pointer rounded p-1 hover:bg-neutral-100"
                          >
                            <PanelLeftClose className="h-5 w-5" />
                          </button>
                        </TooltipTrigger>
                        <TooltipContent>
                          <span>收起工作区</span>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  )}
                  <TooltipProvider>
                    <Tooltip>
                      <TooltipTrigger onClick={() => setShowSettings(true)}>
                        <Link to={'/settings'}>
                          <SlidersHorizontal className="text-muted-foreground hover:text-primary cursor-pointer" />
                        </Link>
                      </TooltipTrigger>
                      <TooltipContent>
                        <span>全局配置</span>
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                </div>
              </header>
              <ScrollArea className="min-h-0 flex-1">
                <div className="p-4">{NoteForm}</div>
              </ScrollArea>
            </aside>
          </ResizablePanel>

          {!isNarrow && <ResizableHandle />}

          {/* 左面板折叠时的展开按钮 */}
          {!isNarrow && isLeftCollapsed && (
            <TooltipProvider>
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    onClick={() => leftPanelRef.current?.expand()}
                    className="flex h-full w-8 shrink-0 items-center justify-center border-r border-neutral-200 bg-white hover:bg-neutral-50"
                  >
                    <PanelLeftOpen className="text-muted-foreground h-4 w-4" />
                  </button>
                </TooltipTrigger>
                <TooltipContent side="right">
                  <span>展开工作区</span>
                </TooltipContent>
              </Tooltip>
            </TooltipProvider>
          )}

          {/* 中间历史 */}
          <ResizablePanel
            ref={middlePanelRef}
            className={`home-portrait-top ${portraitCollapsed || portraitTab !== 'history' ? 'home-portrait-hidden' : ''}`}
            defaultSize={16}
            minSize={10}
            maxSize={30}
            collapsible
            collapsedSize={0}
            onCollapse={() => setIsMiddleCollapsed(true)}
            onExpand={() => setIsMiddleCollapsed(false)}
          >
            <aside className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden border-r border-neutral-200 bg-white">
              <header
                className={`h-10 shrink-0 items-center justify-between border-b border-neutral-100 px-3 ${isNarrow ? 'hidden' : 'flex'}`}
              >
                <h2 className="text-base font-medium text-neutral-900">生成历史</h2>
                <TooltipProvider>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        onClick={() => middlePanelRef.current?.collapse()}
                        className="text-muted-foreground hover:text-primary cursor-pointer rounded p-1 hover:bg-neutral-100"
                      >
                        <PanelLeftClose className="h-4 w-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent>
                      <span>收起历史</span>
                    </TooltipContent>
                  </Tooltip>
                </TooltipProvider>
              </header>
              <div className="min-h-0 flex-1 overflow-hidden">{History}</div>
            </aside>
          </ResizablePanel>

          {!isNarrow && <ResizableHandle />}

          {/* 中间面板折叠时的展开按钮 */}
          {!isNarrow && isMiddleCollapsed && (
            <TooltipProvider>
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    onClick={() => middlePanelRef.current?.expand()}
                    className="flex h-full w-8 shrink-0 items-center justify-center border-r border-neutral-200 bg-white hover:bg-neutral-50"
                  >
                    <HistoryIcon className="text-muted-foreground h-4 w-4" />
                  </button>
                </TooltipTrigger>
                <TooltipContent side="right">
                  <span>展开历史</span>
                </TooltipContent>
              </Tooltip>
            </TooltipProvider>
          )}

          {isNarrow && !portraitCollapsed && (
            <div
              role="separator"
              aria-label="调整上方面板高度"
              aria-orientation="horizontal"
              aria-valuemin={20}
              aria-valuemax={75}
              aria-valuenow={portraitTopHeight}
              tabIndex={0}
              className="focus:outline-primary flex h-2 shrink-0 cursor-row-resize touch-none items-center justify-center border-y border-neutral-200 bg-neutral-100"
              onPointerDown={event => {
                if (event.button !== 0) return
                const height = portraitBodyRef.current?.getBoundingClientRect().height || 0
                if (!height) return
                dragStartRef.current = { y: event.clientY, height, top: portraitTopHeight }
                event.currentTarget.setPointerCapture(event.pointerId)
              }}
              onPointerMove={event => {
                const start = dragStartRef.current
                if (!start) return
                const next = start.top + ((event.clientY - start.y) / start.height) * 100
                setPortraitTopHeight(Math.min(75, Math.max(20, next)))
              }}
              onPointerUp={finishDragging}
              onPointerCancel={finishDragging}
              onKeyDown={event => {
                if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
                event.preventDefault()
                setPortraitTopHeight(value =>
                  Math.min(75, Math.max(20, value + (event.key === 'ArrowDown' ? 5 : -5)))
                )
              }}
            >
              <span className="h-1 w-12 rounded-full bg-neutral-300" />
            </div>
          )}

          {/* 右边预览 */}
          <ResizablePanel className="home-preview-panel" defaultSize={61} minSize={30}>
            <main
              className={`flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-white ${isNarrow ? 'p-3' : 'p-6'}`}
            >
              {Preview}
            </main>
          </ResizablePanel>
        </ResizablePanelGroup>
      </div>
    </div>
  )
}

export default HomeLayout
