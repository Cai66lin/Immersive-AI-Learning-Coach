import { useEffect, useState } from 'react'
import { learningAgent } from '@/services/learningAgent'
import { useLearningAgentStore } from '@/store/learningAgentStore'
import type { ModelRole, ModelSettings } from '@/store/learningAgentStore/types'

const roles: Record<ModelRole, string> = {
  guide: '目标引导',
  analyse: '资料分析',
  route: '路线规划',
  teach: '教学互动',
}

/** 本课只展示自己的冻结记录，不用全局默认冒充实际执行方案。 */
export default function CourseModelPlan() {
  const { course, busy, applyModelPlan } = useLearningAgentStore()
  const [latest, setLatest] = useState<ModelSettings | null>(null),
    [notice, setNotice] = useState('')
  useEffect(() => {
    let active = true
    void learningAgent
      .settings()
      .then(value => {
        if (active) setLatest(value)
      })
      .catch(() => {
        if (active) setNotice('最新模型方案读取失败，请重试。')
      })
    return () => {
      active = false
    }
  }, [])
  if (!course) return null
  return (
    <section className="space-y-3" aria-label="本课程实际方案">
      <h3>本课程实际方案</h3>
      {(Object.keys(roles) as ModelRole[]).map(role => {
        const row = course.model_plan?.roles[role],
          runtime = row?.runtime_profile?.runtime
        return (
          <div key={role} className="text-sm">
            <strong>{roles[role]}</strong>
            <p>{row ? row.provider_name + ' · ' + row.model : '未记录，无法核实实际模型'}</p>
            {runtime ? (
              <p>
                本课预算：上下文{runtime.context_tokens}／输出{runtime.request_output_tokens}／等待
                {runtime.read_timeout_seconds}秒；思考
                {runtime.thinking === null ? '跟随模型' : runtime.thinking ? '开启' : '关闭'}
              </p>
            ) : (
              <p>参数记录缺失</p>
            )}
          </div>
        )
      })}
      <details>
        <summary>应用最新方案到后续活动</summary>
        {latest?.learning_plan &&
          (Object.keys(roles) as ModelRole[]).map(role => (
            <p key={role}>
              {roles[role]}：{latest.learning_plan!.roles[role].provider_name} ·{' '}
              {latest.learning_plan!.roles[role].model}
            </p>
          ))}
        <p>当前活动保存后，后续活动使用新方案。</p>
        <button
          disabled={
            busy ||
            (course.readonly && course.readonly_reason !== 'model_changed') ||
            !course.model_switch_available ||
            !latest?.learning_plan_revision
          }
          onClick={() => {
            if (
              latest?.learning_plan_revision &&
              confirm('将上方模型方案应用到后续学习活动？')
            )
              void applyModelPlan(latest.learning_plan_revision)
          }}
        >
          对后续活动应用最新方案
        </button>
        {course.model_plan_pending && <p role="status">方案已记录，等待当前活动收尾。</p>}
        {!course.model_switch_available && <p>请先等待当前请求结束，再切换模型方案。</p>}
      </details>
      {notice && <p role="status">{notice}</p>}
    </section>
  )
}
