/* NoteForm.tsx ---------------------------------------------------- */
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from '@/components/ui/form.tsx'
import { useEffect, useRef, useState } from 'react'
import { useForm, useWatch } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { z } from 'zod'

import { Info, Loader2, Plus } from 'lucide-react'
import { Alert, AlertDescription } from '@/components/ui/alert.tsx'
import { generateNote, type UncertainRestartConfirmation } from '@/services/note.ts'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@/components/ui/dialog'
import { isNoteRepository } from '@/store/noteRepository'
import { uploadFile } from '@/services/upload.ts'
import { useTaskStore } from '@/store/taskStore'
import { usePersistenceStatus } from '@/hooks/usePersistenceStatus'
import { persistenceBlocked } from '@/store/persistenceStatus'
import { useModelStore } from '@/store/modelStore'
import { modelIdentity, resolveModel } from '@/utils/modelIdentity'
import { isDesktopWorkspace } from '@/utils/apiBase'
import { selectSharedModel } from '@/services/model'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip.tsx'
import { Checkbox } from '@/components/ui/checkbox.tsx'
import { ScrollArea } from '@/components/ui/scroll-area.tsx'
import { Button } from '@/components/ui/button.tsx'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select.tsx'
import { Input } from '@/components/ui/input.tsx'
import { Textarea } from '@/components/ui/textarea.tsx'
import { noteStyles, noteFormats, videoPlatforms } from '@/constant/note.ts'
import { fetchModels } from '@/services/model.ts'
import { useNavigate } from 'react-router-dom'
import toast from 'react-hot-toast'
import TaskQueueControls from './TaskQueueControls'
import { canRestartUncertain, hasActiveGeneration } from '../utils/taskControl'

