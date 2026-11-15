import { useState } from 'react'
import { Link } from 'react-router-dom'
import {
  activateProjectData,
  stageProjectData,
  type StagedImport,
  listHistoryPackages,
  activateHistoryPackage,
  confirmHistorySaved,
  bindHistoryModel,
  type HistoryPackage,
} from '@/services/projectData'
import { useTaskStore } from '@/store/taskStore'
import { flushTaskPersistence } from '@/store/taskStore/persistence'
import { readingPositions, flushReadingPositions } from '@/store/readingPosition'
import { assertPersistenceWritable } from '@/store/persistenceStatus'
import { useModelStore } from '@/store/modelStore'
import { isNoteRepository } from '@/store/noteRepository'
import NoteTransferPanel from '@/components/NoteTransferPanel'

const resumeReason: Record<string, string> = {
  source_job_missing: '历史成果可阅读；原任务缺少恢复记录。',
  source_generation_mismatch: '前后端代次不一致，已阻止续作',
  source_cancelled: '原作业已取消',
  source_checkpoint_invalid: '原断点无法验证',
  source_checkpoint_missing: '原端登记过的断点已经缺失',
  source_checkpoint_artifact_unavailable: '原断点所需文件缺失或变化',
  source_job_terminal: '原作业已结束，没有可直接继续的生成作业',
  source_repair_media_missing: '文字成果可阅读；补图所需原片待核对。',
  ready: '已确认项目模型，仍需手动继续',
  purged: '此项目记录已经清理',
}

export default function ProjectData() {
  return isNoteRepository ? <NoteTransferPanel /> : <LegacyProjectData />
}

