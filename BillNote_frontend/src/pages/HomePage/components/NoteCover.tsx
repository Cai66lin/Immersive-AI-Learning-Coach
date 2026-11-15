import { useEffect, useRef, useState } from 'react'
import { apiUrl } from '@/utils/apiBase'
import { useNoteRepository } from '@/store/noteRepository'
import { ensureCover } from '@/store/noteRepository/covers'

/** 仅可见条目申请受管封面；失败占位由用户明确重试。 */
export default function NoteCover({ noteId }: { noteId: string }) {
  const cover = useNoteRepository(state => state.notes[noteId]?.cover)
  const target = useRef<HTMLDivElement>(null)
  const [failed, setFailed] = useState(false)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let active = true
    let requested = false
    setFailed(false)
    const load = async () => {
      setBusy(true)
      const result = await ensureCover(noteId)
      if (active) { setFailed(result.state === 'failed'); setBusy(false) }
    }
    const observer = new IntersectionObserver(entries => {
      if (!requested && entries.some(row => row.isIntersecting)) { requested = true; observer.disconnect(); void load() }
    }, { rootMargin: '0px' })
    if (target.current) observer.observe(target.current)
    return () => { active = false; observer.disconnect() }
  }, [noteId])
  return <div ref={target} className="h-10 w-12 shrink-0 overflow-hidden rounded-md bg-neutral-100">
    {cover?.state === 'available' && !failed ? <img alt="封面" className="h-full w-full object-cover"
      src={apiUrl('/note-repository/resources/' + encodeURIComponent(cover.resource_id!))} onError={() => setFailed(true)} />
      : failed || cover?.state === 'failed' ? <button type="button" aria-label="重试加载封面" disabled={busy}
        className="h-full w-full text-[10px] text-neutral-500" onClick={event => {
          event.stopPropagation(); setBusy(true)
          void ensureCover(noteId, true).then(result => { setFailed(result.state !== 'available'); setBusy(false) })
        }}>{busy ? '加载中' : '重试封面'}</button>
        : <span className="flex h-full items-center justify-center text-[10px] text-neutral-400">{busy ? '加载中' : '暂无封面'}</span>}
  </div>
}
