import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { api, type TopicCuration, type WikiList, type WikiTopicDetail, type WikiTopics } from '../../api'
import { useAppState } from '../../state'
import Dialog from '../../components/Dialog'

export function TopicHome({ remember, restore }: {
  remember: (event: React.MouseEvent<HTMLAnchorElement>) => void
  restore: () => (() => void) | undefined
}) {
  const [groups, setGroups] = useState<WikiTopics>()
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const { refreshVersion } = useAppState()
  useEffect(() => {
    const controller = new AbortController()
    setError('')
    api<WikiTopics>('/wiki/topics', { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setGroups(data) })
      .catch(failure => { if (!controller.signal.aborted) setError(failure.message) })
    return () => controller.abort()
  }, [refreshVersion, attempt])
  useEffect(() => {
    if (groups) return restore()
  }, [groups, restore])
  const topics = groups ? [...groups.items, ...(groups.unclassified.page_count ? [groups.unclassified] : [])] : []
  return <section className="wiki-topic-groups" aria-labelledby="wiki-topics-heading">
    <div className="section-title"><h2 id="wiki-topics-heading">知识主题</h2><Link id="wiki-all-entries" to="/wiki?view=all" onClick={remember}>全部条目</Link></div>
    {error && <div className="error-panel" role="alert"><p>{error}</p>
      <button className="button" onClick={() => setAttempt(value => value + 1)}>重试主题</button></div>}
    {!groups && !error && <p role="status">正在读取主题…</p>}
    {groups && !groups.readable_page_count && <p className="subtle">有证据支持的 Wiki 条目会在这里按主题显示。</p>}
    <ul>{topics.map(topic => <li key={topic.id}>
      <Link id={`wiki-home-topic-${topic.id}`} to={`/wiki/topics/${topic.id}`} onClick={remember}>
        <strong>{topic.name}</strong><span>{topic.page_count} 篇</span>
      </Link>
      {(topic.intro || topic.excerpt) && <p>{topic.intro || topic.excerpt}</p>}
    </li>)}</ul>
  </section>
}

const blank: TopicCuration = { intro: null, landing_page_id: null, questions: [] }

export function TopicOverview({ topic, remember }: { topic: WikiTopicDetail; remember: (event: React.MouseEvent<HTMLAnchorElement>) => void }) {
  const [editing, setEditing] = useState(false)
  const { invalidate } = useAppState()
  const questionLinks = topic.questions.flatMap((item, index) => item.page_ids.map(pid => ({ ...item, pid, index })))
  return <>
    <p className="wiki-topic-intro">{topic.intro || topic.excerpt || '暂无主题导读。'}</p>
    <div className="button-row">
      {topic.landing_page_id && <Link className="button primary" id={`wiki-topic-entry-${topic.landing_page_id}`}
        to={`/wiki/${topic.landing_page_id}`} onClick={remember}>阅读「{topic.entry_titles[topic.landing_page_id]}」</Link>}
      {!topic.unclassified && <button className="button" onClick={() => setEditing(true)}>编排主题</button>}
    </div>
    {questionLinks.length > 0 && <ul className="wiki-question-links">{questionLinks.map(({ question, pid, index }) =>
      <li key={`${index}-${pid}`}><Link id={`wiki-question-${index}-${pid}`} to={`/wiki/${pid}`} onClick={remember}>
        {question}<span>{topic.entry_titles[pid]}</span></Link></li>)}</ul>}
    {editing && <CurationEditor topic={topic} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); invalidate() }} />}
  </>
}

