import { useEffect, useRef } from 'react'
import { Link, useLocation, useNavigationType, useSearchParams } from 'react-router'
import { useLiveValue, classes } from '../../reactSupport'
import {
  api,
  date,
  kindLabels,
  statusLabels,
  type RecordItem,
  type Reviews,
  type WikiPage,
} from '../../api'
import { readTabDraft, useAppState, writeTabDraft } from '../../state'
import { Picker } from '../../components/bencho/picker/Picker'
import Icon from '../../components/Icon'
import StatusBadge from '../../components/StatusBadge'
const collectionStatuses = [
  'completed', 'queued', 'waiting_schedule', 'running', 'failed', 'pending_update',
  'waiting_configuration', 'budget_exceeded', 'stopping', 'cancelled',
]
const listPositionKey = 'everything:collection-position'

export default function LibraryView() {
  const { refreshVersion } = useAppState()

  const records = useLiveValue<RecordItem[]>([])
  const pages = useLiveValue<WikiPage[]>([])
  const total = useLiveValue(0)
  const wikiCount = useLiveValue(0)
  const location = useLocation()
  const navigationType = useNavigationType()
  const [query, setQuery] = useSearchParams()
  const kindParam = query.get('kind') ?? ''
  const statusParam = query.get('status') ?? ''
  const viewKind = Object.hasOwn(kindLabels, kindParam) ? kindParam : ''
  const viewStatus = collectionStatuses.includes(statusParam) ? statusParam : ''
  const viewArchived = query.get('archived') === 'true'
  const page = Number(query.get('page') ?? 1)
  const limit = 20
  const viewOffset = Number.isSafeInteger(page) && page > 1 && page < 1000000 ? (page - 1) * limit : 0
  const request = useRef<AbortController>(null)
  const restoredKey = useRef('')
  const loading = useLiveValue(true)
  const error = useLiveValue('')
  const reviewCount = useLiveValue(0)
  const failedImages = useLiveValue<Record<string, string>>({})
  const completed = () =>
    records.current.filter((r) => r.status === 'completed').length
  function changeFilter(key: string, value: string) {
    const next = new URLSearchParams(query)
    if (value) next.set(key, value)
    else next.delete(key)
    if (key !== 'page') next.delete('page')
    if (next.toString() !== query.toString()) setQuery(next)
  }

  async function load(initial = false) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const options = { signal: controller.signal }
    if (initial) loading.current = true
    try {
      const params = new URLSearchParams({
        kind: viewKind,
        status: viewStatus,
        archived: String(viewArchived),
        limit: String(limit),
        offset: String(viewOffset),
      })
      const [data, wiki, reviews] = await Promise.all([
        api<{ items: RecordItem[]; total: number }>('/records?' + params, options),
        api<{ items: WikiPage[] }>('/wiki', options).catch(() => null),
        api<Reviews>('/reviews', options).catch(() => null),
      ])
      if (controller.signal.aborted) return
      reviewCount.current = reviews?.items.length || 0
      records.current = data.items
      total.current = data.total
      if (wiki) {
        wikiCount.current = wiki.items.length
        pages.current = wiki.items.slice(0, 4)
      }
      error.current = ''
    } catch (e) {
      if (!controller.signal.aborted) error.current = (e as Error).message
    } finally {
      if (request.current === controller) {
        request.current = null
        if (!controller.signal.aborted) loading.current = false
      }
    }
  }
  function hostname(url: string | null) {
    try {
      return url ? new URL(url).hostname.replace(/^www\./, '') : '自己的记录'
    } catch {
      return '外部内容'
    }
  }
  useEffect(() => {
    void load(true)
    const timer = window.setInterval(() => {
      if (!document.hidden && !request.current) void load()
    }, 5000)
    return () => {
      request.current?.abort()
      window.clearInterval(timer)
    }
  }, [viewKind, viewStatus, viewArchived, viewOffset, refreshVersion])

  const hasLoaded = !loading.current
  useEffect(() => {
    if (!hasLoaded || loading.current || restoredKey.current === location.key) return
    restoredKey.current = location.key
    // 用户已经点了筛选器时，不要让迟到的列表响应抢走焦点。
    if (document.activeElement && document.activeElement !== document.body) return
    // 返回时等列表完成渲染再恢复焦点，归档后卡片不存在时回到标题。
    const saved = readTabDraft<{ search: string; id: string; top: number }>(listPositionKey)
    const restore = location.state?.restoreCollection || navigationType === 'POP'
    if (restore && saved?.search === location.search) {
      const card = document.getElementById('collection-record-' + saved.id)
      if (card) {
        card.focus({ preventScroll: true })
        window.scrollTo(0, saved.top)
        return
      }
      document.getElementById('collection-title')?.focus({ preventScroll: true })
    }
    window.scrollTo(0, 0)
  }, [hasLoaded, location.key, location.search, location.state, navigationType])
  const viewTotal = total.current
  const viewReviewCount = reviewCount.current
  const viewRecords = records.current
  const viewFailedImages = failedImages.current
  const viewLoading = loading.current
  const viewError = error.current
  const viewWikiCount = wikiCount.current
  const viewPages = pages.current
  const viewCompleted = completed()
  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">个人资料库</span>
          <h1 id="collection-title" tabIndex={-1}>
            内容<span className="title-count">{viewTotal}</span>
          </h1>
          <p>保存原始资料，留下每一次思考</p>
        </div>
        <span className="heading-note">
          <Icon name="clock" />
          按收藏时间排列
        </span>
      </div>
      <Link to="/reviews" className="review-entry paper">
        <span className="review-entry-icon">
          <Icon name="clock" />
        </span>
        <div>
          <strong>
            今日回顾
            {viewReviewCount ? (
              <span className="review-count">{viewReviewCount} 条</span>
            ) : null}
          </strong>
          <span>
            {viewReviewCount
              ? '已有旧内容可供回顾，查看它们与近期收藏的联系'
              : '从收藏记录与已有联系中，重新发现旧内容'}
          </span>
        </div>
        <span className="review-entry-action">
          <span className="review-entry-label">查看回顾</span>
          <Icon name="arrow" />
        </span>
      </Link>
      <div className="library-layout">
        <section>
          <div className="collection-toolbar">
            <div className="filter-tabs">
              {[
                { id: '', label: '全部内容' },
                { id: 'link', label: '链接' },
                { id: 'text', label: '随手记' },
                { id: 'file', label: '附件' },
                { id: 'mixed', label: '混合' },
              ].map((tab) => (
                <button
                  key={tab.id}
                  className={classes('', { selected: viewKind === tab.id })}
                  aria-pressed={viewKind === tab.id}
                  onClick={() => changeFilter('kind', tab.id)}
                >
                  {tab.label}
                </button>
              ))}
            </div>
            <Picker
              label="按处理状态筛选"
              value={viewStatus}
              options={[
                { id: '', label: '全部状态' },
                ...collectionStatuses.map((id) => ({ id, label: statusLabels[id] })),
              ]}
              onValueChange={(value) => changeFilter('status', value)}
            />
          </div>
          <div className="list-caption">
            <span>
              {viewArchived ? '已归档' : '最近收藏'}{' '}
              <span className="subtle">{viewTotal} 条内容</span>
            </span>
            <Link className="text-link" to="/trash">回收站</Link>
            <label className="archive-toggle">
              <input
                checked={viewArchived}
                type="checkbox"
                onChange={(event) => {
                  changeFilter('archived', event.currentTarget.checked ? 'true' : '')
                }}
              />{' '}
              查看归档
            </label>
          </div>
          {viewError ? (
            <div className="error-panel">
              <strong>暂时无法读取知识库</strong>
              <p>{viewError}</p>
              <button
                className="button"
                onClick={() => {
                  load(true)
                }}
              >
                重新连接
              </button>
              <Link to="/settings">检查设置</Link>
            </div>
          ) : viewLoading ? (
            <div className="empty-state">
              <span className="spinner" />
              <p>正在打开你的知识空间…</p>
            </div>
          ) : !viewRecords.length ? (
            <div className="empty-state paper">
              <div className="empty-symbol">
                <Icon name="archive" size={28} />
              </div>
              <h2>{viewKind || viewStatus ? '没有符合当前筛选的收藏' : viewArchived ? '暂无归档内容' : '保存第一份资料'}</h2>
              {viewKind || viewStatus ? (
                <button type="button" className="button" onClick={() => setQuery(viewArchived ? { archived: 'true' } : {})}>清除筛选</button>
              ) : !viewArchived ? (
                <Link to="/capture" className="button primary">
                  <Icon name="plus" />
                  记录内容
                </Link>
              ) : null}
            </div>
          ) : (
            <div className="record-grid" aria-label="收藏列表">
              {(viewRecords ?? []).map((record) => (
                <Link
                  key={record.id}
                  id={'collection-record-' + record.id}
                  to={'/records/' + record.id}
                  state={{ collectionSearch: location.search }}
                  className="record-card"
                  onClick={() => writeTabDraft(listPositionKey, { search: location.search, id: record.id, top: window.scrollY })}
                >
                  {record.preview?.thumbnail_url &&
                  viewFailedImages[record.id] !==
                    record.preview.thumbnail_url ? (
                    <div className="record-cover">
                      <img
                        src={record.preview.thumbnail_url}
                        alt={record.preview.label}
                        loading="lazy"
                        onError={() => {
                          failedImages.current = {
                            ...failedImages.current,
                            [record.id]: record.preview!.thumbnail_url!,
                          }
                        }}
                      />
                      {record.preview.origin === 'page_screenshot' ? (
                        <span className="video-cover-label">网页快照</span>
                      ) : record.preview.kind === 'video' ? (
                        <span className="video-cover-label">
                          <Icon name="play" size={16} />
                          视频
                          {record.preview.duration_seconds ? (
                            <span>
                              {' '}
                              ·{' '}
                              {Math.floor(record.preview.duration_seconds / 60)}
                              :
                              {String(
                                Math.floor(
                                  record.preview.duration_seconds % 60,
                                ),
                              ).padStart(2, '0')}
                            </span>
                          ) : null}
                        </span>
                      ) : null}
                    </div>
                  ) : null}
                  <div className="record-content">
                    <div className="record-meta">
                      <span className="content-kind">
                        <Icon
                          name={
                            record.kind === 'link'
                              ? 'link'
                              : record.kind === 'text'
                                ? 'note'
                                : 'file'
                          }
                        />
                        {kindLabels[record.kind]}
                      </span>
                      <span className="meta-separator">/</span>
                      <time>{date(record.created_at)}</time>
                    </div>
                    <h2>{record.title}</h2>
                    <p className="card-excerpt">
                      {record.summary ||
                        record.content ||
                        record.notes ||
                        '原始内容已保存，等待后台读取与整理'}
                    </p>
                    {record.topics.length ? (
                      <div className="topic-row">
                        {(record.topics.slice(0, 3) ?? []).map((topic) => (
                          <span key={topic} className="topic">
                            {topic}
                          </span>
                        ))}
                      </div>
                    ) : null}
                  </div>
                  {record.preview_status === 'unavailable' ? (
                    <div className="card-preview-warning">
                      预览暂不可用，可在详情重试
                    </div>
                  ) : null}
                  <div className="record-side">
                    <StatusBadge status={record.status} />
                    <span className="source-host">{hostname(record.url)}</span>
                  </div>
                </Link>
              ))}
            </div>
          )}
          {viewTotal > limit ? (
            <div className="pagination">
              <button
                className="button"
                disabled={viewOffset === 0}
                onClick={() => {
                  changeFilter('page', viewOffset > limit ? String(viewOffset / limit) : '')
                }}
              >
                上一页
              </button>
              <span>
                {Math.floor(viewOffset / limit) + 1} /{' '}
                {Math.ceil(viewTotal / limit)}
              </span>
              <button
                className="button"
                disabled={viewOffset + limit >= viewTotal}
                onClick={() => {
                  changeFilter('page', String(viewOffset / limit + 2))
                }}
              >
                下一页
              </button>
            </div>
          ) : null}
        </section>
        <aside className="context-column">
          <section className="index-card paper">
            <div className="section-title">
              <h2>知识索引</h2>
              <Icon name="wiki" />
            </div>
            <div className="index-total">
              {viewWikiCount}
              <span>个 Wiki 页面</span>
            </div>
            <p>收藏中的知识按主题汇合，每一节都能追溯原文</p>
            <Link to="/wiki" className="text-link">
              浏览知识 Wiki
              <Icon name="arrow" />
            </Link>
          </section>
          <div className="side-section">
            <div className="section-title">
              <h3>最近更新的 Wiki</h3>
              <Icon name="wiki" size={18} />
            </div>
            {(viewPages ?? []).map((page) => (
              <Link key={page.id} to={'/wiki/' + page.id} className="wiki-mini">
                <span className="wiki-mini-icon">
                  <Icon name="wiki" size={17} />
                </span>
                <span>
                  {page.title}
                  <small>
                    {page.source_ids.length} 份来源 · v{page.version}
                  </small>
                </span>
                <Icon name="arrow" size={15} />
              </Link>
            ))}
            {!viewPages.length ? (
              <p className="side-empty">
                整理后的知识会在这里汇聚。
                <br />
                每个页面都能回到原始来源。
              </p>
            ) : null}
          </div>
          <div className="quiet-note">
            <Icon name="link" />
            <div>
              <strong>从原文到知识</strong>
              <p>
                本页 {viewCompleted} 条已整理
                <br />
                每次收藏与来源版本独立保留
              </p>
              <Link to="/graph" className="text-link">
                探索知识图谱
                <Icon name="arrow" />
              </Link>
            </div>
          </div>
        </aside>
      </div>
    </>
  )
}
