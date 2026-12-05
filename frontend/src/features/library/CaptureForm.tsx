import { useEffect, useRef } from 'react'
import {
  useLiveValue,
  useUpdateEffect,
  afterPaint,
  useAppNavigate,
} from '../../reactSupport'
import { api, type Recognition } from '../../api'
import Icon from '../../components/Icon'
import { useCaptureDraft } from '../../state'

// 同一页面会话内共用文件摘要，站内导航回来仍可检测重复。
const fileHashes = new WeakMap<File, string>()

export default function CaptureForm() {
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
    missingFiles,
    excluded,
    receipt,
    submissionKey,
    checkingFiles,
    fileInfo,
    fileChecks,
    addCaptureFile,
    submitCapture,
    clearCaptureDraft,
  } = useCaptureDraft()
  const busy = () => receipt.current?.state === 'saving' || receipt.current?.state === 'checking'
  const error = useLiveValue('')
  const recognizing = useLiveValue(false)
  const includedCount = () =>
    recognition.current?.links.filter(
      (link) => !excluded.current.includes(link.url),
    ).length || 0
  const canSave = () =>
    !!(text.current.trim() || files.current.length) && !busy() && !checkingFiles.current && !missingFiles.current.length
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const controller = useRef<AbortController | undefined>(undefined)
  const sequence = useRef(0)
  const mounted = useRef(false)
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
    const value = text.current
    recognizing.current = true
    try {
      const result = await api<Recognition>('/captures/recognize', {
        method: 'POST',
        body: JSON.stringify({ text: value }),
        signal: controller.current.signal,
      })
      if (current !== sequence.current || value !== text.current) return false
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
    if (!incoming.length || busy()) return
    checkingFiles.current = true
    fileInfo.current = ''
    const tell = (message: string) => {
      fileInfo.current += (fileInfo.current ? ' ' : '') + message
    }
    const check = fileChecks.current.then(async () => {
      for (const file of incoming) {
        if (!file.size) {
          tell(`「${file.name}」是空文件，未添加。`)
          continue
        }
        const hash = crypto.subtle && await crypto.subtle.digest('SHA-256', await file.arrayBuffer())
        const fingerprint = hash && Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('')
        const identity = JSON.stringify([file.name, fingerprint || file.size])
        if (fingerprint && files.current.some(existing => fileHashes.get(existing) === fingerprint)) {
          tell(`已添加过相同内容的附件「${file.name}」。`)
          continue
        }
        if (fingerprint) fileHashes.set(file, fingerprint)
        addCaptureFile(file, identity)
      }
    }).catch(() => { tell('有附件无法读取，请重新选择。') }).finally(() => {
      if (fileChecks.current === check) checkingFiles.current = false
    })
    fileChecks.current = check
  }
  function choose(event: React.ChangeEvent<HTMLInputElement>) {
    const input = event.target as HTMLInputElement
    addFiles(Array.from(input.files || []))
    input.value = ''
  }
  function drop(event: React.DragEvent) {
    if (busy()) return
    const incoming = Array.from(event.dataTransfer?.files || [])
    if (incoming.length) addFiles(incoming)
    else {
      const value = event.dataTransfer?.getData('text/plain') || ''
      if (value) text.current += (text.current ? '\n' : '') + value
    }
  }
  function paste(event: React.ClipboardEvent) {
    if (busy()) return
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
    clearTimeout(timer.current)
    controller.current?.abort()
    ++sequence.current
    recognizing.current = false
    const id = await submitCapture(files.current.map(file => JSON.stringify([
      file.name, fileHashes.get(file) || file.size,
    ])))
    // 如果用户在提交期间主动切页，只在应用壳显示回执。
    if (id && mounted.current && window.location.pathname === '/capture') {
      await router('/records/' + id)
    }
  }
  useEffect(() => {
    mounted.current = true
    void (async () => {
      await afterPaint()
      if (!mounted.current) return
      editor.current?.focus()
      if (!busy()) void recognizeNow()
    })()
    return () => {
      mounted.current = false
      clearTimeout(timer.current)
      controller.current?.abort()
    }
  }, [])
  const viewBusy = busy()
  const retryingOriginal = receipt.current?.state === 'unknown' && receipt.current.key === submissionKey.current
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
  const viewMissing = missingFiles.current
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
                {checkingFiles.current ? '正在检查附件…' : viewRecognizing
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
            {fileInfo.current && <p className="subtle" role="status">{fileInfo.current}</p>}
            {!!viewMissing.length && (
              <div className="notice">
                <p>请重新选择刷新前添加的附件：{viewMissing.join('、')}</p>
                <button type="button" className="button small" onClick={() => { missingFiles.current = [] }}>
                  移除未恢复的附件
                </button>
              </div>
            )}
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
            {(viewText || viewTitle || viewNotes || viewPurpose !== 'auto' || viewFiles.length || viewMissing.length) ? (
              <button type="button" className="button subtle-button" disabled={viewBusy || checkingFiles.current}
                onClick={() => { if (window.confirm('丢弃当前录入草稿？')) clearCaptureDraft() }}>
                丢弃草稿
              </button>
            ) : null}
            <button className="button primary" disabled={!viewCanSave}>
              {viewBusy ? <span className="spinner" /> : null}
              {viewBusy ? (receipt.current?.state === 'checking' ? '正在核对…' : '正在保存…')
                : retryingOriginal ? '用原草稿重试' : '保存到知识库'}
              <Icon name="arrow" size={17} />
            </button>
          </div>
        </form>
      </section>
    </>
  )
}
