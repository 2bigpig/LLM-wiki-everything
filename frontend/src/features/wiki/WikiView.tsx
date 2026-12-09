import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigationType, useParams, useSearchParams } from 'react-router'
import { api, date, type WikiList, type WikiSummary, type WikiTopicDetail } from '../../api'
import { useAppState } from '../../state'
import Icon from '../../components/Icon'
import { TopicHome, TopicOverview } from './WikiTopics'

type IndexState = { scope: string; data: WikiList }
const indexPositions = new Map<string, { result?: IndexState; top: number; focus: string; revision: number }>()

function Highlight({ value, ranges = [] }: { value: string; ranges?: [number, number][] }) {
  let start = 0
  return <>{ranges.map(([from, to]) => {
    const before = value.slice(start, from)
    start = to
    return <span key={from}>{before}<mark>{value.slice(from, to)}</mark></span>
  })}{value.slice(start)}</>
}

export function WikiEntries({ items, remember }: { items: WikiSummary[]; remember: (event: React.MouseEvent<HTMLAnchorElement>) => void }) {
  return <ul className="wiki-index-entries">
    {items.map(page => <li key={page.id} className="wiki-index-entry">
      <h2><Link id={`wiki-entry-${page.id}`} to={`/wiki/${page.id}`} onClick={remember}>{page.title}</Link></h2>
      {page.match?.snippet ? <p><Highlight value={page.match.snippet} ranges={page.match.highlights} /></p>
        : page.excerpt ? <p>{page.excerpt}</p> : null}
      <div className="wiki-index-meta">
        {page.match?.section_id && <Link id={`wiki-hit-${page.id}`} to={`/wiki/${page.id}#section-${page.match.section_id}`} onClick={remember}>
          转到「{page.match.heading || '命中章节'}」</Link>}
        <span>{page.evidence_count ? `${page.evidence_count} 份有效证据` : '暂无证据正文'}</span>
        <time dateTime={page.updated_at}>{date(page.updated_at)}</time>
      </div>
    </li>)}
  </ul>
}

