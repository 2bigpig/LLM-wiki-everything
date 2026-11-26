import { useEffect, Fragment } from 'react'
import { useLiveValue } from '../../reactSupport'
import { api } from '../../api'
import { useAppState } from '../../state'
import TimePicker from '../../components/TimePicker'
import './LLMSchedule.css'
interface Policy {
  enabled: boolean
  start: string
  end: string
  timezone: string
  end_policy: 'finish_batch' | 'wait_next_window'
}
interface Schedule {
  policy: Policy
  open_now: boolean
  next_window_at: string
}
export default function LLMSchedule() {
  const { invalidate, notify } = useAppState()

  const policy = useLiveValue<Policy | null>(null)
  const saved = useLiveValue<Schedule | null>(null)
  const error = useLiveValue('')
  const busy = useLiveValue(false)
  async function load() {
    try {
      const data = await api<Schedule>('/model-settings/schedule')
      saved.current = data
      policy.current = { ...data.policy }
      error.current = ''
    } catch (e) {
      error.current = (e as Error).message
    }
  }
  async function save() {
    if (busy.current || !policy.current || !saved.current) return
    // 手输支持中文冒号；关闭调度时丢弃隐藏字段中的非法草稿，避免无法关闭。
    for (const field of ['start', 'end'] as const) {
      const normalized = policy.current[field].trim().replace('：', ':')
      if (!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(normalized)) {
        if (policy.current.enabled) {
          error.current = '请输入有效时间（00:00–23:59）。'
          return
        }
        policy.current[field] = saved.current.policy[field]
      } else policy.current[field] = normalized
    }
    if (policy.current.enabled && policy.current.start === policy.current.end) {
      error.current = '开始和结束时间不能相同；全天执行请关闭调度。'
      return
    }
    busy.current = true
    error.current = ''
    try {
      saved.current = await api<Schedule>('/model-settings/schedule', {
        method: 'PUT',
        body: JSON.stringify(policy.current),
      })
      policy.current = { ...saved.current.policy }
      invalidate()
      notify('LLM 执行时间已保存，等待任务将按新策略调度。')
    } catch (e) {
      error.current = (e as Error).message
    } finally {
      busy.current = false
    }
  }
  function nextTime() {
    if (!saved.current) return ''
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: saved.current.policy.timezone,
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(new Date(saved.current.next_window_at))
  }
  useEffect(() => {
    void load()
  }, [])
  const viewPolicy = policy.current
  const viewSaved = saved.current
  const viewError = error.current
  const viewBusy = busy.current
  return (
    <>
      <section className="paper schedule-card" aria-label="LLM 执行时间">
        <div className="section-title">
          <h2>LLM 执行时间</h2>
          {viewSaved ? (
            <span className="subtle">
              {!viewSaved.policy.enabled
                ? '立即处理'
                : viewSaved.open_now
                  ? '当前处于执行时段'
                  : `下次 ${nextTime()} · ${viewSaved.policy.timezone}`}
            </span>
          ) : null}
        </div>
        <p className="subtle">
          统一安排分析、关联、Wiki
          和深层回顾，利用厂商优惠时段；保存资料和本地模型处理照常进行
        </p>
        {viewPolicy ? (
          <form
            onSubmit={(event) => {
              event.preventDefault()
              save()
            }}
          >
            <fieldset disabled={viewBusy}>
              <label className="schedule-toggle">
                <input
                  checked={viewPolicy.enabled}
                  type="checkbox"
                  onChange={(event) => {
                    if (policy.current)
                      policy.current = {
                        ...policy.current,
                        enabled: event.currentTarget.checked,
                      }
                  }}
                />
                按每日优惠时段运行
              </label>
              {viewPolicy.enabled ? (
                <Fragment>
                  <div className="schedule-fields">
                    <TimePicker
                      value={viewPolicy.start}
                      label="开始时间"
                      disabled={viewBusy}
                      onValueChange={(value) => {
                        if (policy.current)
                          policy.current = {
                            ...policy.current,
                            start: value as typeof policy.current.start,
                          }
                      }}
                    />
                    <TimePicker
                      value={viewPolicy.end}
                      label="结束时间"
                      disabled={viewBusy}
                      onValueChange={(value) => {
                        if (policy.current)
                          policy.current = {
                            ...policy.current,
                            end: value as typeof policy.current.end,
                          }
                      }}
                    />
                    <label className="field">
                      时区
                      <input
                        value={viewPolicy.timezone}
                        required
                        list="schedule-zones"
                        placeholder="Asia/Shanghai"
                        onChange={(event) => {
                          if (policy.current)
                            policy.current = {
                              ...policy.current,
                              timezone: event.currentTarget
                                .value as typeof policy.current.timezone,
                            }
                        }}
                      />
                    </label>
                  </div>
                  <p className="subtle">
                    点击时钟滚动选择小时、分钟，也可直接输入；使用 24
                    小时制（00:00–23:59）。
                  </p>
                  <datalist id="schedule-zones">
                    <option value="Asia/Shanghai" />
                    <option value="UTC" />
                  </datalist>
                  <label className="field">
                    结束时的处理方式
                    <select
                      value={viewPolicy.end_policy}
                      aria-label="结束时的处理方式"
                      onChange={(event) => {
                        if (policy.current)
                          policy.current = {
                            ...policy.current,
                            end_policy: event.currentTarget
                              .value as typeof policy.current.end_policy,
                          }
                      }}
                    >
                      <option value="finish_batch">本批全部完成（默认）</option>
                      <option value="wait_next_window">时段外等待</option>
                    </select>
                  </label>
                  <p className="subtle">
                    {viewPolicy.end_policy === 'finish_batch'
                      ? '时段内进入本批的任务会继续完成；结束后新提交的任务等待下次。'
                      : '结束后不再发起新请求；在途请求正常完成，剩余步骤等待下次。'}{' '}
                    支持跨午夜，以所填时区为准。
                  </p>
                </Fragment>
              ) : null}
            </fieldset>
            {viewError ? (
              <div className="error-panel" role="alert">
                {viewError}
              </div>
            ) : null}
            <div className="schedule-actions">
              <button className="button" disabled={viewBusy}>
                {viewBusy ? '保存中…' : '保存执行时间'}
              </button>
              <span className="subtle">
                模型测试始终即时执行；实际折扣以厂商规则为准
              </span>
            </div>
          </form>
        ) : viewError ? (
          <div className="error-panel">
            <p>{viewError}</p>
            <button
              className="button"
              onClick={() => {
                void load()
              }}
            >
              重新读取
            </button>
            <p>更新项目后请重启后端再刷新</p>
          </div>
        ) : null}
      </section>
    </>
  )
}
