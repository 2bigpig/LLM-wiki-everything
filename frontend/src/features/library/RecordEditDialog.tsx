import { useState } from 'react'
import { api, post, type Recognition, type RecordItem } from '../../api'
import { useAppState } from '../../state'
import Dialog from '../../components/Dialog'
import Icon from '../../components/Icon'

export default function RecordEditDialog({ record, onDismiss, onSaved }: {
  record: RecordItem
  onDismiss: () => void
  onSaved: () => void
}) {
  const { invalidate, notify } = useAppState()
  const [draft, setDraft] = useState(() => ({
    title: record.title, content: record.content, notes: record.notes, purpose: record.purpose,
  }))
  const [operation, setOperation] = useState<'save' | 'clean' | null>(null)
  const [error, setError] = useState('')
  const [info, setInfo] = useState('')

  async function clean() {
    if (operation) return
    setOperation('clean')
    setError('')
    setInfo('')
    try {
      const found = await post<Recognition>('/captures/recognize', { text: draft.content })
      if (!found.share_title) {
        setInfo('未识别到可自动清理的抖音分享格式。')
        return
      }
      setDraft(value => ({
        ...value,
        title: found.share_title!.slice(0, 300),
        content: [found.body, ...found.links.map(link => link.url)].filter(Boolean).join('\n'),
      }))
      setInfo('已提取分享标题并保留链接，请核对后保存。')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setOperation(null)
    }
  }

  async function save() {
    if (operation) return
    setOperation('save')
    setError('')
    try {
      // 提交打开编辑框时的版本，后台刷新期间也不能覆盖其他编辑。
      await api('/records/' + record.id, {
        method: 'PUT',
        body: JSON.stringify({ ...draft, version: record.version }),
      })
      invalidate()
      notify('修改已保存，将整理新版本。')
      onSaved()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setOperation(null)
    }
  }

  function dismiss() {
    if (!operation) onDismiss()
  }

  return (
    <Dialog label="编辑原始记录" onDismiss={dismiss}>
      <form className="edit-panel" onSubmit={event => { event.preventDefault(); void save() }}>
        <div className="section-title">
          <h2>编辑原始记录</h2>
          <button type="button" className="icon-button" aria-label="关闭编辑" disabled={!!operation} onClick={dismiss}>
            <Icon name="close" />
          </button>
        </div>
        <fieldset disabled={!!operation} style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}>
          <label className="field">
            标题
            <input value={draft.title} required maxLength={300}
              onChange={event => setDraft({ ...draft, title: event.currentTarget.value })} />
          </label>
          <label className="field">
            原文
            <textarea aria-label="原文" value={draft.content} rows={8} maxLength={200000}
              onChange={event => setDraft({ ...draft, content: event.currentTarget.value })} />
          </label>
          {(record.url || /https?:\/\//i.test(draft.content)) && (
            <button type="button" className="button small" onClick={clean}>
              {operation === 'clean' ? '正在识别…' : '清理分享文字'}
            </button>
          )}
          {info && <p className="subtle" role="status">{info}</p>}
          <label className="field">
            个人备注
            <textarea aria-label="个人备注" value={draft.notes} rows={3} maxLength={20000}
              onChange={event => setDraft({ ...draft, notes: event.currentTarget.value })} />
          </label>
          <label className="field">
            整理用途
            <select value={draft.purpose} onChange={event => setDraft({ ...draft, purpose: event.currentTarget.value })}>
              <option value="auto">自动判断</option>
              <option value="learning">学习资料</option>
              <option value="interview">面试复盘</option>
              <option value="note">个人随笔</option>
            </select>
          </label>
        </fieldset>
        <p className="subtle">保存后整理新版本。依赖旧来源的图谱关系会暂时移除，Wiki 旧引用仍可查看。</p>
        {error && <p className="error-panel" role="alert">{error}</p>}
        <button className="button primary" disabled={!!operation}>
          {operation === 'save' ? '保存中…' : '保存并整理新版本'}
        </button>
      </form>
    </Dialog>
  )
}
