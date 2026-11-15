'use client'

import { useTaskStore } from '@/store/taskStore'
import { useEffect, useState } from 'react'
import { cn } from '@/lib/utils'
import { ScrollArea } from '@/components/ui/scroll-area.tsx'

import { useReadingPosition } from '../hooks/useReadingPosition'

const TranscriptViewer = () => {
  const task = useTaskStore(state => state.getCurrentTask())
  const [activeSegment, setActiveSegment] = useState<number | null>(null)

  useEffect(() => {
    setActiveSegment(null)
  }, [task?.id])
  const reading = useReadingPosition({
    taskId: task?.id,
    kind: 'transcript',
    content: JSON.stringify(task?.transcript?.segments || []),
    enabled: !!task?.transcript?.segments?.length,
  })

  const formatTime = (seconds: number): string => {
    const mins = Math.floor(seconds / 60)
    const secs = Math.floor(seconds % 60)
    return `${mins}:${secs.toString().padStart(2, '0')}`
  }

  const handleSegmentClick = (index: number) => {
    setActiveSegment(index)
  }

  return (
    <div className="transcript-viewer flex h-full w-full flex-col rounded-md border bg-white p-4 shadow-sm">
      <h2 className="mb-4 text-lg font-medium">转写结果</h2>
      {task?.repository?.source?.attribution === 'unknown' && <p className="mb-3 text-sm text-neutral-500">原任务转写资料</p>}
      {!task?.transcript?.segments?.length ? (
        <div className="text-muted-foreground flex h-full items-center justify-center">
          暂无转写内容
        </div>
      ) : (
        <>
          <div className="text-muted-foreground mb-3 grid grid-cols-[80px_1fr] gap-2 border-b pb-2 text-xs font-medium">
            <div>时间</div>
            <div>内容</div>
          </div>
          <ScrollArea
            className="min-h-0 w-full flex-1"
            viewportRef={reading.viewportRef}
            viewportProps={reading.viewportProps}
          >
            <div data-reading-root className="space-y-1">
              {task.transcript.segments.map((segment, index) => (
                <div
                  key={index}
                  data-reading-time={segment.start}
                  className={cn(
                    'group grid grid-cols-[80px_1fr] gap-2 rounded-md p-2 transition-colors hover:bg-slate-50',
                    activeSegment === index && 'bg-slate-100'
                  )}
                  onClick={() => handleSegmentClick(index)}
                >
                  <div className="flex items-center gap-1 text-xs text-slate-500">
                    <button
                      className="invisible rounded-full p-0.5 text-slate-400 group-hover:visible hover:bg-slate-200 hover:text-slate-700"
                      onClick={e => {
                        e.stopPropagation()
                      }}
                    >
                      {/*<Play className="h-3 w-3" />*/}
                    </button>
                    <span>{formatTime(segment.start)}</span>
                  </div>

                  <div className="text-sm leading-relaxed text-slate-700">
                    {'speaker' in segment &&
                      typeof segment.speaker === 'string' &&
                      segment.speaker && (
                        <span className="mr-2 rounded bg-slate-200 px-1.5 py-0.5 text-xs font-medium text-slate-700">
                          {segment.speaker}
                        </span>
                      )}
                    {segment.text}
                  </div>
                </div>
              ))}
            </div>
          </ScrollArea>
        </>
      )}

      {task && !!task.transcript?.segments?.length && (
        <div className="mt-4 flex justify-between border-t pt-3 text-xs text-slate-500">
          <span>共 {task.transcript.segments.length} 条片段</span>
          <span>
            总时长:{' '}
            {formatTime(task.transcript.segments[task.transcript.segments.length - 1]?.end || 0)}
          </span>
        </div>
      )}
    </div>
  )
}

export default TranscriptViewer
