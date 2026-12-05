import { useEffect, useState } from 'react'
import { ApiError, api, post, type Recognition, type RecordItem } from '../../api'
import { readTabDraft, useAppState, writeTabDraft } from '../../state'
import { useLiveValue } from '../../reactSupport'
import Dialog from '../../components/Dialog'
import Icon from '../../components/Icon'

function editable(record: RecordItem) {
  return {
    title: record.title, content: record.content, notes: record.notes, purpose: record.purpose,
    private_notes: record.private_notes ?? '',
  }
}

type Fields = ReturnType<typeof editable>
type Field = keyof Fields
type Base = { version: number; values: Fields }
type EditDraft = { base: Base; draft: Fields; conflicts: Field[] }
const fieldLabels: Record<Field, string> = {
  title: '标题', content: '原文', notes: '整理说明', purpose: '整理用途', private_notes: '私人备注',
}

/** 两边改了同一字段且值不同才产生冲突，其他字段直接合并。 */
function mergeEdit(base: Fields, mine: Fields, latest: Fields) {
  const draft = { ...latest }
  const conflicts: Field[] = []
  for (const key of Object.keys(fieldLabels) as Field[]) {
    if (mine[key] === base[key]) continue
    draft[key] = mine[key]
    if (latest[key] !== base[key] && latest[key] !== mine[key]) conflicts.push(key)
  }
  return { draft, conflicts }
}

export default function RecordEditDialog({ record, onDismiss, onSaved }: {
  record: RecordItem
  onDismiss: () => void
  onSaved: () => void
}) {
  const { invalidate, notify } = useAppState()
  const storage = 'everything:record-edit:' + record.id
  const [restored] = useState(() => readTabDraft<EditDraft>(storage))
  const [base, setBase] = useState<Base>(() => restored?.base ?? { version: record.version, values: editable(record) })
  const [draft, setDraft] = useState(() => restored?.draft ?? editable(record))
  const [conflicts, setConflicts] = useState<Field[]>(restored?.conflicts ?? [])
  const [closing, setClosing] = useState(false)
  const operation = useLiveValue<'save' | 'clean' | null>(null)
  const [error, setError] = useState('')
  const [info, setInfo] = useState('')
  const dirty = (Object.keys(draft) as Field[]).some(key => draft[key] !== base.values[key])
  const affectsKnowledge = draft.content !== base.values.content || draft.notes !== base.values.notes ||
    draft.purpose !== base.values.purpose
  useEffect(() => {
    writeTabDraft(storage, dirty || conflicts.length ? { base, draft, conflicts } : null)
  }, [storage, dirty, base, draft, conflicts])

  async function clean() {
    if (operation.current) return
    operation.current = 'clean'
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
      operation.current = null
    }
  }

  function submit(values: Fields, version: number, update: boolean) {
    return api<RecordItem>('/records/' + record.id, {
      method: 'PUT',
      body: JSON.stringify({ ...values, version, update_knowledge: update }),
    })
  }

  async function save(update: boolean) {
    if (operation.current || closing || conflicts.length) return
    operation.current = 'save'
    setError('')
    try {
      let saved: RecordItem
      try {
        saved = await submit(draft, base.version, update)
      } catch (e) {
        if (!(e instanceof ApiError) || e.code !== 'version_conflict') throw e
        const latest = await api<RecordItem>('/records/' + record.id)
        const values = editable(latest)
        const merged = mergeEdit(base.values, draft, values)
        setBase({ version: latest.version, values })
        setDraft(merged.draft)
        setConflicts(merged.conflicts)
        if (merged.conflicts.length) {
          setError('这条收藏已在其他页面修改，请选择重叠字段要保留的版本。')
          return
        }
        saved = await submit(merged.draft, latest.version, update)
      }
      writeTabDraft(storage, null)
      invalidate()
      notify(saved.knowledge_update_required
        ? '已保存原件，可在详情查看差异并决定是否更新。'
        : saved.knowledge_reuse ? '已保存原件，沿用现有整理。' : '已保存。')
      onSaved()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      operation.current = null
    }
  }

  function dismiss() {
    if (operation.current) return
    if (dirty || conflicts.length) setClosing(true)
    else onDismiss()
  }

  const busy = !!operation.current
  return (
    <Dialog label="编辑原始记录" onDismiss={dismiss}>
      <form className="edit-panel" onSubmit={event => {
        event.preventDefault()
        const submitter = (event.nativeEvent as SubmitEvent).submitter
        void save(submitter instanceof HTMLButtonElement && submitter.value === 'update')
      }}>
        <div className="section-title">
          <h2>编辑原始记录</h2>
          <button type="button" className="icon-button" aria-label="关闭编辑" disabled={busy} onClick={dismiss}>
            <Icon name="close" />
          </button>
        </div>
        <div className="edit-content">
          <fieldset className="edit-fields" disabled={busy || closing}>
            {conflicts.map(key => (
              <div className="notice" key={key}>
                <strong>{fieldLabels[key]}</strong>
                <p>已保存的版本</p>
                <pre>{base.values[key] || '空白'}</pre>
                <p>我的修改</p>
                <pre>{draft[key] || '空白'}</pre>
                <div className="edit-actions">
                  <button type="button" className="button" onClick={() => {
                    setDraft(current => ({ ...current, [key]: base.values[key] }))
                    setConflicts(current => current.filter(field => field !== key))
                    setError('')
                  }}>使用已保存的版本</button>
                  <button type="button" className="button" onClick={() => {
                    setConflicts(current => current.filter(field => field !== key))
                    setError('')
                  }}>保留我的修改</button>
                </div>
              </div>
            ))}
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
                {operation.current === 'clean' ? '正在识别…' : '清理分享文字'}
              </button>
            )}
            {info && <p className="subtle" role="status">{info}</p>}
            <label className="field">
              私人备注
              <textarea aria-label="私人备注" value={draft.private_notes} rows={3} maxLength={20000}
                onChange={event => setDraft({ ...draft, private_notes: event.currentTarget.value })} />
            </label>
            <label className="field">
              整理说明
              <textarea aria-label="整理说明" value={draft.notes} rows={3} maxLength={20000}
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
        </div>
        {error && <p className="error-panel" role="alert">{error}</p>}
        {closing ? (
          <div className="edit-actions" role="group" aria-label="关闭前处理草稿">
            <button type="button" className="button primary" autoFocus onClick={() => setClosing(false)}>继续编辑</button>
            <button type="button" className="button" onClick={onDismiss}>保留草稿</button>
            <button type="button" className="button" onClick={() => { writeTabDraft(storage, null); onDismiss() }}>丢弃</button>
          </div>
        ) : (
          <div className="edit-actions">
            <button type="button" className="button" onClick={dismiss} disabled={busy}>取消</button>
            <button type="submit" className="button primary" disabled={busy || !!conflicts.length}>
              {operation.current === 'save' ? '保存中…' : '保存'}
            </button>
            {affectsKnowledge && <button type="submit" value="update" className="button" disabled={busy || !!conflicts.length}>
              保存并更新相关知识
            </button>}
          </div>
        )}
      </form>
    </Dialog>
  )
}
