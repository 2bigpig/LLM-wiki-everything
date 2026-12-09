import { useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { Link, useLocation, useNavigationType } from 'react-router'
import { ApiError, api, locationLabel, type WikiCitation, type WikiDetail } from '../../api'
import Dialog from '../../components/Dialog'
import MarkdownContent, { parseMarkdown } from '../../components/MarkdownContent'
import { useAppState } from '../../state'

const wideEvidence = '(min-width: 1120px)'
const relatedLinkPrefix = 'wiki-related-link-'
const withdrawnCitationMessage = '该来源已从当前正文撤下。'
type ReadingPosition = { top: number; trigger: string }
const readingPositions = new Map<string, ReadingPosition>()

type Preview = { id: string; loading: boolean; error?: string; withdrawn?: boolean; source?: WikiCitation & { text: string } }
type RelatedReason = { kind: 'outgoing' | 'incoming' | 'source' } | { kind: 'topic'; name: string }
type RelatedEntry = { id: string; title: string; reasons: RelatedReason[] }
const relatedLabels = { outgoing: '本文链接', incoming: '链接到本文', source: '共享来源' }

function WikiRelated({ id, remember, returning }: {
  id: string; remember: (event: MouseEvent<HTMLAnchorElement>, trigger?: string) => void; returning?: ReadingPosition
}) {
  const { refreshVersion } = useAppState()
  const [open, setOpen] = useState(Boolean(returning))
  const [items, setItems] = useState<RelatedEntry[]>()
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const returnPosition = useRef(returning)
  const summary = useRef<HTMLElement>(null)
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    setItems(undefined)
    setError('')
    api<{ items: RelatedEntry[] }>(`/wiki/${id}/related`, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setItems(data.items) })
      .catch(failure => { if (!controller.signal.aborted) setError(failure.message) })
    return () => controller.abort()
  }, [id, open, attempt, refreshVersion])

  useEffect(() => {
    const position = returnPosition.current
    if (!position || (!items && !error)) return
    const frame = requestAnimationFrame(() => {
      returnPosition.current = undefined
      const link = document.getElementById(position.trigger)
      if (link) {
        window.scrollTo(0, position.top)
        link.focus({ preventScroll: true })
      } else summary.current?.focus()
    })
    return () => cancelAnimationFrame(frame)
  }, [items, error])

  return <section className="wiki-related" aria-labelledby="wiki-related-title">
    <div className="section-title"><h2 id="wiki-related-title">继续阅读</h2>
      <Link id="wiki-graph-link" to={`/graph?${new URLSearchParams({ focus: `wiki:${id}` })}`} onClick={remember}>
        在知识图谱中查看
      </Link></div>
    <details open={open} onToggle={event => setOpen(event.currentTarget.open)}>
      <summary ref={summary}>相关条目</summary>
      {error && <div role="alert"><p>{error}</p><button className="button small" onClick={() => setAttempt(value => value + 1)}>重试关联</button></div>}
      {!items && !error && <p role="status">正在查找相关条目…</p>}
      {items?.length === 0 && <p className="subtle">暂无相关条目。</p>}
      {Boolean(items?.length) && <ul>{items?.map(item => <li key={item.id}>
        <Link id={relatedLinkPrefix + item.id} to={`/wiki/${item.id}`} onClick={remember}>{item.title}</Link>
        <span>{item.reasons.map(reason => reason.kind === 'topic' ? `主题 · ${reason.name}` : relatedLabels[reason.kind]).join('　')}</span>
      </li>)}</ul>}
    </details>
  </section>
}

