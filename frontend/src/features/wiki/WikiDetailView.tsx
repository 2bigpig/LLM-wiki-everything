import { useEffect, Fragment } from 'react'
import { Link } from 'react-router'
import {
  useLiveValue,
  useUpdateEffect,
  usePageLocation,
} from '../../reactSupport'
import { api, date, locationLabel, post, type WikiPage } from '../../api'
import { useAppState } from '../../state'
import Icon from '../../components/Icon'
import MarkdownContent from '../../components/MarkdownContent'
import Dialog from '../../components/Dialog'
export default function WikiDetailView() {
  const { invalidate, notify } = useAppState()

  const route = usePageLocation()
  const page = useLiveValue<WikiPage | null>(null)
  const error = useLiveValue('')
  const personal = useLiveValue('')
  const editing = useLiveValue(false)
  const busy = useLiveValue(false)
  const previous = useLiveValue<{
    version: number
    generated: string
    personal: string
  } | null>(null)
  async function load() {
    try {
      page.current = await api<WikiPage>('/wiki/' + route.params.id)
      if (!editing.current) personal.current = page.current.personal
      error.current = ''
    } catch (e) {
      error.current = (e as Error).message
    }
  }
  async function save() {
    if (!page.current) return
    busy.current = true
    try {
      await api('/wiki/' + page.current.id, {
        method: 'PUT',
        body: JSON.stringify({
          version: page.current.version,
          personal: personal.current,
        }),
      })
      editing.current = false
      await load()
      invalidate()
      notify('个人笔记已保存，自动整理会保留你的内容。')
    } catch (e) {
      notify((e as Error).message, true)
    } finally {
      busy.current = false
    }
  }
  async function viewVersion(version: number) {
    try {
      previous.current = await api(
        '/wiki/' + route.params.id + '/revisions/' + version,
      )
    } catch (e) {
      notify((e as Error).message, true)
    }
  }
  async function restore() {
    if (!page.current || !previous.current) return
    if (
      !window.confirm(
        `恢复第 ${previous.current.version} 版？当前内容会保留在历史中。`,
      )
    )
      return
    busy.current = true
    try {
      await post('/wiki/' + page.current.id + '/restore', {
        version: page.current.version,
        revision: previous.current.version,
      })
      previous.current = null
      editing.current = false
      await load()
      invalidate()
      notify('已恢复，并创建新的历史版本。')
    } catch (e) {
      notify((e as Error).message, true)
    } finally {
      busy.current = false
    }
  }
  useUpdateEffect(() => {
    void (() => {
      page.current = null
      editing.current = false
      previous.current = null
      void load()
    })()
  }, [route.params.id])
  useEffect(() => {
    void load()
  }, [])
  const viewPage = page.current
  const pendingRepair = viewPage?.repair?.status
  useEffect(() => {
    if (!pendingRepair || !['queued', 'waiting_schedule', 'budget_exceeded'].includes(pendingRepair)) return
    const timer = window.setInterval(() => { if (!document.hidden) void load() }, 5000)
    return () => window.clearInterval(timer)
  }, [pendingRepair, route.params.id])
  // 正文沿用历史版，已撤下的引用在阅读视图中只显示标记，原稿和修订仍可追溯。
  const visibleIds = new Set(viewPage?.sources?.map(source => source.id))
  const generated = (viewPage?.generated ?? '').replace(
    /\[(来源 \d+)\]\(\/records\/[\w-]+#source-([\w-]+)\)/g,
    (link, label: string, id: string) => visibleIds.has(id) ? link : label + '（已撤下）',
  )
  const viewEditing = editing.current
  const viewPersonal = personal.current
  const viewBusy = busy.current
  const viewError = error.current
  const viewPrevious = previous.current
  return (
    <>
      <Link to="/wiki" className="back-link">
        <Icon name="back" size={16} />
        全部 Wiki
      </Link>
      {viewError ? (
        <div className="error-panel">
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
      ) : !viewPage ? (
        <div className="empty-state">
          <span className="spinner" />
        </div>
      ) : (
        <Fragment>
          <div className="detail-heading">
            <div>
              <span className="eyebrow">知识页面 · 持续更新</span>
              <h1>{viewPage.title}</h1>
              <p className="subtle">
                {viewPage.source_ids.length} 份证据片段 · 版本{' '}
                {viewPage.version} · {date(viewPage.updated_at)} 更新
              </p>
            </div>
            <a href={'/api/wiki/' + viewPage.id + '/export'} className="button">
              <Icon name="download" size={17} />
              导出 Markdown
            </a>
          </div>
          <div className="detail-layout">
            <section>
              <article className="paper reading-paper">
                <div className="section-title">
                  <span className="inference-label">
                    <Icon name="wiki" size={16} />
                    AI 综合整理
                  </span>
                  <span className="subtle">点击引用，可核对原文</span>
                </div>
                {viewPage.knowledge_status === 'pending_update' ? (
                  <p className="notice" role="status">知识待更新 · 这里只显示仍有完整证据的章节。上次生成内容可以在历史版本中查看。</p>
                ) : viewPage.knowledge_status === 'no_evidence' ? (
                  <p className="notice">当前没有有效证据。可在历史版本中查看原生成内容。</p>
                ) : null}
                {viewPage.repair && viewPage.knowledge_status === 'pending_update' && (
                  <div className="notice" role="status">
                    {viewPage.repair.error || (viewPage.repair.status === 'queued' ? '已排队复核剩余来源。' : '可用剩余来源重写此页。')}
                    {['manual', 'failed'].includes(viewPage.repair.status) && <button className="button small" disabled={busy.current}
                      onClick={async () => {
                        busy.current = true
                        try { await post('/wiki/' + viewPage.id + '/repair'); await load(); invalidate() }
                        catch (e) { notify((e as Error).message, true) }
                        finally { busy.current = false }
                      }}>复核此页</button>}
                  </div>
                )}
                <MarkdownContent content={generated} />
              </article>
              <section className="paper reading-paper personal-section">
                <div className="section-title">
                  <h2>个人笔记</h2>
                  {!viewEditing ? (
                    <button
                      className="button small"
                      onClick={() => {
                        editing.current = true
                      }}
                    >
                      <Icon name="edit" size={15} />
                      编辑
                    </button>
                  ) : null}
                </div>
                <p className="subtle">
                  你的表达独立保留，自动更新不会覆盖这里的内容。
                </p>
                {viewEditing ? (
                  <form
                    onSubmit={(event) => {
                      event.preventDefault()
                      save()
                    }}
                  >
                    <textarea
                      value={viewPersonal}
                      className="markdown-editor"
                      rows={10}
                      aria-label="个人笔记 Markdown"
                      maxLength={100000}
                      onChange={(event) => {
                        personal.current = event.currentTarget.value
                      }}
                    />
                    <div className="button-row">
                      <button className="button primary" disabled={viewBusy}>
                        {viewBusy ? '保存中…' : '保存笔记'}
                      </button>
                      <button
                        type="button"
                        className="button"
                        onClick={() => {
                          editing.current = false
                          personal.current = viewPage.personal
                        }}
                      >
                        取消
                      </button>
                    </div>
                  </form>
                ) : viewPage.personal ? (
                  <MarkdownContent content={viewPage.personal} />
                ) : (
                  <p className="side-empty">
                    写下自己的理解、补充或尚未解决的问题。
                  </p>
                )}
              </section>
            </section>
            <aside className="context-column">
              <section className="paper side-card">
                <div className="section-title">
                  <h3>知识从哪里来</h3>
                  <Icon name="link" size={18} />
                </div>
                {(viewPage.sources ?? []).map((source) => (
                  <Link
                    key={source.id}
                    to={'/records/' + source.record_id + '#source-' + source.id}
                    className="source-mini"
                  >
                    <strong>{source.record_title}</strong>
                    <span>
                      {locationLabel(source.locator)}
                      {source.stale ? <em> · 历史原件</em> : null}
                      {source.archived ? <em> · 已归档</em> : null}
                    </span>
                  </Link>
                ))}
              </section>
              <section className="paper side-card">
                <div className="section-title">
                  <h3>页面更新历史</h3>
                  <Icon name="clock" size={18} />
                </div>
                {(viewPage.revisions ?? []).map((revision) => (
                  <button
                    key={revision.id}
                    className="revision-item"
                    onClick={() => {
                      viewVersion(revision.version)
                    }}
                  >
                    <span className="revision-dot" />
                    <span>
                      <strong>
                        v{revision.version} ·{' '}
                        {revision.actor === 'ai'
                          ? '自动整理'
                          : revision.actor === 'restore'
                            ? '恢复历史'
                            : '个人编辑'}
                      </strong>
                      <small>{date(revision.created_at)}</small>
                    </span>
                    <Icon name="arrow" size={14} />
                  </button>
                ))}
              </section>
            </aside>
          </div>
        </Fragment>
      )}
      {viewPrevious ? (
        <Dialog
          label="查看历史版本"
          onDismiss={() => {
            previous.current = null
          }}
        >
          <section className="revision-panel">
            <div className="section-title">
              <h2>查看历史 · 第 {viewPrevious.version} 版</h2>
              <button
                className="icon-button"
                aria-label="关闭历史版本"
                onClick={() => {
                  previous.current = null
                }}
              >
                <Icon name="close" />
              </button>
            </div>
            <div className="revision-content">
              <MarkdownContent content={viewPrevious.generated} />
              <h2>当时的个人笔记</h2>
              <MarkdownContent
                content={viewPrevious.personal || '尚无个人笔记。'}
              />
            </div>
            <div className="dialog-footer">
              <span>恢复会创建新版本，保留现有历史。</span>
              <button
                className="button primary"
                disabled={
                  viewBusy || viewPrevious.version === viewPage?.version
                }
                onClick={restore}
              >
                恢复此版本
              </button>
            </div>
          </section>
        </Dialog>
      ) : null}
    </>
  )
}
