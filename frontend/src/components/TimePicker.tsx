import { useEffect, useRef, useId } from 'react'
import { useLiveValue, afterPaint } from '../reactSupport'
import Icon from './Icon'
import './TimePicker.css'

export const clockTimePattern = /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/
export const normalizeClockTime = (value: string) =>
  value.trim().replace('：', ':').replace(/^([0-9]):/, '0$1:')

export default function TimePicker(
  props: { label: string; disabled?: boolean } & {
    value: string
    onValueChange: (value: string) => void
  },
) {
  const id = useId()
  const root = useRef<HTMLDivElement>(null)
  const hours = useRef<HTMLDivElement>(null)
  const minutes = useRef<HTMLDivElement>(null)
  const open = useLiveValue(false)
  const touched = useLiveValue(false)
  const valid = () => clockTimePattern.test(normalizeClockTime(props.value))
  const error = () =>
    !valid() && (touched.current || props.value.length > 0)
      ? '请输入有效时间（00:00–23:59）'
      : ''
  const parts = () =>
    valid() ? normalizeClockTime(props.value).split(':').map(Number) : [0, 0]
  const columns = [
    { name: '小时', count: 24 },
    { name: '分钟', count: 60 },
  ]
  const pad = (number: number) => String(number).padStart(2, '0')
  const rowHeight = 36
  function commit() {
    touched.current = true
    if (valid()) props.onValueChange(normalizeClockTime(props.value))
  }
  async function toggle() {
    open.current = !open.current
    if (!open.current) return
    await afterPaint()
    // 上下各留两行空白，使 00、23、59 也能停在滚轮中心。
    ;[hours.current, minutes.current].forEach((column, index) => {
      if (column) column.scrollTop = parts()[index]! * rowHeight
    })
    hours.current?.focus({ preventScroll: true })
  }
  function choose(column: number, number: number, align = true) {
    if (props.disabled) return
    const next = [...parts()]
    next[column] = Math.max(0, Math.min(columns[column]!.count - 1, number))
    props.onValueChange(next.map(pad).join(':'))
    if (align)
      (column === 0 ? hours.current : minutes.current)?.scrollTo({
        top: next[column]! * rowHeight,
      })
  }
  function scroll(column: number, event: React.UIEvent<HTMLDivElement>) {
    choose(
      column,
      Math.round((event.target as HTMLElement).scrollTop / rowHeight),
      false,
    )
  }
  function key(column: number, event: React.KeyboardEvent) {
    const targets: Record<string, number> = {
      ArrowUp: parts()[column]! - 1,
      ArrowDown: parts()[column]! + 1,
      Home: 0,
      End: columns[column]!.count - 1,
    }
    if (event.key in targets) {
      event.preventDefault()
      choose(column, targets[event.key]!)
    }
  }
  function closeOutside(event: PointerEvent) {
    if (!root.current?.contains(event.target as Node)) open.current = false
  }
  function leave(event: React.FocusEvent) {
    if (!root.current?.contains(event.relatedTarget as Node | null))
      open.current = false
  }
  useEffect(() => {
    void (() => document.addEventListener('pointerdown', closeOutside))()
    return () => {
      ;(() => document.removeEventListener('pointerdown', closeOutside))()
    }
  }, [])
  const viewError = error()
  const viewOpen = open.current
  const viewParts = parts()
  return (
    <>
      <div
        ref={root}
        className="field time-picker"
        onBlur={leave}
        onKeyDown={(event) => {
          if (event.key !== 'Escape') return
          event.stopPropagation()
          event.preventDefault()
          open.current = false
        }}
      >
        <label htmlFor={id}>{props.label}</label>
        <div className="time-input">
          <input
            id={id}
            value={props.value}
            type="text"
            placeholder="HH:mm"
            required
            autoComplete="off"
            spellCheck={false}
            pattern="(?:[01]?[0-9]|2[0-3])[:：][0-5][0-9]"
            disabled={props.disabled}
            aria-invalid={!!viewError}
            aria-describedby={viewError ? id + '-error' : undefined}
            onBlur={commit}
            onChange={(event) => {
              props.onValueChange(event.currentTarget.value)
            }}
            onFocus={() => {
              open.current = false
            }}
          />
          <button
            type="button"
            disabled={props.disabled}
            aria-label={props.label + '滚轮选择'}
            aria-expanded={viewOpen}
            aria-controls={id + '-wheels'}
            onClick={toggle}
          >
            <Icon name="clock" size={18} />
          </button>
        </div>
        {viewError ? (
          <p id={id + '-error'} className="time-error" role="alert">
            {viewError}
          </p>
        ) : null}
        {viewOpen ? (
          <div id={id + '-wheels'} className="time-wheel-panel">
            {(columns ?? []).map((column, index) => (
              <div key={column.name} className="wheel-track">
                <span className="wheel-caption">{column.name}</span>
                <div className="wheel-window">
                  <div
                    ref={(element) => {
                      if (index === 0) hours.current = element
                      else minutes.current = element
                    }}
                    className="wheel-column"
                    role="listbox"
                    tabIndex={props.disabled ? -1 : 0}
                    aria-label={props.label + column.name}
                    aria-activedescendant={`${id}-${index}-${viewParts[index]}`}
                    onScroll={(event) => {
                      scroll(index, event)
                    }}
                    onKeyDown={(event) => {
                      key(index, event)
                    }}
                  >
                    {Array.from(
                      { length: column.count },
                      (_, index) => index + 1,
                    ).map((number) => (
                      <div
                        id={`${id}-${index}-${number - 1}`}
                        key={number}
                        role="option"
                        className="wheel-option"
                        aria-selected={viewParts[index] === number - 1}
                        onClick={() => {
                          choose(index, number - 1)
                        }}
                      >
                        {pad(number - 1)}
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            ))}
            <button
              type="button"
              className="wheel-done"
              onClick={() => {
                open.current = false
              }}
            >
              完成
            </button>
          </div>
        ) : null}
      </div>
    </>
  )
}
