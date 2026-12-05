import { useEffect, useRef } from 'react'
import { Link } from 'react-router'
import { useLiveValue, classes } from '../../reactSupport'
import { api, date, post, requiresReanalysis, stageLabels, type Run } from '../../api'
import { useAppState } from '../../state'
import Icon from '../../components/Icon'
import { StepPlayer } from '../../components/bencho/step-player/StepPlayer'
import StatusBadge from '../../components/StatusBadge'
export default function TasksView() {
  const { invalidate, notify } = useAppState()

  const runs = useLiveValue<Run[]>([])
  const error = useLiveValue('')
  const busy = useLiveValue('')
  const active = () =>
    runs.current.filter((r) =>
      ['queued', 'running', 'waiting_schedule', 'stopping'].includes(r.status),
    ).length
  async function load() {
    try {
      runs.current = (await api<{ items: Run[] }>('/runs')).items
      error.current = ''
    } catch (e) {
      error.current = (e as Error).message
    }
  }
  async function action(run: Run, cancel: boolean) {
    if (busy.current) return
    if (
      cancel &&
      !window.confirm('停止后续整理步骤？当前正在执行的步骤可能仍需完成。')
    )
      return
    busy.current = run.id
    try {
      const result = await post<Run>(
        cancel
          ? '/runs/' + run.id + '/cancel'
          : '/runs/' + run.id + '/retry',
        cancel ? undefined : { updated_at: run.updated_at },
      )
      invalidate()
      await load()
      notify(cancel ? '已请求停止后续步骤。' :
        ['queued', 'running', 'waiting_schedule'].includes(result.status) ? '已提交重试。' :
          '已刷新任务状态。')
    } catch (e) {
      notify((e as Error).message, true)
    } finally {
      busy.current = ''
    }
  }
  const timer = useRef<ReturnType<typeof setInterval>>(undefined)
  useEffect(() => {
    void (() => {
      void load()
      timer.current = setInterval(() => {
        if (!document.hidden) void load()
      }, 4000)
    })()
    return () => {
      ;(() => clearInterval(timer.current))()
    }
  }, [])
  const viewActive = active()
  const viewRuns = runs.current
  const viewError = error.current
  const viewBusy = busy.current
  return (
    <>
      <div className="page-heading">
        <div>
          <span className="eyebrow">后台任务</span>
          <h1>整理进度</h1>
          <p>查看读取、分析与 Wiki 更新的执行状态</p>
        </div>
        <span className="heading-counter">
          {viewActive}
          <small>个任务正在排队或处理</small>
        </span>
      </div>
      {viewError ? (
        <div className="error-panel">
          <p>{viewError}</p>
          <button
            className="button"
            onClick={() => {
              void load()
            }}
          >
            重新连接
          </button>
        </div>
      ) : !viewRuns.length ? (
        <div className="empty-state paper">
          <Icon name="tasks" size={38} />
          <h2>一切准备就绪</h2>
          <p>保存第一条内容后，整理进度会出现在这里。</p>
        </div>
      ) : (
        <div className="paper task-table-wrapper">
          <table className="task-table" role="table" aria-label="整理任务">
            <thead role="rowgroup">
              <tr role="row">
                <th scope="col" role="columnheader">整理内容</th>
                <th scope="col" role="columnheader">当前步骤</th>
                <th scope="col" role="columnheader">状态</th>
                <th scope="col" role="columnheader">操作</th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {(viewRuns ?? []).map((run) => (
                <tr key={run.id} role="row">
                  <td role="cell" className="task-content">
                    <Link
                      to={'/records/' + run.record_id}
                      className="task-title"
                    >
                      {run.record_title}
                    </Link>
                    <small className="task-desktop-meta">
                      {date(run.created_at)} · 原件 v{run.original_version ?? run.version} · 整理 v{run.version} · 执行{' '}
                      {run.attempts} 次
                    </small>
                    <small className="task-desktop-meta" title={run.id}>最后进展 {date(run.updated_at)} · {run.id.slice(0, 8)}</small>
                    {run.scheduled_for && ['waiting_schedule', 'budget_exceeded'].includes(run.status) ? (
                      <p className="subtle">
                        预计 {date(run.scheduled_for)} 继续
                      </p>
                    ) : null}
                    {run.error && !['cancelled', 'stopping'].includes(run.status) ? (
                      <p
                        className={classes(
                          '',
                          run.status === 'waiting_schedule'
                            ? 'subtle'
                            : 'task-error',
                        )}
                      >
                        {run.error}
                      </p>
                    ) : null}
                  </td>
                  <td role="cell" className="task-steps">
                    <div className="task-desktop-steps">
                      {stageLabels[run.stage] || run.stage}
                      <StepPlayer stage={run.stage} status={run.status} compact />
                    </div>
                    <details className="task-mobile-steps">
                      <summary>查看整理步骤和版本</summary>
                      {stageLabels[run.stage] || run.stage}
                      <StepPlayer stage={run.stage} status={run.status} compact />
                      <small className="task-mobile-meta">
                        {date(run.created_at)} · 原件 v{run.original_version ?? run.version} · 整理 v{run.version} · 执行 {run.attempts} 次
                      </small>
                      <small className="task-mobile-meta">最后进展 {date(run.updated_at)} · {run.id.slice(0, 8)}</small>
                    </details>
                  </td>
                  <td role="cell" className="task-status">
                    <StatusBadge status={run.status} />
                  </td>
                  <td role="cell" className="task-actions">
                    {run.archived ? (
                      <Link className="button small" to={'/records/' + run.record_id}>查看归档</Link>
                    ) : run.superseded ? (
                      <Link className="button small" to={'/records/' + run.record_id}>
                        {run.current_version === run.version ? '查看当前任务' : `查看当前整理 v${run.current_version}`}
                      </Link>
                    ) : ['queued', 'running', 'waiting_schedule'].includes(
                      run.status,
                    ) ? (
                      <button
                        className="button small"
                        disabled={!!viewBusy}
                        onClick={() => {
                          action(run, true)
                        }}
                      >
                        停止
                      </button>
                    ) : requiresReanalysis(run) ? (
                      <Link className="button small" to={'/records/' + run.record_id}>查看并重新分析</Link>
                    ) : [
                        'failed',
                        'waiting_configuration',
                        'budget_exceeded',
                        'cancelled',
                      ].includes(run.status) ? (
                      <button
                        className="button small"
                        disabled={!!viewBusy}
                        onClick={() => {
                          action(run, false)
                        }}
                      >
                        重试
                      </button>
                    ) : run.status === 'stopping' ? (
                      <span className="subtle">当前步骤结束后停止</span>
                    ) : (
                      <span className="subtle">已保留结果</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  )
}
