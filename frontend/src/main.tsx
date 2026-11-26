import { lazy, Suspense } from 'react'
import { createRoot } from 'react-dom/client'
import {
  createBrowserRouter,
  Navigate,
  RouterProvider,
  useParams,
} from 'react-router'
import App from './App'
import { AppStateProvider, CaptureDraftProvider } from './state'
import './style.css'
import './workspace.css'

const Library = lazy(() => import('./features/library/LibraryView'))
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

const router = createBrowserRouter([
  {
    path: '/',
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
      { index: true, element: <Library /> },
      { path: 'capture', element: <Capture /> },
      { path: 'records/:id', element: <RecordRoute /> },
      { path: 'wiki', element: <Wiki /> },
      { path: 'wiki/:id', element: <WikiRoute /> },
      { path: 'tasks', element: <Tasks /> },
      { path: 'settings', element: <Settings /> },
      { path: 'search', element: <Search /> },
      { path: 'graph', element: <Graph /> },
      { path: 'reviews', element: <Reviews /> },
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
