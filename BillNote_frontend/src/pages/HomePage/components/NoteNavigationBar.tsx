import { ChevronLeft, ChevronRight } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { NoteNavigation } from '../hooks/useNoteNavigation'

export default function NoteNavigationBar({
  navigation,
  busy = false,
}: {
  navigation: NoteNavigation
  busy?: boolean
}) {
  return (
    <nav
      aria-label="同分组笔记切换"
      className="flex min-w-0 flex-wrap items-center gap-2 border-b pb-2 text-sm"
    >
      <Button
        variant="outline"
        size="sm"
        disabled={busy || navigation.blocked || !navigation.previous}
        onClick={() => navigation.go('previous')}
        title={navigation.previous ? `Alt＋↑ · ${navigation.previous.label}` : '没有上一篇'}
      >
        <ChevronLeft className="h-4 w-4" />
        上一篇
      </Button>
      <span
        className="min-w-0 flex-1 truncate text-center text-xs text-neutral-500"
        title={navigation.groupName}
      >
        {navigation.total === 0
          ? '当前组没有可切换的笔记'
          : navigation.position === null
            ? `当前未匹配 · 共 ${navigation.total} 篇`
            : `${navigation.position} / ${navigation.total} 篇`}
      </span>
      <Button
        variant="outline"
        size="sm"
        disabled={busy || navigation.blocked || !navigation.next}
        onClick={() => navigation.go('next')}
        title={navigation.next ? `Alt＋↓ · ${navigation.next.label}` : '没有下一篇'}
      >
        下一篇
        <ChevronRight className="h-4 w-4" />
      </Button>
    </nav>
  )
}
