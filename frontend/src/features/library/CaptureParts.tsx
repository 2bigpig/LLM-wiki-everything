import type { CapturePart } from '../../api'
import './CaptureParts.css'
export default function CaptureParts(
  props: { parts: CapturePart[]; disabled: boolean; archived: boolean } & {
    onRetry: (id: string) => void
  },
) {
  const status: Record<string, string> = {
    queued: '等待读取',
    succeeded: '已读取',
    failed: '读取失败',
    waiting_browser: '等待浏览器处理',
    unavailable: '未取得有效内容',
    skipped: '已跳过',
  }
  function label(part: CapturePart) {
    if (
      part.status === 'succeeded' &&
      ['audio', 'remote_audio'].includes(part.kind)
    )
      return '转写完成'
    if (
      part.status === 'succeeded' &&
      ['image', 'remote_image', 'pdf_ocr'].includes(part.kind)
    )
      return '识别完成'
    return status[part.status] || part.status
  }

  return (
    <>
      <ul className="content-parts" aria-label="各部分读取状态">
        {(props.parts ?? []).map((part) => (
          <li key={part.id}>
            <div>
              <strong>{part.label}</strong>
              <small>{label(part)}</small>
              {part.error ? <p className="warning-text">{part.error}</p> : null}
              {(part.details ?? []).map((detail) => (
                <p key={detail} className="subtle">
                  {detail}
                </p>
              ))}
            </div>
            {!props.archived &&
            ['failed', 'waiting_browser', 'unavailable'].includes(
              part.status,
            ) ? (
              <button
                className="button small"
                disabled={props.disabled}
                aria-label={'重试' + part.label}
                onClick={() => {
                  props.onRetry(part.id)
                }}
              >
                重试此部分
              </button>
            ) : null}
          </li>
        ))}
      </ul>
    </>
  )
}
