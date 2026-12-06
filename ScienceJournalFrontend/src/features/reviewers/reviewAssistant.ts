/** Parse the streamed AI analysis (`## [key] Title` sections) into parts the UI can use. */

export const CRITERION_KEYS = [
  'importance_applicability', 'novelty_application', 'originality', 'innovation_product',
  'results_significance', 'coherence', 'style_quality', 'editorial_compliance',
] as const

export type CriterionKey = typeof CRITERION_KEYS[number]
export type AssistantRecommendation = 'accept' | 'major_revision' | 'reject'

export const SECTION_TITLES: Record<string, string> = {
  overview: 'Общая характеристика',
  materials: 'Таблицы, рисунки и графики',
  references: 'Литература и ссылки',
  importance_applicability: 'Важность и применимость',
  novelty_application: 'Новизна и применение',
  originality: 'Оригинальность',
  innovation_product: 'Новый процесс, услуга или продукт',
  results_significance: 'Значимость результатов',
  coherence: 'Логичность и связность',
  style_quality: 'Научный стиль и язык',
  editorial_compliance: 'Требования редакции',
  strengths: 'Сильные стороны',
  questions: 'Вопросы к автору',
  recommendation: 'Предварительная рекомендация',
}

/** Sections whose text is useful in the general comments field. */
export const COMMENT_SECTIONS = new Set(['overview', 'materials', 'references', 'questions'])

export type AssistantSection = {
  key: string
  title: string
  body: string
  /** Body without the score line and the suggested remark. */
  observations: string
  score: number | null
  remark: string
  recommendation: AssistantRecommendation | null
  /** Up to three key reasons behind the recommendation. */
  reasons: string[]
  complete: boolean
  isCriterion: boolean
}

const HEADING_RE = /^##\s*\[([a-z_]+)\]\s*(.*)$/
const SCORE_LINE_RE = /^\**\s*[\p{L}\s]{0,24}:?\s*\**\s*(\d)\s*\/\s*5\b|^\**\s*[\p{L}\s]{1,24}:\s*\**\s*[—–-]\s*\**\s*$/u

export function parseAnalysis(text: string, finished: boolean) {
  const lines = text.replace(/\r\n/g, '\n').split('\n')
  const preamble: string[] = []
  const raw: { key: string; title: string; lines: string[] }[] = []
  for (const line of lines) {
    const match = HEADING_RE.exec(line.trim())
    if (match) raw.push({ key: match[1], title: match[2].trim(), lines: [] })
    else if (raw.length) raw[raw.length - 1].lines.push(line)
    else preamble.push(line)
  }

  const sections: AssistantSection[] = raw.map((section, index) => {
    const body = section.lines.join('\n').trim()
    const bodyLines = body.split('\n')
    let score: number | null = null
    const firstLine = bodyLines.findIndex((l) => l.trim())
    const scoreMatch = firstLine >= 0 ? SCORE_LINE_RE.exec(bodyLines[firstLine].trim()) : null
    if (scoreMatch) {
      score = scoreMatch[1] ? Math.min(5, Math.max(1, Number(scoreMatch[1]))) : null
      bodyLines.splice(firstLine, 1)
    }
    const remark = bodyLines.filter((l) => l.trim().startsWith('>')).map((l) => l.trim().replace(/^>\s?/, '')).join(' ').trim()
    const observations = bodyLines.filter((l) => !l.trim().startsWith('>')).join('\n').trim()
    const code = /`(accept|major_revision|reject)`/.exec(body)
    let reasons: string[] = []
    if (section.key === 'recommendation') {
      const rest = body.replace(/`(accept|major_revision|reject)`[.:]?/, '').trim()
      const item = /^(\d+[.)]|[-*•])\s+/
      reasons = rest.split('\n').map((l) => l.trim()).filter((l) => item.test(l)).map((l) => l.replace(item, ''))
      if (!reasons.length && rest) reasons = rest.replace(/^[—–-]\s*/, '').split(/(?<=[.!?])\s+/).filter(Boolean)
      reasons = reasons.slice(0, 3)
    }
    return {
      key: section.key,
      title: SECTION_TITLES[section.key] || section.title || section.key,
      body,
      observations,
      score,
      remark,
      recommendation: section.key === 'recommendation' && code ? (code[1] as AssistantRecommendation) : null,
      reasons,
      complete: finished || index < raw.length - 1,
      isCriterion: (CRITERION_KEYS as readonly string[]).includes(section.key),
    }
  })

  return { preamble: preamble.join('\n').trim(), sections }
}

/** Markdown → plain text for the review form fields. */
export function toPlainText(markdown: string): string {
  return markdown
    .split('\n')
    .filter((line) => !/^\s*\|?\s*:?-{2,}/.test(line))
    .map((line) => line
      .replace(/^#{1,6}\s+/, '')
      .replace(/^>\s?/, '')
      .replace(/^\|(.*)\|$/, (_, row: string) => row.split('|').map((c) => c.trim()).join(' — '))
      .replace(/\*\*([^*]+)\*\*/g, '$1')
      .replace(/\*([^*\s][^*]*)\*/g, '$1')
      .replace(/`([^`]+)`/g, '$1')
      .replace(/\[([^\]]+)\]\((https?:[^)]+)\)/g, '$1 ($2)')
      .replace(/^\s*[-*•]\s+/, '— '))
    .join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

/** What goes into a form field: the suggested remark, or the whole section as plain text. */
export function insertionText(section: AssistantSection): string {
  return section.remark || toPlainText(section.observations || section.body)
}

export type AssistantTab = 'summary' | 'criteria' | 'materials'

export function tabOf(key: string): AssistantTab {
  if ((CRITERION_KEYS as readonly string[]).includes(key)) return 'criteria'
  if (key === 'materials' || key === 'references') return 'materials'
  return 'summary'
}
