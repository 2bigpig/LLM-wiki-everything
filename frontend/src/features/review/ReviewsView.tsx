import { useEffect, useRef } from 'react'
import { Link } from 'react-router'
import {
  useLiveValue,
  afterPaint,
  routeHref,
  useAppNavigate,
} from '../../reactSupport'
import { api, date, post, type Reviews, type Source } from '../../api'
import { useAppState } from '../../state'
import Icon from '../../components/Icon'
export default function ReviewsView() {
  const { notify } = useAppState()

  const router = useAppNavigate()
  const root = useRef<HTMLDivElement>(null)
  const data = useLiveValue<Reviews | null>(null)
  const error = useLiveValue('')
  const loading = useLiveValue(true)
  const busy = useLiveValue('')
  const blocked = useLiveValue<{ resource_id: string; label: string }[]>([])
  const seen = new Set<string>()
  const observer = useRef<IntersectionObserver | undefined>(undefined)
  async function load() {
    loading.current = true
    try {
      data.current = await api<Reviews>('/reviews')
      error.current = ''
      await afterPaint()
      observer.current?.disconnect()
      root.current
        ?.querySelectorAll<HTMLElement>('[data-card-id]')
        .forEach((element) => observer.current?.observe(element))
    } catch (e) {
      error.current = (e as Error).message
    } finally {
      loading.current = false
    }
  }
  async function preference(values: {
    enabled?: boolean
    pause?: boolean
    resume?: boolean
  }) {
    try {
      await api('/reviews/preferences', {
        method: 'PATCH',
        body: JSON.stringify(values),
      })
      await load()
    } catch (e) {
      notify((e as Error).message, true)
    }
  }
  async function feedback(id: string, action: string) {
    if (busy.current) return
    busy.current = id
    try {
      await post('/reviews/' + id + '/feedback', { action })
      await load()
    } catch (e) {
      notify((e as Error).message, true)
    } finally {
      busy.current = ''
    }
  }
  async function markSeen(id: string) {
    if (seen.has(id)) return
    seen.add(id)
    try {
      await post('/reviews/' + id + '/feedback', { action: 'seen' })
    } catch {
      seen.delete(id)
    }
  }
  async function loadBlocked() {
    try {
      blocked.current = (
        await api<{ items: typeof blocked.current }>('/reviews/blocked')
      ).items
    } catch (e) {
      notify((e as Error).message, true)
    }
  }
  async function restore(id: string) {
    try {
      await post('/reviews/resources/' + id + '/restore')
      await loadBlocked()
    } catch (e) {
      notify((e as Error).message, true)
    }
  }
  async function openSource(id: string) {
    try {
      const source = await api<Source>('/sources/' + id)
      await router('/records/' + source.record_id + '#source-' + id)
    } catch (e) {
      notify((e as Error).message, true)
    }
  }
  useEffect(() => {
    void (() => {
      // 只将真正进入视口的卡片记为已展示，不能把尚未看到的条目消耗掉。
      observer.current = new IntersectionObserver(
        (entries) => {
          for (const entry of entries)
            if (entry.isIntersecting) {
              const id = (entry.target as HTMLElement).dataset.cardId
              if (id) void markSeen(id)
            }
        },
        { threshold: 0.25 },
      )
      void load()
    })()
    return () => {
      ;(() => observer.current?.disconnect())()
    }
  }, [])
  const viewLoading = loading.current
  const viewData = data.current
  const viewError = error.current
  const viewBusy = busy.current
  const viewBlocked = blocked.current
  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">站内回顾</span>
          <h1>发现与回顾</h1>
          <p>根据收藏记录与已有联系，回看以前的资料</p>
        </div>
        <button
          className="button"
          disabled={viewLoading}
          onClick={() => {
            void load()
          }}
        >
          刷新
        </button>
      </div>
      <section className="paper review-preferences">
        <div>
          <strong>每日站内回顾</strong>
          <p className="subtle">
            {viewData?.timezone || '加载中'} · {viewData?.daily_time || '—'}{' '}
            后由后台生成，每天最多 {viewData?.daily_limit || '—'}{' '}
            条。不会发送外部通知。
          </p>
          {viewData?.preferences.paused_until ? (
            <p className="notice">
              已暂停至 {date(viewData.preferences.paused_until)}。
            </p>
          ) : null}
          {viewData && !viewData.configured_enabled ? (
            <p className="notice">部署配置已关闭每日回顾。</p>
          ) : null}
        </div>
        <div className="button-row">
          {viewData ? (
            <label>
              <input
                type="checkbox"
                checked={viewData.preferences.enabled}
                onChange={(event) => {
                  preference({
                    enabled: (event.target as HTMLInputElement).checked,
                  })
                }}
              />
              启用回顾
            </label>
          ) : null}
          <button
            className="button small"
            onClick={() => {
              preference({ pause: true })
            }}
          >
            暂停 {viewData?.pause_days || '—'} 天
          </button>
          {viewData?.preferences.paused_until ? (
            <button
              className="button small"
              onClick={() => {
                preference({ resume: true })
              }}
            >
              恢复回顾
            </button>
          ) : null}
        </div>
      </section>
      {viewError ? (
        <p className="error-message" role="alert">
          {viewError}
        </p>
      ) : null}
      <section ref={root} className="review-grid" aria-busy={viewLoading}>
        {(viewData?.items ?? []).map((card) => (
          <article
            key={card.id}
            data-card-id={card.id}
            className="paper review-card"
          >
            <div className="section-title">
              <span className="topic">
                {card.kind === 'related'
                  ? '新旧知识相遇'
                  : card.kind === 'revisit'
                    ? '再次关注'
                    : '重新发现'}
              </span>
              <Icon name="clock" size={18} />
            </div>
            <Link to={'/records/' + card.record_id}>
              <h2>{card.title}</h2>
            </Link>
            <p>{card.reason}</p>
            <div className="button-row">
              <Link
                className="text-link"
                to={routeHref({
                  path: '/graph',
                  query: { focus: 'resource:' + card.resource_id },
                })}
              >
                查看收藏时间线
              </Link>
              {(card.evidence.sources || []).map((evidence) => (
                <button
                  key={evidence.source_id}
                  className="text-link"
                  onClick={() => {
                    openSource(evidence.source_id)
                  }}
                >
                  核对依据
                </button>
              ))}
            </div>
            <div className="review-actions">
              <button
                className="button small"
                disabled={!!viewBusy}
                onClick={() => {
                  feedback(card.id, 'helpful')
                }}
              >
                {card.feedback === 'helpful' ? '已标记有帮助' : '有帮助'}
              </button>
              <button
                className="button small"
                disabled={!!viewBusy}
                onClick={() => {
                  feedback(card.id, 'snooze')
                }}
              >
                暂不需要
              </button>
              <button
                className="text-link"
                disabled={!!viewBusy}
                onClick={() => {
                  feedback(card.id, 'inaccurate')
                }}
              >
                不准确
              </button>
              <button
                className="text-link"
                disabled={!!viewBusy}
                onClick={() => {
                  feedback(card.id, 'never')
                }}
              >
                不再推荐
              </button>
            </div>
          </article>
        ))}
      </section>
      {!viewLoading && !viewData?.items.length ? (
        <div className="empty-state paper">
          <Icon name="clock" size={34} />
          <h2>今天暂时没有新的回顾</h2>
          <p>
            达到回顾时间、后台运行且有符合条件的旧内容时，会显示在这里。
            <br />
            资料较新时，先继续收藏，不会为了凑数编造推荐。
          </p>
        </div>
      ) : null}
      <details
        className="paper blocked-resources"
        onToggle={(event) => {
          ;(event.target as HTMLDetailsElement).open && loadBlocked()
        }}
      >
        <summary>管理不再推荐的内容</summary>
        {!viewBlocked.length ? (
          <p className="subtle">没有被排除的内容。</p>
        ) : null}
        {(viewBlocked ?? []).map((item) => (
          <div key={item.resource_id}>
            <span>{item.label}</span>
            <button
              className="button small"
              onClick={() => {
                restore(item.resource_id)
              }}
            >
              恢复推荐
            </button>
          </div>
        ))}
      </details>
    </>
  )
}
