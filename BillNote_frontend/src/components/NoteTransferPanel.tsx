import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { Upload, Download, History } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { noteTransfer, type TransferOperation } from '@/services/noteTransfer'
import { noteRepository, RepositoryRequestError, type SourceDeletion } from '@/services/noteRepository'
import { useNoteRepository } from '@/store/noteRepository'
import { useTaskStore } from '@/store/taskStore'
import { buildGroups } from '@/pages/HomePage/utils/taskGroups'
import { getSharedModels, type SharedModels } from '@/services/model'
import ImportFlow from './noteTransfer/ImportFlow.tsx'
import ExportFlow from './noteTransfer/ExportFlow.tsx'
import OperationHistory from './noteTransfer/OperationHistory.tsx'
import { isRunning, type TransferTab } from './noteTransfer/presentation'
import { exportNoteRows } from './noteTransfer/exportSelectionModel'

const tabs = [
  { id: 'import', label: '导入笔记', icon: Upload },
  { id: 'export', label: '导出笔记', icon: Download },
  { id: 'history', label: '操作记录', icon: History },
] as const

function revealTransfer(target: HTMLElement) {
  const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  target.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'center' })
}

export default function NoteTransferPanel() {
  const notes = useNoteRepository(state => state.notes)
  const history = useTaskStore(state => state)
  const groups = buildGroups(history)
  const phase = useNoteRepository(state => state.phase)
  const [tab, setTab] = useState<TransferTab>('import')
  const [operations, setOperations] = useState<TransferOperation[]>([])
  const [importId, setImportId] = useState<string | null>(null)
  const [exportId, setExportId] = useState<string | null>(null)
  const [uploads, setUploads] = useState<{ id: string; label: string; bytes: number }[]>([])
  const [models, setModels] = useState<SharedModels | null>(null)
  const [resumeModels, setResumeModels] = useState<Record<string, number>>({})
  const [resumeConfirmed, setResumeConfirmed] = useState<Record<string, boolean>>({})
  const [selected, setSelected] = useState<string[]>([])
  const [whole, setWhole] = useState(true)
  const [profile, setProfile] = useState<'complete' | 'results'>('complete')
  const [file, setFile] = useState<File | null>(null)
  const [notice, setNotice] = useState('')
  const [diagnostic, setDiagnostic] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirmations, setConfirmations] = useState<Record<string, boolean>>({})
  const [confirmationBindings, setConfirmationBindings] = useState<Record<string, string>>({})
  const [markers, setMarkers] = useState<SourceDeletion[] | null>(null)
  const [markerConfirmations, setMarkerConfirmations] = useState<Record<string, boolean>>({})
  const markerIntents = useRef<Record<string, string>>({})
  const [cleanConfirmations, setCleanConfirmations] = useState<Record<string, boolean>>({})
  const [decisions, setDecisions] = useState<Record<string, Record<string, string>>>({})
  const [uncertain, setUncertain] = useState<Record<string, boolean>>({})
  const acting = useRef(false)
  const alive = useRef(true)
  const inspection = useRef(0)
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([])
  const panelRef = useRef<HTMLDivElement | null>(null)
  const resultRef = useRef<HTMLElement | null>(null)
  const recordRefs = useRef<Record<string, { card?: HTMLElement; heading?: HTMLElement }>>({})
  const revealSequence = useRef(0)
  const completedReveal = useRef<string | null>(null)
  const handledHistory = useRef(0)
  const [pendingReveal, setPendingReveal] = useState<string | null>(null)
  const [historyTarget, setHistoryTarget] = useState<{ id: string; sequence: number } | null>(null)
  const [highlight, setHighlight] = useState<{ kind: 'export' | 'history'; id: string; sequence: number } | null>(null)
  const downloadSequence = useRef(0)
  const [downloadAttempt, setDownloadAttempt] = useState<{ id: string; sequence: number } | null>(null)
  const [dismissedExports, setDismissedExports] = useState<Record<string, boolean>>({})
  const activeImport =
    importId === null
      ? (operations.find(item => item.kind === 'import') ?? null)
      : (operations.find(item => item.id === importId) ?? null)
  const selectedExport =
    exportId === null
      ? (operations.find(item => item.kind === 'export' && item.state !== 'completed') ?? null)
      : (operations.find(item => item.id === exportId) ?? null)
  const activeExport = selectedExport && !dismissedExports[selectedExport.id] ? selectedExport : null
  const resumableImports = Object.values(notes).filter(
    note =>
      note.run?.source_state &&
      !note.queue &&
      note.run.state !== 'cancelled' &&
      (note.run.state !== 'succeeded' || note.metadata.completion?.status === 'partial')
  )

  const inspect = async () => {
    const sequence = ++inspection.current
    try {
      const result = await noteTransfer.list()
      const pending = await noteRepository.uploads()
      if (!alive.current || sequence !== inspection.current) return
      setOperations(result.operations)
      setUploads(pending.uploads)
      setUncertain(previous =>
        Object.fromEntries(
          Object.entries(previous).filter(([id]) => {
            const item = result.operations.find(row => row.id === id)
            return (
              !item || !['completed', 'cancelled', 'failed', 'interrupted'].includes(item.state)
            )
          })
        )
      )
    } catch {
      if (alive.current && sequence === inspection.current)
        setNotice('操作记录读取失败，请刷新状态查看进度。')
    }
  }
  const act = async (callback: () => Promise<unknown>, id?: string) => {
    if (acting.current) return
    if (id && uncertain[id]) {
      setNotice('操作结果待确认，请先刷新状态。')
      return
    }
    acting.current = true
    setBusy(true)
    setNotice('')
    setDiagnostic('')
    try {
      await callback()
      await inspect()
    } catch (error) {
      if (alive.current) {
        const unknown = error instanceof RepositoryRequestError && error.uncertain
        setNotice(
          unknown
            ? '连接已中断，操作结果待确认，请刷新状态。'
            : '操作未完成，请查看详情。'
        )
        if (error instanceof RepositoryRequestError) setDiagnostic(error.category)
        if (unknown && id) setUncertain(previous => ({ ...previous, [id]: true }))
      }
      await inspect()
    } finally {
      acting.current = false
      if (alive.current) setBusy(false)
    }
  }
  useEffect(() => {
    alive.current = true
    void inspect()
    return () => {
      alive.current = false
    }
    // 只有进入页面时只读恢复操作，不因界面状态变化重发请求。
  }, [])
  const hasRunning = operations.some(isRunning) || Object.values(uncertain).some(Boolean)
  useEffect(() => {
    if (!hasRunning) return
    const timer = window.setInterval(() => {
      void inspect()
    }, 2000)
    return () => window.clearInterval(timer)
  }, [hasRunning])
  useEffect(() => {
    if (tab === 'import' && activeImport) panelRef.current?.focus({ preventScroll: true })
    // 分区键盘导航保留标签焦点；只有导入结果变更时定位内容。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeImport?.id, activeImport?.state, activeImport?.phase])
  useEffect(() => {
    if (tab !== 'export') setPendingReveal(null)
    if (tab !== 'history') setHistoryTarget(null)
    setHighlight(null)
  }, [tab])
  useEffect(() => {
    if (!alive.current || tab !== 'export' || !pendingReveal || activeExport?.id !== pendingReveal ||
      activeExport.state !== 'completed' || completedReveal.current === pendingReveal || !resultRef.current) return
    // 只响应本页明确发起的本次完成；自动定位不改变键盘焦点。
    completedReveal.current = pendingReveal
    revealTransfer(resultRef.current)
    setHighlight({ kind: 'export', id: pendingReveal, sequence: ++revealSequence.current })
    setPendingReveal(null)
  }, [tab, pendingReveal, activeExport?.id, activeExport?.state])
  useEffect(() => {
    if (!alive.current || tab !== 'history' || !historyTarget || handledHistory.current === historyTarget.sequence ||
      !operations.some(item => item.id === historyTarget.id)) return
    const target = recordRefs.current[historyTarget.id]
    if (!target?.card || !target.heading) return
    handledHistory.current = historyTarget.sequence
    revealTransfer(target.card)
    target.heading.focus({ preventScroll: true })
    setHighlight({ kind: 'history', id: historyTarget.id, sequence: historyTarget.sequence })
  }, [tab, historyTarget, operations])
  useEffect(() => {
    if (!highlight) return
    const timer = window.setTimeout(() => setHighlight(null), 2000)
    return () => window.clearTimeout(timer)
  }, [highlight])
  useEffect(() => {
    if (!downloadAttempt) return
    const timer = window.setTimeout(() => {
      if (!alive.current || downloadSequence.current !== downloadAttempt.sequence) return
      // 仅收起本次操作的界面结果；不推断文件已保存，也不取消或清理操作。
      ++downloadSequence.current
      setDismissedExports(previous => ({ ...previous, [downloadAttempt.id]: true }))
      setDownloadAttempt(null)
    }, 30000)
    return () => window.clearTimeout(timer)
  }, [downloadAttempt])

  const tabKey = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let next = index
    if (event.key === 'ArrowRight') next = (index + 1) % tabs.length
    else if (event.key === 'ArrowLeft') next = (index + tabs.length - 1) % tabs.length
    else if (event.key === 'Home') next = 0
    else if (event.key === 'End') next = tabs.length - 1
    else return
    event.preventDefault()
    setTab(tabs[next].id)
    tabRefs.current[next]?.focus()
  }
  const inspectFile = () => {
    if (!file || phase !== 'ready') return
    const id = crypto.randomUUID()
    return act(async () => {
      setImportId(id)
      setNotice('正在检查资料包。检查完成后还需要你明确确认导入。')
      await noteTransfer.createImport(id)
      const uploaded = await noteTransfer.upload(id, file)
      if (uploaded.state === 'ready' && uploaded.phase === 'uploaded')
        await noteTransfer.validate(id)
      setNotice('')
    }, id)
  }
  const createExport = () => {
    if (phase !== 'ready' || (!whole && selected.length === 0)) return
    const id = crypto.randomUUID()
    return act(async () => {
      setExportId(id)
      setPendingReveal(id)
      setNotice('正在准备导出文件，完成后即可下载。')
      await noteTransfer.export(id, profile, whole ? undefined : selected)
      setNotice('')
    }, id)
  }
  const showOperation = (item: TransferOperation) => {
    setTab(item.kind)
    if (item.kind === 'import') setImportId(item.id)
    else {
      setExportId(item.id)
      ++downloadSequence.current
      setDownloadAttempt(null)
      setDismissedExports(previous => {
        const next = { ...previous }
        delete next[item.id]
        return next
      })
    }
    setNotice('')
  }

  return (
    <section
      aria-labelledby="note-transfer-heading"
      className="h-full min-h-0 overflow-y-auto bg-white"
    >
      <div className="mx-auto w-full max-w-5xl space-y-6 p-6 lg:p-8">
        <header className="space-y-2">
          <p className="text-sm text-neutral-500">设置 / 笔记导入导出</p>
          <h1 id="note-transfer-heading" className="text-2xl font-semibold text-neutral-900">
            笔记导入导出
          </h1>
          <p className="text-sm leading-6 text-neutral-500">
            导入笔记资料包，或备份已有笔记。
          </p>
        </header>
        <div
          role="tablist"
          aria-label="笔记资料操作"
          className="flex gap-2 border-b border-neutral-200"
        >
          {tabs.map((item, index) => (
            <button
              key={item.id}
              ref={node => {
                tabRefs.current[index] = node
              }}
              type="button"
              role="tab"
              id={`transfer-tab-${item.id}`}
              aria-selected={tab === item.id}
              aria-controls={`transfer-panel-${item.id}`}
              tabIndex={tab === item.id ? 0 : -1}
              onClick={() => setTab(item.id)}
              onKeyDown={event => tabKey(event, index)}
              className={`flex items-center gap-2 border-b-2 px-4 py-3 text-sm font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-blue-500 ${tab === item.id ? 'border-blue-600 text-blue-600' : 'border-transparent text-neutral-500 hover:text-neutral-900'}`}
            >
              <item.icon className="h-4 w-4" aria-hidden="true" />
              {item.label}
            </button>
          ))}
        </div>
        {phase !== 'ready' && (
          <p role="status" className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm">
            笔记库尚未就绪，请先检查服务状态。
          </p>
        )}
        {notice && (
          <p
            role="status"
            aria-live="polite"
            className="rounded-lg bg-neutral-50 px-4 py-3 text-sm leading-6 text-neutral-600"
          >
            {notice}
          </p>
        )}
        {diagnostic && (
          <details className="rounded-lg border px-4 py-3 text-sm text-neutral-500">
            <summary className="cursor-pointer">本次请求诊断</summary>
            <p className="mt-3 break-all">系统原因：{diagnostic}</p>
          </details>
        )}
        <div
          role="tabpanel"
          id={`transfer-panel-${tab}`}
          aria-labelledby={`transfer-tab-${tab}`}
          ref={panelRef}
          tabIndex={-1}
          className="min-w-0 outline-none"
        >
          {tab === 'import' && (
            <ImportFlow
              file={file}
              operation={activeImport}
              busy={busy}
              ready={phase === 'ready'}
              confirmed={!!activeImport && !!confirmations[activeImport.id] &&
                confirmationBindings[activeImport.id] === (activeImport.progress.confirmation_token ?? activeImport.id)}
              uncertain={!!uncertain[activeImport?.id ?? '']}
              decisions={decisions[activeImport?.id ?? ''] ?? {}}
              onFile={value => {
                setFile(value)
                setNotice('')
              }}
              onInspect={() => inspectFile()}
              onConfirm={value => {
                if (activeImport) {
                  setConfirmations(previous => ({ ...previous, [activeImport.id]: value }))
                  setConfirmationBindings(previous => ({ ...previous, [activeImport.id]: activeImport.progress.confirmation_token ?? activeImport.id }))
                }
              }}
              onDecision={(key, value) => {
                if (activeImport) {
                  setDecisions(previous => ({
                    ...previous,
                    [activeImport.id]: { ...previous[activeImport.id], [key]: value },
                  }))
                  setConfirmations(previous => ({ ...previous, [activeImport.id]: false }))
                }
              }}
              onPublish={() => {
                if (
                  activeImport &&
                  confirmations[activeImport.id] &&
                  confirmationBindings[activeImport.id] === (activeImport.progress.confirmation_token ?? activeImport.id) &&
                  !activeImport.progress.conflicts?.some(row => row.blocking)
                )
                  return act(async () => {
                    setNotice('正在提交导入确认…')
                    const accepted = await noteTransfer.publish(activeImport.id, decisions[activeImport.id] ?? {}, activeImport.progress.confirmation_token)
                    setOperations(previous => previous.map(item => item.id === activeImport.id ? accepted : item))
                    setConfirmations(previous => ({ ...previous, [activeImport.id]: false }))
                    setNotice(accepted.state === 'completed' ? '导入已完成。' : '导入确认已受理，正在核对保存结果。')
                  }, activeImport.id)
              }}
              onValidate={() =>
                activeImport &&
                act(async () => {
                  setConfirmations(previous => ({ ...previous, [activeImport.id]: false }))
                  await noteTransfer.validate(activeImport.id)
                }, activeImport.id)
              }
              onUpload={() =>
                activeImport &&
                file &&
                act(async () => {
                  setConfirmations(previous => ({ ...previous, [activeImport.id]: false }))
                  await noteTransfer.upload(activeImport.id, file)
                }, activeImport.id)
              }
              onCancel={() =>
                activeImport &&
                act(async () => {
                  await noteTransfer.cancel(activeImport.id)
                  setNotice('')
                }, activeImport.id)
              }
              onNew={() => {
                setImportId('')
                setFile(null)
                setNotice('')
                setDiagnostic('')
              }}
              onRefresh={() => void inspect()}
              onView={() => {
                void useNoteRepository.getState().refresh()
              }}
            />
          )}
          {tab === 'export' && (
            <ExportFlow
              whole={whole}
              profile={profile}
              selected={selected}
              notes={exportNoteRows(notes, history.tasks, groups)}
              groups={groups.map(group => ({
                id: group.id,
                name: group.name,
                ids: group.members.map(row => row.task.id).filter(id => !!notes[id]),
              }))}
              busy={busy}
              ready={phase === 'ready'}
              operation={activeExport}
              downloadUrl={activeExport ? noteTransfer.downloadUrl(activeExport.id) : null}
              resultRef={node => { resultRef.current = node }}
              highlighted={highlight?.kind === 'export' && highlight.id === activeExport?.id}
              downloadStarted={!!downloadAttempt && downloadAttempt.id === activeExport?.id}
              onDownload={() => {
                if (activeExport?.state === 'completed')
                  setDownloadAttempt({ id: activeExport.id, sequence: ++downloadSequence.current })
              }}
              onWhole={setWhole}
              onProfile={setProfile}
              onSelect={setSelected}
              onExport={() => createExport()}
              onRetry={() =>
                activeExport &&
                act(async () => {
                  setPendingReveal(activeExport.id)
                  await noteTransfer.export(
                    activeExport.id,
                    activeExport.request.profile ?? 'complete',
                    activeExport.request.note_ids ?? undefined
                  )
                }, activeExport.id)
              }
              onRecords={() => {
                if (!activeExport) return
                setHistoryTarget({ id: activeExport.id, sequence: ++revealSequence.current })
                setTab('history')
              }}
            />
          )}
          {tab === 'history' && (
            <div className="space-y-6">
              <OperationHistory
                operations={operations}
                busy={busy}
                cleanConfirmations={cleanConfirmations}
                targetId={historyTarget?.id}
                highlightedId={highlight?.kind === 'history' ? highlight.id : undefined}
                onRecordRef={(id, kind, node) => {
                  recordRefs.current[id] = { ...recordRefs.current[id], [kind]: node ?? undefined }
                }}
                onInspect={showOperation}
                onRefresh={() => void inspect()}
                onCancel={item => {
                  void act(async () => {
                    await noteTransfer.cancel(item.id)
                  }, item.id)
                }}
                onCleanConfirm={(id, value) =>
                  setCleanConfirmations(previous => ({ ...previous, [id]: value }))
                }
                onCleanup={item => {
                  if (cleanConfirmations[item.id])
                    return act(async () => {
                      await noteTransfer.cleanup(item.id)
                      setCleanConfirmations(previous => ({ ...previous, [item.id]: false }))
                    }, item.id)
                }}
              />
              <details className="rounded-xl border p-5">
                <summary className="cursor-pointer font-medium">防重导标记</summary>
                <p className="my-3 text-sm text-neutral-500">清理标记后，可再次导入该来源的笔记。</p>
                <Button type="button" variant="outline" disabled={busy} onClick={() => act(async () => {
                  setMarkers((await noteRepository.sourceDeletions()).markers)
                  setMarkerConfirmations({})
                })}>读取标记清单</Button>
                {markers?.length === 0 && <p className="mt-3 text-sm">暂无防重导标记。</p>}
                {markers?.map(marker => {
                  const key = JSON.stringify([marker.source_id, marker.task_id, marker.sequence])
                  return <div key={key} className="mt-4 space-y-3 border-t pt-3 text-sm">
                    <p className="break-all">来源：{marker.source_id} · 原任务：{marker.task_id}</p>
                    <label className="flex items-start gap-2"><input type="checkbox" checked={!!markerConfirmations[key]}
                      onChange={event => setMarkerConfirmations(previous => ({ ...previous, [key]: event.target.checked }))} />
                      允许再次导入此来源</label>
                    <Button type="button" variant="outline" disabled={busy || !markerConfirmations[key]}
                      onClick={() => markerConfirmations[key] && act(async () => {
                        const id = markerIntents.current[key] ??= crypto.randomUUID()
                        await noteRepository.clearSourceDeletion(marker, id)
                        setMarkerConfirmations(previous => ({ ...previous, [key]: false }))
                        setMarkers((await noteRepository.sourceDeletions()).markers)
                      })}>清理此标记</Button>
                  </div>
                })}
              </details>
              {resumableImports.length > 0 && (
                <details className="rounded-xl border p-5">
                  <summary className="cursor-pointer font-medium">迁入任务的后续生成设置</summary>
                  <div className="mt-4 space-y-4">
                    <p className="text-sm leading-6 text-neutral-500">
                      选择对应模型并登记，随后可在生成历史继续任务。
                    </p>
                    <Button
                      type="button"
                      variant="outline"
                      disabled={busy}
                      onClick={() => void act(async () => setModels(await getSharedModels()))}
                    >
                      读取本机已配置模型
                    </Button>
                    {resumableImports.map(note => (
                      <div key={note.id} className="space-y-3 rounded-lg border p-4">
                        <p className="font-medium">
                          {typeof note.metadata.audio_meta?.title === 'string'
                            ? note.metadata.audio_meta.title
                            : '未命名笔记'}
                        </p>
                        {note.run!.state === 'succeeded' ? (
                          <p className="text-sm">继续补齐已有成果的配图。</p>
                        ) : (
                          <select
                            className="w-full rounded-md border p-2 text-sm"
                            value={resumeModels[note.id] ?? ''}
                            onChange={event =>
                              setResumeModels(value => ({
                                ...value,
                                [note.id]: Number(event.target.value),
                              }))
                            }
                          >
                            <option value="">选择原模型对应的本机已保存配置</option>
                            {models?.models.map(model => (
                              <option key={model.id} value={model.id}>
                                {models.providers.find(
                                  provider => provider.id === model.provider_id
                                )?.name || model.provider_id}{' '}
                                · {model.model_name}
                              </option>
                            ))}
                          </select>
                        )}
                        <label className="flex items-start gap-2 text-sm">
                          <input
                            type="checkbox"
                            className="size-4 accent-blue-600"
                            checked={!!resumeConfirmed[note.id]}
                            onChange={event =>
                              setResumeConfirmed(value => ({
                                ...value,
                                [note.id]: event.target.checked,
                              }))
                            }
                          />
                          确认模型对应关系
                        </label>
                        <Button
                          type="button"
                          variant="outline"
                          disabled={
                            busy ||
                            !resumeConfirmed[note.id] ||
                            (note.run!.state !== 'succeeded' && !resumeModels[note.id])
                          }
                          onClick={() =>
                            act(async () => {
                              const model = models?.models.find(
                                value => value.id === resumeModels[note.id]
                              )
                              const repair = note.run!.state === 'succeeded'
                              if (!repair && !model) return
                              const modelId = repair ? null : model!.id,
                                revision = repair ? null : model!.revision
                              const input = new TextEncoder().encode(
                                JSON.stringify([note.run!.id, modelId, revision])
                              )
                              const hash = await crypto.subtle.digest('SHA-256', input)
                              const operationId =
                                'resume:' +
                                Array.from(new Uint8Array(hash), value =>
                                  value.toString(16).padStart(2, '0')
                                ).join('')
                              await noteRepository.resumePlan(note.id, {
                                run_id: note.run!.id,
                                model_id: modelId,
                                model_revision: revision,
                                operation_id: operationId,
                                confirmed: true,
                              })
                              await useNoteRepository.getState().refresh()
                              setNotice(
                                '续作设置已保存，可到生成历史继续；模型调用可能计费。'
                              )
                            })
                          }
                        >
                          保存续作设置
                        </Button>
                      </div>
                    ))}
                  </div>
                </details>
              )}
              {uploads.length > 0 && (
                <details className="rounded-xl border p-5">
                  <summary className="cursor-pointer font-medium">未提交的本地上传</summary>
                  <div className="mt-4 space-y-3">
                    <p className="text-sm leading-6 text-neutral-500">
                      清理尚未用于生成的上传副本，释放空间。
                    </p>
                    {uploads.map(item => (
                      <div
                        key={item.id}
                        className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3"
                      >
                        <span className="text-sm break-all">
                          {item.label} · {(item.bytes / 1024 / 1024).toFixed(1)} MB
                        </span>
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          disabled={busy}
                          onClick={() => void act(() => noteRepository.discardUpload(item.id))}
                        >
                          丢弃未提交上传
                        </Button>
                      </div>
                    ))}
                  </div>
                </details>
              )}
            </div>
          )}
        </div>
      </div>
    </section>
  )
}
