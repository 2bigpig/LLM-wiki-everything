import {
  createContext,
  useCallback,
  useContext,
  useState,
  type ReactNode,
} from 'react'
import { useLiveValue } from './reactSupport'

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

function emptyDraft() {
  return {
    text: '',
    title: '',
    notes: '',
    purpose: 'auto',
    files: [] as File[],
    excluded: [] as string[],
    submissionKey: crypto.randomUUID(),
  }
}

type Draft = ReturnType<typeof emptyDraft>
const CaptureDraft = createContext<{ current: Draft } | null>(null)

export function CaptureDraftProvider({ children }: { children: ReactNode }) {
  const [draft] = useState(() => ({ current: emptyDraft() }))
  return <CaptureDraft.Provider value={draft}>{children}</CaptureDraft.Provider>
}

function useDraftField<K extends keyof Draft>(
  draft: { current: Draft },
  key: K,
) {
  return useLiveValue(draft.current[key], (value) => {
    draft.current[key] = value
  })
}

/** 文件和幂等键随应用会话保留，刷新即清空。 */
export function useCaptureDraft() {
  const draft = useContext(CaptureDraft)
  if (!draft) throw new Error('页面缺少录入草稿')
  return {
    text: useDraftField(draft, 'text'),
    title: useDraftField(draft, 'title'),
    notes: useDraftField(draft, 'notes'),
    purpose: useDraftField(draft, 'purpose'),
    files: useDraftField(draft, 'files'),
    excluded: useDraftField(draft, 'excluded'),
    submissionKey: useDraftField(draft, 'submissionKey'),
    clearCaptureDraft: () => {
      draft.current = emptyDraft()
    },
  }
}
