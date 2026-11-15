import type {
  Course,
  Progress,
  MemoryScope,
  ResourceStatus,
  MonitorView,
} from './types'

export const scopeText = (scope?: MemoryScope | null) =>
  !scope
    ? ''
    : scope.kind === 'general'
      ? '通用'
      : scope.kind === 'pending'
        ? '适用范围待确认'
        : Object.entries(scope.versions)
            .map(([key, version]) => `${key}=${version}`)
            .join('、')

export function parseEnvironment(value: string): Record<string, string> | null {
  const result: Record<string, string> = {}
  for (const line of value.split(/\r?\n/).filter(line => line.trim())) {
    const equal = line.indexOf('=')
    if (equal < 1) return null
    const key = line.slice(0, equal).trim().toLowerCase(),
      version = line.slice(equal + 1).trim()
    if (
      !key ||
      !version ||
      Object.prototype.hasOwnProperty.call(result, key) ||
      ['__proto__', 'constructor', 'prototype'].includes(key)
    )
      return null
    result[key] = version
  }
  return result
}
export const environmentText = (value: Record<string, string> = {}) =>
  Object.entries(value)
    .map(([key, version]) => `${key}=${version}`)
    .join('\n')

export const phaseNames: Record<string, string> = {
  guide: '确定学习方向',
  await_prepare: '确认课程准备',
  await_framework: '确认完整课程框架',
  index: '建立本机检索索引',
  analyse: '逐篇分析知识',
  route: '组织学习路线',
  learn: '学习与应用',
  review: '归纳与复习',
  complete: '本轮完成',
}
export const eventNames: Record<string, string> = {
  created: '课程已建立',
  activity_saved: '当前教学活动已保存',
  user_input_saved: '你的输入已保存',
  index_ready: '本机检索索引就绪',
  progress_saved: '阶段成果已保存',
  partial_progress_saved: '有效部分已保存',
  analysis_complete: '来源分析完成',
  route_complete: '学习路线就绪',
  framework_confirmed: '课程框架已确认',
  framework_revision_requested: '调整要求已保存，复用分析组织框架',
  course_complete: '课程阶段已完成',
  paused: '已暂停',
  paused_after_save: '当前结果已收尾保存并暂停',
  failed: '已停止，保留已有成果',
  uncertain: '等待确认请求状态',
  evidence_ready: '教学依据已就绪',
  review_started: '复习已开始',
  review_response_saved: '复习作答已保存',
}
const errors: Record<string, string> = {
  knowledge_image_authorization_required: '这篇文章含待授权的原图，请确认课程配图权限后重试。',
  knowledge_image_save_pending: '配图保存结果待核对，请保留当前草稿。',
  knowledge_reference_changed: '关联知识已修订，请核对引用和当前正文。',
  knowledge_repository_unavailable: '笔记仓库暂不可读，请保留当前内容后重试。',
  knowledge_structure_invalid: '请核对章节编号、目录和知识锚点后保存。',
  knowledge_publish_failed: '知识笔记保存未完成，请保留输入并重试。',
  monitoring_decision_stale: '运行提醒已更新，请核对当前状态后再选择。',
  monitoring_waiting: '请先处理当前运行提醒。',
  monitoring_save_failed: '监测记录保存待完成，请刷新状态后重试。',
  monitoring_unavailable: '运行监测暂时不可用，请重试读取状态。',
  snapshot_unavailable: '参考片段已变化，请重新读取并选择。',
  mcp_not_ready: '知识笔记工具待配置，可先保存整理任务继续学习。',
  mcp_changed: '知识笔记工具已变化，请核对配置后继续。',
  mcp_operation_uncertain: '文件操作结果待核对，请保留当前草稿。',
  mcp_workspace_conflict: '工作草稿与本次基线不一致，请核对后继续。',
  mcp_close_failed: '文件结果已保留，工具收尾待核对。',
  mcp_io_failed: '文件读写失败，草稿已保留。请核对详情后继续。',
  mcp_edit_ambiguous: '修改位置重复，请补足原文上下文。',
  knowledge_structure_ambiguous: '请确认新增知识的上位章节和逻辑层级。',
  stale_summary: '知识笔记已更新，请重新核对。',
  summary_structure_invalid: '请核对知识层级，上位知识点应形成清晰的先后关系。',
  summary_not_found: '完成并确认本单元小结后，可在这里阅读。',
  summary_save_pending: '保存结果待核对，请完成这次保存。',
  summary_save_rejected: '本次修改尚未保存，请核对内容后重试。',
  summary_editor_required: '请打开关联知识小结修改正文。',
  option_content_required: '教练正在核对选项内容，请查看当前活动。',
  assessment_required: '反馈缺少对应知识点，当前结果已保存，请查看过程记录。',
  memory_scope_invalid: '请填写适用范围与精确技术版本。',
  resource_confirmation_required: '请先核对补课请求，再确认本次重试。',
  resource_retry_used: '本次重试已使用，请核对现有结果。',
  review_unavailable: '当前课程尚未提供本次复习。',
  review_answer_required: '请完成本次复习作答。',
  resource_request_uncertain: '补课请求结果待核对，请查看过程记录。',
  web_request_failed: '补课请求尚未发出，请重试。',
  transcript_request_uncertain: '转录结果待核对，请查看补取记录。',
  memory_context_changed: '记忆已更新，请核对当前教学上下文。',
  memory_changed: '引用的记忆已更新，请刷新来源。',
  memory_index_failed: '记忆索引保存待完成，请在学习设置中重试。',
  resource_authorization_required: '请确认本课能力授权。',
  search_provider_required: '请选择已配置的DeepSeek搜索服务。',
  search_provider_changed: '搜索服务已变化，请核对本课授权。',
  transcriber_not_ready: '转录引擎尚未就绪，请查看音频转写设置。',
  agent_request_failed: '服务暂时不可用，请刷新状态。',
  event_stream_failed: '活动连接中断，已请求暂停。先刷新状态确认保存结果，再决定是否继续。',
  request_uncertain: '请求结果待确认，再次提交可能重复计费。',
  tool_required: '模型工具调用失败，请检查模型设置。',
  invalid_output: '模型输出格式异常，请查看详情。',
  model_changed: '模型配置已变更，此课程保留只读。请用新配置建立新课程。',
  source_changed: '课程来源已变化，请核对来源版本。',
  history_source_required: '请从生成历史选择课程笔记。',
  explicit_framework_confirmation_required: '请先确认课程框架或提出调整，再开始学习。',
  save_failed: '保存失败，请在当前页面重试。',
  stale_revision: '课程状态已更新，请刷新状态后再操作。',
  stale_activity: '当前题目已变化，请刷新状态。',
  activity_running: '当前活动还在执行，请等待收尾或暂停。',
  service_identity_mismatch: '学习服务连接异常，请检查服务状态。',
  credential_required: '请在本机填写密钥；新地址复用旧密钥须单独确认。',
  readonly_course: '请先核对课程当前状态。',
  learning_state_invalid: '学习状态无法读取，请核对保存记录。',
}
export function errorText(category: string) {
  return (
    errors[category] ||
    `操作未完成（${category.replace(/[^a-z_]/gi, '') || 'request_failed'}），请刷新状态查看详情。`
  )
}
export function mergeCourse(current: Course | null, incoming: Course): Course {
  if (current?.id === incoming.id && current.revision > incoming.revision) return current
  return { ...(current?.id === incoming.id ? current : {}), ...incoming }
}
export function moneyText(money?: ResourceStatus['money']) {
  if (!money) return '费用未知'
  const amount = money.amount
  const known = money.known_amount
  if (amount == null || money.unknown_count > 0)
    return known == null || /^0+(?:\.0+)?$/.test(known)
      ? '费用未知'
      : `已知费用 ${known} ${money.currency}，另有费用待核对`
  return `${amount} ${money.currency}`
}
export function monitorStatus(monitor?: MonitorView) {
  if (!monitor) return '正在核对运行状态'
  if (monitor.unsaved || monitor.save_error) return '监测记录保存待完成，后续请求等待处理'
  if (monitor.interrupt_state === 'requested') return '已请求中断，等待读取结束'
  if (monitor.interrupt_state === 'dispatched') return '中断已派发，等待实际结果'
  if (monitor.interrupt_state === 'unavailable') return '中断未完成，等待当前读取收尾'
  if (monitor.interrupt_state === 'saved')
    return monitor.waiting ? '当前请求已保存，等待本人确认' : '当前请求已保存'
  if (monitor.interrupt_state === 'finishing' && monitor.waiting)
    return '正在收尾，后续请求等待确认'
  const names: Record<string, string> = {
    idle: '等待下一步',
    prepared: '请求已准备',
    running: '正在运行',
    started: '请求已开始',
    streaming: '正在输出',
    finishing: '正在收尾保存',
    finished: '本次请求已完成',
    complete: '结果已完成',
    completed: '结果已完成',
    incomplete: '本次请求未完成，片段已保留',
    paused: '已暂停',
    interrupted: '已中断',
    cancelled: '已取消',
    failed: '请求失败',
    uncertain: '结果待核对',
    waiting: '等待确认',
  }
  if (
    monitor.pause_requested &&
    !['paused', 'interrupted', 'cancelled', 'complete', 'completed', 'finished', 'failed'].includes(
      monitor.status
    )
  )
    return '已请求暂停，等待当前请求收尾'
  return names[monitor.status] || '正在核对运行状态'
}
export const monitoringReasons: Record<string, string> = {
  no_output: '模型暂未返回新片段，请核对是否继续观察。',
  long_output: '模型仍在持续输出，请查看当前进展。',
  repeated_result: '连续请求返回重复结果，请核对当前学习进展。',
  correction_repeated: '同一错误已多次出现，请查看卡点并选择后续操作。',
  correction_long: '当前目标已持续纠错较长时间，请查看进展并选择后续操作。',
  interrupted: '本次请求未完成，可查看已保留片段。',
}
export function progressText(course: Course | null, progress: Progress | null) {
  if (progress?.phase === 'transcript') return '正在补取原课字幕与转录'
  if (progress?.phase === 'web') return '正在查找补课资料'
  const phase = phaseNames[progress?.phase || course?.phase || ''] || '正在处理'
  if (progress?.total != null) return `${phase} · ${progress.completed ?? 0} / ${progress.total}`
  const preparation = course?.preparation
  return course?.phase === 'analyse' && preparation?.total
    ? `${phase} · ${preparation.analysed} / ${preparation.total}`
    : phase
}

