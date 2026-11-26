import { useEffect, useMemo, useRef, useId, Fragment } from 'react'
import { useLiveValue, afterPaint, classes } from '../../reactSupport'
import type { TokenActivityData, TokenActivityValue } from '../../api'
import './TokenActivity.css'
export default function TokenActivity(
  props: { data: TokenActivityData | null; error?: string } & {
    onRetry: () => void
  },
) {
  type Mode = 'day' | 'week' | 'cumulative'
  type Cell = TokenActivityValue & {
    date: string
    end: string
    available: boolean
  }
  const id = useId()
  const mode = useLiveValue<Mode>('day')
  const selected = useLiveValue(-1)
  const scroller = useRef<HTMLDivElement>(null)
  const grid = useRef<HTMLDivElement>(null)
  const modes: { id: Mode; name: string }[] = [
    { id: 'day', name: '每日' },
    { id: 'week', name: '每周' },
    { id: 'cumulative', name: '累计' },
  ]
  const empty = () => ({
    used_tokens: 0,
    actual_tokens: 0,
    estimated_tokens: 0,
    call_count: 0,
  })
  const addDate = (date: string, days: number) =>
    new Date(Date.parse(date + 'T00:00:00Z') + days * 86400000)
      .toISOString()
      .slice(0, 10)
  const formatDate = (date: string) => date.replaceAll('-', '/')
  const leading = () =>
    props.data
      ? (new Date(props.data.start + 'T00:00:00Z').getUTCDay() + 6) % 7
      : 0
  const columns = () =>
    props.data ? Math.ceil((leading() + props.data.days.length) / 7) : 53
  const viewMode = mode.current
  const viewCells = useMemo(() => {
    if (!props.data) return []
    const running = { ...props.data.prior }
    const days = props.data.days.map((day) => {
      for (const key of Object.keys(running) as (keyof TokenActivityValue)[])
        running[key] += day[key]
      return {
        ...day,
        ...(viewMode === 'cumulative' ? running : {}),
        end: day.date,
        available: day.date <= props.data!.today,
      }
    })
    // 年初按周一对齐，跨年占位不计入本年的用量或周汇总。
    for (let offset = leading(); offset > 0; offset--) {
      const date = addDate(props.data.start, -offset)
      days.splice(leading() - offset, 0, {
        ...empty(),
        date,
        end: date,
        available: false,
      })
    }
    if (viewMode === 'week') {
      const weeks: Cell[] = []
      for (let offset = 0; offset < days.length; offset += 7) {
        const group = days.slice(offset, offset + 7),
          week = group.filter((day) => day.available),
          value = empty()
        for (const day of week)
          for (const key of Object.keys(value) as (keyof TokenActivityValue)[])
            value[key] += day[key]
        weeks.push({
          ...value,
          date: week[0]?.date || group[0]!.date,
          end: week.at(-1)?.date || group.at(-1)!.date,
          available: week.length > 0,
        })
      }
      return weeks
    }
    // 未来日期留空，不画成0用量；末周补齐七行保持月份与列对齐。
    while (days.length % 7) {
      const date = addDate(days.at(-1)!.date, 1)
      days.push({ ...empty(), date, end: date, available: false })
    }
    return days
  }, [props.data, viewMode])
  const maximum = viewCells.reduce(
    (value, cell) =>
      cell.available ? Math.max(value, cell.used_tokens) : value,
    0,
  )
  const active = () => viewCells[selected.current]
  const firstAvailable = () => viewCells.findIndex((cell) => cell.available)
  const lastAvailable = () =>
    viewCells.reduce((last, cell, index) => (cell.available ? index : last), -1)
  const hasUsage = () => props.data?.days.some((day) => day.used_tokens > 0)
  function level(value: number) {
    return value > 0 && maximum > 0
      ? Math.max(1, Math.ceil((value / maximum) * 4))
      : 0
  }
  function describe(cell: Cell) {
    const period =
      mode.current === 'week'
        ? `${formatDate(cell.date)}–${formatDate(cell.end)}`
        : `${mode.current === 'cumulative' ? '截至 ' : ''}${formatDate(cell.date)}`
    return `${period} · ${mode.current === 'cumulative' ? '累计 ' : ''}${cell.used_tokens.toLocaleString()} Tokens · 实际 ${cell.actual_tokens.toLocaleString()} · 预留／待确认 ${cell.estimated_tokens.toLocaleString()} · ${cell.call_count.toLocaleString()} 次调用`
  }
  const months = () => {
    const result: { name: string; column: number }[] = []
    if (!props.data) return result
    props.data.days.forEach((day, index) => {
      if (
        day.date.endsWith('-01') ||
        (index === 0 && Number(day.date.slice(8)) <= 7)
      ) {
        result.push({
          name: Number(day.date.slice(5, 7)) + '月',
          column: Math.floor((index + leading()) / 7) + 1,
        })
      }
    })
    return result
  }
  async function resetView() {
    selected.current = lastAvailable()
    await afterPaint()
    if (scroller.current) scroller.current.scrollLeft = 0
  }
  useEffect(() => {
    void resetView()
  }, [props.data?.start, props.data?.end, props.data?.today, mode.current])
  function move(event: React.KeyboardEvent, index: number) {
    const step = mode.current === 'week' ? 1 : 7
    const offsets: Record<string, number> = {
      ArrowLeft: -step,
      ArrowRight: step,
      ArrowUp: -1,
      ArrowDown: 1,
    }
    if (!(event.key in offsets) && event.key !== 'Home' && event.key !== 'End')
      return
    event.preventDefault()
    const last = lastAvailable()
    const target =
      event.key === 'Home'
        ? firstAvailable()
        : event.key === 'End'
          ? last
          : Math.max(
              firstAvailable(),
              Math.min(last, index + offsets[event.key]!),
            )
    selected.current = target
    ;(
      grid.current?.querySelector(
        `[data-index="${target}"]`,
      ) as HTMLButtonElement | null
    )?.focus()
  }
  const viewColumns = columns()
  const viewSelected = selected.current
  const viewMonths = months()
  const viewHasUsage = hasUsage()
  const viewActive = active()
  return (
    <>
      <section className="token-activity" aria-label="Token 活动">
        <div className="activity-heading">
          <h3 id={id}>Token 活动</h3>
          <div
            className="activity-tabs"
            role="group"
            aria-label="Token 活动统计方式"
          >
            {(modes ?? []).map((tab) => (
              <button
                key={tab.id}
                type="button"
                aria-pressed={viewMode === tab.id}
                onClick={() => {
                  mode.current = tab.id
                }}
              >
                {tab.name}
              </button>
            ))}
          </div>
        </div>
        {props.error ? (
          <p className="activity-error" role="status">
            {props.error}{' '}
            <button
              type="button"
              className="text-link"
              onClick={() => {
                props.onRetry()
              }}
            >
              重试
            </button>
          </p>
        ) : null}
        {props.data ? (
          <Fragment>
            <div
              ref={scroller}
              className="activity-scroll"
              aria-labelledby={id}
            >
              <div className="activity-calendar">
                <div className="calendar-body">
                  <div
                    ref={grid}
                    className={classes('activity-grid', {
                      weekly: viewMode === 'week',
                    })}
                    style={{
                      gridTemplateColumns: `repeat(${viewColumns}, minmax(0, 1fr))`,
                    }}
                    role="group"
                    aria-label={
                      viewMode === 'week'
                        ? '每格一周的 Token 热力图'
                        : viewMode === 'cumulative'
                          ? '按日期累计的 Token 热力图'
                          : '每格一天的 Token 热力图'
                    }
                  >
                    {(viewCells ?? []).map((cell, index) => (
                      <button
                        key={cell.date}
                        type="button"
                        className={classes('activity-cell', {
                          selected: viewSelected === index,
                          future: !cell.available,
                        })}
                        data-level={level(cell.used_tokens)}
                        data-index={index}
                        disabled={!cell.available}
                        tabIndex={viewSelected === index ? 0 : -1}
                        aria-label={
                          cell.available ? describe(cell) : '未来日期'
                        }
                        title={cell.available ? describe(cell) : undefined}
                        onPointerMove={() => {
                          selected.current = index
                        }}
                        onFocus={() => {
                          selected.current = index
                        }}
                        onClick={() => {
                          selected.current = index
                        }}
                        onKeyDown={(event) => {
                          move(event, index)
                        }}
                      />
                    ))}
                  </div>
                </div>
                <div
                  className="activity-months"
                  aria-hidden="true"
                  style={{
                    gridTemplateColumns: `repeat(${viewColumns}, minmax(0, 1fr))`,
                  }}
                >
                  {(viewMonths ?? []).map((month) => (
                    <span
                      key={month.column}
                      style={{ gridColumn: month.column }}
                    >
                      {month.name}
                    </span>
                  ))}
                </div>
              </div>
            </div>
            <div className="activity-footer">
              <p>
                {props.data.start.slice(0, 4)}年 ·{' '}
                {viewMode === 'week'
                  ? '每格一周'
                  : viewMode === 'cumulative'
                    ? '历史累计至对应日期'
                    : '每格一天'}
                {!viewHasUsage && viewMode !== 'cumulative' ? (
                  <span> · 暂无 Token 用量</span>
                ) : null}
              </p>
              <div
                className="activity-legend"
                aria-label="颜色从浅到深表示用量从少到多，相对当前视图"
              >
                <span>少</span>
                {[0, 1, 2, 3, 4].map((value) => (
                  <i key={value} data-level={value} />
                ))}
                <span>多</span>
              </div>
            </div>
            <p className="activity-detail" aria-live="polite">
              {viewActive?.available
                ? describe(viewActive)
                : '悬停、点击或使用方向键查看用量'}
            </p>
          </Fragment>
        ) : !props.error ? (
          <p className="activity-loading" role="status">
            正在读取 Token 活动…
          </p>
        ) : null}
      </section>
    </>
  )
}
