import { Download } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { TransferOperation } from '@/services/noteTransfer'
import { formatBytes, operationPresentation, toneClasses } from './presentation'
import ExportSelection from './ExportSelection.tsx'
import type { ExportGroup, ExportNote } from './exportSelectionModel'

interface Props {
  whole: boolean
  profile: 'complete' | 'results'
  selected: string[]
  notes: ExportNote[]
  groups: ExportGroup[]
  busy: boolean
  ready: boolean
  operation: TransferOperation | null
  downloadUrl: string | null
  resultRef?: (node: HTMLElement | null) => void
  highlighted?: boolean
  downloadStarted?: boolean
  onDownload?: () => void
  onWhole: (value: boolean) => void
  onProfile: (value: 'complete' | 'results') => void
  onSelect: (value: string[]) => void
  onExport: () => void
  onRetry: () => void
  onRecords: () => void
}

export default function ExportFlow(props: Props) {
  const item = props.operation
  const status = item ? operationPresentation(item) : null
  return (
    <div className="min-w-0 max-w-full space-y-6">
      <section className="min-w-0 max-w-full space-y-6 rounded-xl border bg-white p-6">
        <div>
          <h2 className="text-lg font-semibold">导出笔记资料</h2>
          <p className="mt-1 text-sm text-neutral-500">
            选择笔记和导出内容，创建资料包后下载。
          </p>
        </div>
        <fieldset className="min-w-0 space-y-3">
          <legend className="mb-3 font-medium">1. 选择导出范围</legend>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="radio"
              name="export-scope"
              className="size-4 accent-blue-600"
              checked={props.whole}
              onChange={() => props.onWhole(true)}
            />
            全部笔记
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="radio"
              name="export-scope"
              className="size-4 accent-blue-600"
              checked={!props.whole}
              onChange={() => props.onWhole(false)}
            />
            选择笔记或分组
          </label>
          {!props.whole && (
            <ExportSelection notes={props.notes} groups={props.groups} selected={props.selected}
              busy={props.busy} onSelect={props.onSelect} />
          )}
        </fieldset>
        <fieldset className="space-y-3">
          <legend className="mb-3 font-medium">2. 选择导出内容</legend>
          <label
            className={`flex items-start gap-3 rounded-lg border p-4 ${props.profile === 'complete' ? 'border-blue-300 bg-blue-50/50' : ''}`}
          >
            <input
              type="radio"
              name="export-profile"
              className="mt-1 size-4 accent-blue-600"
              checked={props.profile === 'complete'}
              onChange={() => props.onProfile('complete')}
            />
            <span>
              <span className="block font-medium">完整备份</span>
              <span className="mt-1 block text-sm leading-6 text-neutral-500">
                包含全部版本、转写、配图、阅读与问答记录及可用断点；整库备份还包含回收站资料。
              </span>
            </span>
          </label>
          <label
            className={`flex items-start gap-3 rounded-lg border p-4 ${props.profile === 'results' ? 'border-blue-300 bg-blue-50/50' : ''}`}
          >
            <input
              type="radio"
              name="export-profile"
              className="mt-1 size-4 accent-blue-600"
              checked={props.profile === 'results'}
              onChange={() => props.onProfile('results')}
            />
            <span>
              <span className="block font-medium">精简成果</span>
              <span className="mt-1 block text-sm leading-6 text-neutral-500">
                当前笔记成果、转写和结果配图，适合只带走阅读资料。
              </span>
            </span>
          </label>
        </fieldset>
        <Button
          type="button"
          size="lg"
          disabled={props.busy || !props.ready || (!props.whole && !props.selected.length)}
          onClick={props.onExport}
        >
          <Download aria-hidden="true" />
          {props.busy ? '正在准备…' : '创建导出文件'}
        </Button>
      </section>
      {item && status && (
        <section ref={props.resultRef} data-export-result={item.id} data-highlighted={!!props.highlighted}
          className={`scroll-my-6 space-y-4 rounded-lg border p-5 ${toneClasses[status.tone]} ${props.highlighted ? 'ring-2 ring-blue-300' : ''}`}>
          <div role="status" aria-live="polite">
            <h3 className="font-semibold">{status.title}</h3>
            <p className="mt-1 text-sm leading-6">{status.description}</p>
          </div>
          {item.state === 'completed' && !item.progress.artifact_cleaned && props.downloadUrl && (
            <Button asChild>
              <a href={props.downloadUrl} download onClick={props.onDownload}>
                下载导出文件
              </a>
            </Button>
          )}
          {props.downloadStarted && !item.progress.artifact_cleaned && (
            <p role="status" aria-live="polite" className="text-sm">已发起下载，请在系统下载记录中查看保存结果。</p>
          )}
          {item.result?.bytes != null && (
            <p className="text-sm">文件大小：{formatBytes(item.result.bytes)}</p>
          )}
          {item.progress.artifact_cleaned && (
            <p className="text-sm">导出文件已清理，可查看操作记录。</p>
          )}
          {['failed', 'interrupted'].includes(item.state) && (
            <Button type="button" disabled={props.busy} onClick={props.onRetry}>
              继续准备此导出文件
            </Button>
          )}
          <Button type="button" variant="outline" disabled={props.busy} onClick={props.onRecords}>
            查看操作记录
          </Button>
        </section>
      )}
    </div>
  )
}
