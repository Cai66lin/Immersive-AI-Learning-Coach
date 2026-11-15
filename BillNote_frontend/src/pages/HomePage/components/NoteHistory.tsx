import { useTaskStore } from '@/store/taskStore'
import { Checkbox } from '@/components/ui/checkbox.tsx'
import { Button } from '@/components/ui/button.tsx'
import { Trash } from 'lucide-react'
import Fuse from 'fuse.js'
import { FC, useState, useMemo } from 'react'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip.tsx'
import LazyImage from '@/components/LazyImage.tsx'

interface NoteHistoryProps {
  onSelect: (taskId: string) => void
  selectedId: string | null
  selectedIds: Set<string>
  onToggleTask: (id: string) => void
  onToggleAllSuccess: () => void
  onExportSelected: () => void
  selectedCount: number
  allSuccessSelected: boolean
  successTotal: number
  failedTotal: number
  onDeleteFailed: () => void
}

const NoteHistory: FC<NoteHistoryProps> = ({
  onSelect,
  selectedId,
  selectedIds,
  onToggleTask,
  onToggleAllSuccess,
  onExportSelected,
  selectedCount,
  allSuccessSelected,
  successTotal,
  failedTotal,
  onDeleteFailed,
}) => {
  const tasks = useTaskStore(state => state.tasks)
  const removeTask = useTaskStore(state => state.removeTask)
  // 确保baseURL没有尾部斜杠
  const baseURL = (String(import.meta.env.VITE_API_BASE_URL || 'api')).replace(/\/$/, '')
  const [search, setSearch] = useState('')
  const fuse = useMemo(() => new Fuse(tasks, {
    keys: ['audioMeta.title'],
    threshold: 0.4 // 匹配精度（越低越严格）
  }), [tasks])
  const filteredTasks = search.trim()
    ? fuse.search(search).map(result => result.item)
    : tasks

  return (
    <div className="flex flex-col">
      {/* 搜索框 */}
      <div className="mb-2">
        <input
          type="text"
          placeholder="搜索笔记标题..."
          className="w-full rounded border border-neutral-300 px-3 py-1 text-sm outline-none focus:border-primary"
          value={search}
          onChange={e => setSearch(e.target.value)}
        />
      </div>

      {/* 批量导出工具行 */}
      <div className="mb-1 flex items-center gap-2 text-xs text-neutral-500">
        <label className="flex cursor-pointer items-center gap-1.5">
          <Checkbox
            checked={allSuccessSelected}
            disabled={successTotal === 0}
            onCheckedChange={() => onToggleAllSuccess()}
          />
          全选已完成（{successTotal}）
        </label>
        <span className="ml-auto">{selectedCount} 已选</span>
      </div>
      <Button
        type="button"
        size="small"
        variant={selectedCount > 0 ? 'default' : 'outline'}
        disabled={selectedCount === 0}
        onClick={onExportSelected}
        className="mb-2 w-full"
      >
        导出所选 Markdown（{selectedCount}）
      </Button>
      <Button
        type="button"
        size="small"
        variant={failedTotal > 0 ? 'destructive' : 'outline'}
        disabled={failedTotal === 0}
        onClick={onDeleteFailed}
        className="mb-2 w-full"
      >
        删除失败任务（{failedTotal}）
      </Button>

      {filteredTasks.length === 0 ? (
        <div className="rounded-md border border-neutral-200 bg-neutral-50 py-6 text-center">
          <p className="text-sm text-neutral-500">暂无记录</p>
        </div>
      ) : (
        <div className="flex flex-col gap-2 overflow-hidden">
          {filteredTasks.map(task => {
            const canExport = task.status === 'SUCCESS'
            return (
              <div
                key={task.id}
                onClick={() => onSelect(task.id)}
                className={[
                  'flex cursor-pointer flex-col rounded-md border border-neutral-200 p-3',
                  selectedId === task.id && 'border-primary bg-primary-light',
                ].join(' ')}
              >
                <div className="flex items-center gap-4">
                  {/* 勾选（仅已完成可勾，用于批量导出） */}
                  <span onClick={e => e.stopPropagation()}>
                    <Checkbox
                      checked={selectedIds.has(task.id)}
                      disabled={!canExport}
                      onCheckedChange={() => onToggleTask(task.id)}
                      aria-label="勾选导出"
                    />
                  </span>
                  {/* 封面图 */}
                  {task.platform === 'local' ? (
                    <img
                      src={
                        task.audioMeta.cover_url ? `${task.audioMeta.cover_url}` : '/placeholder.png'
                      }
                      alt="封面"
                      className="h-10 w-12 rounded-md object-cover"
                    />
                  ) : (
                    <LazyImage
                      src={
                        task.audioMeta.cover_url
                          ? `${baseURL}/image_proxy?url=${encodeURIComponent(task.audioMeta.cover_url)}`
                          : '/placeholder.png'
                      }
                      alt="封面"
                    />
                  )}

                  {/* 标题 + 状态 */}
                  <div className="flex w-full items-center justify-between gap-2">
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <div className="line-clamp-2 max-w-[160px] flex-1 overflow-hidden text-sm text-ellipsis">
                            {task.audioMeta.title || '未命名笔记'}
                          </div>
                        </TooltipTrigger>
                        <TooltipContent>
                          <p>{task.audioMeta.title || '未命名笔记'}</p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  </div>
                </div>
                <div className="mt-2 flex items-center justify-between text-[10px]">
                  <div className="shrink-0">
                    {task.status === 'SUCCESS' && (
                      <div className="bg-primary w-10 rounded p-0.5 text-center text-white">
                        已完成
                      </div>
                    )}
                    {task.status !== 'SUCCESS' && task.status !== 'FAILED' ? (
                      <div className="w-10 rounded bg-green-500 p-0.5 text-center text-white">
                        等待中
                      </div>
                    ) : (
                      <></>
                    )}
                    {task.status === 'FAILED' && (
                      <div className="w-10 rounded bg-red-500 p-0.5 text-center text-white">失败</div>
                    )}
                  </div>

                  <div>
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <Button
                            type="button"
                            size="small"
                            variant="ghost"
                            onClick={e => {
                              e.stopPropagation()
                              removeTask(task.id)
                            }}
                            className="shrink-0"
                          >
                            <Trash className="text-muted-foreground h-4 w-4" />
                          </Button>
                        </TooltipTrigger>
                        <TooltipContent>
                          <p>删除</p>
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

export default NoteHistory
