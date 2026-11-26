import { useEffect, useState } from 'react'
import { ApiError, api } from '../../api'
import { useAppState } from '../../state'
import TimePicker, { clockTimePattern, normalizeClockTime } from '../../components/TimePicker'
import ScheduleClock, { minutesPerDay, type MinuteRange } from './ScheduleClock'
import './LLMSchedule.css'

type Window = { start: string; end: string }
interface Policy extends Window {
  enabled: boolean
  end_policy: 'finish_batch' | 'wait_next_window'
  windows?: Window[]
}
interface Schedule {
  policy: Policy
  open_now: boolean
  next_window_at: string
}
type Draft = Omit<Policy, 'windows'> & { windows: (Window & { id: string })[] }
const beijingTimezone = 'Asia/Shanghai'

function toMinutes(value: string) {
  const clock = normalizeClockTime(value)
  if (!clockTimePattern.test(clock)) return null
  const [hour, minute] = clock.split(':').map(Number)
  return hour * 60 + minute
}

function sortWindows<T extends Window>(windows: T[]) {
  // 没有合法开始时间的草稿留在末尾，方便连续填写。
  return [...windows].sort((left, right) =>
    (toMinutes(left.start) ?? minutesPerDay) - (toMinutes(right.start) ?? minutesPerDay))
}

const editable = (policy: Policy): Draft => ({
  ...policy,
  windows: sortWindows(policy.windows ?? [{ start: policy.start, end: policy.end }])
    .map(window => ({ ...window, id: crypto.randomUUID() })),
})

function rangesOf(windows: Window[]): MinuteRange[] {
  // 跨午夜的时段在钟面上分成当天末尾与次日开头。
  return windows.flatMap<MinuteRange>(window => {
    const start = toMinutes(window.start)
    const end = toMinutes(window.end)
    if (start === null || end === null || start === end) return []
    if (start < end) return [[start, end]]
    return end ? [[0, end], [start, minutesPerDay]] : [[start, minutesPerDay]]
  }).sort(([left], [right]) => left - right)
}

