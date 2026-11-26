import { useEffect, useState } from 'react'

export type MinuteRange = [start: number, end: number]
export const minutesPerDay = 24 * 60
const hours = Array.from({ length: 24 }, (_, hour) => {
  const radians = hour * Math.PI / 12
  return {
    hour,
    left: (50 + 62 * Math.sin(radians)).toFixed(2) + '%',
    top: (50 - 62 * Math.cos(radians)).toFixed(2) + '%',
  }
})
const hourLabel = (hour: number) => String(hour).padStart(2, '0')
const timeLabel = (minutes: number) => hourLabel(Math.floor(minutes / 60)) + ':' + hourLabel(minutes % 60)
const angle = (minutes: number) => minutes / 4

function mergeRanges(ranges: MinuteRange[]) {
  const merged: MinuteRange[] = []
  for (const [start, end] of ranges) {
    const previous = merged.at(-1)
    if (previous && previous[1] >= start) previous[1] = Math.max(previous[1], end)
    else merged.push([start, end])
  }
  return merged
}

function clockFill(ranges: MinuteRange[]) {
  if (!ranges.length) return 'var(--schedule-closed)'
  let cursor = 0
  const stops: string[] = []
  for (const [start, end] of ranges) {
    if (cursor < start) stops.push(`var(--schedule-closed) ${angle(cursor)}deg ${angle(start)}deg`)
    stops.push(`var(--schedule-open) ${angle(start)}deg ${angle(end)}deg`)
    cursor = end
  }
  if (cursor < minutesPerDay) stops.push(`var(--schedule-closed) ${angle(cursor)}deg 360deg`)
  return `conic-gradient(${stops.join(', ')})`
}

export default function ScheduleClock({ ranges, timezone, restricted }: {
  ranges: MinuteRange[]
  timezone: string
  restricted: boolean
}) {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 15000)
    return () => window.clearInterval(timer)
  }, [])

  const merged = mergeRanges(ranges)
  const covered = merged.reduce((total, [start, end]) => total + end - start, 0)
  const current = new Intl.DateTimeFormat('zh-CN', {
    timeZone: timezone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(now)
  const [hour, minute] = current.split(':').map(Number)
  const labels = merged.map(([start, end]) => timeLabel(start) + '–' + timeLabel(end))
  const duration = covered === minutesPerDay ? '全天可执行'
    : covered === 0 ? '填写起止时间后显示'
    : '每日可执行 ' + [Math.floor(covered / 60) && Math.floor(covered / 60) + ' 小时',
      covered % 60 && covered % 60 + ' 分钟'].filter(Boolean).join(' ')

  return (
    <figure className="schedule-clock">
      <div className="schedule-clock-dial" role="img"
        aria-label={['24 小时执行时钟', covered === minutesPerDay ? '全天可执行' : labels.join('、') || '暂无有效时段',
          '北京时间 ' + current].join('，')}
        style={{ background: clockFill(merged) }}>
        <div className="schedule-clock-face" aria-hidden="true">
          <span>{current}</span>
          <small>北京时间</small>
        </div>
        {hours.map(({ hour, left, top }) => (
          <span key={hour} aria-hidden="true">
            <span className="schedule-clock-tick" style={{ transform: `rotate(\${hour * 15}deg)` }} />
            <span className="schedule-clock-hour" style={{ left, top }}>{hourLabel(hour)}</span>
          </span>
        ))}
        <span className="schedule-clock-hand" aria-hidden="true"
          style={{ transform: `rotate(${angle(hour * 60 + minute)}deg)` }} />
      </div>
      <figcaption>
        <strong>24 小时执行时钟</strong>
        <p className="subtle">{duration}</p>
        {restricted && <div className="schedule-clock-legend">
          <span><i /> 可执行</span><span><i /> 时段外</span>
        </div>}
      </figcaption>
    </figure>
  )
}
