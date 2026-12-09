import { useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router'
import { ApiError, api, date, post, type WikiBody, type WikiRevisionSummary } from '../../api'
import Dialog from '../../components/Dialog'
import Icon from '../../components/Icon'
import MarkdownContent from '../../components/MarkdownContent'

type Scope = 'body' | 'body_and_notes' | 'notes'
export type WikiRevision = { version: number; generated: string; personal: string; citations: {
  source_id: string; state: 'current' | 'historical' | 'unavailable'; record_title?: string; href?: string
}[] }
type Preview = { version: number; revision: number; scope: Scope; token: string; can_apply: boolean;
  current_body: WikiBody; body: WikiBody; current_personal: string; personal: string; impact: {
    added_citation_count: number; removed_citation_count: number; excluded_paragraph_count: number;
    legacy_body_excluded: boolean; notes_changed: boolean
  }
}

export function WikiRevisionList({ id, version, onSelect }: {
  id: string; version: number; onSelect: (version: number) => void
}) {
  const location = useLocation()
  const [open, setOpen] = useState(location.hash === '#wiki-history')
  const [items, setItems] = useState<WikiRevisionSummary[]>()
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const summary = useRef<HTMLElement>(null)

  useEffect(() => {
    if (location.hash !== '#wiki-history') return
    setOpen(true)
    const frame = requestAnimationFrame(() => {
      document.getElementById('wiki-history')?.scrollIntoView()
      summary.current?.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(frame)
  }, [location.key, location.hash])

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    setError('')
    api<{ items: WikiRevisionSummary[] }>(`/wiki/${id}/revisions`, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setItems(data.items) })
      .catch(failure => { if (!controller.signal.aborted) setError(failure.message) })
    return () => controller.abort()
  }, [id, version, open, attempt])

  return <details id="wiki-history" className="paper side-card" open={open}
    onToggle={event => setOpen(event.currentTarget.open)}>
    <summary ref={summary}>页面更新历史</summary>
    {error && <div role="alert"><p>{error}</p>
      <button className="button small" onClick={() => setAttempt(value => value + 1)}>重试历史</button>
    </div>}
    {!items && !error && <p role="status">正在读取历史…</p>}
    {items?.length === 0 && <p className="subtle">暂无历史版本。</p>}
    {items?.map(revision => <button key={revision.id} className="revision-item" onClick={() => onSelect(revision.version)}>
      <span className="revision-dot" />
      <span><strong>v{revision.version} · {revision.actor === 'ai' ? '自动整理'
        : revision.actor === 'restore' ? '恢复历史' : revision.actor === 'system' ? '自动维护' : '个人编辑'}</strong>
        <small>{date(revision.created_at)}</small></span>
      <Icon name="arrow" size={14} />
    </button>)}
  </details>
}

function text(body: WikiBody) {
  if (body.kind === 'empty') return ''
  if (body.kind === 'legacy') return body.markdown
  return body.sections.map(section => `## ${section.heading}\n\n${section.paragraphs.map(p => p.markdown).join('\n\n')}`).join('\n\n')
}

function Changes({ before, after }: { before: string; after: string }) {
  if (before === after) return <p className="subtle">没有变化</p>
  const old = before.split('\n')
  const next = after.split('\n')
  let prefix = 0
  while (prefix < old.length && prefix < next.length && old[prefix] === next[prefix]) prefix++
  let suffix = 0
  while (suffix < old.length - prefix && suffix < next.length - prefix && old.at(-1 - suffix) === next.at(-1 - suffix)) suffix++
  const removed = old.slice(prefix, old.length - suffix).join('\n')
  const added = next.slice(prefix, next.length - suffix).join('\n')
  return <div className="wiki-history-diff">
    {removed && <div><strong>将替换的当前内容</strong><pre>{removed}</pre></div>}
    {added && <div><strong>恢复后的内容</strong><pre>{added}</pre></div>}
  </div>
}

