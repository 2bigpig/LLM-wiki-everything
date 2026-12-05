import { useEffect, useRef, Fragment } from 'react'
import { useLiveValue } from '../../reactSupport'
import { api, post } from '../../api'
import { useAppState } from '../../state'
import SecretInput from '../../components/SecretInput'
import type { Connection, LimitField, ModelCapabilities, OutputParameter, Overview, Profile, TokenLimits } from './types'
import './ModelSettings.css'

type ModelForm = Pick<Profile, 'connection_id' | 'name' | 'model' | 'kind' | 'enabled' | 'timeout_seconds' |
  'max_output_tokens' | 'temperature' | 'thinking' | 'api_version'> & {
  limit_overrides: TokenLimits
  output_parameter: OutputParameter | null
}

export default function ModelSettings(props: {} & { onChanged: () => void }) {
  const { invalidate, notify } = useAppState()

  const data = useLiveValue<Overview | null>(null)
  const error = useLiveValue('')
  const busy = useLiveValue(false)
  const connectionDialog = useRef<HTMLDialogElement>(null)
  const modelDialog = useRef<HTMLDialogElement>(null)
  const connectionId = useLiveValue('')
  const modelId = useLiveValue('')
  const replaceKey = useLiveValue(false)
  const key = useLiveValue('')
  const connection = useLiveValue({
    name: '',
    provider: 'custom',
    protocol: 'openai',
    base_url: '',
    enabled: true,
  })
  const model = useLiveValue<ModelForm>({
    connection_id: '',
    name: '',
    model: '',
    kind: 'llm',
    enabled: true,
    timeout_seconds: 180,
    max_output_tokens: 2400,
    temperature: null,
    thinking: 'default',
    api_version: '2024-10-21',
    limit_overrides: {},
    output_parameter: null,
  })
  const capabilities = useLiveValue<ModelCapabilities | null>(null)
  const capabilityBusy = useLiveValue(false)
  const capabilityMessage = useLiveValue('')
  const capabilityRequest = useRef<AbortController | null>(null)
  const [limitConnection, limitModel] = [model.current.connection_id, model.current.model.trim()]
  async function loadCapabilities(refresh = false) {
    capabilityRequest.current?.abort()
    const controller = new AbortController()
    capabilityRequest.current = controller
    if (!limitConnection || !limitModel || !modelDialog.current?.open) return
    capabilityBusy.current = true
    capabilityMessage.current = ''
    try {
      const result = await api<ModelCapabilities>('/model-settings/connections/' + limitConnection + '/capabilities', {
        method: 'POST', body: JSON.stringify({ model: limitModel, refresh }), signal: controller.signal,
      })
      if (!controller.signal.aborted) {
        capabilities.current = result
        if (refresh) capabilityMessage.current = Object.values(result.origins).includes('provider')
          ? '已读取可用的厂商规格。' : '已检查厂商，当前使用目录或手动规格。'
      }
    } catch {
      if (!controller.signal.aborted && refresh) capabilityMessage.current = '规格暂时无法读取，可继续手动配置。'
    } finally {
      if (!controller.signal.aborted) capabilityBusy.current = false
    }
  }
  useEffect(() => {
    capabilityRequest.current?.abort()
    capabilityBusy.current = false
    capabilityMessage.current = ''
    capabilities.current = null
    const timer = window.setTimeout(() => { void loadCapabilities() }, 350)
    return () => {
      window.clearTimeout(timer)
      capabilityRequest.current?.abort()
    }
  }, [limitConnection, limitModel])
  const protocols = ['openai', 'azure', 'anthropic', 'google', 'deepseek']
  const llmConnections = () =>
    data.current?.connections.filter(
      (c) => !c.read_only && c.protocol !== 'bge',
    ) || []
  async function load(quiet = false) {
    try {
      data.current = await api<Overview>('/model-settings')
      error.current = ''
    } catch (e) {
      if (!quiet) error.current = (e as Error).message
    }
  }
  async function perform(action: () => Promise<unknown>, message: string) {
    if (busy.current) return
    busy.current = true
    try {
      await action()
      notify(message)
      await load()
      props.onChanged()
      invalidate()
      return true
    } catch (e) {
      notify((e as Error).message, true)
      return false
    } finally {
      busy.current = false
    }
  }
  function preset() {
    const selected = data.current?.presets.find(
      (p) => p.id === connection.current.provider,
    )
    if (selected) {
      connection.current.protocol = selected.protocol
      connection.current.base_url = selected.base_url
      if (!connectionId.current) connection.current.name = selected.name
    }
  }
  function openConnection(row?: Connection, copy = false) {
    connectionId.current = copy ? '' : row?.id || ''
    key.current = ''
    replaceKey.current = false
    connection.current = row
      ? {
          name: row.name + (copy ? ' 副本' : ''),
          provider: row.provider,
          protocol: row.protocol,
          base_url: row.base_url,
          enabled: row.enabled,
        }
      : {
          name: '',
          provider: 'custom',
          protocol: 'openai',
          base_url: '',
          enabled: true,
        }
    if (!row) preset()
    connectionDialog.current?.showModal()
  }
  async function saveConnection() {
    const payload = {
      ...connection.current,
      api_key: !connectionId.current || replaceKey.current ? key.current : null,
    }
    const saved = await perform(
      () =>
        connectionId.current
          ? api('/model-settings/connections/' + connectionId.current, {
              method: 'PATCH',
              body: JSON.stringify(payload),
            })
          : post('/model-settings/connections', payload),
      '连接配置已保存。',
    )
    if (saved) {
      key.current = ''
      connectionDialog.current?.close()
    }
  }
  function openModel(row?: Profile) {
    modelId.current = row?.id || ''
    model.current = {
      connection_id: row?.connection_id || llmConnections()[0]?.id || '',
      name: row?.name || '',
      model: row?.model || '',
      kind: row?.kind || 'llm',
      enabled: row?.enabled ?? true,
      timeout_seconds:
        row?.timeout_seconds ?? data.current?.defaults.timeout_seconds ?? 180,
      max_output_tokens:
        row?.max_output_tokens ??
        data.current?.defaults.max_output_tokens ??
        2400,
      temperature: row?.temperature ?? null,
      thinking: row?.thinking || 'default',
      api_version: row?.api_version || '2024-10-21',
      limit_overrides: row?.limit_overrides ?? {},
      output_parameter: row?.output_parameter ?? null,
    }
    modelDialog.current?.showModal()
  }
  const limitFields: { id: LimitField; name: string }[] = [
    { id: 'input', name: '最大输入' }, { id: 'output', name: '模型最大输出' }, { id: 'context', name: '上下文窗口' },
  ]
  const originLabels = { provider: '厂商', catalog: '开源目录', manual: '部署配置' }
  async function saveModel() {
    const saved = await perform(
      () =>
        modelId.current
          ? api('/model-settings/models/' + modelId.current, {
              method: 'PATCH',
              body: JSON.stringify(model.current),
            })
          : post('/model-settings/models', model.current),
      '模型修订已保存，新任务将使用新参数。',
    )
    if (saved) modelDialog.current?.close()
  }
  const discovered = useLiveValue<string[]>([])
  const discoverConnection = useLiveValue('')
  async function discover(row: Connection) {
    await perform(async () => {
      const result = await post<{ models: string[] }>(
        '/model-settings/connections/' + row.id + '/discover',
      )
      discovered.current = result.models
      discoverConnection.current = row.id
    }, '模型列表已读取，也可手动填写其他模型 ID。')
  }
  async function test(row: Profile, kind: string) {
    await perform(async () => {
      const result = await post<{
        succeeded: boolean
        detail: string
        duration_seconds: number
      }>('/model-settings/models/' + row.id + '/test', { kind })
      if (!result.succeeded) throw new Error(result.detail)
      notify(result.detail + ' · ' + result.duration_seconds.toFixed(1) + ' 秒')
    }, '测试结果已记录。')
  }
  async function toggle(row: Connection) {
    await perform(
      () =>
        api('/model-settings/connections/' + row.id, {
          method: 'PATCH',
          body: JSON.stringify({
            name: row.name,
            provider: row.provider,
            protocol: row.protocol,
            base_url: row.base_url,
            enabled: !row.enabled,
          }),
        }),
      row.enabled ? '连接已停用，后续调用将停止。' : '连接已启用。',
    )
  }
  async function useDefault(profile: Profile) {
    await perform(
      () =>
        api('/model-settings/bindings', {
          method: 'PUT',
          body: JSON.stringify({ bindings: { default: profile.id } }),
        }),
      '默认模型已更新，全部整理阶段统一使用此模型。',
    )
  }
  useEffect(() => {
    void (() => {
      void load()
    })()
    return () => {
      ;(() => {
        key.current = ''
        connectionDialog.current?.close()
        modelDialog.current?.close()
      })()
    }
  }, [])
  const viewBusy = busy.current
  const viewError = error.current
  const viewData = data.current
  const viewLlmConnections = llmConnections()
  const viewDiscovered = discovered.current
  const viewDiscoverConnection = discoverConnection.current
  const viewModel = model.current
  const viewConnectionId = connectionId.current
  const viewConnection = connection.current
  const viewReplaceKey = replaceKey.current
  const viewKey = key.current
  const viewModelId = modelId.current
  return (
    <>
      <section className="paper model-manager">
        <div className="section-title">
          <div>
            <h2>模型连接</h2>
            <p className="subtle">
              只管理 LLM 连接，Embedding 与 OCR 使用项目内置技术栈。
            </p>
          </div>
          <button
            className="button"
            disabled={viewBusy}
            onClick={() => {
              load()
            }}
          >
            刷新
          </button>
        </div>
        {viewError ? (
          <div className="error-panel">
            <p>{viewError}</p>
            <p>
              本机准备命令：
              <code>
                {
                  'powershell -ExecutionPolicy Bypass -File .\\scripts\\prepare-model-settings.ps1'
                }
              </code>
            </p>
          </div>
        ) : null}
        {viewData ? (
          <Fragment>
            {!viewData.credential_ready ? (
              <p className="error-panel">
                请先运行本机准备命令生成模型主密钥，再保存厂商密钥。
              </p>
            ) : null}
            <div className="button-row">
              <button
                className="button primary"
                disabled={viewBusy}
                onClick={() => {
                  openConnection()
                }}
              >
                添加连接
              </button>
              <button
                className="button"
                disabled={viewBusy || !viewLlmConnections.length}
                onClick={() => {
                  openModel()
                }}
              >
                添加模型
              </button>
            </div>
            <div className="model-rows">
              {(viewLlmConnections ?? []).map((row) => (
                <article key={row.id} className="model-row">
                  <div className="model-row-title">
                    <strong>{row.name}</strong>
                    <span className="topic">
                      {row.enabled ? '已启用' : '已停用'}
                    </span>
                  </div>
                  <p className="subtle">
                    {row.protocol} ·{' '}
                    {row.key_configured
                      ? '密钥已配置'
                      : '未设置密钥 / 本地免密'}
                  </p>
                  <p className="model-address">{row.base_url}</p>
                  <div className="button-row">
                    <button
                      className="button ghost"
                      disabled={viewBusy}
                      onClick={() => {
                        openConnection(row)
                      }}
                    >
                      编辑
                    </button>
                    <button
                      className="button ghost"
                      disabled={viewBusy}
                      onClick={() => {
                        openConnection(row, true)
                      }}
                    >
                      复制配置
                    </button>
                    <button
                      className="button ghost"
                      disabled={viewBusy || !row.enabled}
                      onClick={() => {
                        discover(row)
                      }}
                    >
                      读取模型列表
                    </button>
                    <button
                      className="button ghost"
                      disabled={viewBusy}
                      onClick={() => {
                        toggle(row)
                      }}
                    >
                      {row.enabled ? '停用' : '启用'}
                    </button>
                  </div>
                  {row.id === viewDiscoverConnection ? (
                    <p className="subtle model-address">
                      发现的模型：
                      {viewDiscovered.join('、') ||
                        '服务未返回列表，请手动添加。'}
                    </p>
                  ) : null}
                  {(
                    viewData.models.filter((m) => m.connection_id === row.id) ??
                    []
                  ).map((profile) => (
                    <div key={profile.id} className="model-profile">
                      <div>
                        <strong>{profile.name}</strong>
                        <p className="subtle">
                          LLM · {profile.model} ·{' '}
                          {profile.enabled ? '已启用' : '已停用'}
                        </p>
                        {profile.probes.length ? (
                          <p className="subtle">
                            最近测试：
                            {profile.probes[0]?.succeeded
                              ? '通过'
                              : '未通过'} · {profile.probes[0]?.detail}
                          </p>
                        ) : (
                          <p className="subtle">
                            尚未验证 · 配置成功不代表模型能力已通过测试
                          </p>
                        )}
                      </div>
                      <div className="button-row">
                        <button
                          className="button"
                          disabled={
                            viewBusy ||
                            !row.enabled ||
                            !profile.enabled ||
                            viewData.bindings.default === profile.id
                          }
                          onClick={() => {
                            useDefault(profile)
                          }}
                        >
                          {viewData.bindings.default === profile.id
                            ? '当前默认模型'
                            : '设为默认模型'}
                        </button>
                        <button
                          className="button"
                          disabled={viewBusy}
                          onClick={() => {
                            openModel(profile)
                          }}
                        >
                          编辑模型
                        </button>
                        <button
                          className="button"
                          disabled={
                            viewBusy || !row.enabled || !profile.enabled
                          }
                          onClick={() => {
                            test(profile, 'connection')
                          }}
                        >
                          测试调用
                        </button>
                        <button
                          className="button"
                          disabled={
                            viewBusy || !row.enabled || !profile.enabled
                          }
                          onClick={() => {
                            test(profile, 'json')
                          }}
                        >
                          测试 JSON
                        </button>
                      </div>
                    </div>
                  ))}
                </article>
              ))}
            </div>
            <p className="subtle">
              测试会发送少量测试文本，可能产生厂商调用费用，计入今日额度。复制配置需要重新填写密钥。
            </p>
            {viewBusy ? (
              <p className="subtle" role="status">
                正在处理，请等待结果…
              </p>
            ) : null}
          </Fragment>
        ) : null}
      </section>
      <dialog
        ref={connectionDialog}
        className="model-dialog"
        onClose={() => {
          key.current = ''
        }}
      >
        <form
          onSubmit={(event) => {
            event.preventDefault()
            saveConnection()
          }}
        >
          <div className="section-title">
            <h2>{viewConnectionId ? '编辑连接' : '添加连接'}</h2>
            <button
              type="button"
              className="button"
              onClick={() => {
                connectionDialog.current?.close()
              }}
            >
              关闭
            </button>
          </div>
          <div className="model-form-grid">
            <label className="field">
              厂商预设
              <select
                value={viewConnection.provider}
                onChange={(event) => {
                  if (connection.current)
                    connection.current = {
                      ...connection.current,
                      provider: event.currentTarget
                        .value as typeof connection.current.provider,
                    }
                  preset()
                }}
              >
                {(viewData?.presets ?? []).map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              连接名称
              <input
                value={viewConnection.name}
                required
                maxLength={100}
                onChange={(event) => {
                  if (connection.current)
                    connection.current = {
                      ...connection.current,
                      name: event.currentTarget
                        .value as typeof connection.current.name,
                    }
                }}
              />
            </label>
            <label className="field">
              协议
              <select
                value={viewConnection.protocol}
                onChange={(event) => {
                  if (connection.current)
                    connection.current = {
                      ...connection.current,
                      protocol: event.currentTarget
                        .value as typeof connection.current.protocol,
                    }
                }}
              >
                {(protocols ?? []).map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              服务地址
              <input
                value={viewConnection.base_url}
                type="url"
                required
                maxLength={500}
                onChange={(event) => {
                  if (connection.current)
                    connection.current = {
                      ...connection.current,
                      base_url: event.currentTarget
                        .value as typeof connection.current.base_url,
                    }
                }}
              />
            </label>
          </div>
          {viewConnectionId ? (
            <label className="model-check">
              <input
                checked={viewReplaceKey}
                type="checkbox"
                onChange={(event) => {
                  replaceKey.current = event.currentTarget.checked
                }}
              />
              替换密钥；更换地址或协议必须勾选，本地免密可留空
            </label>
          ) : null}
          {!viewConnectionId || viewReplaceKey ? (
            <label className="field">
              API Key
              <SecretInput
                value={viewKey}
                aria-label="API Key"
                autoComplete="new-password"
                placeholder="本地免密服务可留空"
                onValueChange={(value) => {
                  key.current = value
                }}
              />
            </label>
          ) : null}
          <label className="model-check">
            <input
              checked={viewConnection.enabled}
              type="checkbox"
              onChange={(event) => {
                if (connection.current)
                  connection.current = {
                    ...connection.current,
                    enabled: event.currentTarget.checked,
                  }
              }}
            />
            启用此连接
          </label>
          <button className="button primary" disabled={viewBusy}>
            保存连接
          </button>
        </form>
      </dialog>
      <dialog ref={modelDialog} className="model-dialog" aria-label="模型配置">
        <form
          onSubmit={(event) => {
            event.preventDefault()
            saveModel()
          }}
        >
          <div className="section-title">
            <h2>{viewModelId ? '编辑模型' : '添加模型'}</h2>
            <button
              type="button"
              className="button"
              onClick={() => {
                modelDialog.current?.close()
              }}
            >
              关闭
            </button>
          </div>
          <div className="model-form-grid">
            <label className="field">
              连接
              <select
                value={viewModel.connection_id}
                aria-label="模型连接"
                required
                onChange={(event) => {
                  if (model.current)
                    model.current = {
                      ...model.current,
                      connection_id: event.currentTarget.value,
                      limit_overrides: {},
                      output_parameter: null,
                    }
                }}
              >
                {(viewLlmConnections ?? []).map((row) => (
                  <option key={row.id} value={row.id}>
                    {row.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              名称
              <input
                value={viewModel.name}
                required
                maxLength={100}
                onChange={(event) => {
                  if (model.current)
                    model.current = {
                      ...model.current,
                      name: event.currentTarget
                        .value as typeof model.current.name,
                    }
                }}
              />
            </label>
            <label className="field">
              模型 ID
              <input
                value={viewModel.model}
                required
                maxLength={200}
                placeholder="厂商控制台中的模型或部署 ID"
                onChange={(event) => {
                  if (model.current)
                    model.current = {
                      ...model.current,
                      model: event.currentTarget.value,
                      limit_overrides: {},
                      output_parameter: null,
                    }
                }}
              />
            </label>
            <label className="field">
              超时（秒）
              <input
                value={viewModel.timeout_seconds ?? ''}
                type="number"
                min="1"
                max="7200"
                required
                onChange={(event) => {
                  if (model.current)
                    model.current = {
                      ...model.current,
                      timeout_seconds: Number(event.currentTarget.value),
                    }
                }}
              />
            </label>
            <label className="field">
              最大输出 Tokens
              <input
                value={viewModel.max_output_tokens ?? ''}
                type="number"
                min="16"
                max={Math.min(data.current?.defaults.max_output_tokens_limit ?? 1_000_000,
                  viewModel.limit_overrides.output ?? capabilities.current?.limits.output ?? 1_000_000)}
                required
                onChange={(event) => {
                  if (model.current)
                    model.current = {
                      ...model.current,
                      max_output_tokens: Number(event.currentTarget.value),
                    }
                }}
              />
            </label>
          </div>
          <section className="model-token-limits" aria-label="模型能力">
            <div className="section-title">
              <strong>模型能力</strong>
              <button className="button small" type="button" disabled={!limitModel || !limitConnection || capabilityBusy.current}
                onClick={() => { void loadCapabilities(true) }}>刷新能力</button>
            </div>
            <dl>
              {limitFields.map(({ id, name }) => {
                const savedModel = data.current?.models.find(row => row.id === modelId.current &&
                  row.model === limitModel && row.connection_id === limitConnection)
                const selected = capabilities.current ?? savedModel?.capabilities
                const value = viewModel.limit_overrides[id] ?? selected?.limits[id]
                const origin = viewModel.limit_overrides[id] ? 'manual' : selected?.origins[id]
                return <div key={id}><dt>{name}</dt>
                  <dd>{value?.toLocaleString() ?? '未确认'} {origin && <small>{originLabels[origin]}</small>}</dd></div>
              })}
            </dl>
            {capabilityMessage.current && <p role="status">{capabilityMessage.current}</p>}
            {capabilities.current?.limits.output && <button type="button" className="text-link"
              onClick={() => {
                const limit = viewModel.limit_overrides.output ?? capabilities.current?.limits.output
                if (limit) model.current = { ...model.current, max_output_tokens: Math.min(limit, 1_000_000) }
              }}>使用模型输出上限</button>}
          </section>
          <details>
            <summary>更多参数</summary>
            <fieldset className="model-form-grid">
              <legend>实际部署覆盖</legend>
              {limitFields.map(({ id, name }) => <label className="field" key={id}>{name}
                <input type="number" min={id === 'output' ? 16 : id === 'context' ? 32 : 1}
                  placeholder="自动读取"
                  value={viewModel.limit_overrides[id] ?? ''}
                  onChange={(event) => {
                    const next = { ...model.current.limit_overrides }
                    if (event.currentTarget.value) next[id] = Number(event.currentTarget.value)
                    else delete next[id]
                    model.current = { ...model.current, limit_overrides: next }
                  }} />
              </label>)}
              <label className="field">兼容接口输出参数
                <select value={viewModel.output_parameter ?? ''} onChange={(event) => {
                  const value = event.currentTarget.value
                  model.current = { ...model.current,
                    output_parameter: value === 'max_tokens' || value === 'max_completion_tokens' ? value : null }
                }}>
                  <option value="">自动</option><option value="max_tokens">max_tokens</option>
                  <option value="max_completion_tokens">max_completion_tokens</option>
                </select>
              </label>
            </fieldset>
            <div className="model-form-grid">
              <label className="field">
                Temperature（空值使用厂商默认）
                <input
                  value={viewModel.temperature ?? ''}
                  type="number"
                  min="0"
                  max="2"
                  step="0.1"
                  onChange={(event) => {
                    if (model.current)
                      model.current = {
                        ...model.current,
                        temperature:
                          event.currentTarget.value === ''
                            ? null
                            : Number(event.currentTarget.value),
                      }
                  }}
                />
              </label>
              <label className="field">
                兼容协议思考模式
                <select
                  value={viewModel.thinking}
                  onChange={(event) => {
                    if (model.current)
                      model.current = {
                        ...model.current,
                        thinking: event.currentTarget
                          .value as typeof model.current.thinking,
                      }
                  }}
                >
                  <option value="default">厂商默认</option>
                  <option value="enabled">启用</option>
                  <option value="disabled">禁用</option>
                </select>
              </label>
              <label className="field">
                Azure API 版本
                <input
                  value={viewModel.api_version}
                  maxLength={50}
                  onChange={(event) => {
                    if (model.current)
                      model.current = {
                        ...model.current,
                        api_version: event.currentTarget
                          .value as typeof model.current.api_version,
                      }
                  }}
                />
              </label>
            </div>
            <p className="subtle">
              厂商与模型支持不同参数，保存后请测试；不支持的关键参数不会自动删除。
            </p>
          </details>
          <label className="model-check">
            <input
              checked={viewModel.enabled}
              type="checkbox"
              onChange={(event) => {
                if (model.current)
                  model.current = {
                    ...model.current,
                    enabled: event.currentTarget.checked,
                  }
              }}
            />
            启用此模型
          </label>
          <button className="button primary" disabled={viewBusy}>
            保存模型
          </button>
        </form>
      </dialog>
    </>
  )
}
