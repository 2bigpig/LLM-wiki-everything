import { useEffect, useRef, Fragment } from 'react'
import { useLiveValue, classes } from '../../reactSupport'
import { api, date, type Capabilities, type Usage } from '../../api'
import ModelSettings from './ModelSettings'
import QuickModelSetup from './QuickModelSetup'
import LLMSchedule from './LLMSchedule'
import TokenBudget from './TokenBudget'
import CaptureBrowser from './CaptureBrowser'
import type { Overview } from './types'
import './SettingsView.css'
export default function SettingsView() {
  const settingsRevision = useLiveValue(0)
  const advanced = useLiveValue(false)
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
      const results = await Promise.allSettled([
        api<Capabilities>('/capabilities'),
        api<Usage>('/usage'),
      ])
      if (request !== generation.current) return
      if (results[0].status === 'fulfilled')
        capabilities.current = results[0].value
      if (results[1].status === 'fulfilled') usage.current = results[1].value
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
  const viewAdvanced = advanced.current
  return (
    <>
      <div className="page-heading settings-heading">
        <div>
          <h1>设置与用量</h1>
          <p>接入模型，让收藏开始自动整理</p>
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
          <QuickModelSetup data={viewOverview} onChanged={changed} />
          <LLMSchedule />
          <TokenBudget />
          <CaptureBrowser />
          <div className="secondary-status">
            {viewCapabilities ? (
              <section className="compact-services">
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
                <p>
                  Embedding 与 OCR 为项目内置模型，无需配置；状态仅代表已配置
                </p>
              </section>
            ) : null}
          </div>
          <details
            className="advanced-settings"
            onToggle={(event) => {
              advanced.current = (event.target as HTMLDetailsElement).open
            }}
          >
            <summary>
              高级设置<span>LLM 连接、模型参数与调用记录</span>
            </summary>
            {viewAdvanced ? (
              <Fragment>
                <ModelSettings key={viewSettingsRevision} onChanged={changed} />
                <section className="paper settings-card recent-calls">
                  <h2>最近的模型调用</h2>
                  {viewUsage?.calls.length ? (
                    <div className="usage-list">
                      {(viewUsage.calls.slice(0, 20) ?? []).map((call) => (
                        <div key={call.id}>
                          <span>
                            <strong>{call.model}</strong>
                            <small>
                              {call.stage} · {date(call.created_at)}
                            </small>
                          </span>
                          <span>
                            {call.charged_tokens.toLocaleString()} Tokens
                            <small>
                              {call.status === 'succeeded'
                                ? '返回成功'
                                : '含预留或异常调用'}
                            </small>
                          </span>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="subtle">尚无模型调用</p>
                  )}
                  {viewCapabilities ? (
                    <p className="subtle">
                      {viewCapabilities.support_note} · 单次上传上限{' '}
                      {viewCapabilities.max_upload_mb} MB · 音视频时长上限{' '}
                      {viewCapabilities.max_media_minutes} 分钟
                    </p>
                  ) : null}
                </section>
              </Fragment>
            ) : null}
          </details>
        </Fragment>
      ) : null}
    </>
  )
}