/** 只处理围栏／行内代码以外的展示转义，不改保存的原始内容。 */
export function displayText(value: string) {
  return value
    .split(/(```[\s\S]*?```|`[^`\n]*`)/g)
    .map((part, index) => (index % 2 ? part : part.replace(/\\r\\n|\\n/g, '\n')))
    .join('')
}
export function safeLink(value?: string) {
  if (!value) return undefined
  try {
    const parsed = new URL(value)
    return ['https:', 'http:'].includes(parsed.protocol) ? value : undefined
  } catch {
    return undefined
  }
}

/** 仅移动最近正文容器；页面级阅读为固定顶栏留出空间。 */
export function scrollKnowledgeTarget(target: HTMLElement, container?: HTMLElement) {
  let pane = container || target.parentElement
  if (!container) {
    while (pane && pane !== document.scrollingElement) {
      if (/(auto|scroll)/.test(window.getComputedStyle(pane).overflowY) && pane.scrollHeight > pane.clientHeight) break
      pane = pane.parentElement
    }
  }
  if (pane && (container || pane !== document.scrollingElement)) {
    pane.scrollTop += target.getBoundingClientRect().top - pane.getBoundingClientRect().top - pane.clientTop - 12
  } else {
    const header = target.closest('.la-shell')?.querySelector('.la-header')
    const inset = header?.getBoundingClientRect().bottom || 0
    window.scrollTo({ top: window.scrollY + target.getBoundingClientRect().top - inset - 12 })
  }
}