function CurationEditor({ topic, onClose, onSaved }: { topic: WikiTopicDetail; onClose: () => void; onSaved: () => void }) {
  const [draft, setDraft] = useState(topic.curation ?? blank)
  const [titles, setTitles] = useState(topic.entry_titles)
  const [choices, setChoices] = useState<WikiList>()
  const [query, setQuery] = useState('')
  const [submitted, setSubmitted] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [loadError, setLoadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setLoadError('')
    setChoices(undefined)
    api<WikiList>(`/wiki?${new URLSearchParams({ topic: topic.id, q: submitted, limit: '50' })}`, { signal: controller.signal })
      .then(data => {
        if (controller.signal.aborted) return
        setChoices(data)
        setTitles(previous => ({ ...previous, ...Object.fromEntries(data.items.map(page => [page.id, page.title])) }))
      }).catch(failure => { if (!controller.signal.aborted) setLoadError(failure.message) })
    return () => controller.abort()
  }, [topic.id, submitted, attempt])
  function options(selected: string[]) {
    const candidates = new Map(choices?.items.map(page => [page.id, page.title]))
    for (const id of selected) if (!candidates.has(id)) candidates.set(id, titles[id] ?? '已保存的条目')
    return [...candidates].map(([id, title]) => <option key={id} value={id}>{title}</option>)
  }
  async function save() {
    setBusy(true)
    setError('')
    try {
      await api(`/wiki/topics/${topic.id}`, { method: 'PATCH', body: JSON.stringify(draft) })
      onSaved()
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  return <Dialog label="编排 Wiki 主题" onDismiss={() => { if (!busy) onClose() }}><section className="revision-panel">
    <div className="section-title"><h2>编排「{topic.name}」</h2><button type="button" className="button small" disabled={busy} onClick={onClose}>关闭编排</button></div>
    <div className="wiki-topic-editor">
      <form className="button-row" onSubmit={event => { event.preventDefault(); setSubmitted(query.trim()); setAttempt(n => n + 1) }}>
        <input type="search" aria-label="查找主题内条目" value={query} maxLength={200} onChange={event => setQuery(event.target.value)} />
        <button className="button">查找条目</button>
      </form>
      {loadError ? <p role="alert">{loadError}</p> : choices?.next_cursor && <p className="subtle">只列出前 50 篇。使用搜索定位其他条目。</p>}
      <form className="wiki-topic-editor" onSubmit={event => { event.preventDefault(); void save() }}>
        <label>主题导读<textarea rows={4} maxLength={4000} value={draft.intro ?? ''}
          onChange={event => setDraft({ ...draft, intro: event.target.value || null })} /></label>
        <label>导读入口页<select value={draft.landing_page_id ?? ''}
          onChange={event => setDraft({ ...draft, landing_page_id: event.target.value || null })}>
          <option value="">不指定入口页</option>{options(draft.landing_page_id ? [draft.landing_page_id] : [])}
        </select></label>
        {draft.questions.map((item, index) => <fieldset key={index}>
          <legend>问题 {index + 1}</legend>
          <label>问题<input required maxLength={200} value={item.question} onChange={event => setDraft({ ...draft,
            questions: draft.questions.map((row, i) => i === index ? { ...row, question: event.target.value } : row),
          })} /></label>
          <label>相关条目<select multiple required value={item.page_ids} onChange={event => setDraft({ ...draft,
            questions: draft.questions.map((row, i) => i === index ? { ...row, page_ids: Array.from(event.target.selectedOptions, option => option.value) } : row),
          })}>{options(item.page_ids)}</select></label>
          <button className="button small" type="button" onClick={() => setDraft({ ...draft, questions: draft.questions.filter((_, i) => i !== index) })}>移除问题</button>
        </fieldset>)}
        <div className="dialog-footer">
          {error && <p role="alert">{error}</p>}
          <button type="button" className="button" disabled={draft.questions.length >= 20}
            onClick={() => setDraft({ ...draft, questions: [...draft.questions, { question: '', page_ids: [] }] })}>添加问题</button>
          <button className="button primary" disabled={busy}>保存主题编排</button>
        </div>
      </form>
    </div>
  </section></Dialog>
}

type Membership = { id: string; name: string; included: boolean; action: 'include' | 'exclude' | null }
export function PageTopics({ id }: { id: string }) {
  const [open, setOpen] = useState(false)
  const [items, setItems] = useState<Membership[]>([])
  const [choices, setChoices] = useState<{ id: string; name: string }[]>()
  const [attempt, setAttempt] = useState(0)
  const [pick, setPick] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const { invalidate, refreshVersion } = useAppState()
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    setError('')
    api<{ items: Membership[]; choices: { id: string; name: string }[] }>(`/wiki/${id}/topics`, { signal: controller.signal })
      .then(data => {
        if (!controller.signal.aborted) { setItems(data.items); setChoices(data.choices) }
      }).catch(failure => { if (!controller.signal.aborted) setError(failure.message) })
    return () => controller.abort()
  }, [id, open, refreshVersion, attempt])
  async function update(topicId: string, action: Membership['action']) {
    setBusy(true)
    setError('')
    try {
      await api(`/wiki/${id}/topics/${topicId}`, { method: 'PUT', body: JSON.stringify({ action }) })
      setPick('')
      invalidate()
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  return <><button className="button" onClick={() => setOpen(true)}>管理主题</button>
    {open && <Dialog label="管理 Wiki 主题" onDismiss={() => { if (!busy) setOpen(false) }}><section className="revision-panel">
      <div className="section-title"><h2>管理主题</h2><button className="button small" disabled={busy} onClick={() => setOpen(false)}>关闭主题</button></div>
      {error && <div role="alert"><p>{error}</p>
        <button className="button small" onClick={() => setAttempt(value => value + 1)}>重新读取主题</button></div>}
      {choices ? <>
        <ul className="wiki-memberships">{items.map(topic => <li key={topic.id}>
          <span>{topic.name} · {topic.action === 'exclude' ? '已排除' : topic.action === 'include' ? '手动归属' : '自动归属'}</span>
          {topic.included && <button className="button small" disabled={busy} onClick={() => void update(topic.id, 'exclude')}>排除此主题</button>}
          {topic.action && <button className="button small" disabled={busy} onClick={() => void update(topic.id, null)}>恢复自动归属</button>}
        </li>)}</ul>
        <form className="button-row" onSubmit={event => { event.preventDefault(); if (pick) void update(pick, 'include') }}>
          <select aria-label="选择要加入的主题" value={pick} onChange={event => setPick(event.target.value)}>
            <option value="">选择主题</option>{choices.filter(topic => !items.some(item => item.id === topic.id && (item.included || item.action === 'include')))
              .map(topic => <option key={topic.id} value={topic.id}>{topic.name}</option>)}
          </select><button className="button primary" disabled={!pick || busy}>加入主题</button>
        </form>
      </> : !error && <p role="status">正在读取主题…</p>}
    </section></Dialog>}
  </>
}
