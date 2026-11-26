import { useEffect, useRef } from 'react'
import {
  useLiveValue,
  useUpdateEffect,
  afterPaint,
  useAppNavigate,
} from '../../reactSupport'
import {
  api,
  type CaptureHistory,
  type Recognition,
  type RecordItem,
} from '../../api'
import { useAppState } from '../../state'
import Icon from '../../components/Icon'
import { useCaptureDraft } from '../../state'
import { useBlocker } from 'react-router'
export default function CaptureForm() {
  const { invalidate, notify } = useAppState()

  const router = useAppNavigate()
  const editor = useRef<HTMLTextAreaElement>(null)
  const picker = useRef<HTMLInputElement>(null)
  const recognition = useLiveValue<Recognition | null>(null)
  const {
    text,
    title,
    notes,
    purpose,
    files,
    excluded,
    submissionKey,
    clearCaptureDraft,
  } = useCaptureDraft()
  const busy = useLiveValue(false)
  const error = useLiveValue('')
  const recognizing = useLiveValue(false)
  const includedCount = () =>
    recognition.current?.links.filter(
      (link) => !excluded.current.includes(link.url),
    ).length || 0
  const canSave = () =>
    !!(text.current.trim() || files.current.length) && !busy.current
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const controller = useRef<AbortController | undefined>(undefined)
  const sequence = useRef(0)
  const saved = useRef(false)
  const blocker = useBlocker(() => busy.current && !saved.current)
  useEffect(() => {
    if (blocker.state === 'blocked') blocker.reset()
  }, [blocker])
  useUpdateEffect(() => {
    void (() => {
      if (!busy.current) submissionKey.current = crypto.randomUUID()
    })()
  }, [
    text.current,
    title.current,
    notes.current,
    purpose.current,
    files.current,
    excluded.current,
  ])
  useUpdateEffect(() => {
    void (() => {
      clearTimeout(timer.current)
      timer.current = setTimeout(() => {
        void recognizeNow()
      }, 300)
    })()
  }, [text.current])
  async function recognizeNow(): Promise<boolean> {
    controller.current?.abort()
    controller.current = new AbortController()
    const current = ++sequence.current
    recognizing.current = true
    try {
      const result = await api<Recognition>('/captures/recognize', {
        method: 'POST',
        body: JSON.stringify({ text: text.current }),
        signal: controller.current.signal,
      })
      if (current !== sequence.current) return false
      recognition.current = result
      const remaining = excluded.current.filter((url) =>
        result.links.some((link) => link.url === url),
      )
      if (remaining.length !== excluded.current.length)
        excluded.current = remaining
      return true
    } catch (e) {
      if (e instanceof DOMException && e.name === 'AbortError') return false
      if (current === sequence.current) error.current = (e as Error).message
      return false
    } finally {
      if (current === sequence.current) recognizing.current = false
    }
  }
  function addFiles(incoming: File[]) {
    files.current = [...files.current, ...incoming]
  }
  function choose(event: React.ChangeEvent<HTMLInputElement>) {
    const input = event.target as HTMLInputElement
    addFiles(Array.from(input.files || []))
    input.value = ''
  }
  function drop(event: React.DragEvent) {
    if (busy.current) return
    const incoming = Array.from(event.dataTransfer?.files || [])
    if (incoming.length) addFiles(incoming)
    else {
      const value = event.dataTransfer?.getData('text/plain') || ''
      if (value) text.current += (text.current ? '\n' : '') + value
    }
  }
  function paste(event: React.ClipboardEvent) {
    const incoming = Array.from(event.clipboardData?.files || [])
    if (!incoming.length) return
    event.preventDefault()
    addFiles(incoming)
    const value = event.clipboardData?.getData('text/plain') || ''
    if (value) {
      const start = editor.current?.selectionStart ?? text.current.length
      const end = editor.current?.selectionEnd ?? start
      text.current =
        text.current.slice(0, start) + value + text.current.slice(end)
    }
  }
  function toggle(url: string, checked: boolean) {
    excluded.current = checked
      ? excluded.current.filter((item) => item !== url)
      : [...excluded.current, url]
  }
  async function save() {
    if (!canSave()) return
    error.current = ''
    busy.current = true
    clearTimeout(timer.current)
    try {
      if (!(await recognizeNow())) return
      if (includedCount() > recognition.current!.max_links)
        throw new Error(
          `一次最多自动读取 ${recognition.current!.max_links} 个链接，请取消部分链接的读取。`,
        )
      if (files.current.length > recognition.current!.max_attachments)
        throw new Error(
          `一次最多添加 ${recognition.current!.max_attachments} 个附件。`,
        )
      const form = new FormData()
      for (const file of files.current) form.append('files', file)
      for (const [key, value] of Object.entries({
        text: text.current,
        title: title.current,
        notes: notes.current,
        purpose: purpose.current,
        excluded_urls: JSON.stringify(excluded.current),
      }))
        form.append(key, value)
      const result = await api<
        RecordItem & { history_matches: CaptureHistory[] }
      >('/captures', {
        method: 'POST',
        body: form,
        headers: { 'Idempotency-Key': submissionKey.current },
      })
      invalidate()
      notify(
        result.history_matches.length
          ? '已保存。这份内容你以前也收藏过，可在详情查看当时的记录。'
          : '已保存，后台会自动读取与整理。',
      )
      saved.current = true
      clearCaptureDraft()
      await router('/records/' + result.id)
    } catch (e) {
      error.current = (e as Error).message
    } finally {
      busy.current = false
    }
  }
  useEffect(() => {
    void (async () => {
      await afterPaint()
      editor.current?.focus()
      void recognizeNow()
    })()
    return () => {
      ;(() => {
        clearTimeout(timer.current)
        controller.current?.abort()
      })()
    }
  }, [])
  const viewBusy = busy.current
  const viewText = text.current
  const viewRecognizing = recognizing.current
  const viewFiles = files.current
  const viewIncludedCount = includedCount()
  const viewRecognition = recognition.current
  const viewExcluded = excluded.current
  const viewTitle = title.current
  const viewPurpose = purpose.current
  const viewNotes = notes.current
  const viewError = error.current
  const viewCanSave = canSave()
  return (
    <>
      <section className="capture-form paper">
        <form
          onSubmit={(event) => {
            event.preventDefault()
            save()
          }}
          onDragOver={(event) => {
            event.preventDefault()
          }}
          onDrop={(event) => {
            event.preventDefault()
            drop(event)
          }}
        >
          <fieldset className="capture-fields" disabled={viewBusy}>
            <label className="field">
              内容
              <textarea
                ref={editor}
                aria-label="内容"
                value={viewText}
                rows={7}
                maxLength={200000}
                placeholder="写下想法，粘贴一个或多个链接，也可以粘贴截图或拖入文件…"
                onPaste={paste}
                onChange={(event) => {
                  text.current = event.currentTarget.value
                }}
              />
            </label>
            <div className="capture-tools">
              <button
                type="button"
                className="button"
                onClick={() => {
                  picker.current?.click()
                }}
              >
                <Icon name="plus" size={16} />
                添加附件
              </button>
              <span className="subtle">
                {viewRecognizing
                  ? '正在识别…'
                  : `已识别 ${viewIncludedCount} 个待读链接 · ${viewFiles.length} 个附件`}
              </span>
            </div>
            <input
              ref={picker}
              className="capture-file-input"
              type="file"
              multiple
              aria-label="选择上传文件"
              accept=".txt,.md,.pdf,.docx,.png,.jpg,.jpeg,.webp,.mp3,.wav,.m4a,.flac,.ogg,.mp4,.webm,.mkv,.mov"
              onChange={choose}
            />
            {viewFiles.length ? (
              <ul className="capture-files">
                {(viewFiles ?? []).map((file, index) => (
                  <li key={index}>
                    <Icon name="file" size={16} />
                    <span>{file.name}</span>
                    <small>{(file.size / 1024).toFixed(1)} KB</small>
                    <button
                      type="button"
                      className="icon-button"
                      aria-label={'移除附件 ' + file.name}
                      onClick={() => {
                        files.current = files.current.filter(
                          (_, i) => i !== index,
                        )
                      }}
                    >
                      <Icon name="close" size={15} />
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
            {viewRecognition?.links.length ? (
              <div className="capture-links">
                <span className="subtle">
                  自动读取这些来源，可取消；原始输入始终保留。
                </span>
                {(viewRecognition.links ?? []).map((link) => (
                  <label key={link.url}>
                    <input
                      type="checkbox"
                      checked={!viewExcluded.includes(link.url)}
                      onChange={(event) => {
                        toggle(
                          link.url,
                          (event.target as HTMLInputElement).checked,
                        )
                      }}
                    />
                    <span>
                      {link.kind === 'video' ? '视频' : '网页'} · {link.url}
                    </span>
                  </label>
                ))}
              </div>
            ) : null}
            {(viewRecognition?.warnings ?? []).map((warning) => (
              <p key={warning} className="notice">
                {warning}
              </p>
            ))}
            <details className="capture-options">
              <summary>更多选项</summary>
              <label className="field">
                标题 <span className="optional">选填</span>
                <input
                  value={viewTitle}
                  maxLength={300}
                  placeholder="不填会根据内容命名"
                  onChange={(event) => {
                    title.current = event.currentTarget.value
                  }}
                />
              </label>
              <div className="form-grid">
                <label className="field">
                  整理用途
                  <select
                    value={viewPurpose}
                    onChange={(event) => {
                      purpose.current = event.currentTarget.value
                    }}
                  >
                    <option value="auto">自动判断</option>
                    <option value="learning">学习资料</option>
                    <option value="interview">面试复盘</option>
                    <option value="note">个人随笔</option>
                  </select>
                </label>
                <label className="field">
                  为什么收藏 <span className="optional">选填</span>
                  <input
                    value={viewNotes}
                    maxLength={20000}
                    placeholder="此刻的想法，也许与上次不同"
                    onChange={(event) => {
                      notes.current = event.currentTarget.value
                    }}
                  />
                </label>
              </div>
            </details>
          </fieldset>
          {viewError ? (
            <p className="error-message" role="alert">
              {viewError}
            </p>
          ) : null}
          <div className="dialog-footer">
            <span>
              <Icon name="link" size={16} />
              原始内容与来源一同保存
            </span>
            <button className="button primary" disabled={!viewCanSave}>
              {viewBusy ? <span className="spinner" /> : null}
              {viewBusy ? '正在保存…' : '保存到知识库'}
              <Icon name="arrow" size={17} />
            </button>
          </div>
        </form>
      </section>
    </>
  )
}
