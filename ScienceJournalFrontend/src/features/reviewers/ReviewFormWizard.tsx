import { useEffect, useRef } from 'react'
import { CRITERION_KEYS, type CriterionKey } from './reviewAssistant'
import { REVIEW_STEPS, isStepFilled, stepTitle, type ReviewDraft } from './reviewSteps'
import './reviewFormWizard.css'

const VERDICTS = [
  { value: 'accept', label: 'Принять', hint: 'Статью можно публиковать' },
  { value: 'major_revision', label: 'Доработать', hint: 'Нужны исправления автора' },
  { value: 'reject', label: 'Отклонить', hint: 'Статью не публиковать' },
] as const

type Props = {
  draft: ReviewDraft
  onChange: (key: keyof ReviewDraft, value: string) => void
  step: number
  onStep: (index: number) => void
  readOnly: boolean
  criterionQuestions: Record<CriterionKey, string>
  commentsLabel: string
}

export default function ReviewFormWizard({ draft, onChange, step, onStep, readOnly, criterionQuestions, commentsLabel }: Props) {
  const current = REVIEW_STEPS[step]
  const chipsRef = useRef<HTMLDivElement | null>(null)
  const filled = REVIEW_STEPS.filter((s) => isStepFilled(draft, s)).length
  const isLast = step === REVIEW_STEPS.length - 1

  // Keep the active step chip visible when the list scrolls horizontally.
  useEffect(() => {
    const chip = chipsRef.current?.querySelector<HTMLElement>(`[data-step="${current}"]`)
    chip?.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'smooth' })
  }, [current])

  const go = (index: number) => onStep(Math.max(0, Math.min(REVIEW_STEPS.length - 1, index)))

  return (
    <div className="rw">
      <div className="rw-steps">
        <div className="rw-steps__top">
          <span className="rw-steps__progress">Заполнено {filled} из {REVIEW_STEPS.length}</span>
          <span className="rw-steps__bar" aria-hidden="true"><i style={{ width: `${(filled / REVIEW_STEPS.length) * 100}%` }} /></span>
        </div>
        <div className="rw-steps__chips" ref={chipsRef} role="tablist" aria-label="Разделы рецензии">
          {REVIEW_STEPS.map((s, index) => {
            const done = isStepFilled(draft, s)
            return (
              <button
                key={s}
                data-step={s}
                type="button"
                role="tab"
                aria-selected={index === step}
                className={`rw-chip${index === step ? ' is-active' : ''}${done ? ' is-done' : ''}`}
                onClick={() => go(index)}
              >
                <span className="rw-chip__mark" aria-hidden="true">{done ? '✓' : s === 'final' ? '★' : index === 0 ? '✎' : index}</span>
                {stepTitle(s)}
              </button>
            )
          })}
        </div>
      </div>

      <div className="rw-card" role="tabpanel">
        {current === 'final' ? (
          <>
            <div className="rw-card__head">
              <span className="rw-card__num">Итог</span>
              <h3>Итоговая рекомендация</h3>
            </div>
            <div className="rw-verdicts" role="radiogroup" aria-label="Итоговая рекомендация">
              {VERDICTS.map(({ value, label, hint }) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={draft.recommendation === value}
                  disabled={readOnly}
                  className={`rw-verdict rw-verdict--${value}${draft.recommendation === value ? ' is-selected' : ''}`}
                  onClick={() => onChange('recommendation', value)}
                >
                  <span>{label}</span>
                  <small>{hint}</small>
                </button>
              ))}
            </div>
            <h4 className="rw-summary__title">Проверьте рецензию перед отправкой</h4>
            <ul className="rw-summary">
              {REVIEW_STEPS.slice(0, -1).map((s, index) => {
                const done = isStepFilled(draft, s)
                return (
                  <li key={s} className={done ? 'is-done' : ''}>
                    <button type="button" onClick={() => go(index)}>
                      <span className="rw-summary__mark" aria-hidden="true">{done ? '✓' : '!'}</span>
                      <span className="rw-summary__name">{stepTitle(s)}</span>
                      <span className="rw-summary__state">{done ? `${draft[s as keyof ReviewDraft].trim().length} симв.` : 'не заполнено'}</span>
                    </button>
                  </li>
                )
              })}
            </ul>
          </>
        ) : (
          <>
            <div className="rw-card__head">
              <span className="rw-card__num">{current === 'comments' ? 'Общее' : `Критерий ${step} из ${CRITERION_KEYS.length}`}</span>
              <h3>{stepTitle(current)}</h3>
            </div>
            <label className="rw-card__question" htmlFor={`review-field-${current}`}>
              {current === 'comments' ? commentsLabel : criterionQuestions[current]}
            </label>
            <textarea
              id={`review-field-${current}`}
              className="text-input review-field rw-card__input"
              rows={12}
              placeholder={current === 'comments'
                ? 'Общее впечатление о статье, главные замечания и пожелания автору'
                : 'Ваша оценка и замечания по этому критерию'}
              value={draft[current]}
              onChange={(e) => onChange(current, e.target.value)}
              disabled={readOnly}
              autoFocus={false}
            />
            <div className="rw-card__meta">
              <span>{draft[current].trim().length} символов</span>
              {!readOnly && <span>Текст из ИИ-помощника можно вставить кнопкой «Вставить» справа</span>}
            </div>
          </>
        )}
      </div>

      <div className="rw-nav">
        <button className="button button--ghost" type="button" onClick={() => go(step - 1)} disabled={step === 0}>
          Назад
        </button>
        <span className="rw-nav__pos">{step + 1} / {REVIEW_STEPS.length}</span>
        <button className="button button--primary" type="button" onClick={() => go(step + 1)} disabled={isLast}>
          {step === REVIEW_STEPS.length - 2 ? 'К итогу' : 'Далее'}
        </button>
      </div>
    </div>
  )
}
