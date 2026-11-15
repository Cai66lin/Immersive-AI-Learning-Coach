/** 不序列化整份历史，只比较本次补丁真正涉及的字段。 */
export function equalValue(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  const left = a as Record<string, unknown>
  const right = b as Record<string, unknown>
  const keys = Object.keys(left)
  return keys.length === Object.keys(right).length && keys.every(key => Object.prototype.hasOwnProperty.call(right, key) && equalValue(left[key], right[key]))
}

export function sameTaskPatch(task: object, patch: object) {
  const current = task as Record<string, unknown>
  const update = patch as Record<string, unknown>
  return Object.keys(update).every(key => {
    if (key === 'markdown' && typeof update.markdown === 'string' && Array.isArray(current.markdown)) {
      const versions = current.markdown as Array<{ generation?: number; content: string; resultRevision?: number }>
      const version = update.generation ? versions.find(value => value.generation === update.generation) : versions[0]
      return !!version && version.content === update.markdown && (version.resultRevision ?? 1) === (update.resultRevision ?? 1)
    }
    return equalValue(current[key], update[key])
  })
}
