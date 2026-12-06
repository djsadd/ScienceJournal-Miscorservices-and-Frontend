import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, ApiError } from '../../api/client'
import type { AIReviewContext, AIReviewLinks, AIReviewStage, AIReviewStreamEvent } from '../../api/client'
import MarkdownLite from '../../shared/components/MarkdownLite'
import './reviewAssistant.css'
import { formatReviewRecommendation } from '../../shared/labels'
import {
  COMMENT_SECTIONS, insertionText, parseAnalysis,
  type AssistantRecommendation, type AssistantSection, type CriterionKey,
} from './reviewAssistant'

type Status = 'idle' | 'running' | 'done' | 'stopped' | 'error'

type StoredReview = { id: number; status: string; review_text: string | null; created_at: string; completed_at: string | null }

const STAGES: { key: AIReviewStage; label: string }[] = [
  { key: 'extract', label: 'Материалы' },
  { key: 'links', label: 'Ссылки и DOI' },
  { key: 'analysis', label: 'Чтение рукописи' },
  { key: 'writing', label: 'Анализ' },
]

const LINK_STATUS: Record<string, string> = {
  not_found: 'не найден', broken: 'ошибка', unreachable: 'не отвечает',
}

type Props = {
  articleId: number
  lang: 'ru' | 'en' | 'kz'
  currentRecommendation: string
  onInsert: (target: CriterionKey | 'comments', text: string) => void
  onInsertAllCriteria: (values: Partial<Record<CriterionKey, string>>) => void
  onPickRecommendation: (value: AssistantRecommendation) => void
}

const withoutType = <T extends { type: string }>(event: T): Omit<T, 'type'> => {
  const copy: Partial<T> = { ...event }
  delete copy.type
  return copy as Omit<T, 'type'>
}

