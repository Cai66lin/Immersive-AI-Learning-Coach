export interface ReadingPosition {
  schema: 1
  progress: number
  atEnd: boolean
  anchor?: { key: string; occurrence: number; within: number; time?: number }
}

const clamp = (value: number) => Math.min(1, Math.max(0, Number.isFinite(value) ? value : 0))

/** 只持久化短哈希与位置，不复制正文或原文。 */
export function contentIdentity(text: string): string {
  let hash = 2166136261
  for (let i = 0; i < text.length; i++) hash = Math.imul(hash ^ text.charCodeAt(i), 16777619)
  return `${text.length}-${(hash >>> 0).toString(36)}`
}

function blocks(viewport: HTMLElement) {
  const root = viewport.querySelector('[data-reading-root]')
  if (!root) return []
  const elements = Array.from(
    root.querySelectorAll<HTMLElement>(
      '[data-reading-time],h1,h2,h3,h4,h5,h6,p,li,pre,table,blockquote,img'
    )
  )
  const occurrences = new Map<string, number>()
  const viewportTop = viewport.getBoundingClientRect().top
  return elements
    .filter(el => el.getBoundingClientRect().height > 0)
    .map(el => {
      const rect = el.getBoundingClientRect()
      const rawTime = el.getAttribute('data-reading-time')
      const time = rawTime === null ? undefined : Number(rawTime)
      const key = Number.isFinite(time)
        ? `time:${time}`
        : el.id
          ? `id:${el.id}`
          : contentIdentity(
              `${el.tagName}:${(el.textContent || '').replace(/\s+/g, ' ').trim()}:${el.getAttribute('src')?.replace(/^https?:\/\/[^/]+/, '') || ''}`
            )
      const occurrence = occurrences.get(key) || 0
      occurrences.set(key, occurrence + 1)
      return {
        key,
        occurrence,
        time,
        top: rect.top - viewportTop + viewport.scrollTop,
        height: rect.height,
      }
    })
}

export function captureReadingPosition(viewport: HTMLElement): ReadingPosition {
  const max = Math.max(0, viewport.scrollHeight - viewport.clientHeight)
  const entries = blocks(viewport)
  const anchor =
    entries.find(
      e => e.top <= viewport.scrollTop + 1 && e.top + e.height > viewport.scrollTop + 1
    ) || entries.find(e => e.top >= viewport.scrollTop)
  return {
    schema: 1,
    progress: max > 0 ? clamp(viewport.scrollTop / max) : 0,
    atEnd: max > 0 && max - viewport.scrollTop <= 2,
    anchor:
      anchor && viewport.scrollTop > 1
        ? {
            key: anchor.key,
            occurrence: anchor.occurrence,
            within: clamp((viewport.scrollTop - anchor.top) / anchor.height),
            ...(Number.isFinite(anchor.time) ? { time: anchor.time } : {}),
          }
        : undefined,
  }
}

export function resolveReadingTop(
  viewport: HTMLElement,
  position?: ReadingPosition | null
): number {
  if (!position || position.schema !== 1) return 0
  const max = Math.max(0, viewport.scrollHeight - viewport.clientHeight)
  if (position.atEnd) return max
  const entries = blocks(viewport)
  let anchor =
    position.anchor &&
    entries.find(e => e.key === position.anchor?.key && e.occurrence === position.anchor.occurrence)
  if (!anchor && Number.isFinite(position.anchor?.time)) {
    anchor = entries
      .filter(e => Number.isFinite(e.time))
      .sort(
        (a, b) =>
          Math.abs(a.time! - position.anchor!.time!) - Math.abs(b.time! - position.anchor!.time!)
      )[0]
  }
  return Math.max(
    0,
    Math.min(
      max,
      anchor
        ? anchor.top + clamp(position.anchor!.within) * anchor.height
        : clamp(position.progress) * max
    )
  )
}
