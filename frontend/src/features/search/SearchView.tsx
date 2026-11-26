import { useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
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
  const submitted = params.get('q') ?? ''
  const [viewQuery, setQuery] = useState(submitted)
  const [result, setResult] = useState<SearchResult>(empty)
  const [viewLoading, setLoading] = useState(false)
  const [viewError, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    setQuery(submitted)
    setError('')
    setLoading(Boolean(submitted.trim()))
    setResult(empty)
    if (submitted.trim()) {
      void api<SearchResult>('/search?q=' + encodeURIComponent(submitted), {
        signal: controller.signal,
      })
        .then((data) => {
          if (!controller.signal.aborted) setResult(data)
        })
        .catch((error) => {
          if (!controller.signal.aborted) setError((error as Error).message)
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false)
        })
    }
    return () => controller.abort()
  }, [submitted])

  function submit() {
    if (viewQuery.trim())
      void navigate('/search?' + new URLSearchParams({ q: viewQuery.trim() }))
  }
  const {
    warnings: viewWarnings,
    semantic: viewSemantic,
    items: viewResults,
  } = result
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
      <p className="list-caption">
        {viewSemantic ? '关键词 + 语义检索' : '关键词检索'}
        <span className="subtle">{viewResults.length} 个证据片段</span>
      </p>
      {viewError ? (
        <div className="error-panel">
          <p>{viewError}</p>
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
            </Link>
          ))}
        </div>
      )}
    </>
  )
}
