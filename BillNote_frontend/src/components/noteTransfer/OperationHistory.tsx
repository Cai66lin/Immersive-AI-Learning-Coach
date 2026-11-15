import { Button } from '@/components/ui/button'
import type { TransferOperation } from '@/services/noteTransfer'
import { canCancel, formatBytes, operationPresentation, toneClasses } from './presentation'

interface Props {
  operations: TransferOperation[]
  busy: boolean
  cleanConfirmations: Record<string, boolean>
  targetId?: string
  highlightedId?: string
  onRecordRef?: (id: string, kind: 'card' | 'heading', node: HTMLElement | null) => void
  onInspect: (item: TransferOperation) => void
  onRefresh: () => void
  onCancel: (item: TransferOperation) => void
  onCleanConfirm: (id: string, value: boolean) => void
  onCleanup: (item: TransferOperation) => void
}

export default function OperationHistory(props: Props) {
  return (
    <section className="space-y-4" aria-labelledby="transfer-history-heading">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 id="transfer-history-heading" className="text-lg font-semibold">
            操作记录
          </h2>
          <p className="mt-1 text-sm text-neutral-500">
            查看导入导出进度、结果和文件。
          </p>
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={props.busy}
          onClick={props.onRefresh}
        >
          刷新记录
        </Button>
      </div>
      {!props.operations.length && (
        <div className="rounded-xl border bg-neutral-50 px-6 py-12 text-center text-sm text-neutral-500">
          暂无导入导出记录
        </div>
      )}
      {props.targetId && !props.operations.some(item => item.id === props.targetId) && (
        <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">对应操作记录暂不可见，请点击“刷新记录”核对。</p>
      )}
      {props.operations.map(item => {
        const status = operationPresentation(item)
        return (
          <article key={item.id} ref={node => props.onRecordRef?.(item.id, 'card', node)}
            data-operation-id={item.id} data-highlighted={props.highlightedId === item.id}
            className={`scroll-my-6 space-y-4 rounded-xl border bg-white p-5 ${props.highlightedId === item.id ? 'ring-2 ring-blue-300' : ''}`}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 ref={node => props.onRecordRef?.(item.id, 'heading', node)} tabIndex={-1}
                  data-operation-heading={item.id} className="font-semibold focus:outline-none">
                  {item.kind === 'import' ? '笔记导入' : '笔记导出'}
                </h3>
                <p
                  className={`mt-2 inline-block rounded-full border px-2.5 py-1 text-xs ${toneClasses[status.tone]}`}
                >
                  {status.title}
                </p>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={props.busy}
                onClick={() => props.onInspect(item)}
              >
                查看进度
              </Button>
            </div>
            <p className="text-sm leading-6 text-neutral-500">{status.description}</p>
            {item.progress.counts && (
              <p className="text-sm text-neutral-600">
                笔记 {item.progress.counts.notes ?? 0} 篇 · 版本{' '}
                {item.progress.counts.revisions ?? 0} 个 · 资源 {item.progress.resources_done ?? 0}{' '}
                / {item.progress.counts.resources ?? 0}
              </p>
            )}
            <details className="border-t pt-3 text-sm">
              <summary className="cursor-pointer text-neutral-600 select-none">
                详情与文件清理
              </summary>
              <dl className="my-4 space-y-2 break-all text-neutral-500">
                <div>
                  <dt>操作编号</dt>
                  <dd>{item.id}</dd>
                </div>
                <div>
                  <dt>原始阶段</dt>
                  <dd>{item.phase}</dd>
                </div>
                {item.error && (
                  <div>
                    <dt>系统原因</dt>
                    <dd>{item.error}</dd>
                  </div>
                )}
                {item.result?.bytes != null && (
                  <div>
                    <dt>文件大小</dt>
                    <dd>{formatBytes(item.result.bytes)}</dd>
                  </div>
                )}
              </dl>
              {canCancel(item) && (
                <Button
                  type="button"
                  variant="outline"
                  disabled={props.busy}
                  onClick={() => props.onCancel(item)}
                >
                  取消此操作
                </Button>
              )}
              {item.progress.artifact_cleaned && (
                <p className="text-neutral-500">操作文件已清理，可继续查看记录。</p>
              )}
              {['completed', 'cancelled'].includes(item.state) &&
                !item.progress.artifact_cleaned && (
                  <div className="space-y-3 rounded-lg border border-amber-200 bg-amber-50 p-4">
                    <h4 className="font-medium text-amber-950">清理本次操作文件</h4>
                    <p className="text-sm leading-6 text-amber-900">
                      删除本次资料包和临时文件，释放空间。
                    </p>
                    <label className="flex items-start gap-2 text-sm leading-6">
                      <input
                        type="checkbox"
                        className="mt-1 size-4 accent-red-600"
                        checked={!!props.cleanConfirmations[item.id]}
                        disabled={props.busy}
                        onChange={event => props.onCleanConfirm(item.id, event.target.checked)}
                      />
                      确认删除本次资料包和临时文件
                    </label>
                    <Button
                      type="button"
                      variant="destructive"
                      size="sm"
                      disabled={props.busy || !props.cleanConfirmations[item.id]}
                      onClick={() => props.onCleanup(item)}
                    >
                      清理本次操作文件
                    </Button>
                  </div>
                )}
            </details>
          </article>
        )
      })}
    </section>
  )
}
