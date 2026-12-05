import { useEffect, useRef, Fragment } from 'react'
import { useLiveValue, classes } from '../../reactSupport'
import { api, date, stageLabels, type Capabilities, type Usage } from '../../api'
import ModelSettings from './ModelSettings'
import QuickModelSetup from './QuickModelSetup'
import LLMSchedule from './LLMSchedule'
import TokenBudget from './TokenBudget'
import CaptureBrowser from './CaptureBrowser'
import type { Overview } from './types'
import './SettingsView.css'
export default function SettingsView() {
  const settingsRevision = useLiveValue(0)
  const managing = useLiveValue(false)
  const overview = useLiveValue<Overview | null>(null)
  const capabilities = useLiveValue<Capabilities | null>(null)
  const usage = useLiveValue<Usage | null>(null)
  const error = useLiveValue('')
  const loading = useLiveValue(true)
  const generation = useRef(0)
  async function load() {
    const request = ++generation.current
    try {
      const result = await api<Overview>('/model-settings')
      if (request !== generation.current) return
      overview.current = result
      error.current = ''
      loading.current = false
      const resultCaps = await api<Capabilities>('/capabilities').catch(() => null)
      if (request === generation.current && resultCaps) capabilities.current = resultCaps
    } catch (e) {
      if (request === generation.current) error.current = (e as Error).message
    } finally {
      if (request === generation.current) loading.current = false
    }
  }
  function changed() {
    settingsRevision.current++
    void load()
  }
  useEffect(() => {
    void load()
    return () => {
      ;(() => {
        generation.current++
      })()
    }
  }, [])
  const viewError = error.current
  const viewLoading = loading.current
  const viewOverview = overview.current
  const viewCapabilities = capabilities.current
  const viewSettingsRevision = settingsRevision.current
  const viewUsage = usage.current
  const viewManaging = managing.current
  return (
    <>
      <div className="page-heading settings-heading">
        <div>
          <h1>设置与用量</h1>
        </div>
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
      ) : null}
      {viewLoading ? (
        <p className="subtle" role="status">
          正在读取配置…
        </p>
      ) : null}
      {viewOverview ? (
        <Fragment>
          <div className="settings-grid">
            <QuickModelSetup data={viewOverview} onChanged={changed}
              managing={viewManaging} onManage={() => { managing.current = !managing.current }} />
            <LLMSchedule />
          </div>
          {viewManaging && (
            <div id="model-management" className="settings-model-management">
              <ModelSettings key={viewSettingsRevision} onChanged={changed} />
            </div>
          )}
          <TokenBudget onUsage={value => { usage.current = value }} />
          <div className="settings-grid service-grid">
            <CaptureBrowser />
            {viewCapabilities ? (
              <section className="paper compact-services">
                <h2>当前整理能力</h2>
                <div>
                  {[
                    { name: 'LLM', enabled: viewCapabilities.llm },
                    { name: 'OCR · PaddleOCR', enabled: viewCapabilities.ocr },
                    { name: 'ASR', enabled: viewCapabilities.asr },
                    {
                      name: '语义检索 · BGE-M3',
                      enabled: viewCapabilities.embeddings,
                    },
                  ].map((item) => (
                    <span key={item.name}>
                      <i
                        className={classes('service-dot', {
                          ready: item.enabled,
                        })}
                      />
                      {item.name} · {item.enabled ? '已配置' : '未启用'}
                    </span>
                  ))}
                </div>
              </section>
            ) : null}
          </div>
          <details className="call-history">
            <summary>历史调用</summary>
            {viewUsage?.calls.length ? (
              <div className="paper usage-list recent-calls">
                {viewUsage.calls.slice(0, 20).map(call => {
                  const local = call.operation === 'embedding' && viewOverview.connections.some(
                    connection => connection.id === call.connection_id && connection.protocol === 'bge',
                  )
                  const stage = call.stage.split(':')[0]
                  const label = local ? '本地向量检索'
                    : call.operation === 'test' ? '模型测试'
                    : call.operation === 'embedding' ? '向量调用'
                    : stageLabels[stage] ?? call.stage
                  const state = ({
                    succeeded: '返回成功', reserved: '处理中', unknown: '结果待核对', truncated: '输出截断',
                  } as Record<string, string>)[call.status] ?? '调用异常'
                  return (
                    <div key={call.id}>
                      <span>
                        <strong>{call.model}</strong>
                        <small>{label} · {date(call.created_at)}</small>
                        <small title={call.id}>调用 {call.id.slice(0, 8)}
                          {call.run_id && ' · 任务 ' + call.run_id.slice(0, 8)}
                          {call.receipt?.provider_id && ' · 厂商 ' + call.receipt.provider_id}
                        </small>
                        {call.receipt?.reason && <small>{call.receipt.reason}</small>}
                      </span>
                      <span>
                        {local ? '不计 Token 额度' : (call.input_tokens == null || call.output_tokens == null ? '预留 ' : '实耗 ') +
                          call.charged_tokens.toLocaleString() + ' Tokens'}
                        <small>{state}
                          {call.duration_seconds != null && ' · ' + call.duration_seconds.toFixed(2) + ' 秒'}
                        </small>
                      </span>
                    </div>
                  )
                })}
              </div>
            ) : <p className="subtle">{viewUsage ? '尚无模型调用' : '正在读取历史调用…'}</p>}
          </details>
        </Fragment>
      ) : null}
    </>
  )
}
