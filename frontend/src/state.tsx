import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { useLiveValue } from './reactSupport'
import { api, ApiError, type CaptureHistory } from './api'

export type Notification = { id: number; text: string; error: boolean }
let nextNotification = 0

function useStateValue() {
  const [refreshVersion, setRefreshVersion] = useState(0)
  const [graphRevision, setGraphRevision] = useState('')
  const [notifications, setNotifications] = useState<Notification[]>([])
  const invalidate = useCallback(
    () => setRefreshVersion((value) => value + 1),
    [],
  )
  const dismiss = useCallback(
    (id: number) =>
      setNotifications((items) => items.filter((item) => item.id !== id)),
    [],
  )
  const notify = useCallback(
    (text: string, error = false) => {
      const id = ++nextNotification
      setNotifications((items) => [...items, { id, text, error }])
      window.setTimeout(() => dismiss(id), 6500)
    },
    [dismiss],
  )
  return {
    refreshVersion,
    graphRevision,
    setGraphRevision,
    notifications,
    invalidate,
    notify,
    dismiss,
  }
}

const AppState = createContext<ReturnType<typeof useStateValue> | null>(null)

export function AppStateProvider({ children }: { children: ReactNode }) {
  const value = useStateValue()
  return <AppState.Provider value={value}>{children}</AppState.Provider>
}

export function useAppState() {
  const state = useContext(AppState)
  if (!state) throw new Error('页面缺少应用状态')
  return state
}

/** 会话草稿仅随当前标签页恢复；浏览器禁用存储时仍可继续编辑。 */
export function readTabDraft<T>(key: string): T | null {
  try {
    const value = sessionStorage.getItem(key)
    return value ? JSON.parse(value) as T : null
  } catch {
    return null
  }
}

export function writeTabDraft(key: string, value: unknown) {
  try {
    if (value === null) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, JSON.stringify(value))
  } catch {
    // 存储不可用或已满时，保留当前页面的内存草稿。
  }
}

const captureDraftKey = 'everything:capture-draft'
const captureReceiptKey = 'everything:capture-receipt'

function emptyDraft() {
  return {
    text: '',
    title: '',
    notes: '',
    purpose: 'auto',
    files: [] as File[],
    missingFiles: [] as string[],
    excluded: [] as string[],
    submissionKey: crypto.randomUUID(),
  }
}

type Draft = ReturnType<typeof emptyDraft>
type CaptureReceipt = {
  key: string
  state: 'saving' | 'checking' | 'unknown' | 'saved' | 'failed'
  fileIdentities: string[]
  message: string
  recordId?: string
}

