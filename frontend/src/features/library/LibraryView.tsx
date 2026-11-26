import { useEffect, useRef } from 'react'
import { Link } from 'react-router'
import { useLiveValue, useUpdateEffect, classes } from '../../reactSupport'
import {
  api,
  date,
  kindLabels,
  type RecordItem,
  type Reviews,
  type WikiPage,
} from '../../api'
import { useAppState } from '../../state'
import { Picker } from '../../components/bencho/picker/Picker'
import Icon from '../../components/Icon'
import StatusBadge from '../../components/StatusBadge'
export default function LibraryView() {
  const { refreshVersion } = useAppState()

  const records = useLiveValue<RecordItem[]>([])
  const pages = useLiveValue<WikiPage[]>([])
  const total = useLiveValue(0)
  const wikiCount = useLiveValue(0)
  const kind = useLiveValue('')
  const status = useLiveValue('')
  const archived = useLiveValue(false)
  const loading = useLiveValue(true)
  const error = useLiveValue('')
  const offset = useLiveValue(0)
  const limit = 20
  const reviewCount = useLiveValue(0)
  const failedImages = useLiveValue<Record<string, string>>({})
  const completed = () =>
    records.current.filter((r) => r.status === 'completed').length
  async function load(initial = false) {
    if (initial) loading.current = true
    try {
      const params = new URLSearchParams({
        kind: kind.current,
        status: status.current,
        archived: String(archived.current),
        limit: String(limit),
        offset: String(offset.current),
      })
      const [data, wiki, reviews] = await Promise.all([
        api<{ items: RecordItem[]; total: number }>('/records?' + params),
        api<{ items: WikiPage[] }>('/wiki'),
        api<Reviews>('/reviews').catch(() => null),
      ])
      reviewCount.current = reviews?.items.length || 0
      records.current = data.items
      total.current = data.total
      wikiCount.current = wiki.items.length
      pages.current = wiki.items.slice(0, 4)
      error.current = ''
    } catch (e) {
      error.current = (e as Error).message
    } finally {
      loading.current = false
    }
  }
  const timer = useRef<ReturnType<typeof setInterval>>(undefined)
  useUpdateEffect(() => {
    void (() => {
      offset.current = 0
      void load(true)
    })()
  }, [kind.current, status.current, archived.current])
  useUpdateEffect(() => {
    void (() => load())()
  }, [offset.current, refreshVersion])
  function hostname(url: string | null) {
    try {
      return url ? new URL(url).hostname.replace(/^www\./, '') : '自己的记录'
    } catch {
      return '外部内容'
    }
  }
  useEffect(() => {
    void (() => {
      void load()
      timer.current = setInterval(() => {
        if (!document.hidden) void load()
      }, 5000)
    })()
    return () => {
      ;(() => clearInterval(timer.current))()
    }
  }, [])
  const viewTotal = total.current
  const viewReviewCount = reviewCount.current
  const viewKind = kind.current
  const viewStatus = status.current
  const viewArchived = archived.current
  const viewRecords = records.current
  const viewFailedImages = failedImages.current
  const viewLoading = loading.current
  const viewError = error.current
  const viewOffset = offset.current
  const viewWikiCount = wikiCount.current
  const viewPages = pages.current
  const viewCompleted = completed()
  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">个人资料库</span>
          <h1>
            我的收藏<span className="title-count">{viewTotal}</span>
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
                  onClick={() => {
                    kind.current = tab.id
                  }}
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
                { id: 'completed', label: '整理完成' },
                { id: 'queued', label: '等待整理' },
                { id: 'running', label: '正在整理' },
                { id: 'failed', label: '处理失败' },
                { id: 'waiting_configuration', label: '等待配置' },
                { id: 'budget_exceeded', label: '额度不足' },
                { id: 'cancelled', label: '已停止' },
              ]}
              onValueChange={(value) => {
                status.current = value
              }}
            />
          </div>
          <div className="list-caption">
            <span>
              {viewArchived ? '已归档' : '最近收藏'}{' '}
              <span className="subtle">{viewTotal} 条内容</span>
            </span>
            <label className="archive-toggle">
              <input
                checked={viewArchived}
                type="checkbox"
                onChange={(event) => {
                  archived.current = event.currentTarget.checked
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
              <h2>{viewArchived ? '暂无归档内容' : '保存第一份资料'}</h2>
              <p>文字、链接、截图和文件，都可以从同一个入口保存</p>
              {!viewArchived ? (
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
                  to={'/records/' + record.id}
                  className="record-card"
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
                  offset.current -= limit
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
                  offset.current += limit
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
