import type { Answer, Course } from '@/store/learningAgentStore/types'

export default function CourseFramework({
  course,
  answer,
  edit,
  action,
  disabled,
}: {
  course: Course
  answer: Answer
  edit: (answer: Answer) => void
  action: (kind: string, extra?: Record<string, unknown>) => Promise<void>
  disabled: boolean
}) {
  const framework = course.framework
  if (!framework) return null
  return (
    <section className="la-activity la-framework" aria-label="完整课程框架">
      <p className="la-eyebrow">课程准备完成 · 先确认整体，再进入学习</p>
      <h1>这门课将怎样一步步学会</h1>
      <p>
        {framework.source_count} 份来源 · {framework.units.length} 个单元 ·{' '}
        {framework.covered_concepts} 个已归属知识点
      </p>
      <ol>
        {framework.units.map(unit => (
          <li key={unit.number}>
            <h2>
              {unit.number}. {unit.title}
            </h2>
            <p>{unit.objective}</p>
            <small>
              {unit.prerequisite_units.length
                ? `先修单元：${unit.prerequisite_units.join('、')}`
                : '可作为起点'}{' '}
              · {unit.source_ids.length} 份来源
            </small>
            {!!unit.teaching_supplements.length && (
              <p>教学补充：{unit.teaching_supplements.join('；')}</p>
            )}
          </li>
        ))}
      </ol>
      <details>
        <summary>查看覆盖说明与调整框架</summary>
        <p>{framework.coverage_note}</p>
        <p>调整顺序、拆合单元或讲解深浅会复用现有分析；更换来源请另建课程。</p>
        <textarea
          aria-label="课程框架调整要求"
          placeholder="希望调整什么，例如先补基础、拆分某个单元或增加示例走读"
          value={answer.text || ''}
          disabled={disabled}
          onChange={event => edit({ text: event.target.value })}
        />
        <button
          type="button"
          disabled={disabled || !answer.text?.trim()}
          onClick={() =>
            void action('revise_framework', {
              framework_revision: framework.revision,
              instruction: answer.text,
            })
          }
        >
          调整后重新确认
        </button>
      </details>
      <button
        type="button"
        className="la-primary"
        disabled={disabled}
        onClick={() =>
          void action('confirm_framework', {
            framework_revision: framework.revision,
          })
        }
      >
        确认框架，开始学习
      </button>
    </section>
  )
}