export default function LLMSchedule() {
  const { invalidate, notify } = useAppState()
  const [draft, setDraft] = useState<Draft | null>(null)
  const [saved, setSaved] = useState<Schedule | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function load() {
    try {
      const result = await api<Schedule>('/model-settings/schedule')
      setSaved(result)
      setDraft(editable(result.policy))
      setError('')
    } catch (e) {
      setError((e as Error).message)
    }
  }
  useEffect(() => { void load() }, [])

  function update(patch: Partial<Draft>) {
    setError('')
    setDraft(current => current && { ...current, ...patch })
  }

  function changeWindow(id: string, field: keyof Window, value: string) {
    setError('')
    setDraft(current => current && {
      ...current,
      windows: current.windows.map(window => window.id === id ? { ...window, [field]: value } : window),
    })
  }

  function finishEditingWindow(event: React.FocusEvent<HTMLDivElement>) {
    if (event.currentTarget.contains(event.relatedTarget)) return
    // 移到同一行的结束时间、滚轮时保留位置，离开这一行再调整顺序。
    setDraft(current => {
      if (!current) return current
      const windows = sortWindows(current.windows)
      return windows.some((window, index) => window !== current.windows[index])
        ? { ...current, windows } : current
    })
  }

  const supportsMultiple = Array.isArray(saved?.policy.windows)

  async function save() {
    if (busy || !draft || !saved) return
    // 关闭调度时保留上一次有效的时段，避免非法草稿阻止切回即时处理。
    const windows = sortWindows(draft.enabled
      ? draft.windows.map(({ start, end }) => ({ start: normalizeClockTime(start), end: normalizeClockTime(end) }))
      : saved.policy.windows ?? [{ start: saved.policy.start, end: saved.policy.end }])
    if (windows.some(({ start, end }) => !clockTimePattern.test(start) || !clockTimePattern.test(end))) {
      setError('请输入有效时间（00:00–23:59）。')
      return
    }
    if (draft.enabled && windows.some(({ start, end }) => start === end)) {
      setError('开始和结束时间不能相同；全天执行请关闭调度。')
      return
    }
    const ranges = rangesOf(windows)
    if (draft.enabled && ranges.some(([start], index) => index > 0 && start < ranges[index - 1][1])) {
      setError('执行时段不能重叠。')
      return
    }
    setBusy(true)
    setError('')
    try {
      // 旧后端拒绝未知字段。显式构造请求，同时避免提交界面临时 ID。
      const result = await api<Schedule>('/model-settings/schedule', {
        method: 'PUT',
        body: JSON.stringify({
          enabled: draft.enabled,
          end_policy: draft.end_policy,
          ...windows[0],
          ...(supportsMultiple ? { windows } : { timezone: beijingTimezone }),
        }),
      })
      setSaved(result)
      setDraft(editable(result.policy))
      invalidate()
      notify('LLM 执行时间已保存，等待任务将按新策略调度。')
    } catch (e) {
      setError(e instanceof ApiError && e.code === 'validation_error' && e.message.includes('body.windows')
        ? '后端版本暂不支持这组时段，请重启后端并刷新页面后再试。'
        : (e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const nextTime = saved && new Intl.DateTimeFormat('zh-CN', {
    timeZone: beijingTimezone, month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(new Date(saved.next_window_at))

  return (
    <section className="paper schedule-card" aria-label="LLM 执行时间">
      <div className="section-title">
        <h2>LLM 执行时间</h2>
        {saved && <span className="settings-status">
          {!saved.policy.enabled ? '立即处理' : saved.open_now ? '时段内' : '下次 ' + nextTime}
        </span>}
      </div>
      {draft ? (
        <form onSubmit={event => { event.preventDefault(); void save() }}>
          <fieldset disabled={busy}>
            <label className="schedule-toggle">
              <input type="checkbox" checked={draft.enabled}
                onChange={event => update({ enabled: event.currentTarget.checked })} />
              按每日优惠时段运行
            </label>
            <ScheduleClock ranges={draft.enabled ? rangesOf(draft.windows) : [[0, minutesPerDay]]}
              timezone={beijingTimezone} restricted={draft.enabled} />
            {draft.enabled && (
              <>
                <div className="schedule-windows">
                  {draft.windows.map((window, index) => (
                    <div className="schedule-window" key={window.id} onBlur={finishEditingWindow}>
                      <TimePicker label={index ? '开始时间 ' + (index + 1) : '开始时间'}
                        value={window.start} disabled={busy}
                        onValueChange={value => changeWindow(window.id, 'start', value)} />
                      <TimePicker label={index ? '结束时间 ' + (index + 1) : '结束时间'}
                        value={window.end} disabled={busy}
                        onValueChange={value => changeWindow(window.id, 'end', value)} />
                      {draft.windows.length > 1 && (
                        <button type="button" className="text-link remove-window"
                          aria-label={'移除执行时段 ' + (index + 1)}
                          onClick={() => update({ windows: draft.windows.filter(item => item.id !== window.id) })}>
                          移除
                        </button>
                      )}
                    </div>
                  ))}
                </div>
                <div className="schedule-add">
                  {supportsMultiple && (
                    <button type="button" className="text-link" disabled={draft.windows.length >= 8}
                      onClick={() => update({ windows: [...draft.windows, { start: '', end: '', id: crypto.randomUUID() }] })}>
                      ＋ 添加时段
                    </button>
                  )}
                  <span className="subtle">北京时间 · 支持跨午夜</span>
                </div>
                {!supportsMultiple && <p className="subtle schedule-note">当前后端支持单个时段，重启后端并刷新后可添加多个时段。</p>}
                <div className="schedule-fields">
                  <label className="field">
                    结束时的处理方式
                    <select aria-label="结束时的处理方式" value={draft.end_policy}
                      onChange={event => update({ end_policy: event.currentTarget.value as Policy['end_policy'] })}>
                      <option value="finish_batch">本批全部完成（默认）</option>
                      <option value="wait_next_window">时段外等待</option>
                    </select>
                  </label>
                </div>
                <p className="subtle schedule-note">
                  {draft.end_policy === 'finish_batch'
                    ? '时段内进入本批的任务继续完成，新任务等待下次。'
                    : '时段结束后，在途请求正常完成，后续请求等待下次。'}
                </p>
              </>
            )}
          </fieldset>
          {error && <div className="error-panel" role="alert">{error}</div>}
          <div className="schedule-actions">
            <button className="button small" disabled={busy}>
              {busy ? '保存中…' : '保存执行时间'}
            </button>
          </div>
        </form>
      ) : error ? (
        <div className="error-panel">
          <p>{error}</p><button className="button small" onClick={load}>重新读取</button>
        </div>
      ) : <p className="subtle" role="status">正在读取执行时间…</p>}
    </section>
  )
}
