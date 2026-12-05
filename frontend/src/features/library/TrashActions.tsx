import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { api, date, post } from '../../api'
import Dialog from '../../components/Dialog'
import { useAppState } from '../../state'

interface Impact { pages: number; relations: number; other_captures: {id: string; title: string}[]; version: number }
interface Entry { id: string; title: string; version: number; deleted_at: string }

export function RemoveCapture({ id }: { id: string }) {
  const [impact, setImpact] = useState<Impact | null>(null)
  const [incorrect, setIncorrect] = useState(false)
  const [busy, setBusy] = useState(false)
  const { invalidate, notify } = useAppState()
  const navigate = useNavigate()
  async function inspect() {
    setBusy(true)
    try {
      setIncorrect(false)
      setImpact(await api<Impact>('/records/' + id + '/delete-impact'))
    } catch (e) { notify((e as Error).message, true) }
    finally { setBusy(false) }
  }
  async function remove() {
    if (!impact || busy) return
    setBusy(true)
    try {
      await post('/records/' + id + '/trash', { version: impact.version, incorrect })
      invalidate()
      notify('已移入回收站，可在「内容」中恢复。')
      navigate('/')
    } catch (e) { notify((e as Error).message, true); setImpact(null) }
    finally { setBusy(false) }
  }
  return <>
    <button className="button subtle-button" disabled={busy} onClick={inspect}>移入回收站</button>
    {impact && <Dialog label="移入回收站" onDismiss={() => !busy && setImpact(null)}>
      <section className="paper reading-paper">
        <h2>移入回收站？</h2>
        <p>这次收藏将退出搜索、图谱和回顾。影响 {impact.pages} 页 Wiki、{impact.relations} 条知识关联。</p>
        {impact.other_captures.length > 0 && <details>
          <summary>保留使用相同资源的其他 {impact.other_captures.length} 条收藏</summary>
          {impact.other_captures.map(item => <p key={item.id}><Link className="text-link" to={'/records/' + item.id}>{item.title}</Link></p>)}
        </details>}
        {(impact.pages > 0 || impact.relations > 0) && <label>
          <input type="checkbox" checked={incorrect} onChange={e => setIncorrect(e.target.checked)} /> 来源内容有误，立即安排复核
        </label>}
        {impact.pages > 0 && <p className="subtle">没有有效依据的生成正文将撤下。其他受影响页面{incorrect ? '按模型时段和额度排队复核' : '等待你手动复核'}，个人笔记保留。</p>}
        <div className="button-row"><button className="button" disabled={busy} onClick={() => setImpact(null)}>取消</button>
          <button className="button primary" disabled={busy} onClick={remove}>确认移入回收站</button></div>
      </section>
    </Dialog>}
  </>
}

export default function TrashView() {
  const [data, setData] = useState<{ items: Entry[]; total: number } | null>(null)
  const [offset, setOffset] = useState(0)
  const [refresh, setRefresh] = useState(0)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [purging, setPurging] = useState<Entry | null>(null)
  const { invalidate, notify } = useAppState()
  useEffect(() => {
    const controller = new AbortController()
    api<{ items: Entry[]; total: number }>('/trash?limit=20&offset=' + offset, {signal: controller.signal})
      .then(value => { if (controller.signal.aborted) return
        if (offset && !value.items.length) setOffset(Math.max(0, offset - 20))
        else { setData(value); setError('') }
      }).catch(e => { if (!controller.signal.aborted) setError(e.message) })
    return () => controller.abort()
  }, [offset, refresh])
  async function act(item: Entry, purge = false) {
    setBusy(true)
    try {
      if (purge) await api('/trash/' + item.id + '?version=' + item.version, {method:'DELETE'})
      else await post('/trash/' + item.id + '/restore')
      notify(purge ? '收藏已永久删除。' : '已恢复收藏。')
      setPurging(null); setRefresh(n => n + 1); invalidate()
    } catch (e) { notify((e as Error).message, true) }
    finally { setBusy(false) }
  }
  return <section>
    <Link className="text-link" to="/">返回内容</Link><h1>回收站</h1>
    {error ? <p role="alert">{error} <button onClick={() => setRefresh(n => n + 1)}>重试</button></p> :
      !data ? <p>正在读取…</p> : !data.total ? <p>回收站为空。</p> : data.items.map(item =>
        <article className="paper side-card" key={item.id}><h2>{item.title}</h2><p>{date(item.deleted_at)} 移入</p>
          <div className="button-row"><button className="button" disabled={busy} onClick={() => act(item)}>恢复收藏</button>
            <button className="text-link" disabled={busy} onClick={() => setPurging(item)}>永久删除</button></div></article>)}
    {data && data.total > 20 && <div className="button-row">
      <button disabled={!offset} onClick={() => setOffset(offset - 20)}>上一页</button>
      <button disabled={offset + 20 >= data.total} onClick={() => setOffset(offset + 20)}>下一页</button></div>}
    {purging && <Dialog label="永久删除收藏" onDismiss={() => !busy && setPurging(null)}>
      <section className="paper reading-paper"><h2>永久删除「{purging.title}」？</h2>
        <p>原件、转写和专属附件将无法恢复。其他收藏、Wiki 历史修订、个人笔记和已有备份保留。</p>
        <div className="button-row"><button className="button" disabled={busy} onClick={() => setPurging(null)}>取消</button>
          <button className="button primary" disabled={busy} onClick={() => act(purging, true)}>确认永久删除</button></div>
      </section></Dialog>}
  </section>
}
