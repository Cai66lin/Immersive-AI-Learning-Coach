import type { Activity as ActivityType, Answer, KnowledgeSummaryDraft } from '@/store/learningAgentStore/types'
import Content from './Content'
import KnowledgeSummary from './KnowledgeSummary.tsx'

export default function Activity({
  activity,
  answer,
  edit,
  submit,
  disabled,
  readonly = false,
  reviewRound = false,
  reviewStage,
  summary,
}: {
  activity: ActivityType
  answer: Answer
  edit: (value: Answer) => void
  submit: (value?: Answer) => void
  disabled: boolean
  readonly?: boolean
  reviewRound?: boolean
  reviewStage?: string
  summary?: KnowledgeSummaryDraft | null
}) {
  if (summary && ['summary', 'unit_complete'].includes(activity.kind))
    return <KnowledgeSummary draft={summary} answer={answer} edit={edit} submit={submit}
      disabled={disabled} readonly={readonly} />
  const textInput = activity.kind === 'practice'
  const needsChoice = activity.kind === 'choice'
  return (
    <article className="la-activity">
      <p className="la-eyebrow">
        {{
          lesson: '先把知识学清楚',
          example: '看一个完整例子',
          choice: '做一个小选择',
          practice: '从模仿走向应用',
          feedback: '反馈与下一步',
          summary: '把书读薄',
          unit_complete: '带着方法继续',
          unit_boundary: '本单元已完成',
        }[activity.kind] || '学习活动'}
      </p>
      <h1>{activity.title}</h1>
      <Content text={activity.body} />
      {activity.selection_feedback && (
        <p role="status">
          你选择了 {activity.selection_feedback.selected}。
          {activity.selection_feedback.is_correct ? '判断正确。' : `正确选项：${activity.selection_feedback.correct}。`}
        </p>
      )}
      {activity.kind === 'unit_boundary' && activity.next_unit_title && <p>下一单元：{activity.next_unit_title}</p>}
      {needsChoice && (
        <fieldset disabled={disabled || readonly}>
          <legend className="la-sr">选择最符合的一项</legend>
          {activity.options?.map(option => (
            <label
              key={option.id}
              className={`la-option ${answer.selected === option.id ? 'la-selected' : ''}`}
            >
              <input
                type="radio"
                name={activity.id}
                checked={answer.selected === option.id}
                onChange={() => edit({ ...answer, selected: option.id })}
              />
              <span>
                {option.label}
                {option.description && <small>{option.description}</small>}
              </span>
            </label>
          ))}
        </fieldset>
      )}
      {textInput && (
        <label className="la-answer">
          {activity.answer_prompt ||
            (activity.kind === 'summary'
              ? '结合自己的练习，归纳条件、方法和常见错误'
              : '写下你的应用思路、改动或答案')}
          <textarea
            rows={6}
            value={answer.text || ''}
            disabled={disabled || readonly}
            onChange={event => edit({ ...answer, text: event.target.value })}
          />
        </label>
      )}
      {activity.hint && (
        <details>
          <summary>需要一点提示</summary>
          <Content text={activity.hint} />
        </details>
      )}
      {!readonly && !textInput && !needsChoice && !['unit_boundary', 'unit_complete'].includes(activity.kind) && !reviewRound && (
        <details>
          <summary>补充回答或提问（可选）</summary>
          <label className="la-answer">
            你的补充
            <textarea rows={3} value={answer.text || ''} disabled={disabled}
              onChange={event => edit({ ...answer, text: event.target.value })} />
          </label>
        </details>
      )}
      {!readonly && !(reviewRound && activity.kind === 'feedback') && (
        <details>
          <summary>换讲法的方向（可选）</summary>
          <label className="la-answer">
            希望怎样调整
            <textarea rows={2} value={answer.help_direction || ''} disabled={disabled}
              placeholder="例如：用一个更贴近实际工作的例子"
              onChange={event => edit({ ...answer, help_direction: event.target.value })} />
          </label>
        </details>
      )}
      {!readonly && (
        <div className="la-actions">
          <button
            className="la-primary"
            disabled={
              disabled || (needsChoice && !answer.selected) || (textInput && !answer.text?.trim())
            }
            onClick={() => submit({ ...answer, action: activity.kind === 'unit_boundary'
              ? activity.next_unit_title ? 'next_unit' : 'complete_course' : 'continue' })}
          >
            {needsChoice || textInput
              ? '提交，听听教练的反馈'
              : reviewRound && activity.kind === 'feedback'
                ? reviewStage === 'help'
                  ? '回到复习题'
                  : '完成本次复习'
                : activity.kind === 'unit_boundary'
                  ? activity.next_unit_title ? '进入下一单元' : '完成本课'
                : activity.kind === 'unit_complete'
                  ? '确认本单元'
                  : '理解了，继续'}
          </button>
          {(textInput || needsChoice || reviewRound) && (
            <button
              disabled={disabled}
              onClick={() =>
                submit({ ...answer, action: reviewRound ? 'defer' : 'skip' })
              }
            >
              {reviewRound ? '稍后复习' : '跳过本题'}
            </button>
          )}
          {reviewRound && activity.kind === 'feedback' && reviewStage !== 'help' && (
            <button disabled={disabled} onClick={() => submit({ action: 'practice' })}>
              再练一次
            </button>
          )}
          {(textInput || needsChoice) && !reviewRound && (
            <button disabled={disabled} onClick={() => submit({ ...answer, action: 'difficulty' })}>太难了</button>
          )}
          {!(reviewRound && activity.kind === 'feedback') && (
            <button
              disabled={disabled}
              onClick={() =>
                submit({
                  ...answer,
                  action: 'help',
                  help_direction: answer.help_direction?.trim() || '希望换一种解释或例子',
                })
              }
            >
              换个讲法
            </button>
          )}
        </div>
      )}
    </article>
  )
}