export default function WikiHistory({ id, version, revision, dirty, onDismiss, onRestored }: {
  id: string; version: number; revision: WikiRevision; dirty: boolean; onDismiss: () => void; onRestored: () => void
}) {
  const endpoint = `/wiki/${id}/restore`
  const [scope, setScope] = useState<Scope>('body')
  const [reviewing, setReviewing] = useState(false)
  const [preview, setPreview] = useState<Preview>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const states = { current: '当前可查', historical: '仅历史可查', unavailable: '不可访问' }
  const citations = new Map(revision.citations.map(item => [item.source_id, item]))
  const markdown = revision.generated.replace(/\[(来源 \d+)\]\(\/records\/[^/#]+#source-([\w-]+)\)/g,
    (_, label, sourceId) => citations.get(sourceId)?.href ? `[${label}](${citations.get(sourceId)!.href})` : `${label}（不可访问）`)

  useEffect(() => {
    if (!reviewing) return
    const cancel = new AbortController()
    setPreview(undefined)
    setError('')
    setBusy(true)
    post<Preview>(endpoint + '/preview', { version, revision: revision.version, scope }, { signal: cancel.signal })
      .then(data => { if (!cancel.signal.aborted) setPreview(data) })
      .catch(failure => { if (!cancel.signal.aborted) conflict(failure) })
      .finally(() => { if (!cancel.signal.aborted) setBusy(false) })
    return () => cancel.abort()
  }, [endpoint, version, revision.version, scope, reviewing, attempt])

  function conflict(failure: unknown) {
    setError((failure as Error).message)
    if (failure instanceof ApiError && failure.status === 409 && failure.response?.latest) {
      setPreview(failure.response.latest as Preview)
    }
  }

  async function restore() {
    if (!preview || !preview.can_apply || dirty || busy) return
    setBusy(true)
    setError('')
    try {
      await post(endpoint, { version: preview.version, revision: preview.revision, scope: preview.scope, token: preview.token })
      onRestored()
    } catch (failure) { conflict(failure) }
    finally { setBusy(false) }
  }

  return <Dialog label="查看历史版本" onDismiss={() => { if (!busy) onDismiss() }}>
    <section className="revision-panel">
      <div className="section-title"><h2>查看历史 · 第 {revision.version} 版</h2>
        <button className="button small" disabled={busy} onClick={onDismiss}>关闭历史版本</button></div>
      <div className="revision-content">
        {!reviewing ? <>
          <MarkdownContent content={markdown || '当时没有生成正文。'} />
          {revision.citations.length > 0 && <ul>{revision.citations.map((item, index) => <li key={item.source_id}>
            来源 {index + 1} · {item.href ? <a href={item.href}>{item.record_title}</a> : '原件已不可访问'} · {states[item.state]}
          </li>)}</ul>}
          <h3>当时的个人笔记</h3><MarkdownContent content={revision.personal || '尚无个人笔记。'} />
        </> : <>
          <label>恢复范围 <select value={scope} onChange={event => { setPreview(undefined); setScope(event.target.value as Scope) }}>
            <option value="body">仅正文，保留当前笔记</option><option value="body_and_notes">正文和历史笔记</option>
            <option value="notes">仅历史笔记</option>
          </select></label>
          {busy && <p role="status">正在核对证据…</p>}
          {error && <div role="alert"><p>{error}</p>{!preview && <button className="button" onClick={() => setAttempt(n => n + 1)}>重试预览</button>}</div>}
          {preview && <>
            {!preview.can_apply && <p className="notice">该版本没有仍受证据支持的正文。可改为仅恢复历史笔记。</p>}
            {scope !== 'notes' && <><h3>正文变化</h3><Changes before={text(preview.current_body)} after={text(preview.body)} />
              <p className="subtle">新增 {preview.impact.added_citation_count} 份引用，移除 {preview.impact.removed_citation_count} 份引用。
                {preview.impact.excluded_paragraph_count > 0 && ` ${preview.impact.excluded_paragraph_count} 段因证据失效不会恢复。`}</p></>}
            {scope !== 'body' && <><h3>笔记变化</h3><Changes before={preview.current_personal} after={preview.personal} /></>}
          </>}
        </>}
      </div>
      <div className="dialog-footer">
        <span>{dirty ? '请先保存或放弃正在编辑的笔记。' : '恢复会创建新版本，保留现有历史。'}</span>
        {reviewing ? <button className="button primary" disabled={!preview?.can_apply || busy || dirty} onClick={() => void restore()}>确认恢复</button>
          : <button className="button primary" disabled={revision.version === version || dirty} onClick={() => setReviewing(true)}>预览恢复影响</button>}
      </div>
    </section>
  </Dialog>
}
