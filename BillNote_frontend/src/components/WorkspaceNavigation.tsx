import { isDesktopWorkspace } from '@/utils/apiBase'

/** 项目主入口切换；保存与暂停由调用方完成，不在导航中推进课程。 */
export default function WorkspaceNavigation({
  current,
  onSwitch,
  disabled = false,
}: {
  current: 'notes' | 'learning'
  onSwitch: () => void
  disabled?: boolean
}) {
  if (!isDesktopWorkspace) return null
  return (
    <nav
      aria-label="主工作区"
      className="flex shrink-0 items-center gap-1 border-b bg-white px-4 py-2"
    >
      {(['notes', 'learning'] as const).map(value => (
        <button
          key={value}
          type="button"
          aria-current={current === value ? 'page' : undefined}
          disabled={disabled && current !== value}
          className={`rounded-lg px-4 py-2 text-sm font-medium ${current === value ? 'bg-emerald-50 text-emerald-800' : 'text-neutral-600 hover:bg-neutral-100'}`}
          onClick={current === value ? undefined : onSwitch}
        >
          {value === 'notes' ? '笔记' : '学习教练'}
        </button>
      ))}
    </nav>
  )
}