export default function WikiView() {
  const { refreshVersion } = useAppState()
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const navigation = useNavigationType()
  const { topicId } = useParams()
  const q = (params.get('q') ?? '').trim()
  const sort = params.get('sort') === 'updated' ? 'updated' : q ? 'relevance' : 'updated'
  const home = !topicId && !q && params.get('view') !== 'all'
  const scope = JSON.stringify([q, sort, topicId ?? null])
  const [topicResult, setTopicResult] = useState<{ requested: string; data: WikiTopicDetail }>()
  const topic = topicResult && topicResult.requested === topicId ? topicResult.data : undefined
  const [topicError, setTopicError] = useState('')
  const [topicAttempt, setTopicAttempt] = useState(0)
  const [query, setQuery] = useState(q)
  const [result, setResult] = useState<IndexState>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [attempt, setAttempt] = useState(0)
  const request = useRef<AbortController | null>(null)
  const composing = useRef(false)
  const restored = useRef<string | null>(null)
  const returning = navigation === 'POP' ? indexPositions.get(location.key) : undefined
  const cached = returning?.revision === refreshVersion && returning.result?.scope === scope ? returning.result : undefined

  useEffect(() => {
    restored.current = null
  }, [location.key])
  useEffect(() => { setQuery(q) }, [q, location.key])
  useEffect(() => {
    setTopicError('')
    if (!topicId) return
    const controller = new AbortController()
    api<WikiTopicDetail>(`/wiki/topics/${encodeURIComponent(topicId)}`, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setTopicResult({ requested: topicId, data }) })
      .catch(failure => { if (!controller.signal.aborted) setTopicError(failure.message) })
    return () => controller.abort()
  }, [topicId, refreshVersion, topicAttempt])
  useEffect(() => {
    if (home) return
    if (cached && restored.current !== location.key && attempt === 0) {
      setResult(cached)
      setError('')
      setBusy(false)
      return
    }
    void load()
    return () => request.current?.abort()
  }, [home, scope, refreshVersion, attempt, location.key])

  async function load(cursor?: string) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    const search = new URLSearchParams({ q, sort, limit: '24' })
    if (topicId) search.set('topic', topicId)
    if (cursor) search.set('cursor', cursor)
    try {
      const data = await api<WikiList>(`/wiki?${search}`, { signal: controller.signal })
      if (controller.signal.aborted) return
      setResult(previous => ({ scope, data: cursor && previous?.scope === scope ? {
        ...data, items: [...new Map([...previous.data.items, ...data.items].map(item => [item.id, item])).values()],
      } : data }))
    } catch (failure) {
      if (!controller.signal.aborted) setError((failure as Error).message)
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  function change(keyword: string, order?: string) {
    const next = new URLSearchParams(params)
    if (keyword) next.set('q', keyword)
    else next.delete('q')
    if (order === 'updated') next.set('sort', 'updated')
    else next.delete('sort')
    if (next.toString() === params.toString()) setAttempt(value => value + 1)
    else setParams(next)
  }

  const data = result?.scope === scope ? result.data : undefined
  const restore = useCallback(() => {
    if (!returning || restored.current === location.key) return
    const frame = requestAnimationFrame(() => {
      const trigger = document.getElementById(returning.focus)
      if (!trigger) return
      restored.current = location.key
      window.scrollTo(0, returning.top)
      if (trigger.getBoundingClientRect().bottom <= 0 || trigger.getBoundingClientRect().top >= window.innerHeight) {
        trigger.scrollIntoView({ block: 'nearest' })
      }
      trigger.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(frame)
  }, [location.key, returning])
  useEffect(() => {
    if (!home && (data || error || (topic && !returning?.result))) return restore()
  }, [home, data, error, topic, returning, restore])

  function remember(event: React.MouseEvent<HTMLAnchorElement>) {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    indexPositions.delete(location.key)
    indexPositions.set(location.key, {
      result: !home && result?.scope === scope ? result : undefined,
      top: window.scrollY, focus: event.currentTarget.id, revision: refreshVersion,
    })
    const oldest = indexPositions.keys().next().value
    if (indexPositions.size > 8 && oldest !== undefined) indexPositions.delete(oldest)
  }

  return <>
    {!home && <Link className="back-link" to="/wiki"><Icon name="back" size={16} />Wiki 首页</Link>}
    <div className="page-heading wiki-index-heading"><div><h1>{topic?.name ?? '知识 Wiki'}</h1></div></div>
    {topic && !q && <TopicOverview key={topic.id} topic={topic} remember={remember} />}
    {topicError && !q && <div className="error-panel" role="alert"><p>{topicError}</p>
      <button className="button" onClick={() => setTopicAttempt(value => value + 1)}>重试主题导读</button></div>}
    <form className="large-search wiki-index-search" onSubmit={event => {
      event.preventDefault()
      if (!composing.current) change(query.trim(), params.get('sort') ?? undefined)
    }}>
      <Icon name="search" size={20} />
      <input type="search" aria-label="搜索 Wiki" placeholder="输入标题、术语或章节关键词" maxLength={200} value={query}
        onChange={event => setQuery(event.target.value)} onCompositionStart={() => { composing.current = true }}
        onCompositionEnd={() => { composing.current = false }} onKeyDown={event => {
          if (event.key === 'Enter' && (event.nativeEvent.isComposing || composing.current)) event.preventDefault()
        }} />
      <button className="button primary">搜索 Wiki</button>
    </form>
    {home ? <TopicHome remember={remember} restore={restore} /> : <>
    <div className="collection-toolbar wiki-index-toolbar">
      <span className="section-label">{q ? '搜索结果' : topicId ? '主题条目' : '全部条目'}{data ? ` · ${data.total} 篇` : ''}</span>
      {q && <label>排序 <select value={sort} onChange={event => change(q, event.target.value)}>
        <option value="relevance">相关度</option><option value="updated">最近更新</option>
      </select></label>}
    </div>
    {error && <div className="error-panel" role="alert"><p>{error}</p>
      <button className="button" onClick={() => void load()}>重试加载</button></div>}
    {!data && busy ? <p role="status" className="route-loading">正在查找 Wiki…</p> : null}
    {data?.items.length ? <WikiEntries items={data.items} remember={remember} />
      : data && !error && <section className="empty-state paper">
        <h2>{q ? '未找到匹配条目' : topicId ? '此主题暂无可读条目' : '暂无知识页面'}</h2>
        {q ? <><p>试试完整术语或其他关键词。</p><button className="button" onClick={() => change('')}>清除搜索</button></>
          : topicId ? <Link to="/wiki?view=all" className="button">浏览全部条目</Link>
            : <Link to="/capture" className="button primary">收藏一份内容</Link>}
      </section>}
    {data?.next_cursor && <button className="button wiki-more" disabled={busy} onClick={() => void load(data.next_cursor!)}>
      {busy ? '正在加载…' : '加载更多条目'}
    </button>}
    </>}
  </>
}
