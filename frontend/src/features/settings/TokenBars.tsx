import { useMemo, useState } from 'react'
import type { TokenActivityData, TokenActivityValue } from '../../api'

type Bucket = TokenActivityValue & { start: string; end: string; label: string }
const formatter = new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 })
const pageSize = 12

function group(data: TokenActivityData, mode: 'week' | 'month') {
  const buckets = new Map<string, Bucket>()
  for (const day of data.days) {
    let start = day.date.slice(0, 7) + '-01'
    if (mode === 'week') {
      const monday = new Date(day.date + 'T00:00:00Z')
      monday.setUTCDate(monday.getUTCDate() - (monday.getUTCDay() + 6) % 7)
      start = monday.toISOString().slice(0, 10)
      if (day.date > data.today) break
    }
    const bucket = buckets.get(start) ?? {
      start: mode === 'week' ? day.date : start,
      end: day.date,
      label: mode === 'week' ? day.date.slice(5).replace('-', '/') : Number(start.slice(5, 7)) + '月',
      used_tokens: 0, actual_tokens: 0, estimated_tokens: 0, call_count: 0,
    }
    if (day.date <= data.today) {
      bucket.end = day.date
      bucket.used_tokens += day.used_tokens
      bucket.actual_tokens += day.actual_tokens
      bucket.estimated_tokens += day.estimated_tokens
      bucket.call_count += day.call_count
    }
    buckets.set(start, bucket)
  }
  return [...buckets.values()]
}

function describe(bucket: Bucket, mode: 'week' | 'month') {
  const period = mode === 'month'
    ? bucket.start.slice(0, 4) + '年' + bucket.label
    : bucket.start.replaceAll('-', '/') + '–' + bucket.end.replaceAll('-', '/')
  return period + ' · ' + bucket.used_tokens.toLocaleString() + ' Tokens · 实际 ' +
    bucket.actual_tokens.toLocaleString() + ' · 预留／待确认 ' +
    bucket.estimated_tokens.toLocaleString() + ' · ' + bucket.call_count.toLocaleString() + ' 次调用'
}

export default function TokenBars({ data, mode }: { data: TokenActivityData; mode: 'week' | 'month' }) {
  const buckets = useMemo(() => group(data, mode), [data, mode])
  const [previousPages, setPreviousPages] = useState(0)
  const [selection, setSelection] = useState('')
  const end = Math.max(1, buckets.length - previousPages * pageSize)
  const first = Math.max(0, end - pageSize)
  const visible = buckets.slice(first, end)
  const active = visible.find(bucket => bucket.start === selection && bucket.start <= data.today) ??
    visible.filter(bucket => bucket.start <= data.today).at(-1)
  const peak = Math.max(0, ...visible.map(bucket => bucket.used_tokens))
  const unit = 10 ** Math.floor(Math.log10(Math.max(1, peak / 4)))
  const stride = Math.max(1, Math.ceil(peak / (4 * unit)) * unit)
  const max = stride * 4
  const title = mode === 'week' ? '每周 Token 用量柱状图' : '每月 Token 用量柱状图'

  return (
    <div className="bars" aria-label={title} role="group">
      <div className="chart-axis" aria-hidden="true">
        {[4, 3, 2, 1, 0].map(tick => <span key={tick}>{formatter.format(tick * stride)}</span>)}
      </div>
      <div className="chart-scroll">
        <div className="chart-columns" data-mode={mode}
          style={{ gridTemplateColumns: 'repeat(' + visible.length + ', minmax(var(--bar-min), 1fr))' }}>
          {visible.map(bucket => (
            <div className="chart-column" key={bucket.start}>
              <button type="button" disabled={bucket.start > data.today}
                className="chart-bar"
                data-selected={bucket.start === active?.start}
                aria-label={bucket.start > data.today ? bucket.label + '（未来月份）' : describe(bucket, mode)}
                onClick={() => setSelection(bucket.start)}
                onFocus={() => setSelection(bucket.start)}
                onPointerEnter={() => { if (bucket.start <= data.today) setSelection(bucket.start) }}>
                {bucket.start <= data.today && (
                  <i className={bucket.used_tokens ? '' : 'zero'} style={{ height: (bucket.used_tokens / max) * 100 + '%' }} />
                )}
              </button>
              <span className="chart-label" aria-hidden="true">{bucket.label}</span>
            </div>
          ))}
        </div>
      </div>
      {mode === 'week' && buckets.length > pageSize && (
        <div className="chart-pagination">
          <button type="button" className="text-link" disabled={!first}
            onClick={() => setPreviousPages(previousPages + 1)}>较早周</button>
          <span className="subtle">{visible[0]?.label} – {visible.at(-1)?.end.slice(5).replace('-', '/')}</span>
          <button type="button" className="text-link" disabled={!previousPages}
            onClick={() => setPreviousPages(previousPages - 1)}>较近周</button>
        </div>
      )}
      <p className="activity-detail" aria-live="polite">{active ? describe(active, mode) : '暂无 Token 用量'}</p>
    </div>
  )
}
