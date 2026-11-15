/** 退出时等待现有同步，再核对一次；不另建并发轮询。 */
let reconciler: (() => Promise<void>) | undefined
export function registerTaskReconciler(value: () => Promise<void>) {
  reconciler = value
  return () => { if (reconciler === value) reconciler = undefined }
}
export async function reconcileTasksForClose() {
  if (!reconciler) throw new Error('任务同步尚未就绪，尚未完成退出核对')
  await reconciler()
}
