import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, ApiError } from '../../api/client'
import type { AIReviewContext, AIReviewLinks, AIReviewStage, AIReviewStreamEvent } from '../../api/client'
import MarkdownLite from '../../shared/components/MarkdownLite'
import './reviewAssistant.css'
import {
  insertionText, parseAnalysis, tabOf,
  type AssistantRecommendation, type AssistantSection, type AssistantTab, type CriterionKey,
} from './reviewAssistant'

type Status = 'idle' | 'running' | 'done' | 'stopped' | 'error'

type StoredReview = { id: number; status: string; review_text: string | null; created_at: string; completed_at: string | null }

const STAGES: AIReviewStage[] = ['extract', 'links', 'analysis', 'writing']

const VERDICTS: { value: AssistantRecommendation; label: string; hint: string }[] = [
  { value: 'accept', label: 'Принять', hint: 'Можно публиковать' },
  { value: 'major_revision', label: 'Доработать', hint: 'Нужны исправления' },
  { value: 'reject', label: 'Отклонить', hint: 'Не публиковать' },
]

const LINK_STATUS: Record<string, string> = {
  not_found: 'не найден', broken: 'ошибка', unreachable: 'не отвечает',
}

const WIDE_QUERY = '(min-width: 1280px)'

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

function useMediaQuery(query: string) {
  const [matches, setMatches] = useState(() => typeof window !== 'undefined' && window.matchMedia(query).matches)
  useEffect(() => {
    const media = window.matchMedia(query)
    const update = () => setMatches(media.matches)
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [query])
  return matches
}

function ScoreMeter({ score, compact }: { score: number | null; compact?: boolean }) {
  if (score === null) return <span className="ra-score ra-score--none" title="Недостаточно данных для оценки">—</span>
  return (
    <span className={`ra-score ra-score--${score <= 2 ? 'low' : score === 3 ? 'mid' : 'high'}`} aria-label={`Оценка ${score} из 5`}>
      {!compact && (
        <span className="ra-score__bar" aria-hidden="true">
          {[1, 2, 3, 4, 5].map((n) => <i key={n} className={n <= score ? 'is-on' : ''} />)}
        </span>
      )}
      {score}/5
    </span>
  )
}

export default function ReviewAssistantPanel({
  articleId, lang, currentRecommendation, onInsert, onInsertAllCriteria, onPickRecommendation,
}: Props) {
  const wide = useMediaQuery(WIDE_QUERY)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [collapsed, setCollapsed] = useState(false)
  const [tab, setTab] = useState<AssistantTab>('summary')
  const [tabPinned, setTabPinned] = useState(false)
  const [expanded, setExpanded] = useState<Set<string>>(new Set())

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

  const running = status === 'running'
  const finished = status === 'done' || status === 'stopped' || status === 'error' || (status === 'idle' && !!text)
  const { preamble, sections } = useMemo(() => parseAnalysis(text, finished), [text, finished])
  const byTab = (t: AssistantTab) => sections.filter((s) => tabOf(s.key) === t)
  const criteria = byTab('criteria')
  const readyCriteria = criteria.filter((s) => s.complete)
  const verdictSection = sections.find((s) => s.key === 'recommendation')
  const verdict = verdictSection?.recommendation ?? null
  const writingKey = running ? sections[sections.length - 1]?.key : null
  const scored = readyCriteria.filter((s) => s.score !== null)
  const average = scored.length ? scored.reduce((sum, s) => sum + (s.score ?? 0), 0) / scored.length : null
  const visible = wide ? !collapsed : drawerOpen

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
    if (!running) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [running])

  // While streaming, show the tab being written and open the criterion being written.
  useEffect(() => {
    if (!writingKey) return
    if (!tabPinned) setTab(tabOf(writingKey))
    if (tabOf(writingKey) === 'criteria') setExpanded(new Set([writingKey]))
  }, [writingKey, tabPinned])

  useEffect(() => {
    const el = bodyRef.current
    if (!el || !follow || !running) return
    if (el.scrollHeight > el.clientHeight + 4) el.scrollTop = el.scrollHeight
  }, [text, follow, running, tab])

  useEffect(() => {
    if (wide || !drawerOpen) return
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') setDrawerOpen(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [wide, drawerOpen])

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
        setTab('summary')
        setExpanded(new Set())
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
    setTab('summary')
    setTabPinned(false)
    setExpanded(new Set())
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

  const flashLabel = (id: string) => {
    setInserted(id)
    window.setTimeout(() => setInserted((current) => (current === id ? null : current)), 1800)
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
    flashLabel(`${section.key}:${target}`)
  }

  const insertAll = () => {
    const values: Partial<Record<CriterionKey, string>> = {}
    readyCriteria.forEach((section) => { values[section.key as CriterionKey] = insertionText(section) })
    onInsertAllCriteria(values)
    flashLabel('all')
  }

  const chooseTab = (next: AssistantTab) => {
    setTab(next)
    if (running) setTabPinned(next !== tabOf(writingKey || ''))
    if (bodyRef.current) bodyRef.current.scrollTop = 0
  }

  const toggle = (key: string) => setExpanded((current) => {
    const next = new Set(current)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    return next
  })

  const onScroll = () => {
    const el = bodyRef.current
    if (!el || !running) return
    setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 80)
  }

  const elapsed = startedAt ? formatElapsed(now - startedAt) : null
  const progress = stage ? (STAGES.indexOf(stage) + 1) / STAGES.length : 0
  const linkProblems = links?.problems ?? []
  const linksOk = (links?.counts.ok ?? 0) + (links?.counts.redirect ?? 0)
  const hasResult = !!text
  const verdictLabel = VERDICTS.find((v) => v.value === verdict)?.label

  const renderPlain = (section: AssistantSection, commentable: boolean) => (
    <section key={section.key} className={`ra-block${writingKey === section.key ? ' is-writing' : ''}`}>
      <div className="ra-block__head">
        <h3>{section.title}</h3>
        {commentable && section.complete && (
          <button className="ra-link-btn" type="button" onClick={() => insert(section, 'comments')}>
            {inserted === `${section.key}:comments` ? 'Добавлено' : 'В комментарии'}
          </button>
        )}
      </div>
      <MarkdownLite text={section.body} />
      {writingKey === section.key && <span className="ra-caret" aria-hidden="true" />}
    </section>
  )

  const renderVerdict = () => (
    <section className={`ra-verdict-card${verdict ? ` ra-verdict-card--${verdict}` : ''}${writingKey === 'recommendation' ? ' is-writing' : ''}`} aria-label="Итоговая рекомендация ИИ">
      <div className="ra-verdict-card__head">
        <h3>Итоговая рекомендация ИИ</h3>
        {verdictLabel && <span className="ra-verdict-card__pick">{verdictLabel}</span>}
      </div>
      <div className="ra-verdicts" role="group" aria-label="Выберите итоговую рекомендацию">
        {VERDICTS.map(({ value, label, hint }) => (
          <button
            key={value}
            type="button"
            className={`ra-verdict ra-verdict--${value}${verdict === value ? ' is-suggested' : ''}${currentRecommendation === value ? ' is-selected' : ''}`}
            onClick={() => onPickRecommendation(value)}
            aria-pressed={currentRecommendation === value}
          >
            <span>{label}</span>
            <small>{currentRecommendation === value ? 'Ваш выбор' : verdict === value ? 'Советует ИИ' : hint}</small>
          </button>
        ))}
      </div>
      {verdictSection?.reasons.length ? (
        <ol className="ra-reasons">
          {verdictSection.reasons.map((reason, index) => <li key={index}>{reason}</li>)}
        </ol>
      ) : (
        <p className="ra-muted">
          {running ? 'Рекомендация появится в конце анализа, после оценки всех критериев.' : 'Модель не сформулировала рекомендацию.'}
        </p>
      )}
      {!!average && <p className="ra-muted">Средняя оценка по критериям: <b>{average.toFixed(1).replace('.', ',')} из 5</b></p>}
    </section>
  )

  const renderCriterion = (section: AssistantSection) => {
    const open = expanded.has(section.key)
    return (
      <section key={section.key} className={`ra-crit${open ? ' is-open' : ''}${writingKey === section.key ? ' is-writing' : ''}`}>
        <div className="ra-crit__head">
          <button className="ra-crit__toggle" type="button" onClick={() => toggle(section.key)} aria-expanded={open}>
            <span className="ra-crit__chevron" aria-hidden="true">›</span>
            <span className="ra-crit__title">{section.title}</span>
          </button>
          {section.complete && <ScoreMeter score={section.score} compact={!wide} />}
          {section.complete && (
            <button className="ra-insert" type="button" onClick={() => insert(section, section.key as CriterionKey)} title="Вставить замечание в поле этого критерия">
              {inserted === `${section.key}:${section.key}` ? 'Готово' : 'Вставить'}
            </button>
          )}
        </div>
        {open && (
          <div className="ra-crit__body">
            <MarkdownLite text={section.observations} />
            {section.remark && (
              <blockquote className="ra-remark">
                <span className="ra-remark__label">Замечание для формы</span>
                {section.remark}
              </blockquote>
            )}
            {writingKey === section.key && <span className="ra-caret" aria-hidden="true" />}
          </div>
        )}
      </section>
    )
  }

  const renderMaterials = () => (
    <>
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
        <p className="ra-muted">
          {context.pdf_attached
            ? 'PDF передан модели целиком: она видит страницы вместе с рисунками, графиками и формулами.'
            : `Модели переданы изображения рисунков: ${context.images_sent}.`}
        </p>
      )}
      {context?.warnings.map((warning) => <p className="ra__warning" key={warning}>{warning}</p>)}
      {links && links.checked > 0 && (
        <details className={`ra-links${linkProblems.length ? ' ra-links--problems' : ''}`} open={linkProblems.length > 0 && linkProblems.length <= 5}>
          <summary>
            Проверено ссылок: {links.checked}, найдено: {linksOk}
            {linkProblems.length ? `, с проблемами: ${linkProblems.length}` : ', проблем нет'}
          </summary>
          {linkProblems.length > 0 && (
            <ul>
              {linkProblems.map((problem) => (
                <li key={problem.target}>
                  <span className="ra-links__kind">{problem.kind === 'doi' ? 'DOI' : 'URL'}</span>
                  <a href={problem.kind === 'doi' ? `https://doi.org/${problem.target}` : problem.target} target="_blank" rel="noreferrer noopener">{problem.target}</a>
                  <span className="ra-links__status">{LINK_STATUS[problem.status] || problem.status}{problem.http_status ? `, HTTP ${problem.http_status}` : ''}</span>
                </li>
              ))}
            </ul>
          )}
        </details>
      )}
      {byTab('materials').map((section) => renderPlain(section, true))}
      {!context && !byTab('materials').length && (
        <p className="ra-muted">{running ? 'Материалы ещё разбираются…' : 'Сведения о таблицах, рисунках и ссылках появятся после нового анализа.'}</p>
      )}
    </>
  )

  const tabs: { key: AssistantTab; label: string; badge?: string }[] = [
    { key: 'summary', label: 'Итог', badge: verdictLabel },
    { key: 'criteria', label: 'Критерии', badge: criteria.length ? `${readyCriteria.length}/8` : undefined },
    { key: 'materials', label: 'Материалы', badge: linkProblems.length ? `${linkProblems.length} !` : undefined },
  ]

  // Collapsed rail on wide screens, floating launcher on narrow ones.
  if (!visible) {
    const launcher = (
      <>
        <span className={`ra-launcher__dot${running ? ' is-running' : verdict ? ` is-${verdict}` : ''}`} aria-hidden="true" />
        <span>ИИ-помощник</span>
        {running ? <small>{elapsed}</small> : verdictLabel ? <small>{verdictLabel}</small> : null}
      </>
    )
    return wide ? (
      <button className="ra-rail" type="button" onClick={() => setCollapsed(false)} aria-label="Развернуть помощника рецензента">
        {launcher}
      </button>
    ) : (
      <button className="ra-launcher" type="button" onClick={() => setDrawerOpen(true)} aria-label="Открыть помощника рецензента">
        {launcher}
      </button>
    )
  }

  return (
    <>
      {!wide && <div className="ra-backdrop" onClick={() => setDrawerOpen(false)} aria-hidden="true" />}
      <aside
        className={`ra ${wide ? 'ra--side' : 'ra--drawer'}${running ? ' ra--running' : ''}`}
        aria-labelledby="ra-title"
        aria-busy={running}
        role={wide ? undefined : 'dialog'}
        aria-modal={wide ? undefined : true}
      >
        <header className="ra__head">
          <h2 id="ra-title">ИИ-помощник</h2>
          {running && <span className="ra__elapsed">{elapsed}</span>}
          <div className="ra__head-actions">
            {running ? (
              <button className="button button--ghost button--compact ra__stop" type="button" onClick={stop}>Стоп</button>
            ) : (
              <button className="button button--primary button--compact" type="button" onClick={start}>
                {hasResult ? 'Заново' : 'Запустить анализ'}
              </button>
            )}
            <button
              className="ra__icon-btn"
              type="button"
              onClick={() => (wide ? setCollapsed(true) : setDrawerOpen(false))}
              aria-label={wide ? 'Свернуть панель' : 'Закрыть панель'}
              title={wide ? 'Свернуть' : 'Закрыть'}
            >{wide ? '»' : '×'}</button>
          </div>
        </header>

        {running && (
          <div className="ra-progress" role="status">
            <div className="ra-progress__track"><i style={{ width: `${Math.max(progress, 0.08) * 100}%` }} /></div>
            <span>{stageLabel || 'Подключаемся к сервису'}</span>
          </div>
        )}

        {error && (
          <div className="ra__error" role="alert">
            <strong>Анализ не завершён.</strong> {error}
            {hasResult ? ' Полученная часть сохранена.' : ' Запустите анализ ещё раз.'}
          </div>
        )}
        {status === 'stopped' && <p className="ra-muted ra__pad">Анализ остановлен, полученная часть сохранена.</p>}

        {!hasResult && !running ? (
          <div className="ra-empty">
            <p>
              Помощник прочитает рукопись целиком — текст, таблицы, рисунки, графики и список
              литературы, — проверит DOI и ссылки и подготовит черновик по всем восьми критериям
              с итоговой рекомендацией.
            </p>
            <p className="ra-muted">Анализ занимает 1–3 минуты. Всё, что он предложит, нужно проверить: решение остаётся за вами.</p>
          </div>
        ) : (
          <>
            <nav className="ra-tabs" role="tablist" aria-label="Разделы анализа">
              {tabs.map(({ key, label, badge }) => (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  aria-selected={tab === key}
                  className={`ra-tabs__tab${tab === key ? ' is-active' : ''}${writingKey && tabOf(writingKey) === key ? ' is-writing' : ''}`}
                  onClick={() => chooseTab(key)}
                >
                  {label}
                  {badge && <b>{badge}</b>}
                </button>
              ))}
            </nav>

            <div className="ra__body" ref={bodyRef} onScroll={onScroll} role="tabpanel">
              {restoredAt && !running && tab === 'summary' && (
                <p className="ra-muted">Анализ от {new Date(restoredAt).toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' })}</p>
              )}
              {running && !sections.length && (
                text ? <div className="ra-block is-writing"><MarkdownLite text={text} /><span className="ra-caret" aria-hidden="true" /></div>
                  : <div className="ra-skeleton" aria-hidden="true"><i /><i /><i /></div>
              )}

              {tab === 'summary' && (
                <>
                  {renderVerdict()}
                  {preamble && <MarkdownLite text={preamble} />}
                  {byTab('summary').filter((s) => s.key !== 'recommendation').map((section) => renderPlain(section, section.key !== 'strengths'))}
                </>
              )}

              {tab === 'criteria' && (
                criteria.length ? (
                  <>
                    <div className="ra-crit-tools">
                      <button className="ra-link-btn" type="button" onClick={() => setExpanded(expanded.size ? new Set() : new Set(criteria.map((c) => c.key)))}>
                        {expanded.size ? 'Свернуть все' : 'Развернуть все'}
                      </button>
                    </div>
                    {criteria.map(renderCriterion)}
                  </>
                ) : <p className="ra-muted">{running ? 'Критерии появятся после разбора материалов…' : 'Критериев в этом анализе нет.'}</p>
              )}

              {tab === 'materials' && renderMaterials()}
            </div>

            {running && !follow && (
              <button className="ra__follow" type="button" onClick={() => { setFollow(true); const el = bodyRef.current; if (el) el.scrollTop = el.scrollHeight }}>
                К новому тексту
              </button>
            )}

            {hasResult && !running && (
              <footer className="ra__foot">
                <button className="ra-link-btn" type="button" onClick={copyAll}>{copied ? 'Скопировано' : 'Копировать всё'}</button>
                {readyCriteria.length > 0 && (
                  <button className="button button--primary button--compact" type="button" onClick={insertAll}>
                    {inserted === 'all' ? 'Критерии заполнены' : 'Заполнить все критерии'}
                  </button>
                )}
              </footer>
            )}
          </>
        )}
      </aside>
    </>
  )
}
