import { Fragment, type ReactNode } from 'react'

/**
 * A small, safe Markdown renderer for model output: headings, paragraphs,
 * lists, blockquotes, pipe tables and inline bold / italic / code / links.
 * It builds React elements only (no innerHTML) and links only http(s) targets.
 */

const INLINE_RE = /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]\n]+\]\(https?:\/\/[^)\s]+\)|https?:\/\/[^\s<>)\]]+[^\s<>)\].,;:!?»"']|\*[^*\s][^*\n]*\*)/g

function renderInline(text: string, keyPrefix = 'i'): ReactNode[] {
  const nodes: ReactNode[] = []
  let last = 0
  let index = 0
  for (const match of text.matchAll(INLINE_RE)) {
    const token = match[0]
    const start = match.index ?? 0
    if (start > last) nodes.push(text.slice(last, start))
    const key = `${keyPrefix}-${index++}`
    if (token.startsWith('**')) nodes.push(<strong key={key}>{renderInline(token.slice(2, -2), key)}</strong>)
    else if (token.startsWith('`')) nodes.push(<code key={key}>{token.slice(1, -1)}</code>)
    else if (token.startsWith('[')) {
      const label = token.slice(1, token.indexOf(']('))
      const href = token.slice(token.indexOf('](') + 2, -1)
      nodes.push(<a key={key} href={href} target="_blank" rel="noreferrer noopener">{label}</a>)
    } else if (token.startsWith('http')) {
      nodes.push(<a key={key} href={token} target="_blank" rel="noreferrer noopener">{token}</a>)
    } else nodes.push(<em key={key}>{renderInline(token.slice(1, -1), key)}</em>)
    last = start + token.length
  }
  if (last < text.length) nodes.push(text.slice(last))
  return nodes
}

const splitRow = (line: string) =>
  line.trim().replace(/^\|/, '').replace(/\|$/, '').split(/(?<!\\)\|/).map((cell) => cell.replace(/\\\|/g, '|').trim())

const isTableSeparator = (line: string) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line)

export default function MarkdownLite({ text, className }: { text: string; className?: string }) {
  const lines = text.replace(/\r\n/g, '\n').split('\n')
  const blocks: ReactNode[] = []
  let i = 0
  let key = 0

  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()
    const k = `b${key++}`

    if (!trimmed) { i++; continue }

    const heading = /^(#{1,6})\s+(.*)$/.exec(trimmed)
    if (heading) {
      const level = Math.min(heading[1].length + 2, 6)
      const Tag = `h${level}` as 'h3'
      blocks.push(<Tag key={k}>{renderInline(heading[2], k)}</Tag>)
      i++
      continue
    }

    if (/^(-{3,}|\*{3,})$/.test(trimmed)) { blocks.push(<hr key={k} />); i++; continue }

    if (trimmed.startsWith('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const header = splitRow(trimmed)
      const rows: string[][] = []
      i += 2
      while (i < lines.length && lines[i].trim().startsWith('|')) rows.push(splitRow(lines[i++]))
      blocks.push(
        <div className="md-table" key={k}>
          <table>
            <thead><tr>{header.map((cell, c) => <th key={c}>{renderInline(cell, `${k}h${c}`)}</th>)}</tr></thead>
            <tbody>
              {rows.map((row, r) => (
                <tr key={r}>{header.map((_, c) => <td key={c}>{renderInline(row[c] ?? '', `${k}r${r}c${c}`)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>,
      )
      continue
    }

    if (trimmed.startsWith('>')) {
      const quote: string[] = []
      while (i < lines.length && lines[i].trim().startsWith('>')) quote.push(lines[i++].trim().replace(/^>\s?/, ''))
      blocks.push(<blockquote key={k}>{quote.map((q, n) => <Fragment key={n}>{n > 0 && <br />}{renderInline(q, `${k}q${n}`)}</Fragment>)}</blockquote>)
      continue
    }

    const bullet = /^([-*•]|\d+[.)])\s+/
    if (bullet.test(trimmed)) {
      const ordered = /^\d/.test(trimmed)
      const items: string[] = []
      while (i < lines.length) {
        const current = lines[i].trim()
        if (bullet.test(current) && /^\d/.test(current) === ordered) items.push(current.replace(bullet, ''))
        else if (current && !bullet.test(current) && items.length && /^\s{2,}/.test(lines[i])) items[items.length - 1] += ` ${current}`
        else break
        i++
      }
      const ListTag = ordered ? 'ol' : 'ul'
      blocks.push(<ListTag key={k}>{items.map((item, n) => <li key={n}>{renderInline(item, `${k}l${n}`)}</li>)}</ListTag>)
      continue
    }

    const paragraph: string[] = []
    while (i < lines.length) {
      const current = lines[i].trim()
      if (!current || /^(#{1,6}\s|>|\||[-*•]\s|\d+[.)]\s)/.test(current)) break
      paragraph.push(current)
      i++
    }
    if (!paragraph.length) { paragraph.push(trimmed); i++ }
    blocks.push(<p key={k}>{paragraph.map((p, n) => <Fragment key={n}>{n > 0 && <br />}{renderInline(p, `${k}p${n}`)}</Fragment>)}</p>)
  }

  return <div className={['md', className].filter(Boolean).join(' ')}>{blocks}</div>
}
