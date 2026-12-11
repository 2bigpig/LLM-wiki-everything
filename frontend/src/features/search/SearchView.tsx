import { useEffect, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router'
import { api, locationLabel, type SearchHit } from '../../api'
import Icon from '../../components/Icon'
type SearchResult = {
  items: SearchHit[]
  semantic: boolean
  warnings?: string[]
}
const empty: SearchResult = { items: [], semantic: false }

export default function SearchView() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const location = useLocation()
  const submitted = params.get('q') ?? ''
  const [viewQuery, setQuery] = useState(submitted)
  const [attempt, setAttempt] = useState(0)
  const [response, setResponse] = useState<{ query: string; result?: SearchResult; error?: string } | null>(null)

  useEffect(() => {
    setQuery(submitted)
  }, [submitted, location.key])

  useEffect(() => {
    const controller = new AbortController()
    setResponse(null)
    if (submitted.trim()) {
      void api<SearchResult>('/search?q=' + encodeURIComponent(submitted), {
        signal: controller.signal,
      })
        .then((data) => {
          if (!controller.signal.aborted) setResponse({ query: submitted, result: data })
        })
        .catch((error) => {
          if (!controller.signal.aborted) setResponse({ query: submitted, error: (error as Error).message })
        })
    }
    return () => controller.abort()
  }, [submitted, attempt])

  function submit() {
    const keyword = viewQuery.trim()
    if (!keyword) return
    if (keyword === submitted) setAttempt((value) => value + 1)
    else void navigate('/search?' + new URLSearchParams({ q: keyword }))
  }
  const current = response?.query === submitted ? response : null
  const viewLoading = Boolean(submitted.trim()) && current === null
  const viewError = current?.error
  const {
    warnings: viewWarnings,
    semantic: viewSemantic,
    items: viewResults,
  } = current?.result ?? empty
  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">全文与语义检索</span>
          <h1>搜索资料</h1>
          <p>从原文片段找回知识，跳转到对应来源</p>
        </div>
      </div>
      <form
        className="large-search"
        onSubmit={(event) => {
          event.preventDefault()
          submit()
        }}
      >
        <Icon name="search" size={22} />
        <input
          value={viewQuery}
          aria-label="搜索资料"
          placeholder="关键词或内容描述"
          maxLength={300}
          required
          onChange={(event) => {
            setQuery(event.currentTarget.value)
          }}
        />
        <button className="button primary">查找资料</button>
      </form>
      {(viewWarnings ?? []).map((warning) => (
        <p key={warning} className="subtle" role="status">
          {warning}
        </p>
      ))}
      {!viewLoading && !viewError && <p className="list-caption">
        {viewSemantic ? '关键词 + 语义检索' : '关键词检索'}
        <span className="subtle">{viewResults.length} 个证据片段</span>
      </p>}
      {viewError ? (
        <div className="error-panel">
          <p role="alert">{viewError}</p>
          <button type="button" className="button" onClick={submit}>重试搜索</button>
        </div>
      ) : viewLoading ? (
        <div className="empty-state">
          <span className="spinner" />
          <p>正在找回相关资料…</p>
        </div>
      ) : !viewResults.length ? (
        <div className="empty-state paper">
          <Icon name="search" size={34} />
          <h2>暂时没有找到相关片段</h2>
          <p>
            试试具体的概念、技术名词或原文关键词。
            <br />
            尚未读取的资料会在读取完成后进入搜索。
          </p>
        </div>
      ) : (
        <div className="search-results">
          {(viewResults ?? []).map((hit) => (
            <Link
              key={hit.id}
              to={'/records/' + hit.record_id + '#source-' + hit.id}
              className="paper search-result"
            >
              <div className="section-title">
                <h2>{hit.record_title}</h2>
                <Icon name="arrow" size={18} />
              </div>
              <p>
                {hit.text.slice(0, 650)}
                {hit.text.length > 650 ? '…' : ''}
              </p>
              <span className="topic">{locationLabel(hit.locator)}</span>
              {hit.graph_hops && <span className="subtle"> · {hit.graph_hops} 跳关联证据</span>}
            </Link>
          ))}
        </div>
      )}
    </>
  )
}
