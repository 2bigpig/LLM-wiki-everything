import { useEffect, useRef, Fragment } from 'react'
import { useLiveValue, useUpdateEffect } from '../../reactSupport'
import { api, date, type TokenActivityData, type Usage } from '../../api'
import { useAppState } from '../../state'
import TokenActivity from './TokenActivity'
import './TokenBudget.css'
export default function TokenBudget() {
  const { invalidate, notify, refreshVersion } = useAppState()

  const usage = useLiveValue<Usage | null>(null)
  const error = useLiveValue('')
  const busy = useLiveValue(false)
  const approvalOpen = useLiveValue(false)
  const extra = useLiveValue(1000000)
  const reason = useLiveValue('')
  const confirmed = useLiveValue(false)
  const approvalDay = useLiveValue('')
  const activity = useLiveValue<TokenActivityData | null>(null)
  const activityError = useLiveValue('')
  const names: Record<string, string> = {
    day: '今日',
    week: '本周',
    month: '本月',
    year: '本年',
    all: '累计',
  }
  const percent = () =>
    usage.current
      ? Math.min(100, (usage.current.used_tokens / usage.current.limit) * 100)
      : 0
  const timer = useRef<ReturnType<typeof setInterval>>(undefined)
  const alive = useRef(true)
  const signature = useRef('')
  const requestId = useRef('')
  async function load() {
    const results = await Promise.allSettled([
      api<Usage>('/usage'),
      api<TokenActivityData>('/usage/activity'),
    ])
    if (!alive.current) return
    if (results[0].status === 'fulfilled') {
      usage.current = results[0].value
      error.current = ''
    } else error.current = (results[0].reason as Error).message
    if (
      results[1].status === 'fulfilled' &&
      Array.isArray(results[1].value.days)
    ) {
      activity.current = results[1].value
      activityError.current = ''
    } else
      activityError.current = 'Token 活动暂未读取，请确认后端已更新并重启。'
  }
  async function approve() {
    if (busy.current || !usage.current || !confirmed.current) return
    const payload = {
      day: approvalDay.current,
      additional_tokens: extra.current,
      reason: reason.current.trim(),
    }
    const nextSignature = JSON.stringify(payload)
    if (signature.current !== nextSignature) {
      signature.current = nextSignature
      requestId.current = crypto.randomUUID()
    }
    busy.current = true
    error.current = ''
    try {
      const result = await api<Usage>('/usage/approvals', {
        method: 'POST',
        body: JSON.stringify({ ...payload, id: requestId.current }),
      })
      if (!alive.current) return
      usage.current = result
      approvalOpen.current = false
      confirmed.current = false
      reason.current = ''
      signature.current = ''
      requestId.current = ''
      invalidate()
      notify('已批准当天追加额度，等待任务将按执行时段继续处理。')
    } catch (e) {
      if (alive.current) error.current = (e as Error).message
    } finally {
      busy.current = false
    }
  }
  function toggleApproval() {
    approvalOpen.current = !approvalOpen.current
    if (approvalOpen.current) {
      approvalDay.current = usage.current!.daily.day
      confirmed.current = false
    }
  }
  useUpdateEffect(() => {
    void (() => {
      if (!busy.current) void load()
    })()
  }, [refreshVersion])
  useEffect(() => {
    void (() => {
      void load()
      timer.current = setInterval(() => {
        if (!document.hidden && !busy.current) void load()
      }, 10000)
    })()
    return () => {
      ;(() => {
        alive.current = false
        clearInterval(timer.current)
      })()
    }
  }, [])
  const viewBusy = busy.current
  const viewUsage = usage.current
  const viewError = error.current
  const viewActivity = activity.current
  const viewActivityError = activityError.current
  const viewPercent = percent()
  const viewApprovalOpen = approvalOpen.current
  const viewExtra = extra.current
  const viewReason = reason.current
  const viewConfirmed = confirmed.current
  const viewApprovalDay = approvalDay.current
  return (
    <>
      <section
        id="token-budget"
        className="paper token-budget"
        aria-label="Token 额度与统计"
      >
        <div className="section-title">
          <h2>模型用量</h2>
          <button
            className="button small"
            disabled={viewBusy}
            onClick={() => {
              void load()
            }}
          >
            刷新用量
          </button>
        </div>
        <p className="subtle">
          所有整理阶段使用同一默认模型；额度按{' '}
          {viewUsage?.daily?.timezone || 'Asia/Shanghai'}{' '}
          每日重置，周从周一开始。
        </p>
        {viewError ? (
          <div className="error-panel" role="alert">
            {viewError}
          </div>
        ) : null}
        {viewUsage?.daily ? (
          <Fragment>
            {viewUsage.daily.blocked ? (
              <div className="budget-warning" role="alert">
                <strong>今日 Token 额度不足，需要人工处理</strong>
                <p>
                  新的 LLM
                  请求已暂停，原件与已完成结果保留。可审批当天追加额度，或等待次日恢复基础额度。
                </p>
                {viewUsage.daily.required_tokens ? (
                  <p>
                    被拦截请求需预留{' '}
                    {viewUsage.daily.required_tokens.toLocaleString()}{' '}
                    Tokens；今日剩余{' '}
                    {viewUsage.daily.remaining_tokens.toLocaleString()}。
                  </p>
                ) : null}
              </div>
            ) : null}
            <TokenActivity
              data={viewActivity}
              error={viewActivityError}
              onRetry={load}
            />
            <p className="daily-total">
              今日 {viewUsage.used_tokens.toLocaleString()} /{' '}
              {viewUsage.limit.toLocaleString()} Tokens
            </p>
            <div
              className="usage-bar"
              role="progressbar"
              aria-label="今日 Token 预算使用比例"
              aria-valuenow={Math.round(viewPercent)}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <i style={{ width: viewPercent + '%' }} />
            </div>
            <p className="subtle">
              每日基础 {viewUsage.daily.base_limit.toLocaleString()} ·
              今日已批追加 {viewUsage.daily.approved_tokens.toLocaleString()} ·
              剩余 {viewUsage.daily.remaining_tokens.toLocaleString()} Tokens
            </p>
            <p className="subtle">
              今日实际 usage {viewUsage.daily.actual_tokens.toLocaleString()} ·
              预留／待确认 {viewUsage.daily.estimated_tokens.toLocaleString()}{' '}
              Tokens
            </p>
            <dl className="period-totals">
              {Object.entries(names).map(([key, name]) => (
                <div key={key}>
                  <dt>{name}</dt>
                  <dd>
                    {viewUsage.periods[key]?.used_tokens.toLocaleString() ||
                      '0'}
                    {viewUsage.periods[key]?.estimated_tokens ? (
                      <small>
                        含预留{' '}
                        {viewUsage.periods[
                          key
                        ]?.estimated_tokens.toLocaleString()}
                      </small>
                    ) : null}
                  </dd>
                </div>
              ))}
            </dl>
            <p className="subtle">
              按请求发起日归属用量。请求前预留输入和最大输出，厂商返回实际 usage
              后更新；无法确认的用量保留预估。本地 BGE 不计云端
              Tokens，这不是厂商余额。
            </p>
            <button
              className="button"
              aria-expanded={viewApprovalOpen}
              disabled={viewBusy}
              onClick={toggleApproval}
            >
              {viewApprovalOpen ? '收起审批' : '审批当天追加额度'}
            </button>
            {viewApprovalOpen ? (
              <form
                className="approval-form"
                onSubmit={(event) => {
                  event.preventDefault()
                  approve()
                }}
              >
                <div className="approval-fields">
                  <label className="field">
                    追加 Tokens
                    <input
                      value={viewExtra ?? ''}
                      type="number"
                      min="1"
                      max="1000000000000"
                      step="1"
                      required
                      disabled={viewBusy}
                      onChange={(event) => {
                        extra.current = (
                          event.currentTarget.value === ''
                            ? null
                            : Number(event.currentTarget.value)
                        ) as typeof extra.current
                      }}
                    />
                  </label>
                  <label className="field">
                    审批原因
                    <input
                      value={viewReason}
                      required
                      maxLength={500}
                      placeholder="填写此次追加的原因"
                      disabled={viewBusy}
                      onChange={(event) => {
                        reason.current = event.currentTarget.value
                      }}
                    />
                  </label>
                </div>
                <label className="approval-confirm">
                  <input
                    checked={viewConfirmed}
                    type="checkbox"
                    required
                    disabled={viewBusy}
                    onChange={(event) => {
                      confirmed.current = event.currentTarget.checked
                    }}
                  />
                  确认批准 {viewApprovalDay} 当天追加{' '}
                  {Number(viewExtra).toLocaleString()} Tokens，次日失效
                </label>
                <p className="subtle">
                  开发期记录为本机审批操作，尚无登录用户身份。
                </p>
                <button
                  className="button primary"
                  disabled={viewBusy || !viewConfirmed || !viewReason.trim()}
                >
                  {viewBusy ? '审批中…' : '确认批准'}
                </button>
              </form>
            ) : null}
            {viewUsage.approvals.length ? (
              <details className="approval-history">
                <summary>审批记录</summary>
                <ol>
                  {(viewUsage.approvals ?? []).map((item) => (
                    <li key={item.id}>
                      <strong>
                        {item.day} · +{item.additional_tokens.toLocaleString()}{' '}
                        Tokens
                      </strong>
                      <p>{item.reason}</p>
                      <small>
                        本机审批 · {date(item.created_at)} · {item.timezone}
                      </small>
                    </li>
                  ))}
                </ol>
              </details>
            ) : null}
          </Fragment>
        ) : null}
      </section>
    </>
  )
}
