import { useEffect, useRef } from 'react'
import { Link } from 'react-router'
import { useLiveValue, classes } from '../../reactSupport'
import { api, date, post, stageLabels, type Run } from '../../api'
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
      ['queued', 'running', 'waiting_schedule'].includes(r.status),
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
    if (
      cancel &&
      !window.confirm('停止后续整理步骤？当前正在执行的步骤可能仍需完成。')
    )
      return
    busy.current = run.id
    try {
      await post(
        cancel
          ? '/runs/' + run.id + '/cancel'
          : '/records/' + run.record_id + '/retry',
      )
      invalidate()
      await load()
      notify(cancel ? '已请求停止后续步骤。' : '已提交重试。')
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
          <table className="task-table">
            <thead>
              <tr>
                <th>整理内容</th>
                <th>当前步骤</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {(viewRuns ?? []).map((run) => (
                <tr key={run.id}>
                  <td>
                    <Link
                      to={'/records/' + run.record_id}
                      className="task-title"
                    >
                      {run.record_title}
                    </Link>
                    <small>
                      {date(run.created_at)} · 原件 v{run.version} · 执行{' '}
                      {run.attempts} 次
                    </small>
                    {run.scheduled_for && run.status === 'waiting_schedule' ? (
                      <p className="subtle">
                        预计 {date(run.scheduled_for)} 继续
                      </p>
                    ) : null}
                    {run.error ? (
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
                  <td>
                    {stageLabels[run.stage] || run.stage}
                    <StepPlayer stage={run.stage} status={run.status} compact />
                  </td>
                  <td>
                    <StatusBadge status={run.status} />
                  </td>
                  <td>
                    {['queued', 'running', 'waiting_schedule'].includes(
                      run.status,
                    ) ? (
                      <button
                        className="button small"
                        disabled={viewBusy === run.id}
                        onClick={() => {
                          action(run, true)
                        }}
                      >
                        停止
                      </button>
                    ) : [
                        'failed',
                        'waiting_configuration',
                        'budget_exceeded',
                        'cancelled',
                      ].includes(run.status) ? (
                      <button
                        className="button small"
                        disabled={viewBusy === run.id}
                        onClick={() => {
                          action(run, false)
                        }}
                      >
                        重试
                      </button>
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
