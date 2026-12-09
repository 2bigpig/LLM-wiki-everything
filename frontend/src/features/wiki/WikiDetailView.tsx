import { useEffect, useRef, Fragment } from 'react'
import { Link, useBeforeUnload, useBlocker, useParams } from 'react-router'
import { useLiveValue } from '../../reactSupport'
import { ApiError, api, date, post, type WikiDetail } from '../../api'
import { useAppState } from '../../state'
import Icon from '../../components/Icon'
import MarkdownContent from '../../components/MarkdownContent'
import Dialog from '../../components/Dialog'
import WikiReader from './WikiReader'
import WikiHistory, { WikiRevisionList, type WikiRevision } from './WikiHistory'
import { PageTopics } from './WikiTopics'

export default function WikiDetailView() {
  const { id } = useParams()
  return <WikiPageView key={id} id={id!} />
}

function WikiPageView({ id }: { id: string }) {
  const { invalidate, notify, refreshVersion } = useAppState()
  const request = useRef<AbortController | null>(null)
  const page = useLiveValue<WikiDetail | null>(null)
  const error = useLiveValue('')
  const personal = useLiveValue('')
  const editing = useLiveValue(false)
  const busy = useLiveValue(false)
  const previous = useLiveValue<WikiRevision | null>(null)
  const noteBase = useLiveValue<{ version: number; personal: string } | null>(null)
  const noteConflict = useLiveValue(false)
  const historyRequest = useRef<AbortController | null>(null)
  const dirty = editing.current && noteBase.current?.personal !== personal.current
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty && currentLocation.pathname !== nextLocation.pathname)
  useBeforeUnload(event => { if (dirty) event.preventDefault() })
  useEffect(() => () => historyRequest.current?.abort(), [])
  async function load() {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    try {
      const result = await api<WikiDetail>('/wiki/' + id, { signal: controller.signal })
      if (controller.signal.aborted) return
      page.current = result
      if (!editing.current) personal.current = result.personal
      error.current = ''
    } catch (e) {
      if (!controller.signal.aborted) error.current = (e as Error).message
    }
  }
  async function save() {
    if (!page.current || !noteBase.current || noteConflict.current || busy.current) return
    busy.current = true
    try {
      await api('/wiki/' + id, {
        method: 'PUT',
        body: JSON.stringify({ version: noteBase.current.version, personal: personal.current }),
      })
      editing.current = false
      await load()
      invalidate()
      notify('个人笔记已保存。')
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        noteConflict.current = true
        await load()
      } else notify((e as Error).message, true)
    } finally {
      busy.current = false
    }
  }
  async function viewVersion(version: number) {
    historyRequest.current?.abort()
    const controller = new AbortController()
    historyRequest.current = controller
    try {
      const result = await api<WikiRevision>(`/wiki/${id}/revisions/${version}`, { signal: controller.signal })
      if (!controller.signal.aborted) previous.current = result
    } catch (e) {
      if (!controller.signal.aborted) notify((e as Error).message, true)
    }
  }
  useEffect(() => {
    const refreshVisible = () => { if (!document.hidden) void load() }
    void load()
    document.addEventListener('visibilitychange', refreshVisible)
    return () => {
      request.current?.abort()
      document.removeEventListener('visibilitychange', refreshVisible)
    }
  }, [refreshVersion])
  const viewPage = page.current
  const pendingRepair = viewPage?.repair?.status
  useEffect(() => {
    if (!pendingRepair || !['queued', 'waiting_schedule', 'budget_exceeded'].includes(pendingRepair)) return
    const timer = window.setInterval(() => { if (!document.hidden) void load() }, 5000)
    return () => window.clearInterval(timer)
  }, [pendingRepair])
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
      {viewError && !viewPage ? (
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
          <div className="detail-heading wiki-detail-heading">
            <div>
              <h1>{viewPage.title}</h1>
              <p className="subtle">{viewPage.evidence.available_citation_count} 份有效证据 · v{viewPage.version} · {date(viewPage.updated_at)} 更新</p>
            </div>
            <div className="button-row">
              <PageTopics id={viewPage.id} />
              <Link to={{ hash: '#wiki-history' }} className="button">历史</Link>
              <a href={'/api/wiki/' + viewPage.id + '/export'} className="button">
                <Icon name="download" size={17} />导出 Markdown
              </a>
            </div>
          </div>
          {viewError && <div className="notice" role="status">刷新失败，仍显示上次读到的版本。 {viewError}
            <button className="button small" onClick={() => void load()}>重试</button>
          </div>}
          <div className="wiki-reading">
                {viewPage.evidence.state === 'partial' ? (
                  <p className="notice" role="status">部分证据已失效。这里保留仍有完整证据的段落，旧内容可在历史中查看。</p>
                ) : viewPage.evidence.state === 'unavailable' ? (
                  <p className="notice">当前没有证据支持的正文。原生成内容可在历史中查看。</p>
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
            <WikiReader page={viewPage} refresh={load} />
          </div>
          <div className="detail-layout wiki-maintenance">
            <section>
              <section className="paper reading-paper personal-section">
                <div className="section-title">
                  <h2>个人笔记</h2>
                  {!viewEditing ? (
                    <button
                      className="button small"
                      onClick={() => {
                        personal.current = viewPage.personal
                        noteBase.current = { version: viewPage.version, personal: viewPage.personal }
                        noteConflict.current = false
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
                    {noteConflict.current && <div className="notice" role="alert">
                      <p>页面在编辑期间已更新。你的草稿仍在编辑框里。</p>
                      <details><summary>查看当前已保存的笔记</summary><MarkdownContent content={viewPage.personal || '尚无笔记。'} /></details>
                      <button type="button" className="button small" disabled={Boolean(viewError) || viewBusy} onClick={() => {
                        noteBase.current = { version: viewPage.version, personal: viewPage.personal }
                        noteConflict.current = false
                      }}>保留草稿，使用最新版本</button>
                    </div>}
                    <div className="button-row">
                      <button className="button primary" disabled={viewBusy || noteConflict.current}>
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
              <WikiRevisionList id={id} version={viewPage.version} onSelect={viewVersion} />
            </aside>
          </div>
        </Fragment>
      )}
      {viewPrevious && viewPage && <WikiHistory key={viewPrevious.version} id={id} version={viewPage.version}
        revision={viewPrevious} dirty={dirty} onDismiss={() => { previous.current = null }} onRestored={() => {
          previous.current = null
          editing.current = false
          invalidate()
          notify('已恢复，并创建新的历史版本。')
        }} />}
      {blocker.state === 'blocked' && <Dialog label="有未保存的笔记" onDismiss={blocker.reset}>
        <section className="revision-panel"><h2>有未保存的笔记</h2>
          <p>离开此页会放弃这次编辑。</p>
          <div className="dialog-footer"><button className="button" onClick={blocker.reset}>继续编辑</button>
            <button className="button" onClick={blocker.proceed}>放弃笔记并离开</button></div>
        </section>
      </Dialog>}
    </>
  )
}
