import { useEffect, useRef, Fragment } from 'react'
import { Link } from 'react-router'
import {
  useLiveValue,
  useUpdateEffect,
  afterPaint,
  classes,
  routeHref,
  usePageLocation,
  useAppNavigate,
} from '../../reactSupport'
import {
  api,
  date,
  kindLabels,
  locationLabel,
  post,
  relationLabels,
  type MediaPreview,
  type RecordDetail,
  type Source,
} from '../../api'
import { useAppState } from '../../state'
import Icon from '../../components/Icon'
import { StepPlayer } from '../../components/bencho/step-player/StepPlayer'
import StatusBadge from '../../components/StatusBadge'
import MarkdownContent from '../../components/MarkdownContent'
import Dialog from '../../components/Dialog'
import CaptureParts from './CaptureParts'
export default function RecordView() {
  const { invalidate, notify, refreshVersion } = useAppState()

  const route = usePageLocation()
  const router = useAppNavigate()
  const record = useLiveValue<RecordDetail | null>(null)
  const error = useLiveValue('')
  const busy = useLiveValue(false)
  const tab = useLiveValue('analysis')
  const analysisId = useLiveValue('')
  const selectedAttachment = useLiveValue('')
  const editing = useLiveValue(false)
  const highlighted = useLiveValue('')
  const selectedPlatform = useLiveValue('')
  const failedMedia = useLiveValue('')
  const failedThumbnails = useLiveValue<Record<string, boolean>>({})
  const mediaChosen = useLiveValue(false)
  const seekTime = useLiveValue<number | null>(null)
  const editForm = useLiveValue({
    title: '',
    content: '',
    notes: '',
    purpose: 'auto',
  })
  const media = useRef<HTMLMediaElement>(null)
  const inputStatus: Record<string, string> = {
    queued: '等待读取',
    succeeded: '已读取',
    failed: '读取失败',
    skipped: '未读取',
    partial: '已读取部分内容',
    waiting_browser: '等待浏览器处理',
    unavailable: '未取得有效内容',
  }
  const analysis = () =>
    record.current?.analyses.find((a) => a.id === analysisId.current) ||
    record.current?.analyses[0]
  const currentRun = () => record.current?.runs[0]
  const attachment = () =>
    record.current?.attachments.find((a) => a.id === selectedAttachment.current)
  const mediaItems = () => {
    const value = record.current
    if (!value) return []
    const items = [...(value.previews || [])]
    const currentIds = new Set(
      value.inputs?.filter((i) => i.included).map((i) => i.attachment_id),
    )
    for (const file of value.attachments) {
      if (
        !file.media_type.startsWith('image/') &&
        !file.media_type.startsWith('video/')
      )
        continue
      if (
        value.inputs?.length &&
        !currentIds.has(file.id) &&
        file.id !== selectedAttachment.current
      )
        continue
      if (!items.some((i) => i.attachment_id === file.id))
        items.push({
          id: file.id,
          attachment_id: file.id,
          kind: file.media_type.startsWith('video/') ? 'video' : 'image',
          label: file.filename,
          thumbnail_url: null,
          media_url: '/api/files/' + file.id,
        })
    }
    return items
  }
  const activePreview = () =>
    selectedPlatform.current
      ? mediaItems().find((i) => i.id === selectedPlatform.current)
      : mediaItems().find((i) => i.attachment_id === selectedAttachment.current)
  function chooseMedia(item: MediaPreview, manual = true) {
    mediaChosen.current = manual
    selectedAttachment.current = item.attachment_id || ''
    selectedPlatform.current = item.attachment_id ? '' : item.id || ''
    failedMedia.current = ''
    seekTime.current = null
  }
  function chooseAttachment(id: string) {
    mediaChosen.current = true
    selectedAttachment.current = id
    selectedPlatform.current = ''
    failedMedia.current = ''
  }
  function seek() {
    if (
      media.current &&
      seekTime.current !== null &&
      media.current.readyState >= 1
    ) {
      media.current.currentTime = seekTime.current
      seekTime.current = null
    }
  }
  const visibleSources = () =>
    record.current?.sources.filter(
      (s) =>
        s.version === record.current?.version || s.id === highlighted.current,
    ) || []
  async function load() {
    try {
      record.current = await api<RecordDetail>('/records/' + route.params.id)
      error.current = ''
      if (
        selectedPlatform.current &&
        !mediaItems().some((i) => i.id === selectedPlatform.current)
      )
        selectedPlatform.current = ''
      if (!selectedAttachment.current && !selectedPlatform.current) {
        const first =
          mediaItems().find((i) => i.thumbnail_url) || mediaItems()[0]
        if (first) chooseMedia(first, false)
        else
          selectedAttachment.current = record.current.attachments[0]?.id || ''
      }
      // 异步封面就绪后自动选成功来源；手动切换或引用定位后保持用户选择。
      if (!mediaChosen.current && !activePreview()?.thumbnail_url) {
        const first = mediaItems().find((i) => i.thumbnail_url)
        if (first) chooseMedia(first, false)
      }
      await openHash()
    } catch (e) {
      error.current = (e as Error).message
    }
  }
  async function openHash() {
    if (route.hash.startsWith('#source-')) {
      const sourceId = route.hash.substring(8)
      if (highlighted.current === sourceId) return
      await jump(sourceId)
      await afterPaint()
      document
        .getElementById('source-' + highlighted.current)
        ?.scrollIntoView({ block: 'center' })
    }
  }
  async function jump(sourceId: string) {
    const source =
      record.current?.sources.find((s) => s.id === sourceId) ||
      (await api<Source>('/sources/' + sourceId))
    if (source.record_id !== record.current?.id) {
      await router('/records/' + source.record_id + '#source-' + sourceId)
      return
    }
    highlighted.current = sourceId
    tab.current = 'original'
    if (source.locator.attachment_id)
      chooseAttachment(source.locator.attachment_id)
    seekTime.current = source.locator.start ?? null
    await afterPaint()
    seek()
    document
      .getElementById('source-' + sourceId)
      ?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }
  async function action(name: string) {
    if (!record.current) return
    busy.current = true
    try {
      await post('/records/' + record.current.id + '/' + name)
      invalidate()
      await load()
      notify(
        name === 'archive' ? '归档状态已更新。' : '已提交，后台将继续处理。',
      )
    } catch (e) {
      notify((e as Error).message, true)
    } finally {
      busy.current = false
    }
  }
  function beginEdit() {
    if (!record.current) return
    const { title, content, notes, purpose } = record.current
    editForm.current = { title, content, notes, purpose }
    editing.current = true
  }
  async function saveEdit() {
    if (!record.current) return
    busy.current = true
    try {
      await api('/records/' + record.current.id, {
        method: 'PUT',
        body: JSON.stringify({
          ...editForm.current,
          version: record.current.version,
        }),
      })
      editing.current = false
      invalidate()
      await load()
      notify('修改已保存，将整理新版本。')
    } catch (e) {
      notify((e as Error).message, true)
    } finally {
      busy.current = false
    }
  }
  async function feedback(id: string, value: string) {
    try {
      await api('/relations/' + id, {
        method: 'PATCH',
        body: JSON.stringify({ feedback: value }),
      })
      await load()
    } catch (e) {
      notify((e as Error).message, true)
    }
  }
  async function retryInput(id: string, partId?: string) {
    if (!record.current) return
    busy.current = true
    try {
      await post(
        `/records/${record.current.id}/inputs/${id}${partId ? '/parts/' + partId : ''}/retry`,
      )
      await load()
      invalidate()
      notify('已创建新的读取版本，成功部分与历史引用继续保留。')
    } catch (e) {
      notify((e as Error).message, true)
    } finally {
      busy.current = false
    }
  }
  async function insightFeedback(id: string, value: string) {
    try {
      await api('/insights/' + id, {
        method: 'PATCH',
        body: JSON.stringify({ feedback: value }),
      })
      await load()
    } catch (e) {
      notify((e as Error).message, true)
    }
  }
  async function retryInsight(id: string) {
    try {
      await post('/insights/' + id + '/retry')
      await load()
    } catch (e) {
      notify((e as Error).message, true)
    }
  }
  const timer = useRef<ReturnType<typeof setInterval>>(undefined)
  useUpdateEffect(() => {
    void (() => {
      record.current = null
      analysisId.current = ''
      mediaChosen.current = false
      selectedAttachment.current = ''
      selectedPlatform.current = ''
      failedMedia.current = ''
      seekTime.current = null
      highlighted.current = ''
      tab.current = 'analysis'
      void load()
    })()
  }, [route.params.id])
  useUpdateEffect(() => {
    void openHash()
  }, [route.hash])
  useUpdateEffect(() => {
    void load()
  }, [refreshVersion])
  useEffect(() => {
    void (() => {
      void load()
      timer.current = setInterval(() => {
        if (!document.hidden && !editing.current) void load()
      }, 5000)
    })()
    return () => {
      ;(() => clearInterval(timer.current))()
    }
  }, [])
  const viewRecord = record.current
  const viewActivePreview = activePreview()
  const viewFailedThumbnails = failedThumbnails.current
  const viewFailedMedia = failedMedia.current
  const viewBusy = busy.current
  const viewMediaItems = mediaItems()
  const viewError = error.current
  const viewAnalysis = analysis()
  const viewTab = tab.current
  const viewCurrentRun = currentRun()
  const viewAnalysisId = analysisId.current
  const viewSelectedAttachment = selectedAttachment.current
  const viewAttachment = attachment()
  const viewVisibleSources = visibleSources()
  const viewHighlighted = highlighted.current
  const viewEditForm = editForm.current
  const viewEditing = editing.current
  return (
    <>
      <Link to="/" className="back-link">
        <Icon name="back" size={16} />
        返回收藏
      </Link>
      {viewError ? (
        <div className="error-panel">
          <h2>无法打开这条记录</h2>
          <p>{viewError}</p>
          <button
            className="button"
            onClick={() => {
              void load()
            }}
          >
            重试
          </button>
        </div>
      ) : !viewRecord ? (
        <div className="empty-state">
          <span className="spinner" />
        </div>
      ) : (
        <Fragment>
          <div className="detail-heading">
            <div>
              <div className="record-meta">
                <span className="content-kind">
                  <Icon
                    name={viewRecord.kind === 'link' ? 'link' : 'note'}
                    size={17}
                  />
                  {kindLabels[viewRecord.kind]}
                </span>
                <span>
                  {date(viewRecord.created_at)} · 原件 v{viewRecord.version}
                </span>
                {viewRecord.archived ? (
                  <span className="topic">已归档</span>
                ) : null}
              </div>
              <h1>{viewRecord.title}</h1>
              {viewRecord.url ? (
                <a
                  href={viewRecord.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="external-source"
                >
                  {viewRecord.url}
                  <Icon name="arrow" size={14} />
                </a>
              ) : null}
            </div>
            <button
              className="button"
              disabled={viewRecord.archived}
              onClick={beginEdit}
            >
              <Icon name="edit" size={16} />
              编辑记录
            </button>
          </div>
          <div className="detail-layout">
            <section>
              {viewActivePreview ? (
                <section className="media-hero paper" aria-label="媒体预览">
                  <div className="media-stage">
                    {viewActivePreview.kind === 'video' &&
                    viewActivePreview.media_url ? (
                      <video
                        key={viewActivePreview.media_url}
                        ref={(element) => {
                          media.current = element
                        }}
                        src={viewActivePreview.media_url}
                        poster={viewActivePreview.thumbnail_url || undefined}
                        controls
                        preload="metadata"
                        onLoadedMetadata={seek}
                        onError={() => {
                          failedMedia.current = activePreview()!.media_url!
                        }}
                      />
                    ) : (viewActivePreview.media_url ||
                        viewActivePreview.thumbnail_url) &&
                      !viewFailedThumbnails[viewActivePreview.id || ''] ? (
                      <img
                        src={
                          viewActivePreview.media_url ||
                          viewActivePreview.thumbnail_url!
                        }
                        alt={viewActivePreview.label}
                        onError={() => {
                          failedThumbnails.current = {
                            ...failedThumbnails.current,
                            [viewActivePreview.id || '']: true,
                          }
                        }}
                      />
                    ) : (
                      <p className="subtle">暂未取得画面，原始来源已保留</p>
                    )}
                  </div>
                  <div className="media-caption">
                    <span>
                      {viewActivePreview.origin === 'page_screenshot'
                        ? '网页快照'
                        : viewActivePreview.kind === 'video'
                          ? '视频封面'
                          : '图片'}{' '}
                      · {viewActivePreview.label}
                    </span>
                    {viewActivePreview.source_url ? (
                      <a
                        href={viewActivePreview.source_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-link"
                      >
                        {viewActivePreview.kind === 'video'
                          ? '打开原视频'
                          : '打开原网页'}
                        <Icon name="arrow" size={15} />
                      </a>
                    ) : viewActivePreview.media_url ? (
                      <a
                        href={viewActivePreview.media_url}
                        target="_blank"
                        rel="noopener"
                        className="text-link"
                      >
                        打开／下载原件
                        <Icon name="arrow" size={15} />
                      </a>
                    ) : null}
                  </div>
                  {viewFailedMedia === viewActivePreview.media_url ? (
                    <p className="notice">
                      浏览器暂不支持此视频编码，请打开或下载原件播放
                    </p>
                  ) : null}
                  {['unavailable', 'partial'].includes(
                    viewRecord.preview_status,
                  ) && !viewRecord.archived ? (
                    <div className="media-caption">
                      <span className="subtle">
                        部分预览未完成，原始资料仍可使用
                      </span>
                      <button
                        className="button small"
                        disabled={viewBusy}
                        onClick={() => {
                          action('previews/retry')
                        }}
                      >
                        重试预览
                      </button>
                    </div>
                  ) : null}
                  {viewMediaItems.length > 1 ? (
                    <div
                      className="media-selector"
                      role="group"
                      aria-label="切换媒体"
                    >
                      {(viewMediaItems ?? []).map((item, index) => (
                        <button
                          key={item.id}
                          className={classes('media-choice', {
                            selected: viewActivePreview.id === item.id,
                          })}
                          aria-pressed={viewActivePreview.id === item.id}
                          aria-label={
                            '查看媒体 ' + (index + 1) + '：' + item.label
                          }
                          onClick={() => {
                            chooseMedia(item)
                          }}
                        >
                          {item.thumbnail_url &&
                          !viewFailedThumbnails[item.id || ''] ? (
                            <img
                              src={item.thumbnail_url}
                              alt=""
                              loading="lazy"
                              onError={() => {
                                failedThumbnails.current = {
                                  ...failedThumbnails.current,
                                  [item.id || '']: true,
                                }
                              }}
                            />
                          ) : (
                            <Icon
                              name={item.kind === 'video' ? 'play' : 'file'}
                            />
                          )}
                          <span>{index + 1}</span>
                        </button>
                      ))}
                    </div>
                  ) : null}
                </section>
              ) : null}
              {viewRecord.inputs?.length ? (
                <details
                  className="paper source-inputs"
                  open={viewRecord.inputs.some((item) =>
                    [
                      'failed',
                      'partial',
                      'waiting_browser',
                      'unavailable',
                    ].includes(item.status),
                  )}
                >
                  <summary>
                    <strong>本次收藏的来源</strong>
                    <span className="subtle">
                      {viewRecord.inputs.length} 项 · 原件 v{viewRecord.version}
                    </span>
                  </summary>
                  {(viewRecord.inputs ?? []).map((item) => (
                    <div key={item.id} className="source-input">
                      <Icon
                        name={
                          item.kind === 'url'
                            ? 'link'
                            : item.kind === 'file'
                              ? 'file'
                              : 'note'
                        }
                        size={17}
                      />
                      <div>
                        {item.url ? (
                          <a
                            href={item.url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            {item.label}
                          </a>
                        ) : (
                          <strong>{item.label}</strong>
                        )}
                        <small>{inputStatus[item.status] || item.status}</small>
                        {item.error ? (
                          <p className="warning-text">{item.error}</p>
                        ) : null}
                        {(item.details ?? []).map((detail) => (
                          <p key={detail} className="subtle">
                            {detail}
                          </p>
                        ))}
                        {item.parts?.length ? (
                          <CaptureParts
                            parts={item.parts}
                            archived={viewRecord.archived}
                            disabled={
                              viewBusy ||
                              [
                                'queued',
                                'running',
                                'waiting_schedule',
                              ].includes(viewRecord.status)
                            }
                            onRetry={(event) => {
                              retryInput(item.id, event)
                            }}
                          />
                        ) : null}
                      </div>
                      {item.origin !== 'notes' ? (
                        <Link
                          to={routeHref({
                            path: '/graph',
                            query: { focus: 'resource:' + item.resource_id },
                          })}
                          className="text-link"
                        >
                          时间线
                        </Link>
                      ) : null}
                      {[
                        'failed',
                        'partial',
                        'waiting_browser',
                        'unavailable',
                      ].includes(item.status) && !viewRecord.archived ? (
                        <button
                          className="button small"
                          disabled={
                            viewBusy ||
                            ['queued', 'running', 'waiting_schedule'].includes(
                              viewRecord.status,
                            )
                          }
                          onClick={() => {
                            retryInput(item.id)
                          }}
                        >
                          重试此来源
                        </button>
                      ) : null}
                    </div>
                  ))}
                </details>
              ) : null}
              {viewRecord.history_matches?.length ? (
                <div className="capture-history notice">
                  <strong>你曾收藏过这里的内容</strong>
                  {(viewRecord.history_matches.slice(0, 5) ?? []).map(
                    (item) => (
                      <Link
                        key={item.resource_id + item.record_id}
                        to={'/records/' + item.record_id}
                      >
                        {date(item.created_at)} · {item.title}
                        {item.archived ? '（已归档）' : ''}
                      </Link>
                    ),
                  )}
                  <p>每次主动收藏分别保留，这次的想法不会覆盖以前的表达。</p>
                </div>
              ) : null}
              {viewRecord.previews?.some((item) => item.error_message) ? (
                <div className="preview-errors notice" role="status">
                  {(
                    viewRecord.previews.filter((item) => item.error_message) ??
                    []
                  ).map((item) => (
                    <p key={item.id}>
                      <strong>{item.label}</strong>：{item.error_message}
                    </p>
                  ))}
                </div>
              ) : null}
              <div className="content-tabs">
                {[
                  { id: 'analysis', label: '分析整理' },
                  { id: 'original', label: '原始内容' },
                  { id: 'relations', label: '发现联系' },
                ].map((item) => (
                  <button
                    key={item.id}
                    className={classes('', { selected: viewTab === item.id })}
                    onClick={() => {
                      tab.current = item.id
                    }}
                  >
                    {item.label}
                    {item.id === 'relations' ? (
                      <span>
                        {
                          viewRecord.relations.filter(
                            (r) => r.feedback !== 'ignored',
                          ).length
                        }
                      </span>
                    ) : null}
                  </button>
                ))}
              </div>
              {viewTab === 'analysis' ? (
                <div className="paper reading-paper">
                  {viewRecord.coverage.status === 'partial' ? (
                    <p className="notice">
                      以下整理仅覆盖成功读取的部分。未读取的音轨或图片不包含在总结中，可在来源中单独重试。
                    </p>
                  ) : null}
                  {viewAnalysis ? (
                    <Fragment>
                      <div className="section-title">
                        <span className="eyebrow">
                          AI 整理 · 基于已读取的资料
                        </span>
                        {viewRecord.analyses.length > 1 ? (
                          <select
                            value={viewAnalysisId}
                            aria-label="选择分析历史"
                            onChange={(event) => {
                              analysisId.current = event.currentTarget.value
                            }}
                          >
                            <option value="">最新分析</option>
                            {(viewRecord.analyses ?? []).map((item) => (
                              <option key={item.id} value={item.id}>
                                原件 v{item.version} · {date(item.created_at)}
                              </option>
                            ))}
                          </select>
                        ) : null}
                      </div>
                      {viewAnalysis.version !== viewRecord.version ? (
                        <p className="notice">
                          这是原件第 {viewAnalysis.version}{' '}
                          版的分析，当前原件已更新。
                        </p>
                      ) : null}
                      <h2>内容概览</h2>
                      <p className="summary-text">{viewAnalysis.summary}</p>
                      <div className="topic-row">
                        {(viewAnalysis.topics ?? []).map((topic) => (
                          <span key={topic} className="topic">
                            {topic}
                          </span>
                        ))}
                      </div>
                      <hr />
                      <h2>
                        {viewAnalysis.kind === 'interview'
                          ? '面试问答与复盘'
                          : '值得留下的要点'}
                      </h2>
                      {(viewAnalysis.points ?? []).map((point, index) => (
                        <div key={index} className="analysis-point">
                          <span className="point-number">
                            {String(index + 1).padStart(2, '0')}
                          </span>
                          <div>
                            <MarkdownContent content={point.text} />
                            <div className="citation-buttons">
                              {(point.source_ids ?? []).map((sid) => (
                                <button
                                  key={sid}
                                  onClick={() => {
                                    jump(sid)
                                  }}
                                >
                                  <Icon name="link" size={13} />
                                  查看来源
                                </button>
                              ))}
                            </div>
                          </div>
                        </div>
                      ))}
                      {viewAnalysis.observations ? (
                        <Fragment>
                          <hr />
                          <div className="inference-label">
                            <Icon name="wiki" size={16} />
                            AI 分析与建议 · 包含推断
                          </div>
                          <MarkdownContent
                            content={viewAnalysis.observations}
                          />
                        </Fragment>
                      ) : null}
                      <p className="generation-note">
                        {viewAnalysis.model} · {date(viewAnalysis.created_at)} ·
                        请结合原始资料核对
                      </p>
                    </Fragment>
                  ) : (
                    <div className="empty-state">
                      <Icon name="wiki" size={34} />
                      <h2>内容已留下，知识正在生长</h2>
                      <p>
                        {viewCurrentRun?.error ||
                          '后台将读取资料、分析重点，并查找相关的旧内容。'}
                      </p>
                      {viewRecord.status === 'waiting_configuration' ? (
                        <Link to="/settings" className="button primary">
                          配置整理服务
                        </Link>
                      ) : ['failed', 'budget_exceeded', 'cancelled'].includes(
                          viewRecord.status,
                        ) ? (
                        <button
                          className="button"
                          disabled={viewBusy}
                          onClick={() => {
                            action('retry')
                          }}
                        >
                          继续处理
                        </button>
                      ) : null}
                    </div>
                  )}
                </div>
              ) : null}
              {viewTab === 'original' ? (
                <div className="paper reading-paper">
                  <div className="section-title">
                    <h2>原始记录</h2>
                    <span className="subtle">v{viewRecord.version}</span>
                  </div>
                  {viewRecord.content ? (
                    <p className="original-text">{viewRecord.content}</p>
                  ) : null}
                  {viewRecord.notes ? (
                    <div className="personal-note">
                      <span className="eyebrow">为什么收藏 · 个人备注</span>
                      <p>{viewRecord.notes}</p>
                    </div>
                  ) : null}
                  {viewRecord.attachments.length ? (
                    <Fragment>
                      <h3>附件素材</h3>
                      <div className="attachment-list">
                        {(viewRecord.attachments ?? []).map((item) => (
                          <button
                            key={item.id}
                            className={classes('button', {
                              selected: viewSelectedAttachment === item.id,
                            })}
                            onClick={() => {
                              chooseAttachment(item.id)
                            }}
                          >
                            <Icon name="file" size={16} />
                            {item.filename}
                          </button>
                        ))}
                      </div>
                      {viewAttachment ? (
                        <div className="media-preview">
                          {viewAttachment.media_type.startsWith('audio/') ? (
                            <audio
                              ref={(element) => {
                                media.current = element
                              }}
                              key={viewAttachment.id}
                              src={'/api/files/' + viewAttachment.id}
                              controls
                              preload="metadata"
                              onLoadedMetadata={seek}
                            />
                          ) : viewActivePreview ? (
                            <p className="subtle">
                              媒体在页面上方预览，可通过证据片段定位时间
                            </p>
                          ) : (
                            <a
                              href={'/api/files/' + viewAttachment.id}
                              target="_blank"
                              rel="noopener"
                              className="text-link"
                            >
                              打开 {viewAttachment.filename}
                              <Icon name="arrow" size={15} />
                            </a>
                          )}
                        </div>
                      ) : null}
                    </Fragment>
                  ) : null}
                  <h3>
                    已读取的证据片段{' '}
                    <span className="subtle">{viewVisibleSources.length}</span>
                  </h3>
                  {!viewVisibleSources.length ? (
                    <p className="subtle">
                      尚未取得可读片段，原始内容与附件已保留。
                    </p>
                  ) : null}
                  {(viewVisibleSources ?? []).map((source) => (
                    <article
                      id={'source-' + source.id}
                      key={source.id}
                      className={classes('source-card', {
                        highlighted: viewHighlighted === source.id,
                      })}
                    >
                      <div className="source-caption">
                        <span>
                          {locationLabel(source.locator)} · {source.method}
                        </span>
                        {source.stale ? (
                          <span className="warning-text">
                            历史原件 v{source.version}
                          </span>
                        ) : null}
                        {source.locator.start !== undefined ? (
                          <button
                            className="text-link"
                            onClick={() => {
                              jump(source.id)
                            }}
                          >
                            定位片段
                          </button>
                        ) : null}
                      </div>
                      <p className="original-text">{source.text}</p>
                    </article>
                  ))}
                </div>
              ) : null}
              {viewTab === 'relations' ? (
                <div className="paper reading-paper">
                  <h2>新内容，与旧积累相遇</h2>
                  <p className="subtle">
                    每一条联系都有具体理由和两侧依据。你的纠正会被保留。
                  </p>
                  {!viewRecord.relations.length ? (
                    <div className="empty-state">
                      <Icon name="branch" size={32} />
                      <p>
                        目前没有足够依据建立联系。
                        <br />
                        继续积累，合适的内容会在这里相遇。
                      </p>
                    </div>
                  ) : null}
                  {(viewRecord.relations ?? []).map((relation) => (
                    <article
                      key={relation.id}
                      className={classes('relation-card', {
                        muted: relation.feedback === 'ignored',
                      })}
                    >
                      <div className="section-title">
                        <span className="topic">
                          {relationLabels[relation.kind]}
                        </span>
                        <span className="subtle">
                          {relation.feedback === 'accepted'
                            ? '已认可'
                            : relation.feedback === 'ignored'
                              ? '已忽略'
                              : 'AI 建议'}
                        </span>
                      </div>
                      <Link to={'/records/' + relation.target_id}>
                        <h3>{relation.target_title}</h3>
                      </Link>
                      <p>{relation.explanation}</p>
                      {relation.stale ? (
                        <p className="notice">
                          来源已更新，请重新核对这条联系。
                        </p>
                      ) : null}
                      {(relation.evidence ?? []).map((evidence) => (
                        <blockquote key={evidence.source_id}>
                          <p>{evidence.quote}</p>
                          <button
                            className="text-link"
                            onClick={() => {
                              jump(evidence.source_id)
                            }}
                          >
                            核对来源
                            <Icon name="arrow" size={13} />
                          </button>
                        </blockquote>
                      ))}
                      <div className="button-row">
                        {relation.feedback !== 'accepted' ? (
                          <button
                            className="button small"
                            onClick={() => {
                              feedback(relation.id, 'accepted')
                            }}
                          >
                            认可联系
                          </button>
                        ) : null}
                        <button
                          className="button small"
                          onClick={() => {
                            feedback(
                              relation.id,
                              relation.feedback === 'ignored'
                                ? 'suggested'
                                : 'ignored',
                            )
                          }}
                        >
                          {relation.feedback === 'ignored'
                            ? '恢复显示'
                            : '忽略联系'}
                        </button>
                      </div>
                    </article>
                  ))}
                </div>
              ) : null}
            </section>
            <aside className="context-column">
              {viewRecord.context_suggestions?.length ? (
                <div className="paper side-card">
                  <h3>新内容与旧积累</h3>
                  {(viewRecord.context_suggestions ?? []).map((item) => (
                    <article key={item.relation_id} className="context-hint">
                      <span className="subtle">
                        {item.feedback === 'accepted'
                          ? '已认可的联系'
                          : '可能相关 · AI 建议'}
                      </span>
                      <Link to={'/records/' + item.record_id}>
                        <strong>{item.title}</strong>
                      </Link>
                      <p>{item.explanation}</p>
                      {(item.evidence ?? []).map((evidence) => (
                        <button
                          key={evidence.source_id}
                          className="text-link"
                          onClick={() => {
                            jump(evidence.source_id)
                          }}
                        >
                          核对依据
                        </button>
                      ))}
                    </article>
                  ))}
                </div>
              ) : null}
              {(
                (viewRecord.insights || []).filter(
                  (item) =>
                    !item.stale && item.status !== 'insufficient_evidence',
                ) ?? []
              ).map((insight) => (
                <div key={insight.id} className="paper side-card">
                  <span className="eyebrow">
                    再次关注 ·{' '}
                    {insight.feedback === 'accepted' ? '已认可' : '可能相关'}
                  </span>
                  {insight.status === 'ready' ? (
                    <Fragment>
                      {insight.feedback !== 'ignored' ? (
                        <p>{insight.explanation}</p>
                      ) : (
                        <p className="subtle">已忽略此提示，你的反馈会保留。</p>
                      )}
                      {(insight.feedback === 'ignored'
                        ? []
                        : (insight.evidence ?? [])
                      ).map((evidence) => (
                        <button
                          key={evidence.source_id}
                          className="text-link"
                          onClick={() => {
                            jump(evidence.source_id)
                          }}
                        >
                          核对个人表达
                        </button>
                      ))}
                      <div className="button-row">
                        {insight.feedback !== 'accepted' &&
                        insight.feedback !== 'ignored' ? (
                          <button
                            className="button small"
                            onClick={() => {
                              insightFeedback(insight.id, 'accepted')
                            }}
                          >
                            认可
                          </button>
                        ) : null}
                        <button
                          className="button small"
                          onClick={() => {
                            insightFeedback(
                              insight.id,
                              insight.feedback === 'ignored'
                                ? 'suggested'
                                : 'ignored',
                            )
                          }}
                        >
                          {insight.feedback === 'ignored'
                            ? '恢复提示'
                            : '不准确'}
                        </button>
                      </div>
                    </Fragment>
                  ) : (
                    <p className="subtle">
                      {insight.error ||
                        '正在比较两次明确表达，证据不足时不会生成推测。'}
                    </p>
                  )}
                  {[
                    'failed',
                    'waiting_configuration',
                    'budget_exceeded',
                  ].includes(insight.status) ? (
                    <button
                      className="button small"
                      onClick={() => {
                        retryInsight(insight.id)
                      }}
                    >
                      重试解释
                    </button>
                  ) : null}
                </div>
              ))}
              <div className="paper side-card">
                <div className="section-title">
                  <h3>整理状态</h3>
                  <StatusBadge status={viewRecord.status} />
                </div>
                <StepPlayer
                  stage={viewCurrentRun?.stage}
                  status={viewRecord.status}
                />
                {viewCurrentRun?.error ? (
                  <p className="notice">{viewCurrentRun.error}</p>
                ) : null}
                <div className="stack-actions">
                  {!['queued', 'running', 'waiting_schedule'].includes(
                    viewRecord.status,
                  ) && !viewRecord.archived ? (
                    <button
                      className="button"
                      disabled={viewBusy}
                      onClick={() => {
                        action(
                          viewRecord.status === 'completed'
                            ? 'reanalyze'
                            : 'retry',
                        )
                      }}
                    >
                      {viewRecord.status === 'completed'
                        ? '重新分析'
                        : '继续处理'}
                    </button>
                  ) : null}
                  {!viewRecord.archived &&
                  !['queued', 'running', 'waiting_schedule'].includes(
                    viewRecord.status,
                  ) ? (
                    <button
                      className="button subtle-button"
                      disabled={viewBusy}
                      onClick={() => {
                        action('reread')
                      }}
                    >
                      重新读取原件
                    </button>
                  ) : null}
                  <button
                    className="button subtle-button"
                    disabled={viewBusy}
                    onClick={() => {
                      action('archive')
                    }}
                  >
                    {viewRecord.archived ? '恢复归档' : '归档这条记录'}
                  </button>
                </div>
              </div>
              {viewRecord.coverage.details?.length ? (
                <div className="coverage-card">
                  <Icon name="file" size={18} />
                  <h3>实际读取范围</h3>
                  {(viewRecord.coverage.details ?? []).map((item) => (
                    <p key={item}>{item}</p>
                  ))}
                </div>
              ) : null}
              <div className="side-section">
                <h3>参与形成的 Wiki</h3>
                {(viewRecord.pages ?? []).map((page) => (
                  <Link
                    key={page.id}
                    to={'/wiki/' + page.id}
                    className="wiki-mini"
                  >
                    <Icon name="wiki" size={18} />
                    <span>
                      {page.title}
                      <small>版本 {page.version}</small>
                    </span>
                    <Icon name="arrow" size={14} />
                  </Link>
                ))}
                {!viewRecord.pages.length ? (
                  <p className="side-empty">
                    {viewRecord.coverage.wiki_note ||
                      '适合沉淀的知识会进入 Wiki，并保留来源。'}
                  </p>
                ) : null}
              </div>
            </aside>
          </div>
        </Fragment>
      )}
      {viewEditing && viewRecord ? (
        <Dialog
          label="编辑原始记录"
          onDismiss={() => {
            editing.current = false
          }}
        >
          <form
            className="edit-panel"
            onSubmit={(event) => {
              event.preventDefault()
              saveEdit()
            }}
          >
            <div className="section-title">
              <h2>编辑原始记录</h2>
              <button
                type="button"
                className="icon-button"
                aria-label="关闭编辑"
                onClick={() => {
                  editing.current = false
                }}
              >
                <Icon name="close" />
              </button>
            </div>
            <label className="field">
              标题
              <input
                value={viewEditForm.title}
                required
                maxLength={300}
                onChange={(event) => {
                  if (editForm.current)
                    editForm.current = {
                      ...editForm.current,
                      title: event.currentTarget
                        .value as typeof editForm.current.title,
                    }
                }}
              />
            </label>
            <label className="field">
              原文
              <textarea
                value={viewEditForm.content}
                rows={10}
                maxLength={200000}
                onChange={(event) => {
                  if (editForm.current)
                    editForm.current = {
                      ...editForm.current,
                      content: event.currentTarget
                        .value as typeof editForm.current.content,
                    }
                }}
              />
            </label>
            <label className="field">
              个人备注
              <textarea
                value={viewEditForm.notes}
                rows={3}
                onChange={(event) => {
                  if (editForm.current)
                    editForm.current = {
                      ...editForm.current,
                      notes: event.currentTarget
                        .value as typeof editForm.current.notes,
                    }
                }}
              />
            </label>
            <label className="field">
              整理用途
              <select
                value={viewEditForm.purpose}
                onChange={(event) => {
                  if (editForm.current)
                    editForm.current = {
                      ...editForm.current,
                      purpose: event.currentTarget
                        .value as typeof editForm.current.purpose,
                    }
                }}
              >
                <option value="auto">自动判断</option>
                <option value="learning">学习资料</option>
                <option value="interview">面试复盘</option>
                <option value="note">个人随笔</option>
              </select>
            </label>
            <p className="subtle">
              保存后创建新的原件版本。旧引用继续保留，并标明历史版本。
            </p>
            <button className="button primary" disabled={viewBusy}>
              {viewBusy ? '保存中…' : '保存并整理新版本'}
            </button>
          </form>
        </Dialog>
      ) : null}
    </>
  )
}
