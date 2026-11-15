/** 关闭时先排空各类业务保存，再核对统一仓库；读取提示不等同于脏写。 */
import { freezeRepositoryReads, settleRepositoryReads, useNoteRepository } from './index'
import { readingSession } from './readingSession'
import { settleCovers } from './covers'
import { noteEditing } from './editing'

export { freezeRepositoryReads }
export async function waitRepositoryWrites(current: () => void = () => {}) {
  const deadline = Date.now() + 9000
  while (useNoteRepository.getState().pendingWrites) {
    current()
    if (Date.now() >= deadline) throw new Error('统一仓库仍有未确认保存的资料')
    await new Promise(resolve => setTimeout(resolve, 10))
  }
  current()
  if (Object.keys(useNoteRepository.getState().failedWrites).length)
    throw new Error('笔记保存待确认，请重试保存。')
}
export async function settleRepositoryPreparation() {
  await noteEditing.settle()
  await Promise.all([settleRepositoryReads(), settleCovers()])
}
/** 退出只收敛已接收同步；冻结后的普通刷新返回false，不代表必要写入失败。 */
export async function reconcileRepositoryForClose() {
  await settleRepositoryReads()
  await waitRepositoryWrites()
}
export async function confirmRepositorySaved(current: () => void) {
  await waitRepositoryWrites(current)
  readingSession.flush()
  current()
}
