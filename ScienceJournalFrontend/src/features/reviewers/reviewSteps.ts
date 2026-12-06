import { CRITERION_KEYS, SECTION_TITLES, type CriterionKey } from './reviewAssistant'

export const REVIEW_STEPS = ['comments', ...CRITERION_KEYS, 'final'] as const
export type ReviewStep = typeof REVIEW_STEPS[number]
export type ReviewDraft = Record<'comments' | 'recommendation' | CriterionKey, string>

export const stepTitle = (step: ReviewStep) =>
  step === 'comments' ? 'Комментарии' : step === 'final' ? 'Итог' : SECTION_TITLES[step]

export const isStepFilled = (draft: ReviewDraft, step: ReviewStep) =>
  step === 'final' ? ['accept', 'major_revision', 'reject'].includes(draft.recommendation) : !!draft[step].trim()