export default function WikiReader({ page, refresh }: { page: WikiDetail; refresh: () => Promise<void> }) {
  const location = useLocation()
  const navigation = useNavigationType()
  const returning = navigation === 'POP' ? readingPositions.get(location.key) : undefined
  const returningToRelated = returning?.trigger.startsWith(relatedLinkPrefix) ? returning : undefined
  const [wide, setWide] = useState(() => window.matchMedia(wideEvidence).matches)
  const [preview, setPreview] = useState<Preview>()
  const [current, setCurrent] = useState('')
  const [missing, setMissing] = useState(false)
  const title = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLElement | null>(null)
  const previewClose = useRef<HTMLButtonElement>(null)
  const request = useRef<AbortController | null>(null)
  const positioned = useRef('')
  const body = page.body
  const legacy = useMemo(() => body.kind === 'legacy' ? parseMarkdown(body.markdown, 'section-legacy') : null, [body])
  const { introduction, sections, headings, citationOrder } = useMemo(() => {
    const parsedSections = body.kind === 'structured' ? body.sections.map(section => ({
      ...section,
      paragraphs: section.paragraphs.map(paragraph => ({ ...paragraph, parsed: parseMarkdown(paragraph.markdown) })),
    })) : []
    const introIndex = parsedSections.findIndex(section => ['导读', '概述', '简介'].includes(section.heading.trim()))
    const [introduction] = introIndex >= 0 ? parsedSections.splice(introIndex, 1) : []
    const ordered = introduction ? [introduction, ...parsedSections] : parsedSections
    const citationIds = introduction ? ordered.flatMap(section => section.paragraphs.flatMap(p => p.citation_ids)) : []
    return {
      introduction, sections: parsedSections,
      headings: legacy?.headings ?? ordered.map(section => ({ id: `section-${section.id}`, label: section.heading })),
      citationOrder: new Map(Array.from(new Set(citationIds), (id, index) => [id, index + 1] as const)),
    }
  }, [body, legacy])
  const citations = new Map(page.evidence.citations.map((citation, index) => [citation.source_id, {
    citation, index: citationOrder.get(citation.source_id) ?? index + 1,
  }]))
  const removedCitation = preview && !citations.has(preview.id) ? preview.id : undefined
  const excerpt = sections[0]?.paragraphs[0]?.parsed.excerpt || legacy?.excerpt || ''
  const lead = excerpt.match(/^[\s\S]{5,180}?[。！？!?](?:[”」』])?|^[\s\S]{5,180}?\.(?=\s|$)/)?.[0] ?? ''

  useEffect(() => {
    const media = window.matchMedia(wideEvidence)
    const changed = () => setWide(media.matches)
    media.addEventListener('change', changed)
    return () => media.removeEventListener('change', changed)
  }, [])
  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => {
    if (!removedCitation) return
    request.current?.abort()
    setPreview(current => current?.id === removedCitation && !current.withdrawn
      ? { id: removedCitation, loading: false, withdrawn: true, error: withdrawnCitationMessage } : current)
  }, [removedCitation])
  useEffect(() => {
    if (wide && preview) previewClose.current?.focus({ preventScroll: true })
  }, [wide, Boolean(preview)])

  useEffect(() => {
    let anchor = location.hash.slice(1)
    try { anchor = decodeURIComponent(anchor) } catch { /* 浏览器允许原样传入无效转义。 */ }
    const target = anchor.startsWith('section-') ? document.getElementById(anchor) : null
    setMissing(anchor.startsWith('section-') && !target)
    const key = location.key + location.hash
    if (positioned.current === key) return
    positioned.current = key
    if (returningToRelated) return
    const frame = requestAnimationFrame(() => {
      if (returning) {
        const element = document.getElementById(returning.trigger)
        if (element) {
          window.scrollTo(0, returning.top)
          element.focus({ preventScroll: true })
        } else title.current?.focus()
      } else if (target) {
        target.scrollIntoView()
        target.focus({ preventScroll: true })
      } else if (anchor.startsWith('section-')) {
        title.current?.scrollIntoView()
        title.current?.focus({ preventScroll: true })
      }
    })
    return () => cancelAnimationFrame(frame)
  }, [headings, location.key, location.hash, returning, returningToRelated])

  useEffect(() => {
    let frame = 0
    const update = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        const past = headings.filter(({ id }) => (document.getElementById(id)?.getBoundingClientRect().top ?? Infinity) <= 130)
        setCurrent(past.at(-1)?.id ?? headings[0]?.id ?? '')
      })
    }
    update()
    window.addEventListener('scroll', update, { passive: true })
    return () => { window.removeEventListener('scroll', update); cancelAnimationFrame(frame) }
  }, [headings])

  async function showCitation(id: string, element?: HTMLElement) {
    if (element) trigger.current = element
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setPreview({ id, loading: true })
    try {
      const source = await api<WikiCitation & { text: string }>(`/wiki/${page.id}/citations/${id}`, { signal: controller.signal })
      if (!controller.signal.aborted) setPreview({ id, loading: false, source })
    } catch (failure) {
      if (controller.signal.aborted) return
      const withdrawn = failure instanceof ApiError && failure.code === 'citation_unavailable'
      setPreview({ id, loading: false, error: (failure as Error).message, withdrawn })
      if (withdrawn) void refresh()
    }
  }

  function closePreview() {
    request.current?.abort()
    setPreview(undefined)
    requestAnimationFrame(() => {
      if (trigger.current?.isConnected) trigger.current.focus({ preventScroll: true })
      else title.current?.focus()
    })
  }

  function rememberPosition(event: MouseEvent<HTMLAnchorElement>, id = event.currentTarget.id) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    readingPositions.delete(location.key)
    readingPositions.set(location.key, { top: window.scrollY, trigger: id })
    const oldest = readingPositions.keys().next().value
    if (readingPositions.size > 32 && oldest !== undefined) readingPositions.delete(oldest)
  }

  const shownPreview: Preview | undefined = removedCitation
    ? { id: removedCitation, loading: false, withdrawn: true, error: withdrawnCitationMessage } : preview
  const source = shownPreview?.source
  const sourcePanel = shownPreview && <section className="wiki-evidence-content" aria-label="原文对照"
    onKeyDown={event => { if (wide && event.key === 'Escape') closePreview() }}>
    <div className="section-title">
      <h2>原文对照</h2>
      <button ref={previewClose} className="button small" autoFocus={!wide} onClick={closePreview}>关闭原文</button>
    </div>
    {shownPreview.loading && <p role="status">正在读取证据…</p>}
    {shownPreview.error && <div role="status"><p>{shownPreview.error}</p>
      {!shownPreview.withdrawn && <button className="button small" onClick={() => void showCitation(shownPreview.id)}>重试</button>}
    </div>}
    {source && <>
      <h3>{source.record_title}</h3>
      <p className="subtle">{locationLabel(source.locator)} · 原件 v{source.original_version ?? source.version} · 整理 v{source.processing_version}</p>
      <blockquote>{source.text}</blockquote>
      <Link className="button" to={source.href} onClick={event => rememberPosition(event, trigger.current?.id)}>查看原始收藏</Link>
    </>}
  </section>

  function renderSection(section: typeof sections[number], className?: string) {
    return <section className={className} key={section.id}>
      <h2 id={`section-${section.id}`} tabIndex={-1}>{section.heading}</h2>
      {section.paragraphs.map(paragraph => <div id={`paragraph-${paragraph.id}`} key={paragraph.id}>
        <MarkdownContent parsed={paragraph.parsed} />
        <div className="wiki-citations">
          {paragraph.citation_ids.map(id => {
            const item = citations.get(id)
            return item && <button key={id} id={`citation-${paragraph.id}-${id}`} type="button"
              className="wiki-citation" aria-label={`查看引用 ${item.index}：${item.citation.record_title}`}
              onClick={event => void showCitation(id, event.currentTarget)}>[{item.index}]</button>
          })}
        </div>
      </div>)}
    </section>
  }

  const outline = <nav aria-label="本页目录">{headings.map(heading => <Link key={heading.id}
    to={{ hash: `#${heading.id}` }} aria-current={heading.id === current ? 'location' : undefined}>
    {heading.label}
  </Link>)}</nav>
  return <div className="wiki-reader">
    <article className="wiki-article">
      <div ref={title} tabIndex={-1} className="wiki-reading-start" aria-label="正文开头" />
      {missing && <p className="notice" role="status">该章节在当前版本中已不可用。</p>}
      {introduction ? renderSection(introduction, 'wiki-lead') : lead &&
        <div className="wiki-lead"><p className="subtle">正文摘录</p><p>{lead}</p></div>}
      {headings.length > 1 && <details className="wiki-outline-compact"><summary>本页目录</summary>{outline}</details>}
      {legacy && <MarkdownContent parsed={legacy} onLink={link => {
        const match = link.getAttribute('href')?.match(/^\/records\/[^/#]+#source-([\w-]+)$/)
        if (!match || !/^来源 \d+$/.test(link.textContent ?? '') || !citations.has(match[1])) return false
        if (!link.id) link.id = `citation-${match[1]}`
        void showCitation(match[1], link)
        return true
      }} />}
      {sections.map(section => renderSection(section))}
      <WikiRelated id={page.id} remember={rememberPosition} returning={returningToRelated} />
    </article>
    <div className="wiki-reader-side">
      {wide && sourcePanel ? sourcePanel : headings.length > 1 && <div className="wiki-outline-wide">
        <p>本页目录</p>{outline}
      </div>}
    </div>
    {!wide && preview && <Dialog label="原文对照" onDismiss={closePreview}>{sourcePanel}</Dialog>}
  </div>
}
