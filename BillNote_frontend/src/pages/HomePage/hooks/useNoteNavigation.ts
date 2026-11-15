import { useEffect, useMemo, useState } from 'react'
import { useTaskStore } from '@/store/taskStore'
import { buildGroups } from '../utils/taskGroups'
import { navigationDirection, resolveNavigation } from '../utils/taskNavigation'

export interface HistoryNavigationContext {
  search: string
  blocked: boolean
}

function hasOpenDialog() {
  return Array.from(
    document.querySelectorAll<HTMLElement>(
      '[role="dialog"],[role="alertdialog"],[role="listbox"],[aria-modal="true"],.ant-modal'
    )
  ).some(node => node.getClientRects().length > 0 && node.getAttribute('aria-hidden') !== 'true')
}

export function useNoteNavigation(context: HistoryNavigationContext) {
  const tasks = useTaskStore(state => state.tasks)
  const groups = useTaskStore(state => state.groups)
  const assignments = useTaskStore(state => state.assignments)
  const groupOrder = useTaskStore(state => state.groupOrder)
  const currentId = useTaskStore(state => state.currentTaskId)
  const [dialogOpen, setDialogOpen] = useState(false)
  const view = useMemo(
    () => buildGroups({ tasks, groups, assignments, groupOrder }),
    [tasks, groups, assignments, groupOrder]
  )
  const resolved = useMemo(
    () => resolveNavigation(view, currentId, context.search),
    [view, currentId, context.search]
  )
  useEffect(() => {
    const check = () => setDialogOpen(hasOpenDialog())
    const observer = new MutationObserver(check)
    observer.observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['style', 'aria-hidden', 'data-state'],
    })
    check()
    return () => observer.disconnect()
  }, [])
  const blocked = context.blocked || dialogOpen
  const go = (direction: 'previous' | 'next') => {
    if (blocked || hasOpenDialog()) return
    const target = resolved[direction]
    if (target) useTaskStore.getState().setCurrentTask(target.task.id)
  }
  // 快捷键由预览注册，才能同时感知单篇导出的忙碌状态。
  return { ...resolved, blocked, go }
}

export type NoteNavigation = ReturnType<typeof useNoteNavigation>

export function useNavigationKeys(navigation: NoteNavigation | undefined, busy: boolean) {
  useEffect(() => {
    if (!navigation || navigation.blocked || busy) return
    const onKey = (event: KeyboardEvent) => {
      const direction = navigationDirection(event)
      if (!direction || !navigation[direction] || hasOpenDialog()) return
      event.preventDefault()
      navigation.go(direction)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [navigation, busy])
}
