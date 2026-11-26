import { useEffect, useRef, useState, type DependencyList } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router'

/** 跨 await 的控制器需要立即看到写入值，同时让 React 更新界面。 */
export function useLiveValue<T>(initial: T, onChange?: (value: T) => void) {
  const [, render] = useState(0)
  const value = useRef(initial)
  const [cell] = useState(() => ({
    get current() {
      return value.current
    },
    set current(next: T) {
      if (Object.is(next, value.current)) return
      value.current = next
      onChange?.(next)
      render((previous) => previous + 1)
    },
  }))
  return cell
}

export function useUpdateEffect(
  effect: () => void,
  dependencies: DependencyList,
) {
  const previous = useRef(dependencies)
  useEffect(() => {
    const changed = dependencies.some(
      (value, index) => !Object.is(value, previous.current[index]),
    )
    previous.current = dependencies
    if (changed) effect()
  }, dependencies)
}

export function afterPaint() {
  return new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
}

export function classes(base: string, flags: string | Record<string, unknown>) {
  const active =
    typeof flags === 'string'
      ? [flags]
      : Object.keys(flags).filter((key) => flags[key])
  return [base, ...active].filter(Boolean).join(' ')
}

type PageTarget = string | { path: string; query?: Record<string, string> }

export function routeHref(target: PageTarget): string {
  if (typeof target === 'string') return target
  const search = new URLSearchParams(target.query).toString()
  return target.path + (search ? '?' + search : '')
}

export function useAppNavigate() {
  const navigate = useNavigate()
  return (target: PageTarget) => navigate(routeHref(target))
}

export function usePageLocation() {
  const location = useLocation()
  return {
    path: location.pathname,
    fullPath: location.pathname + location.search + location.hash,
    hash: location.hash,
    params: useParams(),
    query: Object.fromEntries(new URLSearchParams(location.search)),
  }
}