function LegacyProjectData() {
  const [file, setFile] = useState<File | null>(null)
  const [staged, setStaged] = useState<StagedImport | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [packages, setPackages] = useState<HistoryPackage[]>([])
  const [mapped, setMapped] = useState<Record<string, string>>({})
  const [gapConfirmations, setGapConfirmations] = useState<Record<string, boolean>>({})
  const modelList = useModelStore(state => state.modelList)
  const loadModels = useModelStore(state => state.loadEnabledModels)
  const inspectPackages = async () => {
    setBusy(true)
    try {
      setPackages((await listHistoryPackages()).packages)
      setGapConfirmations({})
      setNotice('已核对本机资料包；尚未导入或运行任务。')
    } catch {
      setNotice('资料包校验失败，请检查采集结果。')
    } finally {
      setBusy(false)
    }
  }
  const importHistory = async (value: HistoryPackage) => {
    if (busy) return
    const gapConfirmed = gapConfirmations[`${value.id}:${value.manifest_hash}`] === true
    if (value.image_gaps?.length && !gapConfirmed) return
    setBusy(true)
    try {
      assertPersistenceWritable()
      const current = useTaskStore.getState()
      const marker = `history:${value.id}:${value.manifest_hash}`
      const savedImport = localStorage.getItem('bilinote-project-import')
      if (current.tasks.length && savedImport !== marker)
        throw new Error('项目已有历史，请选择空项目导入。')
      const result = await activateHistoryPackage(value, gapConfirmed)
      if (
        current.tasks.length &&
        JSON.stringify(current.tasks) !== JSON.stringify(result.state.tasks)
      )
        throw new Error('项目历史已更新，请重新核对资料包。')
      localStorage.setItem('bilinote-project-import', marker)
      for (const row of result.reading) await readingPositions.save(row.key, row.value)
      await flushReadingPositions()
      useTaskStore.setState(result.state)
      await flushTaskPersistence()
      await confirmHistorySaved(value)
      setNotice(
        value.image_gaps?.length
          ? '历史已导入，源缺图详情可在清单中查看。'
          : '全部历史已保存，任务保持暂停。可查看已有成果；模型映射与继续是独立操作。'
      )
    } catch (error) {
      setNotice(
        error instanceof Error && !('isAxiosError' in error)
          ? error.message
          : '导入尚未完成，请查看当前进度。'
      )
    } finally {
      setBusy(false)
    }
  }
  const mapModel = async (row: HistoryPackage['resume'][number]) => {
    const modelId = mapped[row.task_id]
    if (
      !modelId ||
      busy ||
      !window.confirm('确认所选模型与原任务模型对应？保存后可在生成历史继续任务。')
    )
      return
    setBusy(true)
    try {
      await bindHistoryModel(row.task_id, row.generation, modelId)
      setNotice('模型映射已保存，任务仍暂停；请先完成资料验收，再决定是否继续。')
    } catch {
      setNotice('映射无法保存：请确认完整历史已保存、模型未变化且断点可用。')
    } finally {
      setBusy(false)
    }
  }
  const stage = async () => {
    if (!file || busy) return
    setBusy(true)
    try {
      assertPersistenceWritable()
      const result = await stageProjectData(JSON.parse(await file.text()))
      setStaged(result)
      setNotice('快照已核验，尚未替换当前历史。')
    } catch {
      setNotice('快照校验失败，请选择专用导出文件。')
    } finally {
      setBusy(false)
    }
  }
  const activate = async () => {
    if (!staged || busy) return
    setBusy(true)
    try {
      assertPersistenceWritable()
      const current = useTaskStore.getState()
      const savedImport = localStorage.getItem('bilinote-project-import')
      if (current.tasks.length && savedImport !== staged.id)
        throw new Error('项目已有历史，请选择空项目导入。')
      const result = await activateProjectData(staged.id)
      if (
        current.tasks.length &&
        JSON.stringify(current.tasks) !== JSON.stringify(result.state.tasks)
      )
        throw new Error('项目历史已有后续变化，不能用旧快照覆盖')
      // 保存导入归属便于失败后重试；不代表后续存储已经成功。
      localStorage.setItem('bilinote-project-import', staged.id)
      for (const item of result.reading) await readingPositions.save(item.key, item.value)
      await flushReadingPositions()
      useTaskStore.setState(result.state)
      await flushTaskPersistence()
      setNotice('导入已保存。没有恢复生产任务、聊天、密钥或自动模型调用。')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : '导入尚未完成，请查看当前状态。')
    } finally {
      setBusy(false)
    }
  }
  return (
    <main className="mx-auto max-w-3xl space-y-6 overflow-y-auto p-8">
      <nav className="flex gap-5">
        <Link to="/">返回生成与阅读</Link>
        <Link to="/learning">学习教练</Link>
      </nav>
      <h1 className="text-2xl font-semibold">项目资料</h1>
      <p>从本机资料包导入完整生成历史。</p>
      <section className="space-y-3 rounded-xl border p-5">
        <h2 className="text-lg font-medium">完整生成历史</h2>
        <button disabled={busy} onClick={() => void inspectPackages()}>
          核对本机资料包
        </button>
        {packages.map(value => (
          <section className="space-y-3 border-t pt-3" key={value.id}>
            <p>
              {value.tasks}条历史 · {value.available_images ?? value.images}张可用配图 ·{' '}
              {value.reading}条阅读位置
            </p>
            {!!value.image_gaps?.length && (
              <div className="space-y-2 text-sm text-amber-800">
                <details>
                  <summary>源缺图 {value.image_gaps.length} 张 · 查看范围</summary>
                  {value.image_gaps.map(gap => (
                    <p className="py-1 break-all" key={gap.path}>
                      {gap.path} · 关联任务：{gap.owners.join('、')}
                    </p>
                  ))}
                </details>
                <label className="flex items-start gap-2">
                  <input
                    type="checkbox"
                    checked={gapConfirmations[`${value.id}:${value.manifest_hash}`] === true}
                    disabled={busy}
                    onChange={event =>
                      setGapConfirmations(previous => ({
                        ...previous,
                        [`${value.id}:${value.manifest_hash}`]: event.target.checked,
                      }))
                    }
                  />
                  确认导入本包，包含所列源缺图记录。
                </label>
              </div>
            )}
            <button
              disabled={
                busy ||
                (!!value.image_gaps?.length &&
                  !gapConfirmations[`${value.id}:${value.manifest_hash}`])
              }
              onClick={() => void importHistory(value)}
            >
              确认导入到空项目
            </button>
            <details>
              <summary>续作与模型对应关系</summary>
              <button disabled={busy} onClick={() => void loadModels()}>
                读取项目已保存模型
              </button>
              {value.resume
                .filter(row => row.reason === 'model_mapping_required' || row.reason === 'ready')
                .map(row => (
                  <div className="my-3 space-y-2" key={row.task_id}>
                    <p>
                      原模型：{row.model_name} · 任务{row.task_id}
                    </p>
                    <select
                      aria-label={`任务${row.task_id}的项目模型`}
                      value={mapped[row.task_id] || ''}
                      disabled={busy}
                      onChange={event =>
                        setMapped(previous => ({ ...previous, [row.task_id]: event.target.value }))
                      }
                    >
                      <option value="">明确选择等价项目模型</option>
                      {modelList
                        .filter(model => model.model_name === row.model_name)
                        .map(model => (
                          <option value={model.id} key={model.id}>
                            {model.model_name} · {model.provider_id}
                          </option>
                        ))}
                    </select>
                    <button
                      disabled={busy || !mapped[row.task_id]}
                      onClick={() => void mapModel(row)}
                    >
                      确认映射，保持暂停
                    </button>
                  </div>
                ))}
              <details>
                <summary>其余记录的续作说明</summary>
                {value.resume
                  .filter(row => row.reason !== 'model_mapping_required')
                  .map(row => (
                    <p key={row.task_id} className="my-2 text-sm">
                      任务{row.task_id}：{resumeReason[row.reason] || '资料尚不能验证，未开始生成'}
                    </p>
                  ))}
              </details>
            </details>
          </section>
        ))}
      </section>
      <details>
        <summary>旧版成功笔记快照</summary>
        <input
          aria-label="选择人工快照"
          type="file"
          accept=".json"
          disabled={busy}
          onChange={event => {
            setFile(event.target.files?.[0] || null)
            setStaged(null)
            setNotice('')
          }}
        />
        <button disabled={!file || busy} onClick={() => void stage()}>
          核验快照
        </button>
        {staged && (
          <section className="space-y-3 rounded-xl border p-5">
            <p>
              {staged.tasks}篇笔记 · {staged.reading}条阅读位置 · {staged.images}张本地配图
            </p>
            <button disabled={busy} onClick={() => void activate()}>
              确认导入到空项目
            </button>
          </section>
        )}
      </details>
      {notice && <p role="status">{notice}</p>}
    </main>
  )
}
