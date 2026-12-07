import { useEffect, Fragment } from 'react'
import { Link } from 'react-router'
import { useLiveValue, useUpdateEffect } from '../../reactSupport'
import {
  type GraphData,
  type GraphDetail,
  type GraphEdge,
  type GraphNode,
  type RecordItem,
  relationLabels,
} from '../../api'
import Icon from '../../components/Icon'
export default function GraphInspector(
  props: {
    node: GraphNode | null
    edge: GraphEdge | null
    detail: GraphDetail | null
    data: GraphData | null
    loading: boolean
    error: string
  } & {
    onClose: () => void
    onRetry: () => void
    onExpand: () => void
    onNode: (value: GraphNode) => void
    onEdge: (value: GraphEdge) => void
    onSource: (id: string) => void
    onFeedback: (value: string) => void
    onEdit: (record: RecordItem) => void
  },
) {
  const tab = useLiveValue('history')
  const imageFailed = useLiveValue(false)
  const kinds: Record<string, string> = {
    record: '收藏事件',
    resource: '内容资源',
    topic: '主题',
    wiki: 'Wiki',
  }
  useEffect(() => {
    void (() => {
      tab.current = props.edge ? 'evidence' : 'history'
      imageFailed.current = false
    })()
  }, [props.node?.id || props.edge?.id])
  useUpdateEffect(() => {
    void (() => {
      imageFailed.current = false
    })()
  }, [props.detail?.preview?.thumbnail_url])
  const connections = () =>
    props.node
      ? (props.data?.edges || []).filter(
          (edge) =>
            edge.source === props.node?.id || edge.target === props.node?.id,
        )
      : []
  const related = () => {
    const ids = new Set(
      connections().flatMap((edge) => [edge.source, edge.target]),
    )
    return (props.data?.nodes || []).filter(
      (node) => node.id !== props.node?.id && ids.has(node.id),
    )
  }
  const preview = () => props.detail?.preview
  const targetRecord = () =>
    props.detail?.media_record_id
      ? '/records/' + props.detail.media_record_id
      : props.node?.href
  const external = () => {
    // 封面始终走本站，外链只允许用户主动打开HTTP/HTTPS地址。
    try {
      const url = new URL(props.detail?.url || preview()?.source_url || '')
      return ['http:', 'https:'].includes(url.protocol) ? url.href : ''
    } catch {
      return ''
    }
  }
  const relationTitle = (edge: GraphEdge) =>
    relationLabels[edge.label] || edge.label
  const evidenceState = (edge: GraphEdge) =>
    edge.feedback === 'fact'
      ? '系统事实'
      : edge.feedback === 'accepted'
        ? '已认可'
        : 'AI 建议 · 待核对'
  const failure = () =>
    props.detail?.previews.find((item) => item.error_message)?.error_message
  const date = (value: string) =>
    new Date(value).toLocaleDateString('zh-CN', {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    })
  function changeTab(event: React.KeyboardEvent, value: string) {
    tab.current = value
    const target = event.currentTarget as HTMLElement
    const next =
      value === 'history'
        ? target.previousElementSibling
        : target.nextElementSibling
    ;(next as HTMLElement | null)?.focus()
  }
  const viewImageFailed = imageFailed.current
  const viewFailure = failure()
  const viewTargetRecord = targetRecord()
  const viewPreview = preview()
  const viewExternal = external()
  const viewTab = tab.current
  const viewConnections = connections()
  const viewRelated = related()
  return (
    <>
      <section
        className="graph-inspector"
        aria-label="内容详情"
        aria-busy={props.loading}
      >
        <header className="graph-inspector-heading">
          <div>
            <span className="graph-meta">
              {props.node
                ? kinds[props.node.kind]
                : props.edge
                  ? evidenceState(props.edge)
                  : '内容探索'}
            </span>
            <h2 id="graph-detail-title">
              {props.detail?.node.full_label || props.node?.full_label || props.node?.label ||
                (props.edge ? relationTitle(props.edge) : '沿着联系，找到内容')}
            </h2>
            {!!props.detail?.node.aliases?.length && (
              <p className="graph-meta graph-aliases">别名 · {props.detail.node.aliases.join('、')}</p>
            )}
          </div>
          {props.node || props.edge ? (
            <button
              className="icon-button"
              aria-label="关闭详情"
              onClick={() => {
                props.onClose()
              }}
            >
              <Icon name="close" />
            </button>
          ) : null}
        </header>
        {!props.node && !props.edge ? (
          <div className="graph-inspector-idle">
            <Icon name="branch" size={32} />
            <p>选择一个节点，查看原始内容与收藏历史</p>
            <small>选择连线，核对关系背后的依据</small>
          </div>
        ) : (
          <Fragment>
            {props.loading ? (
              <p className="graph-detail-status" role="status">
                正在读取内容…
              </p>
            ) : props.error ? (
              <div className="graph-detail-status" role="alert">
                <p>{props.error}</p>
                <button
                  className="text-link"
                  onClick={() => {
                    props.onRetry()
                  }}
                >
                  重新读取
                </button>
              </div>
            ) : props.detail && props.node ? (
              <Fragment>
                {viewPreview?.thumbnail_url &&
                !viewImageFailed &&
                viewTargetRecord ? (
                  <Link
                    to={viewTargetRecord}
                    className="graph-media"
                    aria-label="打开媒体收藏详情"
                  >
                    <img
                      src={viewPreview.thumbnail_url}
                      alt={viewPreview.label || props.node.label}
                      onError={() => {
                        imageFailed.current = true
                      }}
                    />
                    {viewPreview.kind === 'video' ? (
                      <span className="graph-media-play">
                        <Icon name="play" size={24} />
                      </span>
                    ) : null}
                    {viewPreview.origin === 'page_screenshot' ? (
                      <span className="graph-media-caption">网页快照</span>
                    ) : null}
                  </Link>
                ) : viewImageFailed ||
                  props.detail.preview_status === 'unavailable' ||
                  props.detail.preview_status === 'pending' ? (
                  <p className="graph-preview-status">
                    {viewImageFailed
                      ? '预览文件暂不可用，可打开收藏查看原件'
                      : props.detail.preview_status === 'pending'
                        ? '预览正在准备，可先查看文字内容'
                        : viewFailure || '暂未取得可用画面'}
                  </p>
                ) : null}
                {viewExternal ? (
                  <a
                    href={viewExternal}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="button small graph-original-link"
                  >
                    {viewPreview?.kind === 'video'
                      ? '打开原视频'
                      : '打开原始链接'}
                    <Icon name="arrow" size={16} />
                  </a>
                ) : null}
                {props.detail.summary || props.detail.content ? (
                  <div className="graph-summary">
                    <span className="graph-meta">
                      {props.detail.summary_label || 'Wiki 内容'}
                    </span>
                    <p>{props.detail.summary || props.detail.content}</p>
                  </div>
                ) : props.detail.record?.content ? (
                  <p className="graph-summary graph-original-text">
                    {props.detail.record.content}
                  </p>
                ) : null}
                <div className="graph-detail-actions">
                  {props.detail.record && !props.detail.record.archived && (
                    <button className="text-link" onClick={() => props.onEdit(props.detail!.record!)}>
                      编辑收藏
                    </button>
                  )}
                  {viewTargetRecord ? (
                    <Link to={viewTargetRecord} className="text-link">
                      {props.node.kind === 'wiki' ? '打开 Wiki' : props.detail.record?.knowledge_update_required ? '打开收藏并更新知识' : '打开收藏'}
                      <Icon name="arrow" size={14} />
                    </Link>
                  ) : null}
                  <button
                    className="text-link"
                    onClick={() => {
                      props.onExpand()
                    }}
                  >
                    以此为中心展开
                  </button>
                </div>
              </Fragment>
            ) : null}
            <div
              className="graph-detail-tabs"
              role="tablist"
              aria-label="内容详情分类"
            >
              <button
                id="graph-history-tab"
                role="tab"
                aria-selected={viewTab === 'history'}
                tabIndex={viewTab === 'history' ? 0 : -1}
                aria-controls="graph-tab-content"
                onClick={() => {
                  tab.current = 'history'
                }}
                onKeyDown={(event) => {
                  if (event.key !== 'ArrowRight') return
                  event.preventDefault()
                  changeTab(event, 'evidence')
                }}
              >
                收藏历史
                {props.detail?.capture_count != null ? (
                  <span>{props.detail.capture_count}</span>
                ) : null}
              </button>
              <button
                id="graph-evidence-tab"
                role="tab"
                aria-selected={viewTab === 'evidence'}
                tabIndex={viewTab === 'evidence' ? 0 : -1}
                aria-controls="graph-tab-content"
                onClick={() => {
                  tab.current = 'evidence'
                }}
                onKeyDown={(event) => {
                  if (event.key !== 'ArrowLeft') return
                  event.preventDefault()
                  changeTab(event, 'history')
                }}
              >
                关联依据
              </button>
            </div>
            <div
              id="graph-tab-content"
              role="tabpanel"
              aria-labelledby={
                viewTab === 'history'
                  ? 'graph-history-tab'
                  : 'graph-evidence-tab'
              }
              className="graph-tab-content"
            >
              {viewTab === 'history' ? (
                <Fragment>
                  {props.detail?.timeline.length ? (
                    <ol className="capture-timeline">
                      {(props.detail.timeline ?? []).map((record) => (
                        <li key={record.id}>
                          <time dateTime={record.created_at}>
                            {date(record.created_at)}
                          </time>
                          <Link to={'/records/' + record.id}>
                            {record.title}
                          </Link>
                          {props.node?.kind === 'resource' && !record.archived && (
                            <button className="text-link" onClick={() => props.onEdit(record)}>编辑此收藏</button>
                          )}
                          {record.notes ? <p>{record.notes}</p> : null}
                          {record.archived ? (
                            <span className="graph-meta">已归档</span>
                          ) : null}
                        </li>
                      ))}
                    </ol>
                  ) : (
                    <p className="graph-meta">
                      {props.node?.kind === 'topic' ||
                      props.node?.kind === 'wiki'
                        ? '可通过下方相关内容查看具体收藏'
                        : '选择内容资源可查看它的收藏时间线'}
                    </p>
                  )}
                  {props.detail?.truncated ? (
                    <p className="notice">
                      共 {props.detail.capture_count} 次收藏，当前展示最近{' '}
                      {props.detail.timeline.length} 次
                    </p>
                  ) : null}
                </Fragment>
              ) : (
                <Fragment>
                  {props.edge ? (
                    <Fragment>
                      <span className="graph-relation-state">
                        {evidenceState(props.edge)}
                      </span>
                      <h3>{relationTitle(props.edge)}</h3>
                      <p>
                        {props.edge.explanation ||
                          '该关系来自已保存的收藏与来源'}
                      </p>
                      {(props.edge.evidence ?? []).map((item) => (
                        <blockquote key={item.source_id}>
                          {item.quote ? <p>{item.quote}</p> : null}
                          <span className="graph-meta">
                            来源版本 v{item.version} ·{' '}
                          </span>
                          <button
                            className="text-link"
                            onClick={() => {
                              props.onSource(item.source_id)
                            }}
                          >
                            核对来源
                          </button>
                        </blockquote>
                      ))}
                      {!props.edge.evidence.length &&
                      props.edge.feedback !== 'fact' ? (
                        <p className="graph-meta">
                          来自主题整理，尚无片段级来源映射
                        </p>
                      ) : null}
                      {['topic', 'relation'].includes(props.edge.kind) &&
                      props.edge.reference_id ? (
                        <div className="button-row">
                          <button
                            className="button small"
                            onClick={() => {
                              props.onFeedback('accepted')
                            }}
                          >
                            认可关系
                          </button>
                          <button
                            className="button small"
                            onClick={() => {
                              props.onFeedback('ignored')
                            }}
                          >
                            忽略关系
                          </button>
                        </div>
                      ) : null}
                    </Fragment>
                  ) : viewConnections.length ? (
                    <Fragment>
                      {(viewConnections ?? []).map((item) => (
                        <button
                          key={item.id}
                          className="graph-evidence-row"
                          onClick={() => {
                            props.onEdge(item)
                          }}
                        >
                          <span>{relationTitle(item)}</span>
                          <small>{evidenceState(item)}</small>
                          <Icon name="arrow" size={14} />
                        </button>
                      ))}
                    </Fragment>
                  ) : (
                    <p className="graph-meta">当前图中暂无关联依据</p>
                  )}
                </Fragment>
              )}
            </div>
            {props.node && viewRelated.length ? (
              <section className="graph-related">
                <h3>当前图中的相关内容</h3>
                {(viewRelated ?? []).map((item) => (
                  <button
                    key={item.id}
                    onClick={() => {
                      props.onNode(item)
                    }}
                  >
                    <span>
                      <small>{kinds[item.kind]}</small>
                      {item.label}
                    </span>
                    <Icon name="arrow" size={14} />
                  </button>
                ))}
              </section>
            ) : null}
            {props.node?.kind === 'resource' &&
            props.detail?.capture_count &&
            props.detail.capture_count > 1 ? (
              <p className="graph-recapture">
                <Icon name="clock" size={16} />
                再次收藏 · 同一资源有 {props.detail.capture_count} 次收藏记录
              </p>
            ) : null}
          </Fragment>
        )}
      </section>
    </>
  )
}
