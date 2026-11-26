import { stageLabels } from '../../../api'
import './StepPlayer.css'

const steps = ['extract', 'analyze', 'relate', 'wiki'] as const

// Bencho 中当前步骤由圆点展宽为条形。进度使用后端的阶段和状态。
export function StepPlayer({
  stage,
  status,
  compact = false,
}: {
  stage?: string
  status?: string
  compact?: boolean
}) {
  const current = steps.findIndex((value) => value === stage)
  const completed = status === 'completed'
  return (
    <ol
      className="spl-track"
      data-compact={compact || undefined}
      aria-label="整理阶段"
    >
      {steps.map((step, index) => {
        const active = !completed && index === current
        const done = completed || index < current
        return (
          <li
            className="spl-step"
            key={step}
            aria-current={active ? 'step' : undefined}
            data-state={active ? 'current' : done ? 'done' : 'queued'}
            title={compact ? stageLabels[step] : undefined}
          >
            <i className="spl-dot" aria-hidden="true">
              <i className="spl-ink" />
            </i>
            <span>{stageLabels[step]}</span>
          </li>
        )
      })}
    </ol>
  )
}