const formatElapsed = (ms: number) => {
  const s = Math.max(0, Math.round(ms / 1000))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

function ScoreMeter({ score }: { score: number | null }) {
  if (score === null) return <span className="ra-score ra-score--none" title="Недостаточно данных для оценки">нет оценки</span>
  return (
    <span className={`ra-score ra-score--${score <= 2 ? 'low' : score === 3 ? 'mid' : 'high'}`} aria-label={`Оценка ${score} из 5`}>
      <span className="ra-score__bar" aria-hidden="true">
        {[1, 2, 3, 4, 5].map((n) => <i key={n} className={n <= score ? 'is-on' : ''} />)}
      </span>
      {score}/5
    </span>
  )
}

export default function ReviewAssistantPanel({
  articleId, lang, currentRecommendation, onInsert, onInsertAllCriteria, onPickRecommendation,
}: Props) {
  const [status, setStatus] = useState<Status>('idle')
  const [stage, setStage] = useState<AIReviewStage | null>(null)
  const [stageLabel, setStageLabel] = useState('')
  const [context, setContext] = useState<AIReviewContext | null>(null)
  const [links, setLinks] = useState<AIReviewLinks | null>(null)
  const [text, setText] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [startedAt, setStartedAt] = useState<number | null>(null)
  const [now, setNow] = useState(Date.now())
  const [restoredAt, setRestoredAt] = useState<string | null>(null)
  const [follow, setFollow] = useState(true)
  const [copied, setCopied] = useState(false)
  const [inserted, setInserted] = useState<string | null>(null)

  const abortRef = useRef<AbortController | null>(null)
  const bufferRef = useRef('')
  const frameRef = useRef<number | null>(null)
  const bodyRef = useRef<HTMLDivElement | null>(null)

  const finished = status === 'done' || status === 'stopped' || status === 'error' || (status === 'idle' && !!text)
  const { preamble, sections } = useMemo(() => parseAnalysis(text, finished), [text, finished])
  const criteria = sections.filter((s) => s.isCriterion && s.complete)
  const recommendation = sections.find((s) => s.key === 'recommendation')?.recommendation ?? null
  const writingKey = status === 'running' ? sections[sections.length - 1]?.key : null

  // Restore the latest finished analysis of this article.
  useEffect(() => {
    let alive = true
    api.get<StoredReview[]>('/ai-reviews', { params: { article_id: articleId, limit: 5 } })
      .then((items) => {
        const last = items.find((item) => item.status === 'completed' && item.review_text?.includes('## ['))
        if (!alive || !last || abortRef.current) return
        setText(last.review_text || '')
        setRestoredAt(last.completed_at || last.created_at)
      })
      .catch(() => { /* history is optional */ })
    return () => { alive = false }
  }, [articleId])

  useEffect(() => () => abortRef.current?.abort(), [])

  useEffect(() => {
    if (status !== 'running') return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [status])

  // Keep the newest text in view while the user has not scrolled away.
  useEffect(() => {
    const el = bodyRef.current
    if (!el || !follow || status !== 'running') return
    if (el.scrollHeight > el.clientHeight + 4) el.scrollTop = el.scrollHeight
  }, [text, follow, status])

  const flush = useCallback(() => {
    frameRef.current = null
    const chunk = bufferRef.current
    bufferRef.current = ''
    if (chunk) setText((current) => current + chunk)
  }, [])

  const handleEvent = useCallback((event: AIReviewStreamEvent) => {
    switch (event.type) {
      case 'stage':
        setStage(event.stage)
        setStageLabel(event.label)
        break
      case 'context':
        setContext(withoutType(event))
        break
      case 'links':
        setLinks(withoutType(event))
        break
      case 'delta':
        bufferRef.current += event.text
        if (frameRef.current === null) frameRef.current = window.requestAnimationFrame(flush)
        break
      case 'completed':
        flush()
        setStatus('done')
        break
      case 'error':
        flush()
        setError(event.message)
        setStatus('error')
        break
      default:
        break
    }
  }, [flush])

  const start = async () => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    bufferRef.current = ''
    setText('')
    setError(null)
    setContext(null)
    setLinks(null)
    setStage(null)
    setRestoredAt(null)
    setFollow(true)
    setStatus('running')
    setStartedAt(Date.now())
    setNow(Date.now())
    try {
      await api.streamAIReview({ article_id: articleId, language: lang === 'kz' ? 'kk' : lang }, handleEvent, controller.signal)
      setStatus((current) => (current === 'running' ? 'done' : current))
    } catch (e) {
      if (controller.signal.aborted) return
      flush()
      setError(e instanceof ApiError ? e.message : e instanceof Error ? e.message : 'Связь с сервисом прервалась')
      setStatus('error')
    } finally {
      if (abortRef.current === controller) abortRef.current = null
    }
  }

  const stop = () => {
    abortRef.current?.abort()
    abortRef.current = null
    flush()
    setStatus('stopped')
  }

  const copyAll = async () => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch { /* clipboard unavailable */ }
  }

  const insert = (section: AssistantSection, target: CriterionKey | 'comments') => {
    onInsert(target, insertionText(section))
    setInserted(`${section.key}:${target}`)
    window.setTimeout(() => setInserted((current) => (current === `${section.key}:${target}` ? null : current)), 1800)
  }

  const insertAll = () => {
    const values: Partial<Record<CriterionKey, string>> = {}
    criteria.forEach((section) => { values[section.key as CriterionKey] = insertionText(section) })
    onInsertAllCriteria(values)
    setInserted('all')
    window.setTimeout(() => setInserted(null), 1800)
  }

  const jumpTo = (key: string) => {
    const el = document.getElementById(`ra-section-${key}`)
    if (!el) return
    setFollow(false)
    el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  const onScroll = () => {
    const el = bodyRef.current
    if (!el || status !== 'running') return
    setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 80)
  }

  const running = status === 'running'
  const hasResult = !!text
  const elapsed = startedAt ? formatElapsed(now - startedAt) : null
  const currentStage = stage ? STAGES.findIndex((s) => s.key === stage) : -1
  const linkProblems = links?.problems ?? []
  const linksOk = (links?.counts.ok ?? 0) + (links?.counts.redirect ?? 0)

  return (
    <aside className={`ra${running ? ' ra--running' : ''}`} aria-labelledby="ra-title" aria-busy={running}>
      <header className="ra__head">
        <div className="ra__heading">
          <h2 id="ra-title">Помощник рецензента</h2>
          <p>
            Читает текст, таблицы, рисунки, графики и список литературы, проверяет DOI и ссылки.
            Черновик анализа нужно проверить, решение остаётся за вами.
          </p>
        </div>
        <div className="ra__head-actions">
          {running ? (
            <button className="button button--ghost ra__stop" type="button" onClick={stop}>Остановить</button>
          ) : (
            <button className="button button--primary" type="button" onClick={start}>
              {hasResult ? 'Проанализировать заново' : 'Проанализировать рукопись'}
            </button>
          )}
        </div>
      </header>

      {(running || stage) && (
        <ol className="ra-steps" aria-label="Ход анализа">
          {STAGES.map((step, index) => {
            const isCurrent = running && index === currentStage
            const isDone = status === 'done' || index < currentStage
            return (
              <li key={step.key} className={`ra-steps__item${isCurrent ? ' is-current' : ''}${isDone ? ' is-done' : ''}`}>
                <span className="ra-steps__dot" aria-hidden="true">{isDone ? '✓' : index + 1}</span>
                <span>{step.label}</span>
              </li>
            )
          })}
        </ol>
      )}

      {running && (
        <p className="ra__status" role="status">
          <span className="ra__pulse" aria-hidden="true" />
          {stageLabel || 'Подключаемся к сервису'}
          {elapsed && <span className="ra__elapsed">{elapsed}</span>}
        </p>
      )}

      {context && (
        <dl className="ra-facts" aria-label="Что увидела модель">
          {context.pages ? <div><dt>Страниц</dt><dd>{context.pages}</dd></div> : null}
          <div><dt>Слов</dt><dd>{context.words.toLocaleString('ru-RU')}</dd></div>
          <div><dt>Таблиц</dt><dd>{context.tables}</dd></div>
          <div><dt>Рисунков</dt><dd>{context.figures}</dd></div>
          {context.charts ? <div><dt>Диаграмм</dt><dd>{context.charts}</dd></div> : null}
          <div><dt>Источников</dt><dd>{context.references}</dd></div>
          <div><dt>DOI</dt><dd>{context.dois}</dd></div>
        </dl>
      )}
      {context && (context.pdf_attached || context.images_sent > 0) && (
        <p className="ra__note">
          {context.pdf_attached
            ? 'PDF передан модели целиком: она видит страницы так, как они свёрстаны, вместе с рисунками и формулами.'
            : `Модели переданы изображения рисунков: ${context.images_sent}.`}
        </p>
      )}
      {context?.warnings.map((warning) => <p className="ra__warning" key={warning}>{warning}</p>)}

      {links && links.checked > 0 && (
        <details className={`ra-links${linkProblems.length ? ' ra-links--problems' : ''}`}>
          <summary>
            Проверено ссылок: {links.checked}. Найдено: {linksOk}
            {linkProblems.length ? `, с проблемами: ${linkProblems.length}` : ', проблем нет'}
            {links.counts.restricted ? `, закрыто для проверки: ${links.counts.restricted}` : ''}
          </summary>
          {linkProblems.length > 0 && (
            <ul>
              {linkProblems.map((problem) => (
                <li key={problem.target}>
                  <span className="ra-links__kind">{problem.kind === 'doi' ? 'DOI' : 'URL'}</span>
                  <a
                    href={problem.kind === 'doi' ? `https://doi.org/${problem.target}` : problem.target}
                    target="_blank" rel="noreferrer noopener"
                  >{problem.target}</a>
                  <span className="ra-links__status">
                    {LINK_STATUS[problem.status] || problem.status}{problem.http_status ? `, HTTP ${problem.http_status}` : ''}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </details>
      )}

      {error && (
        <div className="ra__error" role="alert">
          <strong>Анализ не завершён.</strong> {error}
          {hasResult ? ' Уже полученная часть сохранена ниже.' : ' Попробуйте запустить анализ ещё раз.'}
        </div>
      )}
      {status === 'stopped' && <p className="ra__note">Анализ остановлен. Полученная часть доступна ниже.</p>}

      {sections.length > 0 && (
        <nav className="ra-toc" aria-label="Разделы анализа">
          {sections.map((section) => (
            <button
              key={section.key}
              type="button"
              className={`ra-toc__item${writingKey === section.key ? ' is-writing' : ''}${section.score !== null && section.score <= 2 ? ' is-weak' : ''}`}
              onClick={() => jumpTo(section.key)}
            >
              {section.title}
              {section.score !== null && <b>{section.score}</b>}
            </button>
          ))}
        </nav>
      )}

      {hasResult && (
        <div className="ra__body" ref={bodyRef} onScroll={onScroll}>
          {restoredAt && !running && (
            <p className="ra__note">Последний анализ от {new Date(restoredAt).toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' })}.</p>
          )}
          {preamble && <MarkdownLite text={preamble} className="ra-preamble" />}
          {sections.map((section) => (
            <section
              key={section.key}
              id={`ra-section-${section.key}`}
              className={`ra-section${writingKey === section.key ? ' is-writing' : ''}${section.isCriterion ? ' ra-section--criterion' : ''}`}
            >
              <header className="ra-section__head">
                <h3>{section.title}</h3>
                {section.isCriterion && section.complete && <ScoreMeter score={section.score} />}
              </header>

              {section.key === 'recommendation' ? (
                <>
                  <div className="ra-verdicts" role="group" aria-label="Итоговая рекомендация">
                    {(['accept', 'major_revision', 'reject'] as const).map((value) => (
                      <button
                        key={value}
                        type="button"
                        className={`ra-verdict ra-verdict--${value}${recommendation === value ? ' is-suggested' : ''}${currentRecommendation === value ? ' is-selected' : ''}`}
                        onClick={() => onPickRecommendation(value)}
                        aria-pressed={currentRecommendation === value}
                      >
                        <span>{formatReviewRecommendation(value, lang)}</span>
                        <small>
                          {currentRecommendation === value ? 'Ваш выбор' : recommendation === value ? 'Предлагает ИИ' : 'Выбрать'}
                        </small>
                      </button>
                    ))}
                  </div>
                  <MarkdownLite text={section.body.replace(/`(accept|major_revision|reject)`\.?/, '').trim()} />
                </>
              ) : (
                <>
                  <MarkdownLite text={section.isCriterion ? section.observations : section.body} />
                  {section.isCriterion && section.remark && (
                    <blockquote className="ra-remark">
                      <span className="ra-remark__label">Предлагаемое замечание</span>
                      {section.remark}
                    </blockquote>
                  )}
                </>
              )}

              {section.complete && (section.isCriterion || COMMENT_SECTIONS.has(section.key)) && (
                <div className="ra-section__actions">
                  {section.isCriterion && (
                    <button className="ra-insert" type="button" onClick={() => insert(section, section.key as CriterionKey)}>
                      {inserted === `${section.key}:${section.key}` ? 'Вставлено' : 'Вставить в критерий'}
                    </button>
                  )}
                  {COMMENT_SECTIONS.has(section.key) && (
                    <button className="ra-insert" type="button" onClick={() => insert(section, 'comments')}>
                      {inserted === `${section.key}:comments` ? 'Добавлено' : 'Добавить в комментарии'}
                    </button>
                  )}
                </div>
              )}
              {writingKey === section.key && <span className="ra-caret" aria-hidden="true" />}
            </section>
          ))}
          {running && sections.length === 0 && (
            <div className="ra-section is-writing"><MarkdownLite text={text} /><span className="ra-caret" aria-hidden="true" /></div>
          )}
        </div>
      )}

      {running && !hasResult && (
        <div className="ra-skeleton" aria-hidden="true"><i /><i /><i /></div>
      )}

      {running && !follow && (
        <button className="ra__follow" type="button" onClick={() => { setFollow(true); const el = bodyRef.current; if (el) el.scrollTop = el.scrollHeight }}>
          К новому тексту
        </button>
      )}

      {hasResult && !running && (
        <footer className="ra__foot">
          <button className="button button--ghost button--compact" type="button" onClick={copyAll}>
            {copied ? 'Скопировано' : 'Скопировать анализ'}
          </button>
          {criteria.length > 0 && (
            <button className="button button--primary button--compact" type="button" onClick={insertAll}>
              {inserted === 'all' ? 'Критерии заполнены' : `Заполнить критерии (${criteria.length})`}
            </button>
          )}
        </footer>
      )}
    </aside>
  )
}
