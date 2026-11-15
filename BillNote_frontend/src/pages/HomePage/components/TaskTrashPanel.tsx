import { useCallback, useEffect, useState } from 'react'
import { Button, Modal, Select, Input } from 'antd'
import { listTaskTrash, type TrashItem, type TrashList } from '@/services/taskTrash'
import { emptyTrashItem, maintainTrash, restoreTrash, resolveTrashCapacity } from '@/store/taskStore/taskTrash'
import { useTaskStore, UNGROUPED_ID } from '@/store/taskStore'
import { buildGroups } from '../utils/taskGroups'

const states: Record<string, string> = { preparing: '保存恢复资料', waiting: '正在收尾', capacity: '容量待选择', archive_ready: '待确认移除',
  archived: '可恢复', restoring: '恢复待确认', partial: '清理未完成', purging: '清理待确认', compacting: '清理记录待收尾', purged: '已清空', restored: '已恢复' }
const size = (bytes: number) => `${(bytes / 1024 / 1024).toFixed(1)} MiB`

export default function TaskTrashPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [listing, setListing] = useState<TrashList | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [restoring, setRestoring] = useState<TrashItem | null>(null)
  const [destination, setDestination] = useState(UNGROUPED_ID)
  const [newGroup, setNewGroup] = useState('')
  const tasks = useTaskStore(state => state.tasks)
  const groups = buildGroups(useTaskStore.getState())
  const refresh = useCallback(async () => { try { setListing(await listTaskTrash()) } catch { setError('回收站读取失败，请重试。') } }, [])
  useEffect(() => {
    if (!open) return
    void refresh()
    window.addEventListener('bilinote-trash-changed', refresh)
    return () => window.removeEventListener('bilinote-trash-changed', refresh)
  }, [open, refresh])
  const act = async (action: () => Promise<unknown>) => {
    if (busy) return
    setBusy(true); setError('')
    try { await action(); await refresh() }
    catch (failure) { setError(failure instanceof Error ? failure.message : '操作结果待确认，请刷新状态。') }
    finally { setBusy(false) }
  }
  const confirmPurge = (item: TrashItem) => Modal.confirm({ title: `永久清空“${item.title}”？`,
    content: '永久删除这篇笔记及其专属资料，删除后无法恢复。',
    okText: '永久清空', okButtonProps: { danger: true }, cancelText: '取消',
    onOk: () => act(async () => { const result = await emptyTrashItem(item); if (result.state !== 'purged') throw new Error(`清理未完成：${result.error}`) }) })
  return <>
    <Modal title="回收站" open={open} onCancel={onClose} footer={null} width={680}>
      <div className="space-y-3 text-sm">
        <div className="flex items-center justify-between text-neutral-500"><span>保留30天 · 上限5GiB {listing ? `· 当前逻辑大小 ${size(listing.logical_bytes)}` : ''}</span>
          <Button size="small" loading={busy} onClick={() => void act(maintainTrash)}>核对与收尾</Button></div>
        {error && <p role="alert" className="text-red-700">{error}</p>}
        <div className="max-h-[60vh] space-y-2 overflow-y-auto">
          {listing?.items.filter(item => !['restored', 'purged'].includes(item.state)).map(item => <div key={item.id} className="rounded border p-3">
            <div className="flex justify-between gap-3"><span className="min-w-0 truncate">{item.title || item.task_id}</span><span className="shrink-0 text-neutral-500">{states[item.state] || item.state}</span></div>
            <div className="mt-1 text-xs text-neutral-500">{size(item.logical_bytes)}{item.expires_at ? ` · ${new Date(item.expires_at * 1000).toLocaleDateString()}到期` : ''}
              {item.retained_count > 0 ? ` · 共享或受保护资料保留${item.retained_count}项` : ''}</div>
            {item.error && <p className="mt-1 text-xs text-amber-700">{item.error === 'capacity' ? '回收站空间不足，请清理旧项后重试，或永久删除本篇笔记。' : `尚未确认：${item.error}`}</p>}
            <div className="mt-2 flex gap-2">
              {['archived', 'restoring'].includes(item.state) && <Button size="small" disabled={busy} onClick={() => { setRestoring(item); setNewGroup(''); setDestination(groups.some(group => group.id === item.group_id) ? item.group_id! : UNGROUPED_ID) }}>恢复…</Button>}
              {['archived', 'partial', 'purging', 'compacting'].includes(item.state) && <Button size="small" danger disabled={busy} onClick={() => confirmPurge(item)}>永久清空…</Button>}
              {item.state === 'capacity' && <><Button size="small" disabled={busy} onClick={() => void act(() => resolveTrashCapacity(item, false))}>取消本次回收</Button>
                <Button size="small" danger disabled={busy} onClick={() => Modal.confirm({ title: '永久删除本篇笔记？', content: '将永久删除本篇笔记及其专属资料，删除后无法恢复。', okText: '永久删除本次目标', cancelText: '取消', okButtonProps: { danger: true }, onOk: () => act(() => resolveTrashCapacity(item, true)) })}>永久删除本次目标…</Button></>}
            </div>
          </div>)}
          {listing && !listing.items.some(item => !['restored', 'purged'].includes(item.state)) && <p className="py-8 text-center text-neutral-400">回收站为空</p>}
        </div>
        <details className="text-xs text-neutral-500"><summary>空间与恢复说明</summary><p className="mt-2">容量按资料逻辑大小统计。恢复后的生成任务保持暂停，可在生成历史继续。</p></details>
      </div>
    </Modal>
    <Modal title="恢复笔记" open={!!restoring} onCancel={() => setRestoring(null)} confirmLoading={busy} okText="恢复笔记" cancelText="取消"
      onOk={() => void act(async () => {
        if (!restoring) return
        if (tasks.some(task => task.id === restoring.task_id) && restoring.state !== 'restoring') throw new Error('目标笔记已存在，请核对恢复记录。')
        const target = destination === '__new__' ? useTaskStore.getState().createGroup(newGroup.trim() || '恢复的笔记') : destination
        await restoreTrash(restoring, target)
        setRestoring(null)
      })}>
      <p className="mb-3 text-sm text-neutral-500">选择恢复后的笔记分组。</p>
      <Select className="w-full" value={destination} onChange={setDestination} options={[{ value: UNGROUPED_ID, label: '未分组' }, ...groups.filter(group => group.id !== UNGROUPED_ID).map(group => ({ value: group.id, label: group.name })), { value: '__new__', label: '新建分组…' }]} />
      {destination === '__new__' && <Input className="mt-3" value={newGroup} onChange={event => setNewGroup(event.target.value)} placeholder="新分组名称" />}
    </Modal>
  </>
}
