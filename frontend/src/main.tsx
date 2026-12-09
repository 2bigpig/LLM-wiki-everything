import { lazy, Suspense } from 'react'
import { createRoot } from 'react-dom/client'
import {
  createBrowserRouter,
  Navigate,
  Link,
  RouterProvider,
  useParams,
  useLocation,
} from 'react-router'
import App from './App'
import { AppStateProvider, CaptureDraftProvider } from './state'
import './style.css'
import './workspace.css'

const Library = lazy(() => import('./features/library/LibraryView'))
const Trash = lazy(() => import('./features/library/TrashActions'))
const Capture = lazy(() => import('./features/library/CaptureView'))
const RecordDetail = lazy(() => import('./features/library/RecordView'))
const Wiki = lazy(() => import('./features/wiki/WikiView'))
const WikiDetail = lazy(() => import('./features/wiki/WikiDetailView'))
const Tasks = lazy(() => import('./features/processing/TasksView'))
const Settings = lazy(() => import('./features/settings/SettingsView'))
const Search = lazy(() => import('./features/search/SearchView'))
const Graph = lazy(() => import('./features/graph/GraphView'))
const Reviews = lazy(() => import('./features/review/ReviewsView'))

function RecordRoute() {
  return <RecordDetail key={useParams().id} />
}
function WikiRoute() {
  return <WikiDetail key={useParams().id} />
}

// 错误边界随主布局加载，避免断网时错误提示也依赖失败的页面模块。
function RouteFailure() {
  const { pathname } = useLocation()
  return (
    <section className="error-panel" role="alert">
      <h1>页面暂时无法打开</h1>
      <p>{navigator.onLine === false ? '当前处于离线状态。网络恢复后可重试。' : '读取页面失败。请重试，或返回收藏。'}</p>
      <div className="row">
        <button type="button" className="button" onClick={() => { if (navigator.onLine !== false) window.location.reload() }}>重试加载</button>
        {pathname !== '/' && <Link className="button" to="/">返回收藏</Link>}
      </div>
    </section>
  )
}

const router = createBrowserRouter([
  {
    path: '/',
    errorElement: <RouteFailure />,
    element: (
      <Suspense
        fallback={
          <p className="route-loading" role="status">
            正在打开知识库…
          </p>
        }
      >
        <App />
      </Suspense>
    ),
    children: [
      { path: 'trash', element: <Trash />, errorElement: <RouteFailure /> },
      { index: true, element: <Library />, errorElement: <RouteFailure /> },
      { path: 'capture', element: <Capture />, errorElement: <RouteFailure /> },
      { path: 'records/:id', element: <RecordRoute />, errorElement: <RouteFailure /> },
      { path: 'wiki', element: <Wiki />, errorElement: <RouteFailure /> },
      { path: 'wiki/topics/:topicId', element: <Wiki />, errorElement: <RouteFailure /> },
      { path: 'wiki/:id', element: <WikiRoute />, errorElement: <RouteFailure /> },
      { path: 'tasks', element: <Tasks />, errorElement: <RouteFailure /> },
      { path: 'settings', element: <Settings />, errorElement: <RouteFailure /> },
      { path: 'search', element: <Search />, errorElement: <RouteFailure /> },
      { path: 'graph', element: <Graph />, errorElement: <RouteFailure /> },
      { path: 'reviews', element: <Reviews />, errorElement: <RouteFailure /> },
      { path: '*', element: <Navigate to="/" replace /> },
    ],
  },
])

createRoot(document.getElementById('app')!).render(
  <AppStateProvider>
    <CaptureDraftProvider>
      <RouterProvider router={router} />
    </CaptureDraftProvider>
  </AppStateProvider>,
)
