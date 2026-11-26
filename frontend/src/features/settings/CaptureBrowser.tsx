import { useEffect } from 'react'
import { useLiveValue } from '../../reactSupport'
import { api, post } from '../../api'
import './CaptureBrowser.css'
interface BrowserState {
  status: string
  enabled: boolean
  message: string
}
export default function CaptureBrowser() {
  const state = useLiveValue<BrowserState | null>(null)
  const busy = useLiveValue(false)
  const error = useLiveValue('')
  async function check() {
    if (busy.current) return
    busy.current = true
    error.current = ''
    try {
      state.current = await post<BrowserState>('/capture-browser/check')
    } catch (e) {
      error.current = (e as Error).message
      if (state.current)
        state.current = { ...state.current, status: 'awaiting_authorization' }
    } finally {
      busy.current = false
    }
  }
  useEffect(() => {
    void (async () => {
      try {
        state.current = await api<BrowserState>('/capture-browser')
      } catch (e) {
        error.current = (e as Error).message
      }
    })()
  }, [])
  const viewState = state.current
  const viewBusy = busy.current
  const viewError = error.current
  return (
    <>
      <section
        className="paper browser-connection"
        aria-labelledby="capture-browser-title"
      >
        <div className="section-title">
          <div>
            <h2 id="capture-browser-title">已登录网页读取</h2>
            <p>复用你正在使用的 Edge，读取需要登录的社媒正文和音轨</p>
          </div>
          <span className="topic" role="status">
            {viewBusy
              ? '等待浏览器授权…'
              : viewState?.status === 'connected'
                ? '已连接'
                : viewState?.status === 'awaiting_authorization'
                  ? '等待授权'
                  : '未连接'}
          </span>
        </div>
        <p>
          在 Edge 打开 <code>edge://inspect/#remote-debugging</code>
          ，允许此浏览器实例的远程调试，再检查连接并确认浏览器提示。无需退出或重新登录。
        </p>
        <p className="subtle">
          只采集你提交的内容，不关闭日常浏览器；遇验证码请在 Edge
          手动处理，再到收藏中重试。公开网页和上传文件无需连接。
        </p>
        {viewError ? (
          <p className="warning-text" role="alert">
            {viewError}
          </p>
        ) : null}
        <button
          className="button"
          disabled={viewBusy || viewState?.enabled === false}
          onClick={check}
        >
          {viewBusy ? '正在检查…' : '检查 Edge 连接'}
        </button>
        {viewState?.enabled === false ? (
          <p className="subtle">开发者已在公共配置中关闭此功能。</p>
        ) : null}
      </section>
    </>
  )
}
