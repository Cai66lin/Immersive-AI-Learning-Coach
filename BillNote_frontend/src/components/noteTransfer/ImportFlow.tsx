import { Link } from 'react-router-dom'
import { FileArchive, CheckCircle2, Upload } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { TransferOperation } from '@/services/noteTransfer'
import {
  canCancel,
  familyText,
  formatBytes,
  importStep,
  operationPresentation,
  toneClasses,
} from './presentation'

interface Props {
  file: File | null
  operation: TransferOperation | null
  busy: boolean
  ready: boolean
  confirmed: boolean
  uncertain: boolean
  decisions: Record<string, string>
  onFile: (file: File | null) => void
  onInspect: () => void
  onConfirm: (value: boolean) => void
  onDecision: (key: string, value: string) => void
  onPublish: () => void
  onValidate: () => void
  onUpload: () => void
  onCancel: () => void
  onNew: () => void
  onRefresh: () => void
  onView: () => void
}

export default function ImportFlow(props: Props) {
  const { operation: item, busy, uncertain } = props
  const step = importStep(item)
  const status = item ? operationPresentation(item) : null
  const review = item?.state === 'ready' && item.phase === 'awaiting_confirmation'
  const blocked = item?.progress.conflicts?.some(row => row.blocking)
  const failed = item && ['failed', 'interrupted'].includes(item.state)
  const counts = item?.progress.counts
  return (
    <div className="space-y-6">
      <ol aria-label="导入步骤" className="grid grid-cols-3 rounded-lg border bg-neutral-50 p-4">
        {['选择文件', '核对内容', '确认导入'].map((title, index) => (
          <li
            key={title}
            aria-current={index === step ? 'step' : undefined}
            className="flex items-center gap-2 text-sm"
          >
            <span
              className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full font-semibold ${index === step ? 'bg-blue-600 text-white' : 'bg-white text-neutral-500 ring-1 ring-neutral-200'}`}
            >
              {index + 1}
            </span>
            <span
              className={index === step ? 'font-semibold text-neutral-900' : 'text-neutral-500'}
            >
              {title}
            </span>
          </li>
        ))}
      </ol>
      {!item && (
        <section
          className="space-y-5 rounded-xl border bg-white p-6"
          aria-labelledby="import-file-heading"
        >
          <div>
            <h2 id="import-file-heading" className="text-lg font-semibold">
              选择要导入的资料包
            </h2>
            <p className="mt-1 text-sm text-neutral-500">
              支持本应用导出的 ZIP 资料包。先检查内容，再由你确认导入。
            </p>
          </div>
          <div className="rounded-lg border-2 border-dashed border-blue-200 bg-blue-50/40 p-6">
            <FileArchive className="mb-3 h-8 w-8 text-blue-600" aria-hidden="true" />
            <label htmlFor="note-import-file" className="mb-3 block font-medium">
              选择笔记资料包
            </label>
            <input
              id="note-import-file"
              type="file"
              accept=".zip,application/zip"
              disabled={busy}
              onChange={event => props.onFile(event.target.files?.[0] ?? null)}
              className="block w-full text-sm text-neutral-600 file:mr-4 file:rounded-md file:border-0 file:bg-blue-600 file:px-4 file:py-2 file:font-medium file:text-white hover:file:bg-blue-700 focus-visible:outline-2 focus-visible:outline-blue-500"
            />
            {props.file && (
              <p className="mt-3 text-sm break-all text-neutral-700">
                已选择：{props.file.name} · {formatBytes(props.file.size)}
              </p>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button
              type="button"
              size="lg"
              disabled={busy || !props.file || !props.ready}
              onClick={props.onInspect}
            >
              <Upload aria-hidden="true" />
              {busy ? '正在检查…' : '检查资料包'}
            </Button>
            
          </div>
        </section>
      )}
      {item && status && (
        <>
          <section
            role="status"
            aria-live="polite"
            className={`space-y-2 rounded-lg border p-5 ${toneClasses[status.tone]}`}
          >
            <h2 className="text-lg font-semibold">{status.title}</h2>
            <p className="text-sm leading-6">{status.description}</p>
          </section>
          {counts && (
            <section className="rounded-xl border bg-white p-6" aria-label="资料包内容">
              <h3 className="mb-4 font-semibold">本次资料包内容</h3>
              <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
                {[
                  ['笔记', counts.notes],
                  ['分组', counts.groups],
                  ['版本', counts.revisions],
                  ['配图等资源', counts.resources],
                ]
                  .filter(([, value]) => value != null)
                  .map(([label, value]) => (
                    <div key={label}>
                      <dt className="text-sm text-neutral-500">{label}</dt>
                      <dd className="mt-1 text-2xl font-semibold tabular-nums">{value}</dd>
                    </div>
                  ))}
              </dl>
              {item.progress.resources_done != null && (
                <p className="mt-4 text-sm text-neutral-500">
                  已处理资源：{item.progress.resources_done} / {counts.resources ?? '待核对'}
                </p>
              )}
            </section>
          )}
          {review && (
            <section
              className="space-y-5 rounded-xl border bg-white p-6"
              aria-labelledby="import-review-heading"
            >
              <h3 id="import-review-heading" className="font-semibold">
                核对导入内容
              </h3>
              {item.progress.source_summary && (
                <dl className="grid grid-cols-2 gap-3 text-sm" aria-label="来源核对结果">
                  {Object.entries({ new: '新增笔记', existing: '已有来源', deleted_blocked: '清空标记拦截',
                    not_in_package: '本地其他同源笔记', source_missing: '已核实源缺图',
                    resume_unverified: '仅供阅读的历史记录' }).map(([key, label]) => (
                    <div key={key}><dt>{label}</dt><dd>{item.progress.source_summary?.[key] ?? 0}</dd></div>
                  ))}
                </dl>
              )}
              {!item.progress.conflicts?.length && (
                <p className="flex items-center gap-2 text-sm text-emerald-700">
                  <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                  检查未发现阻止导入的冲突。
                </p>
              )}
              {(item.progress.conflicts ?? []).map((conflict, index) => (
                <label
                  key={conflict.key}
                  className={`block space-y-2 rounded-lg border p-4 ${conflict.blocking ? 'border-red-200 bg-red-50' : 'bg-neutral-50'}`}
                >
                  <span className="block text-sm font-medium">
                    差异 {index + 1}：{familyText[conflict.family] ?? '附属资料'}
                    {conflict.blocking ? '（身份冲突，不能导入）' : ''}
                    {conflict.reason === 'source_deleted' ? '（本地已清空，已有防重导标记）' : ''}
                  </span>
                  <select
                    className="w-full rounded-md border bg-white px-3 py-2 text-sm"
                    aria-label={`差异${index + 1}的处理方式`}
                    disabled={conflict.blocking || busy || uncertain}
                    value={props.decisions[conflict.key] ?? 'local'}
                    onChange={event => props.onDecision(conflict.key, event.target.value)}
                  >
                    {conflict.choices.map(choice => (
                      <option key={choice} value={choice}>
                        {choice === 'local' ? '保留本地资料，记录差异' : '采用包内资料'}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
              <p className="text-sm leading-6 text-neutral-500">
                导入版本可在笔记中切换查看，生成任务以暂停状态保存。
              </p>
              <label className="flex items-start gap-2 rounded-lg bg-neutral-50 p-4 text-sm leading-6">
                <input
                  type="checkbox"
                  className="mt-1 size-4 accent-blue-600"
                  disabled={busy || uncertain || blocked}
                  checked={props.confirmed}
                  onChange={event => props.onConfirm(event.target.checked)}
                />
                已核对内容与差异，确认导入。
              </label>
              <div className="flex flex-wrap gap-3">
                <Button
                  type="button"
                  size="lg"
                  disabled={busy || uncertain || !props.confirmed || blocked}
                  onClick={props.onPublish}
                >
                  {busy ? '正在提交…' : '确认导入'}
                </Button>
                {canCancel(item) && (
                  <Button
                    type="button"
                    variant="outline"
                    disabled={busy || uncertain}
                    onClick={props.onCancel}
                  >
                    取消导入
                  </Button>
                )}
              </div>
            </section>
          )}
          {!review && (
            <div className="flex flex-wrap items-center gap-3">
              {item.state === 'completed' && (
                <Button asChild size="lg">
                  <Link to="/" onClick={props.onView}>
                    查看导入笔记
                  </Link>
                </Button>
              )}
              {item.state === 'ready' && item.phase === 'uploaded' && (
                <Button type="button" disabled={busy || uncertain} onClick={props.onValidate}>
                  检查已接收资料
                </Button>
              )}
              {failed && item.progress.archive_sha256 && (
                <Button type="button" disabled={busy || uncertain} onClick={props.onValidate}>
                  重新检查此资料包
                </Button>
              )}
              {failed && !item.progress.archive_sha256 && (
                <>
                  <label htmlFor="note-import-retry-file" className="text-sm">
                    选择要重新上传的文件
                  </label>
                  <input
                    id="note-import-retry-file"
                    type="file"
                    accept=".zip,application/zip"
                    disabled={busy}
                    onChange={event => props.onFile(event.target.files?.[0] ?? null)}
                  />
                  <Button
                    type="button"
                    disabled={busy || uncertain || !props.file}
                    onClick={props.onUpload}
                  >
                    重新上传所选文件
                  </Button>
                </>
              )}
              {['completed', 'cancelled', 'failed', 'interrupted'].includes(item.state) && (
                <Button type="button" variant="outline" disabled={busy} onClick={props.onNew}>
                  {item.state === 'completed' ? '导入其他资料包' : '选择其他资料包'}
                </Button>
              )}
              {canCancel(item) && (
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy || uncertain}
                  onClick={props.onCancel}
                >
                  取消导入
                </Button>
              )}
              <Button type="button" variant="ghost" disabled={busy} onClick={props.onRefresh}>
                刷新操作状态
              </Button>
            </div>
          )}
          {uncertain && (
            <p
              role="status"
              className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm leading-6"
            >
              导入结果待确认，请先刷新状态。
            </p>
          )}
          <details className="rounded-lg border px-4 py-3 text-sm text-neutral-500">
            <summary className="cursor-pointer select-none">诊断详情</summary>
            <dl className="mt-3 space-y-2 break-all">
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
            </dl>
          </details>
        </>
      )}
    </div>
  )
}
