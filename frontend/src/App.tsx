import { Suspense, useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, Outlet, useLocation, useNavigate } from 'react-router'
import { api, type BudgetStatus, type Capabilities } from './api'
import { useAppState, useCaptureDraft } from './state'
import Icon from './components/Icon'
import { ToastStack } from './components/bencho/toast-stack/ToastStack'

const navigation = [
  { path: '/capture', label: '记录内容', icon: 'plus' },
  { path: '/', label: '内容', icon: 'library' },
  { path: '/wiki', label: '知识 Wiki', icon: 'wiki' },
  { path: '/graph', label: '知识图谱', icon: 'branch' },
  { path: '/reviews', label: '发现与回顾', icon: 'clock' },
  { path: '/tasks', label: '整理进度', icon: 'tasks' },
  { path: '/settings', label: '设置与用量', icon: 'settings' },
]

type Overview = {
  records: number
  pages: number
  relations: number
  pending: number
  graph_revision: string
}

export default function App() {
  const location = useLocation()
  const { receipt, checkCapture, dismissCaptureReceipt } = useCaptureDraft()
  const capture = receipt.current
  const navigate = useNavigate()
  const { notifications, dismiss, setGraphRevision, notify, refreshVersion } =
    useAppState()
  const [overview, setOverview] = useState<Overview | null>(null)
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null)
  const [budget, setBudget] = useState<BudgetStatus | null>(null)
  const [connection, setConnection] = useState<'offline' | 'online' | ''>(
    () => navigator.onLine === false ? 'offline' : '',
  )
  useEffect(() => {
    const offline = () => setConnection('offline')
    const online = () => setConnection('online')
    window.addEventListener('offline', offline)
    window.addEventListener('online', online)
    return () => {
      window.removeEventListener('offline', offline)
      window.removeEventListener('online', online)
    }
  }, [])
  useEffect(() => {
    if (connection !== 'online') return
    const timer = window.setTimeout(() => setConnection(''), 5000)
    return () => window.clearTimeout(timer)
  }, [connection])
  const query = location.pathname === '/search' ? new URLSearchParams(location.search).get('q') ?? '' : ''
  const [search, setSearch] = useState(query)
  const wasBlocked = useRef(false)
  const searchInput = useRef<HTMLInputElement>(null)
  const mobileMenu = useRef<HTMLDialogElement>(null)
  const menuButton = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    setSearch(query)
  }, [query, location.key])

  useEffect(() => {
    let controller: AbortController | null = null
    async function refresh() {
      if (controller || document.hidden) return
      const request = new AbortController()
      controller = request
      try {
        const [stats, caps, usage] = await Promise.allSettled([
          api<Overview>('/overview', { signal: request.signal }),
          api<Capabilities>('/capabilities', { signal: request.signal }),
          api<BudgetStatus>('/usage/status', { signal: request.signal }),
        ])
        if (request.signal.aborted) return
        if (stats.status === 'fulfilled') {
          setOverview(stats.value)
          setGraphRevision(stats.value.graph_revision || '')
        }
        if (caps.status === 'fulfilled') setCapabilities(caps.value)
        if (usage.status === 'fulfilled') {
          if (usage.value.blocked && !wasBlocked.current) {
            notify(
              '今日 Token 额度不足，LLM 已暂停，请到设置页审批处理。',
              true,
            )
          }
          wasBlocked.current = usage.value.blocked
          setBudget(usage.value)
        }
      } finally {
        controller = null
      }
    }
    void refresh()
    const timer = window.setInterval(refresh, 6000)
    return () => {
      controller?.abort()
      window.clearInterval(timer)
    }
  }, [refreshVersion, setGraphRevision, notify])

  useEffect(() => {
    mobileMenu.current?.close()
    if (location.hash === '#token-budget') {
      requestAnimationFrame(() =>
        document.getElementById('token-budget')?.scrollIntoView(),
      )
    } else if (!location.hash && location.pathname !== '/') window.scrollTo(0, 0)
  }, [location.key, location.hash])

  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        searchInput.current?.focus()
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])

  function submitSearch(event: FormEvent) {
    event.preventDefault()
    const query = search.trim()
    if (query) {
      setSearch(query)
      void navigate('/search?' + new URLSearchParams({ q: query }))
    }
  }

  const activePath = location.pathname.startsWith('/records/')
    ? '/'
    : (navigation.find(
        (item) =>
          item.path !== '/' &&
          (location.pathname === item.path ||
            location.pathname.startsWith(item.path + '/')),
      )?.path ?? '/')
  const heading =
    location.pathname === '/search'
      ? '搜索资料'
      : navigation.find((item) => item.path === activePath)?.label
  const navigationLinks = (mobile = false) =>
    navigation.map((item) => {
      const active = item.path === activePath && location.pathname !== '/search'
      return (
        <Link
          key={item.path}
          to={item.path}
          aria-label={item.label}
          aria-current={active ? 'page' : undefined}
          className={
            'nav-item' +
            (active ? ' active' : '') +
            (item.path === '/capture' ? ' nav-capture' : '')
          }
          onClick={mobile ? () => mobileMenu.current?.close() : undefined}
        >
          <Icon name={item.icon} />
          <span>{item.label}</span>
          {item.path === '/' && overview && (
            <span className="nav-count">{overview.records}</span>
          )}
          {item.path === '/tasks' && !!overview?.pending && (
            <span className="nav-count">{overview.pending}</span>
          )}
        </Link>
      )
    })

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <Link to="/" className="brand" aria-label="everything首页">
          <span className="brand-mark" aria-hidden="true">
            <Icon name="archive" size={21} />
          </span>
          <span>everything</span>
        </Link>
        <nav aria-label="主导航">{navigationLinks()}</nav>
        <div className="sidebar-bottom">
          <Link to="/settings" className="service-card">
            <span
              className={'service-dot' + (capabilities?.llm ? ' ready' : '')}
            />
            <span>
              {capabilities?.llm ? '自动整理已配置' : '配置自动整理'}
              {capabilities?.llm && <small>{capabilities.llm_model}</small>}
            </span>
            <Icon name="arrow" size={15} />
          </Link>
        </div>
      </aside>

      <div className="main-shell">
        <header className="topbar">
          <button
            ref={menuButton}
            className="icon-button menu-trigger"
            aria-label="打开导航"
            aria-haspopup="dialog"
            onClick={() => mobileMenu.current?.showModal()}
          >
            <Icon name="menu" />
          </button>
          <span className="breadcrumb">{heading}</span>
          <form className="global-search" role="search" onSubmit={submitSearch}>
            <Icon name="search" />
            <input
              ref={searchInput}
              value={search}
              onChange={(event) => setSearch(event.currentTarget.value)}
              aria-label="搜索知识库"
              placeholder="搜索收藏与知识"
            />
            <kbd>Ctrl K</kbd>
          </form>
        </header>
        <main className="page">
          {connection && (
            <p className="notice" role="status">
              {connection === 'offline' ? '当前处于离线状态。' : '网络已恢复，可以重试。'}
            </p>
          )}
          {capture && (
            <div className="notice capture-receipt" role="status">
              <span>{capture.message}</span>
              {capture.state === 'saved' && (
                <Link className="text-link" to={'/records/' + capture.recordId}>查看记录</Link>
              )}
              {capture.state === 'unknown' && (
                <button type="button" className="button small" onClick={() => void checkCapture()}>核对保存结果</button>
              )}
              {['failed', 'unknown'].includes(capture.state) && location.pathname !== '/capture' && (
                <Link className="text-link" to="/capture">返回录入草稿</Link>
              )}
              {['saved', 'failed'].includes(capture.state) && (
                <button type="button" className="icon-button" aria-label="关闭保存提示" onClick={dismissCaptureReceipt}>
                  <Icon name="close" size={16} />
                </button>
              )}
            </div>
          )}
          {budget?.blocked && (
            <div className="error-panel budget-banner" role="alert">
              <strong>今日 Token 额度不足，新的 LLM 请求已暂停。</strong>
              <Link className="text-link" to="/settings#token-budget">
                处理今日额度
              </Link>
            </div>
          )}
          <Suspense
            fallback={
              <p className="route-loading" role="status">
                正在读取页面…
              </p>
            }
          >
            <Outlet />
          </Suspense>
        </main>
      </div>

      <dialog
        ref={mobileMenu}
        className="mobile-menu"
        aria-label="页面导航"
        onClose={() => menuButton.current?.focus()}
        onClick={(event) => {
          if (event.target === event.currentTarget) event.currentTarget.close()
        }}
      >
        <div className="section-title">
          <span className="brand">
            <Icon name="archive" />
            <span>everything</span>
          </span>
          <button
            className="icon-button"
            aria-label="关闭导航"
            onClick={() => mobileMenu.current?.close()}
          >
            <Icon name="close" />
          </button>
        </div>
        <nav aria-label="手机主导航">{navigationLinks(true)}</nav>
      </dialog>
      <ToastStack items={notifications} onDismiss={dismiss} />
    </div>
  )
}
