import { useEffect, useRef } from 'react'
import { useLiveValue } from '../../reactSupport'
import { api, post } from '../../api'
import './CaptureBrowser.css'
interface BrowserState {
  status: string
  enabled: boolean
  provider?: string
  checked_at?: string | null
  message?: string
}
const checkTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

export default function CaptureBrowser() {
  const state = useLiveValue<BrowserState | null>(null)
  const busy = useLiveValue(false)
  const error = useLiveValue('')
  const generation = useRef(0)
  async function check() {
    if (busy.current) return
    const request = ++generation.current
    busy.current = true
    error.current = ''
    try {
      const result = await post<BrowserState>('/capture-browser/check')
      if (request === generation.current) state.current = result
    } catch (e) {
      if (request !== generation.current) return
      error.current = (e as Error).message
      if (state.current) state.current = { ...state.current, status: 'disconnected' }
    } finally {
      busy.current = false
    }
  }

  useEffect(() => {
    async function refresh() {
      if (busy.current || document.hidden) return
      const request = ++generation.current
      try {
        const result = await api<BrowserState>('/capture-browser')
        if (request === generation.current) {
          state.current = result
          error.current = ''
        }
      } catch (e) {
        if (request === generation.current) error.current = (e as Error).message
      }
    }
    void refresh()
    // 页面只轮询内存快照，实际连接探测由 API 后台统一执行。
    const timer = window.setInterval(refresh, 15000)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      generation.current++
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [])
  const viewState = state.current
  const viewBusy = busy.current
  const viewError = error.current || viewState?.message
  const needsRestart = !!viewState && viewState.enabled && viewState.provider !== 'ego'
  const connected = viewState?.enabled && !needsRestart && viewState.status === 'connected'
  const checking = viewBusy || viewState?.status === 'checking' || (!viewState && !viewError)
  const badge = checking ? 'checking' : connected ? 'connected' : 'disconnected'
  return (
    <>
      <section
        className="paper browser-connection"
        aria-labelledby="capture-browser-title"
      >
        <div className="section-title">
          <div>
            <h2 id="capture-browser-title">已登录网页读取</h2>
          </div>
          <span className="topic browser-status" role="status" data-state={badge}>
            {checking
              ? '检查中…'
              : connected
                ? '已连接'
                : viewState?.status === 'ready_to_check'
                  ? '可检查连接'
                  : '未连接'}
          </span>
        </div>
        <details className="browser-help">
          <summary>如何连接 Ego Lite</summary>
          <p>打开 Ego Lite 并完成首次设置，在其中登录要读取的站点，再检查连接。</p>
          <p className="subtle">遇到验证码请在 Ego Lite 手动处理，再到收藏中重试。公开网页和上传文件无需连接。</p>
        </details>
        {needsRestart && <p className="subtle">后端仍在使用旧版连接，请重启后端后刷新。</p>}
        {viewError ? (
          <p className="warning-text" role="alert">
            {viewError}
          </p>
        ) : null}
        <div className="browser-actions">
          <button className="button" disabled={viewBusy || needsRestart || !viewState?.enabled} onClick={check}>
            {viewBusy ? '正在检查…' : '检查 Ego Lite 连接'}
          </button>
          <span className="subtle browser-last-check">
            {viewState?.checked_at ? (
              <>上次检查 <time dateTime={viewState.checked_at} title="北京时间">
                {checkTime.format(new Date(viewState.checked_at))}
              </time></>
            ) : '尚未检查'}
          </span>
        </div>
        {viewState?.enabled === false ? (
          <p className="subtle">开发者已在公共配置中关闭此功能。</p>
        ) : null}
      </section>
    </>
  )
}
