import { useEffect } from 'react'
import { Link } from 'react-router'
import { useLiveValue, useUpdateEffect } from '../../reactSupport'
import { api, date, type WikiPage } from '../../api'
import { useAppState } from '../../state'
import Icon from '../../components/Icon'
export default function WikiView() {
  const { refreshVersion } = useAppState()

  const pages = useLiveValue<WikiPage[]>([])
  const query = useLiveValue('')
  const loading = useLiveValue(true)
  const error = useLiveValue('')
  const filtered = () =>
    pages.current.filter((p) =>
      p.title.toLowerCase().includes(query.current.toLowerCase()),
    )
  async function load() {
    try {
      pages.current = (await api<{ items: WikiPage[] }>('/wiki')).items
      error.current = ''
    } catch (e) {
      error.current = (e as Error).message
    } finally {
      loading.current = false
    }
  }
  useUpdateEffect(() => {
    void load()
  }, [refreshVersion])
  useEffect(() => {
    void load()
  }, [])
  const viewPages = pages.current
  const viewQuery = query.current
  const viewFiltered = filtered()
  const viewLoading = loading.current
  const viewError = error.current
  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">主题知识</span>
          <h1>知识 Wiki</h1>
          <p>不同来源汇成知识页面，每一节保留原文引用</p>
        </div>
        <span className="heading-counter">
          {viewPages.length}
          <small>个知识页面</small>
        </span>
      </div>
      <div className="collection-toolbar">
        <span className="section-label">全部 Wiki</span>
        <div className="inline-search">
          <Icon name="search" size={17} />
          <input
            value={viewQuery}
            placeholder="查找主题…"
            aria-label="查找 Wiki 主题"
            onChange={(event) => {
              query.current = event.currentTarget.value
            }}
          />
        </div>
      </div>
      {viewError ? (
        <div className="error-panel">
          <p>{viewError}</p>
          <button
            className="button"
            onClick={() => {
              void load()
            }}
          >
            重新连接
          </button>
        </div>
      ) : viewLoading ? (
        <div className="empty-state">
          <span className="spinner" />
        </div>
      ) : !viewFiltered.length ? (
        <div className="empty-state paper">
          <div className="empty-symbol">
            <Icon name="wiki" size={35} />
          </div>
          <h2>{viewQuery ? '还没有找到这个主题' : '暂无知识页面'}</h2>
          <p>
            {viewQuery
              ? '换一个关键词，或收藏相关的新内容。'
              : '保存内容并完成分析后，系统会根据资料创建或更新 Wiki。每一节都保留引用。'}
          </p>
          {!viewQuery ? (
            <Link to="/capture" className="button primary">
              收藏一份内容
              <Icon name="plus" size={17} />
            </Link>
          ) : null}
        </div>
      ) : (
        <div className="wiki-grid">
          {(viewFiltered ?? []).map((page) => (
            <Link key={page.id} to={'/wiki/' + page.id} className="wiki-card">
              <div className="wiki-card-heading">
                <span className="wiki-page-icon">
                  <Icon name="wiki" size={25} />
                </span>
                <span className="subtle">v{page.version}</span>
              </div>
              <h2>{page.title}</h2>
              <p>{page.generated.replace(/[#*\[\]()>]/g, '').slice(0, 150)}</p>
              <div className="card-footer">
                <span>{page.source_ids.length} 份证据片段</span>
                <time>{date(page.updated_at)}</time>
              </div>
            </Link>
          ))}
        </div>
      )}
    </>
  )
}