/* -------------------- 校验 Schema -------------------- */
/** 用户粘贴的链接常缺协议头（如 bilibili.com/...），无任何 scheme 时自动补 https:// */
const withScheme = (url: string) => (/^[a-z][a-z0-9+.-]*:\/\//i.test(url) ? url : `https://${url}`)

/**
 * 把 B 站链接改成指定分P：去掉 `/pN` 尾缀形式，再用 URLSearchParams 设置 `p=i`，
 * 其余 query（如 vd_source 等）保留。返回带 `?p=i` 的链接。
 */
const withPageParam = (url: string, page: number): string => {
  const withS = withScheme(url)
  const noTailP = withS.replace(/\/p\d+(?=[/?#]|$)/, '')
  try {
    const u = new URL(noTailP)
    u.searchParams.set('p', String(page))
    return u.toString()
  } catch {
    return noTailP
  }
}

const formSchema = z
  .object({
    video_url: z.string().optional(),
    platform: z.string().nonempty('请选择平台'),
    quality: z.enum(['fast', 'medium', 'slow']),
    screenshot: z.boolean().optional(),
    link: z.boolean().optional(),
    model_name: z.string().nonempty('请选择模型'),
    format: z.array(z.string()).default([]),
    style: z.string().nonempty('请选择笔记生成风格'),
    extras: z.string().optional(),
    video_understanding: z.boolean().optional(),
    video_interval: z.coerce.number().min(1).max(30).default(6).optional(),
    grid_size: z
      .tuple([z.coerce.number().min(1).max(10), z.coerce.number().min(1).max(10)])
      .default([2, 2])
      .optional(),
  })
  .superRefine(({ video_url, platform }, ctx) => {
    if (platform === 'local') {
      if (!video_url) {
        ctx.addIssue({ code: 'custom', message: '本地视频路径不能为空', path: ['video_url'] })
      }
    }
    else {
      if (!video_url) {
        ctx.addIssue({ code: 'custom', message: '视频链接不能为空', path: ['video_url'] })
      }
      else {
        try {
          const url = new URL(withScheme(video_url))
          if (!['http:', 'https:'].includes(url.protocol))
            throw new Error()
        }
        catch {
          ctx.addIssue({ code: 'custom', message: '请输入正确的视频链接', path: ['video_url'] })
        }
      }
    }
  })

export type NoteFormValues = z.infer<typeof formSchema>

/* -------------------- 可复用子组件 -------------------- */
const SectionHeader = ({ title, tip }: { title: string; tip?: string }) => (
  <div className="my-3 flex items-center justify-between">
    <h2 className="block">{title}</h2>
    {tip && (
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger asChild>
            <Info className="hover:text-primary h-4 w-4 cursor-pointer text-neutral-400" />
          </TooltipTrigger>
          <TooltipContent className="text-xs">{tip}</TooltipContent>
        </Tooltip>
      </TooltipProvider>
    )}
  </div>
)

const CheckboxGroup = ({
  value = [],
  onChange,
  disabledMap,
}: {
  value?: string[]
  onChange: (v: string[]) => void
  disabledMap: Record<string, boolean>
}) => (
  <div className="flex flex-wrap space-x-1.5">
    {noteFormats.map(({ label, value: v }) => (
      <label key={v} className="flex items-center space-x-2">
        <Checkbox
          checked={value.includes(v)}
          disabled={disabledMap[v]}
          onCheckedChange={checked =>
            onChange(checked ? [...value, v] : value.filter(x => x !== v))
          }
        />
        <span>{label}</span>
      </label>
    ))}
  </div>
)

/* -------------------- 主组件 -------------------- */
const NoteForm = () => {
  const navigate = useNavigate();
  const [isUploading, setIsUploading] = useState(false)
  const [uploadSuccess, setUploadSuccess] = useState(false)
  const [archiveMedia, setArchiveMedia] = useState(false)
  const submission = useRef(false)
  const [submitting, setSubmitting] = useState(false)
  const [restartPrompt, setRestartPrompt] = useState<{
    noteId: string; runId: string; signature: string; values: NoteFormValues; operationId: string
  } | null>(null)
  const [restartError, setRestartError] = useState('')
  const restartIntent = useRef<{ key: string; operationId: string } | null>(null)
  const explicitModel = useRef<{ noteId: string | null; value: string } | null>(null)
  /* ---- 批量生成（B 站分P）状态 ---- */
  const [batchFrom, setBatchFrom] = useState('1')
  usePersistenceStatus()
  const saveBlocked = persistenceBlocked()
  const [batchTo, setBatchTo] = useState('2')
  const [batchBusy, setBatchBusy] = useState(false)
  const [batchExpanded, setBatchExpanded] = useState(false)
  /* ---- 全局状态 ---- */
  const { addPendingTask, currentTaskId, setCurrentTask, getCurrentTask, retryTask } =
    useTaskStore()
  const { loadEnabledModels, modelList, showFeatureHint, setShowFeatureHint } = useModelStore()

  /* ---- 表单 ---- */
  const form = useForm<NoteFormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      platform: 'bilibili',
      quality: 'medium',
      model_name: isDesktopWorkspace ? useModelStore.getState().selectedModel : modelList[0]?.model_name || '',
      style: 'minimal',
      video_interval: 6,
      grid_size: [2, 2],
      format: [],
    },
  })
  const currentTask = getCurrentTask()
  const watchedValues = useWatch({ control: form.control })
  const restartSignature = JSON.stringify(watchedValues ?? form.getValues()) + ':' + archiveMedia
  useEffect(() => {
    if (restartPrompt && (restartPrompt.noteId !== currentTaskId || restartPrompt.runId !== currentTask?.repository?.runId ||
      restartPrompt.signature !== restartSignature)) {
      setRestartPrompt(null)
      setRestartError('笔记、运行或配置已变化，请重新核对后确认')
    }
  }, [currentTaskId, currentTask?.repository?.runId, restartSignature, restartPrompt])
  const sourceFormKey = isDesktopWorkspace ? JSON.stringify(currentTask?.formData ?? null) : currentTask?.formData
  const selectedModel = useModelStore(state => state.selectedModel)
  useEffect(() => {
    if (isDesktopWorkspace && !currentTaskId && selectedModel && !form.getValues().model_name)
      form.setValue('model_name', selectedModel)
  }, [currentTaskId, selectedModel, form])

  /* ---- 派生状态（只 watch 一次，提高性能） ---- */
  const platform = useWatch({ control: form.control, name: 'platform' }) as string
  const videoUnderstandingEnabled = useWatch({ control: form.control, name: 'video_understanding' })
  const modelReference = useWatch({ control: form.control, name: 'model_name' }) as string
  const runtimeModel = isDesktopWorkspace ? resolveModel(modelList, modelReference) : undefined
  const runtimeModelId = runtimeModel?.id
  const runtimeInfo = useModelStore(state => state.runtimeById?.[String(runtimeModel?.id)])
  useEffect(() => {
    if (runtimeModelId) void useModelStore.getState().loadRuntime(Number(runtimeModelId))
  }, [runtimeModelId])
  const editing = currentTask && currentTask.id

  const goModelAdd = () => {
    navigate("/settings/model");
  };
  /* ---- 副作用 ---- */
  useEffect(() => {
    loadEnabledModels()

    return
  }, [])
  useEffect(() => {
    if (!currentTask) { setArchiveMedia(false); explicitModel.current = null; return }
    const { formData } = currentTask
    if (explicitModel.current?.noteId !== currentTaskId) explicitModel.current = null
    setArchiveMedia(formData.archive_media ?? false)

    console.log('currentTask.formData.platform:', formData.platform)

    form.reset({
      platform: formData.platform || 'bilibili',
      video_url: formData.video_url || '',
      model_name: isDesktopWorkspace ? explicitModel.current?.value ?? (currentTask.projectImported ? useModelStore.getState().selectedModel :
        modelIdentity({ provider_id: formData.provider_id, model_name: formData.model_name })) : formData.model_name || modelList[0]?.model_name || '',
      style: formData.style || 'minimal',
      quality: formData.quality || 'medium',
      extras: formData.extras || '',
      screenshot: formData.screenshot ?? false,
      link: formData.link ?? false,
      video_understanding: formData.video_understanding ?? false,
      video_interval: formData.video_interval ?? 6,
      grid_size: formData.grid_size ?? [2, 2],
      format: formData.format ?? [],
    })
  }, [
    // 当下面任意一个变了，就重新 reset
    currentTaskId,
    // modelList 用来兜底 model_name
    modelList.length,
    // 同篇同步的新对象引用不代表新表单；真实资料变化时仍保留本篇明确选择。
    sourceFormKey,
  ])

  /* ---- 帮助函数 ---- */
  const isGenerating = () => isNoteRepository ? hasActiveGeneration(getCurrentTask()) :
    !['SUCCESS', 'FAILED', 'FAILD', 'PAUSED', 'INTERRUPTED', 'CANCELLED', undefined].includes(getCurrentTask()?.status)
  const generating = isGenerating()
  const restartAvailable = isNoteRepository && canRestartUncertain(currentTask)
  const handleFileUpload = async (file: File, cb: (url: string) => void) => {
    const formData = new FormData()
    formData.append('file', file)
    setIsUploading(true)
    setUploadSuccess(false)

    try {
  
      const  data  = await uploadFile(formData)
        cb(data.url)
        setUploadSuccess(true)
    } catch (err) {
      console.error('上传失败:', err)
      // message.error('上传失败，请重试')
    } finally {
      setIsUploading(false)
    }
  }

  const onSubmit = async (values: NoteFormValues, confirmation?: UncertainRestartConfirmation) => {
    if (submission.current) return false
    if (saveBlocked) { toast.error('请先完成历史读取或恢复保存，再创建任务'); return }
    if (!confirmation && isNoteRepository && canRestartUncertain(getCurrentTask())) {
      const task = getCurrentTask()!
      const key = task.id + ':' + task.repository!.runId + ':' + restartSignature
      if (restartIntent.current?.key !== key) restartIntent.current = { key, operationId: crypto.randomUUID() }
      setRestartError('')
      setRestartPrompt({ noteId: task.id, runId: task.repository!.runId!, signature: restartSignature,
        values: structuredClone(values), operationId: restartIntent.current.operationId })
      return false
    }
    if (isGenerating() && !confirmation) return false
    if (confirmation && (!canRestartUncertain(getCurrentTask()) || getCurrentTask()?.repository?.runId !== confirmation.run_id)) return false
    const selected = resolveModel(modelList, values.model_name)
    if (!selected) { toast.error('请选择明确的供应商与模型'); return }
    const payload = {
      ...values,
      ...(isNoteRepository ? { archive_media: archiveMedia } : {}),
      video_url:
        values.platform === 'local' ? values.video_url || '' : withScheme(values.video_url || ''),
      model_name: selected.model_name,
      provider_id: selected.provider_id,
      task_id: currentTask?.projectImported ? '' : currentTaskId || '',
      ...(confirmation ? { restart_confirmation: confirmation } : {}),
    }
    submission.current = true
    setSubmitting(true)
    try {
      if (currentTaskId && !currentTask?.projectImported) {
        await retryTask(currentTaskId, payload)
        return true
      }
      const data = await generateNote(payload)
      addPendingTask(data.task_id, values.platform, payload, data.generation)
      return true
    } catch (e: any) {
      if (confirmation) setRestartError('受理尚未确认，请等待状态核对；不要重复新建任务')
      // 就绪门禁：本地转写模型还没下载好。后端返回 reason='transcriber_model_not_ready'，
      // 引导用户去「设置 → 音频转写配置」下载，而不是留一个静默失败的任务。
      if (e?.data?.reason === 'transcriber_model_not_ready') {
        const downloading = e?.data?.downloading
        toast.error(
          downloading
            ? '转写模型正在下载中，请稍候再提交'
            : '转写模型尚未下载，请先去「音频转写配置」页下载',
        )
        if (!downloading) navigate('/settings/transcriber')
        return
      }
      // 其余错误：axios 拦截器已经弹过 toast，这里只兜底不让 promise 变成未处理 rejection
      console.error('提交任务失败：', e)
    } finally {
      submission.current = false
      setSubmitting(false)
    }
  }
  const confirmRestart = async () => {
    const prompt = restartPrompt
    const task = useTaskStore.getState().getCurrentTask()
    const signature = JSON.stringify(form.getValues()) + ':' + archiveMedia
    if (!prompt || submission.current || saveBlocked || prompt.signature !== signature ||
      task?.id !== prompt.noteId || task.repository?.runId !== prompt.runId || !canRestartUncertain(task)) {
      if (!submission.current) setRestartPrompt(null)
      return
    }
    const accepted = await onSubmit(prompt.values, { run_id: prompt.runId, operation_id: prompt.operationId, confirmed: true })
    if (accepted) setRestartPrompt(null)
  }
  const handleFormSubmit = async (values: NoteFormValues) => {
    await onSubmit(values)
  }
  const onInvalid = (errors: FieldErrors<NoteFormValues>) => {
    console.warn('表单校验失败：', errors)
    // message.error('请完善所有必填项后再提交')
  }
  const handleCreateNew = () => {
    // 🔁 这里清空当前任务状态
    // 比如调用 resetCurrentTask() 或者 navigate 到一个新页面
    setCurrentTask(null)
  }

  // 批量创建 B 站分P：为 P{from}..P{to} 逐集创建独立笔记任务
  const batchSubmit = async () => {
    if (saveBlocked) { toast.error('请先恢复本地保存，再批量创建任务'); return }
    if (batchBusy) return
    const from = parseInt(batchFrom, 10)
    const to = parseInt(batchTo, 10)
    if (!Number.isInteger(from) || !Number.isInteger(to) || from < 1 || to < 1 || from > to) {
      toast.error('请检查批量集数区间（至少 P1 起且 from ≤ to）')
      return
    }
    if (to - from + 1 > 200) {
      toast.error('一次批量最多 200 个分P')
      return
    }
    const url = form.getValues().video_url || ''
    if (!/BV[0-9A-Za-z]+/.test(url)) {
      toast.error('批量生成需要一条含 BV 号的 B 站视频链接')
      return
    }
    const model = resolveModel(modelList, form.getValues().model_name)
    if (!model) {
      toast.error('请先选择模型')
      return
    }

    const vals = form.getValues()
    setBatchBusy(true)
    let okCount = 0
    const failedPages: number[] = []
    let modelNotReady = false

    for (let i = from; i <= to; i++) {
      const perUrl = withPageParam(url, i)
      const payload = {
        ...vals,
        ...(isNoteRepository ? { archive_media: archiveMedia } : {}),
        model_name: model.model_name,
        video_url: perUrl,
        provider_id: model.provider_id,
        task_id: '',
      }
      try {
        const data = await generateNote(payload)
        if (!data) throw new Error('未返回 task_id')
          addPendingTask(data.task_id, 'bilibili', payload, data.generation)
        okCount++
      } catch (e) {
        // 就绪门禁：转写模型还没下好 → 整批都会失败，提示一次并中止
        const err = e as { data?: { reason?: string; downloading?: boolean } }
        if (err?.data?.reason === 'transcriber_model_not_ready') {
          modelNotReady = true
          if (!err?.data?.downloading) navigate('/settings/transcriber')
          break
        }
        failedPages.push(i)
        console.error(`批量创建 P${i} 失败：`, e)
      }
    }
    setBatchBusy(false)

    if (modelNotReady) {
      toast.error('转写模型未就绪，批量创建已中止，请先到「音频转写配置」下载模型')
      return
    }
    if (okCount > 0) {
      toast.success(
        failedPages.length > 0
          ? `已创建 ${okCount} 条任务（P${from}-P${to}），失败 ${failedPages.length} 个：P${failedPages.join('、')}`
          : `已创建 ${okCount} 条任务（P${from}-P${to}），可在「生成历史」中查看`
      )
    } else if (failedPages.length > 0) {
      toast.error(`批量创建失败：P${failedPages.join('、')}`)
    }
  }
  const batchExtension = platform === 'bilibili' && (
    <section className="min-w-0 rounded-md border border-blue-100 bg-blue-50/40">
      <button type="button" aria-expanded={batchExpanded} aria-controls="batch-create-extension"
        onClick={() => setBatchExpanded(value => !value)}
        className="flex w-full min-w-0 items-center justify-between gap-2 px-3 py-2 text-left text-sm text-blue-700">
        <span className="min-w-0 break-words">功能扩展 · 批量创建（B站分P）</span>
        <span className="shrink-0">{batchExpanded ? '收起 −' : '展开 +'}</span>
      </button>
      {batchExpanded && <div id="batch-create-extension" className="space-y-2 border-t border-blue-100 p-3">
        <p className="text-xs text-neutral-500">沿用下方配置，按起止集数创建独立任务，可在生成历史查看队列进度。</p>
        <div className="flex min-w-0 flex-wrap items-end gap-2">
          <label className="min-w-0 flex-1 basis-20 text-xs text-neutral-500">起（P）
            <Input aria-label="批量起始分P" type="number" min={1} max={200} value={batchFrom}
              onChange={event => setBatchFrom(event.target.value)} className="mt-1 w-full min-w-0" />
          </label>
          <label className="min-w-0 flex-1 basis-20 text-xs text-neutral-500">止（P）
            <Input aria-label="批量结束分P" type="number" min={1} max={200} value={batchTo}
              onChange={event => setBatchTo(event.target.value)} className="mt-1 w-full min-w-0" />
          </label>
          <Button type="button" className="w-full" onClick={batchSubmit} disabled={batchBusy || saveBlocked}>
            {batchBusy ? '正在创建…' : '批量创建'}
          </Button>
        </div>
        <p className="text-xs text-neutral-400">按所填分P范围逐篇创建笔记。</p>
      </div>}
    </section>
  )
  const FormButton = () => {
    const label = submitting ? '正在提交…' : restartAvailable ? '确认后重新生成' : isNoteRepository && currentTask?.repository?.uncertain ? '调用结果待确认' : generating ? '正在生成…' : editing ? '重新生成' : '生成笔记'

    return (
      <div className="flex gap-2">
        <Button
          type="submit"
          className={!editing ? 'w-full' : 'w-2/3' + ' bg-primary'}
          disabled={submitting || generating && !restartAvailable || saveBlocked}
        >
          {(submitting || generating && !restartAvailable) && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
          {label}
        </Button>

        {editing && (
          <Button type="button" variant="outline" className="w-1/3" onClick={handleCreateNew}>
            <Plus className="mr-2 h-4 w-4" />
            新建笔记
          </Button>
        )}
      </div>
    )
  }

  /* -------------------- 渲染 -------------------- */
  return (
    <div className="h-full w-full">
      <Form {...form}>
        <form onSubmit={form.handleSubmit(handleFormSubmit, onInvalid)} className="space-y-4">
          {/* 顶部按钮 */}
          <FormButton></FormButton>
          {isNoteRepository && currentTask?.repository?.uncertain && <p role="status" className="text-sm text-amber-700">
            {currentTask.message || '上次调用费用及结果未确认，旧版本已保留。'}
          </p>}
          {batchExtension}
          <TaskQueueControls />

          {/* 视频链接 & 平台 */}
          <SectionHeader title="视频链接" tip="支持 B 站、YouTube 等平台" />
          <div className="flex gap-2">
            {/* 平台选择 */}

            <FormField
              control={form.control}
              name="platform"
              render={({ field }) => (
                <FormItem>
                  <Select
                    disabled={!!editing}
                    value={field.value}
                    onValueChange={field.onChange}
                    defaultValue={field.value}
                  >
                    <FormControl>
                      <SelectTrigger className="w-32">
                        <SelectValue />
                      </SelectTrigger>
                    </FormControl>
                    <SelectContent>
                      {videoPlatforms?.map(p => (
                        <SelectItem key={p.value} value={p.value}>
                          <div className="flex items-center justify-center gap-2">
                            <div className="h-4 w-4">{p.logo()}</div>
                            <span>{p.label}</span>
                          </div>
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <FormMessage style={{ display: 'none' }} />
                </FormItem>
              )}
            />
            {/* 链接输入 / 上传框 */}
            <FormField
              control={form.control}
              name="video_url"
              render={({ field }) => (
                <FormItem className="flex-1">
                  {platform === 'local' ? (
                    <>
                      <Input disabled={!!editing} placeholder="请输入本地视频路径" {...field} />
                    </>
                  ) : (
                    <Input disabled={!!editing} placeholder="请输入视频网站链接" {...field} />
                  )}
                  <FormMessage style={{ display: 'none' }} />
                </FormItem>
              )}
            />
          </div>

          <FormField
            control={form.control}
            name="video_url"
            render={({ field }) => (
              <FormItem className="flex-1">
                {platform === 'local' && (
                  <>
                    <div
                      className="hover:border-primary mt-2 flex h-40 cursor-pointer items-center justify-center rounded-md border-2 border-dashed border-gray-300 transition-colors"
                      onDragOver={e => {
                        e.preventDefault()
                        e.stopPropagation()
                      }}
                      onDrop={e => {
                        e.preventDefault()
                        const file = e.dataTransfer.files?.[0]
                        if (file) handleFileUpload(file, field.onChange)
                      }}
                      onClick={() => {
                        const input = document.createElement('input')
                        input.type = 'file'
                        input.accept = 'video/*'
                        input.onchange = e => {
                          const file = (e.target as HTMLInputElement).files?.[0]
                          if (file) handleFileUpload(file, field.onChange)
                        }
                        input.click()
                      }}
                    >
                      {isUploading ? (
                        <p className="text-center text-sm text-blue-500">上传中，请稍候…</p>
                      ) : uploadSuccess ? (
                        <p className="text-center text-sm text-green-500">上传成功！</p>
                      ) : (
                        <p className="text-center text-sm text-gray-500">
                          拖拽文件到这里上传 <br />
                          <span className="text-xs text-gray-400">或点击选择文件</span>
                        </p>
                      )}
                    </div>
                  </>
                )}
                <FormMessage />
              </FormItem>
            )}
          />
          <div className="grid grid-cols-2 gap-2">
            {/* 模型选择 */}
            {

             modelList.length>0?(     <FormField
               className="w-full"
               control={form.control}
               name="model_name"
               render={({ field }) => {
                 const selected = resolveModel(modelList, field.value)
                 return (
                 <FormItem>
                   <SectionHeader title="模型选择" tip="不同模型效果不同，建议自行测试" />
                   <Select
                     onOpenChange={open => {
                       if (open || !isDesktopWorkspace) void loadEnabledModels()
                     }}
                     value={isDesktopWorkspace && !selected ? '' : field.value}
                     onValueChange={value => {
                       if (isDesktopWorkspace && currentTaskId !== useTaskStore.getState().currentTaskId) return
                       const selected = resolveModel(modelList, value)
                       if (isDesktopWorkspace && (!value || !selected)) return
                       if (isDesktopWorkspace) explicitModel.current = { noteId: currentTaskId, value }
                       field.onChange(value)
                       if (isDesktopWorkspace) {
                         useModelStore.getState().setSelectedModel(value)
                         if (selected) void selectSharedModel('generation', Number(selected.id)).catch(() => toast.error('默认模型选择尚未保存'))
                       }
                     }}
                   >
                     <FormControl>
                       <SelectTrigger className="w-full min-w-0 truncate">
                         <SelectValue placeholder="请选择模型">{isDesktopWorkspace ? selected?.model_name : undefined}</SelectValue>
                       </SelectTrigger>
                     </FormControl>
                     <SelectContent>
                       {modelList.map(m => (
                         <SelectItem key={m.id} value={isDesktopWorkspace ? modelIdentity(m) : m.model_name}>
                           {m.model_name}{isDesktopWorkspace && modelList.some(other => other.id !== m.id && other.model_name === m.model_name)
                             ? ` · ${m.provider_name || '未命名供应商'}` : ''}
                         </SelectItem>
                       ))}
                     </SelectContent>
                   </Select>
                   {isDesktopWorkspace && field.value && !selected && <p role="status" className="text-xs text-amber-700">所选模型当前不可用，请重新选择。</p>}
                   {isDesktopWorkspace && runtimeInfo && <p className="text-xs text-neutral-500">应用预算：上下文{runtimeInfo.runtime_profile.runtime.context_tokens}／输出{runtimeInfo.runtime_profile.runtime.request_output_tokens}。{videoUnderstandingEnabled && runtimeInfo.runtime_profile.limits.vision === null ? '图像能力：待供应商确认。' : ''}</p>}
                   <FormMessage />
                 </FormItem>
               )}}
             />): (
               <FormItem>
                 <SectionHeader title="模型选择" tip="不同模型效果不同，建议自行测试" />
                  <Button type={'button'} variant={
                    'outline'
                  } onClick={()=>{goModelAdd()}}>请先添加模型</Button>
                 <FormMessage />
               </FormItem>
             )
            }

            {/* 笔记风格 */}
            <FormField
              className="w-full"
              control={form.control}
              name="style"
              render={({ field }) => (
                <FormItem>
                  <SectionHeader title="笔记风格" tip="选择生成笔记的呈现风格" />
                  <Select
                    value={field.value}
                    onValueChange={field.onChange}
                    defaultValue={field.value}
                  >
                    <FormControl>
                      <SelectTrigger className="w-full min-w-0 truncate">
                        <SelectValue />
                      </SelectTrigger>
                    </FormControl>
                    <SelectContent>
                      {noteStyles.map(({ label, value }) => (
                        <SelectItem key={value} value={value}>
                          {label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <FormMessage />
                </FormItem>
              )}
            />
          </div>
          {/* 视频理解 */}
          {isNoteRepository && <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" checked={archiveMedia} onChange={event => setArchiveMedia(event.target.checked)} />
            <span>长期保存原视频或音频，用于后续查看和完整备份。</span>
          </label>}
          <SectionHeader title="视频理解" tip="将视频截图发给多模态模型辅助分析" />
          <div className="flex flex-col gap-2">
            <FormField
              control={form.control}
              name="video_understanding"
              render={({ field }) => (
                <FormItem>
                  <div className="flex items-center gap-2">
                    <FormLabel>启用</FormLabel>
                    <Checkbox
                      checked={videoUnderstandingEnabled}
                      onCheckedChange={v => form.setValue('video_understanding', v)}
                    />
                  </div>
                  <FormMessage />
                </FormItem>
              )}
            />

            <div className="grid grid-cols-2 gap-4">
              {/* 采样间隔 */}
              <FormField
                control={form.control}
                name="video_interval"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>采样间隔（秒）</FormLabel>
                    <Input disabled={!videoUnderstandingEnabled} type="number" {...field} />
                    <FormMessage />
                  </FormItem>
                )}
              />
              {/* 拼图大小 */}
              <FormField
                control={form.control}
                name="grid_size"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>拼图尺寸（列 × 行）</FormLabel>
                    <div className="flex items-center space-x-2">
                      <Input
                        disabled={!videoUnderstandingEnabled}
                        type="number"
                        value={field.value?.[0] || 3}
                        onChange={e => field.onChange([+e.target.value, field.value?.[1] || 3])}
                        className="w-16"
                      />
                      <span>x</span>
                      <Input
                        disabled={!videoUnderstandingEnabled}
                        type="number"
                        value={field.value?.[1] || 3}
                        onChange={e => field.onChange([field.value?.[0] || 3, +e.target.value])}
                        className="w-16"
                      />
                    </div>
                    <FormMessage />
                  </FormItem>
                )}
              />
            </div>
            <Alert variant="warning" className="text-sm">
              <AlertDescription>
                <strong>提示：</strong>视频理解功能必须使用多模态模型。
              </AlertDescription>
            </Alert>
          </div>

          {/* 笔记格式 */}
          <FormField
            control={form.control}
            name="format"
            render={({ field }) => (
              <FormItem>
                <SectionHeader title="笔记格式" tip="选择要包含的笔记元素" />
                <CheckboxGroup
                  value={field.value}
                  onChange={field.onChange}
                  disabledMap={{
                    link: platform === 'local',
                    screenshot: !videoUnderstandingEnabled,
                  }}
                />
                <FormMessage />
              </FormItem>
            )}
          />

          {/* 备注 */}
          <FormField
            control={form.control}
            name="extras"
            render={({ field }) => (
              <FormItem>
                <SectionHeader title="备注" tip="可在 Prompt 结尾附加自定义说明" />
                <Textarea placeholder="笔记需要罗列出 xxx 关键点…" {...field} />
                <FormMessage />
              </FormItem>
            )}
          />

        </form>
      </Form>
      <Dialog open={!!restartPrompt} onOpenChange={open => { if (!open && !submitting) setRestartPrompt(null) }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>重新生成这篇笔记？</DialogTitle>
            <DialogDescription>上次请求结果待确认。重新生成可能重复计费，并追加一个版本。</DialogDescription>
          </DialogHeader>
          <p>当前模型：{restartPrompt ? resolveModel(modelList, restartPrompt.values.model_name)?.model_name : ''}</p>
          <p>视频理解：{restartPrompt?.values.video_understanding ? `开启（${restartPrompt.values.video_interval}秒，${restartPrompt.values.grid_size?.join('×')}）` : '关闭'}</p>
          {restartError && <p role="alert">{restartError}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={submitting} onClick={() => setRestartPrompt(null)}>取消</Button>
            <Button type="button" disabled={submitting || saveBlocked} onClick={confirmRestart}>
              {submitting ? '正在提交…' : '确认重新生成'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

export default NoteForm