function useCaptureState() {
  const { invalidate } = useAppState()
  const [restored] = useState(() => readTabDraft<CaptureReceipt>(captureReceiptKey))
  const receipt = useLiveValue<CaptureReceipt | null>(
    restored && ['saving', 'checking'].includes(restored.state)
      ? { ...restored, state: 'unknown', message: '正在核对上次保存结果。' }
      : restored,
    (value) => writeTabDraft(captureReceiptKey, value),
  )
  const [initialDraft] = useState<Draft>(() => ({
    ...emptyDraft(),
    ...readTabDraft<Omit<Draft, 'files'>>(captureDraftKey),
  }))
  const draft = useLiveValue(initialDraft, (value) => {
    const { files, missingFiles, ...fields } = value
    writeTabDraft(captureDraftKey, { ...fields, missingFiles: [...missingFiles, ...files.map(file => file.name)] })
  })
  const checkingFiles = useLiveValue(false)
  const fileInfo = useLiveValue('')
  const fileChecks = useRef(Promise.resolve())

  function updateDraft(changes: Partial<Draft>, restoring = false) {
    const current = draft.current
    // 编辑已提交的草稿代表新的内容；补选原附件时沿用原提交编号。
    const submissionKey = !restoring && receipt.current?.key === current.submissionKey
      ? crypto.randomUUID()
      : current.submissionKey
    draft.current = { ...current, ...changes, submissionKey }
  }

  function field<K extends keyof Draft>(key: K) {
    return {
      get current() { return draft.current[key] },
      set current(value: Draft[K]) {
        if (!Object.is(value, draft.current[key])) updateDraft({ [key]: value })
      },
    }
  }

  function clearCaptureDraft() {
    draft.current = emptyDraft()
    fileInfo.current = ''
    writeTabDraft(captureDraftKey, null)
  }

  function addCaptureFile(file: File, identity: string) {
    const { files, missingFiles, submissionKey } = draft.current
    const missing = missingFiles.indexOf(file.name)
    const previous = receipt.current
    if (missing >= 0 && previous?.key === submissionKey && previous.state === 'unknown'
      && !previous.fileIdentities.includes(identity)) {
      fileInfo.current = `「${file.name}」与原提交的附件不同，请重新选择原文件。`
      return
    }
    updateDraft({
      files: [...files, file],
      missingFiles: missing === -1 ? missingFiles : missingFiles.filter((_, index) => index !== missing),
    }, missing >= 0)
  }

  function saved(attempt: CaptureReceipt, recordId: string, history = false) {
    // 先保存回执，再清理对应草稿；刷新时能看到已成功的记录入口。
    receipt.current = { ...attempt, state: 'saved', recordId,
      message: history ? '已保存。这份内容以前也收藏过。' : '已保存，后台会自动读取与整理。' }
    if (draft.current.submissionKey === attempt.key) clearCaptureDraft()
    invalidate()
  }

  async function checkCapture() {
    const attempt = receipt.current
    if (attempt?.state !== 'unknown') return
    receipt.current = { ...attempt, state: 'checking', message: '正在核对上次保存结果…' }
    try {
      const result = await api<{ id: string | null }>('/captures/receipt', {
        headers: { 'Idempotency-Key': attempt.key },
        cache: 'no-store', signal: AbortSignal.timeout(15000),
      })
      if (result.id) saved(attempt, result.id)
      else receipt.current = { ...attempt, state: 'unknown',
        message: '暂未查到上次保存结果。可再次核对，或补齐原草稿后重试。' }
    } catch (error) {
      receipt.current = { ...attempt, state: 'unknown', message: (error as Error).message }
    }
  }

  useEffect(() => {
    const recover = () => { void checkCapture() }
    if (restored?.state === 'saved' && restored.key === draft.current.submissionKey) clearCaptureDraft()
    if (navigator.onLine !== false) recover()
    window.addEventListener('online', recover)
    return () => window.removeEventListener('online', recover)
  }, [])

  async function submitCapture(fileIdentities: string[]) {
    const input = draft.current
    const previous = receipt.current
    if (previous?.state === 'saving' || previous?.state === 'checking'
      || checkingFiles.current || input.missingFiles.length || !(input.text.trim() || input.files.length)) return
    const attempt: CaptureReceipt = { key: input.submissionKey, state: 'saving', fileIdentities, message: '正在保存…' }
    const form = new FormData()
    for (const file of input.files) form.append('files', file)
    for (const [key, value] of Object.entries({
      text: input.text, title: input.title, notes: input.notes, purpose: input.purpose,
      excluded_urls: JSON.stringify(input.excluded),
    })) form.append(key, value)
    // 确保没有改动过的草稿在断线或重新加载后仍用同一个幂等键提交。
    receipt.current = attempt
    try {
      const result = await api<{ id: string; history_matches?: CaptureHistory[] }>('/captures', {
        method: 'POST', body: form, headers: { 'Idempotency-Key': attempt.key },
        signal: input.files.length ? undefined : AbortSignal.timeout(30000),
      })
      saved(attempt, result.id, !!result.history_matches?.length)
      return result.id
    } catch (error) {
      const rejected = error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 408
      receipt.current = { ...attempt, state: rejected ? 'failed' : 'unknown', message: (error as Error).message }
    }
  }

  const dismissCaptureReceipt = () => { receipt.current = null }
  return {
    text: field('text'), title: field('title'), notes: field('notes'), purpose: field('purpose'),
    files: field('files'), missingFiles: field('missingFiles'), excluded: field('excluded'),
    submissionKey: field('submissionKey'), receipt, checkingFiles, fileInfo, fileChecks,
    clearCaptureDraft, addCaptureFile, submitCapture, checkCapture, dismissCaptureReceipt,
  }
}

const CaptureDraft = createContext<ReturnType<typeof useCaptureState> | null>(null)

export function CaptureDraftProvider({ children }: { children: ReactNode }) {
  const draft = useCaptureState()
  return <CaptureDraft.Provider value={draft}>{children}</CaptureDraft.Provider>
}

export function useCaptureDraft() {
  const draft = useContext(CaptureDraft)
  if (!draft) throw new Error('页面缺少录入草稿')
  return draft
}
