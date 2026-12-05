import { useEffect, useRef, Fragment } from 'react'
import { useLiveValue, afterPaint, classes } from '../../reactSupport'
import { ApiError, api, post } from '../../api'
import { useAppState } from '../../state'
import { Picker } from '../../components/bencho/picker/Picker'
import SecretInput from '../../components/SecretInput'
import type { Connection, Overview } from './types'
import './QuickModelSetup.css'
export default function QuickModelSetup(
  props: {
    data: Overview
    onChanged: () => void
    managing: boolean
    onManage: () => void
  },
) {
  const { invalidate, notify } = useAppState()

  const editing = useLiveValue(false)
  const busy = useLiveValue(false)
  const switching = useLiveValue(false)
  const choice = useLiveValue('')
  const activateAfterTest = useLiveValue(true)
  const error = useLiveValue('')
  const stage = useLiveValue(-1)
  const provider = useLiveValue('')
  const address = useLiveValue('')
  const key = useLiveValue('')
  const model = useLiveValue('')
  const apiVersion = useLiveValue('2024-10-21')
  const editAddress = useLiveValue(false)
  const providerInput = useRef<HTMLButtonElement>(null)
  const connectionId = useLiveValue('')
  const reuseId = useLiveValue('')
  const reuseEndpoint = useLiveValue(0)
  const modelId = useLiveValue('')
  const savedTarget = useLiveValue('')
  const savedModel = useLiveValue('')
  const savedKey = useLiveValue(false)
  const testedRevision = useLiveValue('')
  const testedEndpoint = useLiveValue(0)
  const draftTag = useLiveValue(crypto.randomUUID().slice(0, 8))
  const uncertain = useLiveValue<'' | 'connection' | 'model'>('')
  const uncertainName = useRef('')
  const uncertainTarget = useRef('')
  const uncertainModel = useRef('')
  const steps = ['保存连接', '保存模型', '测试 JSON', activateAfterTest.current ? '启用默认模型' : '完成添加']
  const selected = () =>
    props.data.presets.find((p) => p.id === provider.current)
  const local = () =>
    ['ollama', 'lmstudio', 'custom'].includes(provider.current)
  const explicitAddress = () => ['custom', 'azure'].includes(provider.current)
  const target = () =>
    JSON.stringify([
      provider.current,
      selected()?.protocol,
      address.current.trim().replace(/\/+$/, ''),
    ])
  const needsKey = () =>
    !local() && (!savedKey.current || savedTarget.current !== target())
  const current = () =>
    props.data.models.find((m) => m.id === props.data.bindings.default)
  const currentConnection = () =>
    props.data.connections.find((c) => c.id === current()?.connection_id)
  const currentValid = () =>
    current()?.enabled &&
    currentConnection()?.enabled &&
    current()?.endpoint_version === currentConnection()?.endpoint_version
  const currentProbe = () => current()?.probes.find((p) => p.kind === 'json')
  const reusable = props.data.connections.filter(connection =>
    connection.enabled && !connection.read_only && connection.protocol !== 'bge' &&
    props.data.presets.some(preset => preset.id === connection.provider && preset.protocol === connection.protocol),
  )
  const available = props.data.models.filter((profile) =>
    profile.kind === 'llm' && profile.enabled && props.data.connections.some((connection) =>
      connection.id === profile.connection_id && connection.enabled &&
      connection.endpoint_version === profile.endpoint_version,
    ),
  )
  const showForm = () => editing.current || (!current() && !available.length)
  const connectionName = () =>
    `${selected()?.name || '模型'} ${draftTag.current}`
  function chooseProvider() {
    address.current =
      provider.current === 'azure' ? '' : selected()?.base_url || ''
    key.current = ''
    editAddress.current = false
    testedRevision.current = ''
    error.current = ''
    stage.current = -1
  }
  async function start() {
    activateAfterTest.current = !current()
    provider.current = ''
    address.current = ''
    key.current = ''
    model.current = ''
    connectionId.current = ''
    reuseId.current = ''
    modelId.current = ''
    savedTarget.current = ''
    savedModel.current = ''
    savedKey.current = false
    testedRevision.current = ''
    uncertain.current = ''
    error.current = ''
    stage.current = -1
    draftTag.current = crypto.randomUUID().slice(0, 8)
    editing.current = true
    await afterPaint()
    providerInput.current?.focus()
  }
  function reuseConnection(id: string) {
    const row = reusable.find(connection => connection.id === id)
    reuseId.current = row?.id || ''
    provider.current = row?.provider || ''
    chooseProvider()
    if (row) {
      address.current = row.base_url
      reuseEndpoint.current = row.endpoint_version
      rememberConnection(row)
    } else {
      connectionId.current = ''
      savedTarget.current = ''
      savedKey.current = false
    }
  }
  function cancel() {
    key.current = ''
    editing.current = false
    error.current = ''
  }
  function rememberConnection(row: Connection) {
    connectionId.current = row.id
    savedTarget.current = target()
    savedKey.current = row.key_configured
    key.current = ''
    testedRevision.current = ''
  }
  async function reconcile() {
    busy.current = true
    try {
      const latest = await api<Overview>('/model-settings')
      if (uncertain.current === 'connection') {
        const row = latest.connections.find(
          (c) =>
            c.name === uncertainName.current &&
            JSON.stringify([c.provider, c.protocol, c.base_url]) ===
              uncertainTarget.current,
        )
        if (!row)
          throw new Error(
            '暂未查到保存结果。请稍后再次核对，或在模型管理中检查；不会自动重复创建。',
          )
        rememberConnection(row)
      } else {
        const row = latest.models.find(
          (m) =>
            m.connection_id === connectionId.current &&
            m.name === uncertainName.current &&
            m.model === uncertainModel.current,
        )
        if (!row)
          throw new Error(
            '暂未查到模型。请稍后再次核对，或在模型管理中检查；不会自动重复创建。',
          )
        modelId.current = row.id
        savedModel.current = ''
        testedRevision.current = ''
      }
      uncertain.current = ''
      error.current = '已确认保存结果，可以继续测试并启用。'
      props.onChanged()
    } catch (e) {
      handleError(e)
    } finally {
      busy.current = false
    }
  }
  function handleError(e: unknown) {
    error.current = (e as Error).message
  }
  function ambiguous(e: unknown) {
    return e instanceof ApiError && (e.status === 0 || e.status >= 500)
  }
  async function selectModel() {
    const id = choice.current
    if (switching.current || !available.some(model => model.id === id)) return
    switching.current = true
    error.current = ''
    try {
      await api('/model-settings/bindings', {
        method: 'PUT',
        body: JSON.stringify({ bindings: { default: id } }),
      })
      choice.current = ''
      invalidate()
      notify('已切换默认模型，对新任务生效。')
    } catch (e) {
      handleError(e)
    } finally {
      props.onChanged()
      switching.current = false
    }
  }
  async function submit() {
    if (busy.current || uncertain.current) return
    if (!selected()) {
      error.current = '请选择厂商。'
      providerInput.current?.focus()
      return
    }
    editing.current = true
    busy.current = true
    error.current = ''
    try {
      stage.current = 0
      // 首先读取当前配置，避免高级设置、其他标签页的停用或修改被静默覆盖。
      let latest = await api<Overview>('/model-settings')
      if (!latest.credential_ready)
        throw new Error(
          '模型主密钥尚未准备，请先运行 scripts/prepare-model-settings.ps1，重启后端后刷新。',
        )
      const existing = latest.connections.find(
        (c) => c.id === connectionId.current,
      )
      if (connectionId.current && (!existing || !existing.enabled))
        throw new Error('连接已停用或移除。请在模型管理中检查，或重新开始配置。')
      // 复用的连接可能有其他模型在用，添加模型时不修改连接及密钥。
      if (reuseId.current && existing?.endpoint_version !== reuseEndpoint.current)
        throw new Error('所选连接的地址已变更，请取消后重新选取连接。')
      const connectionChanged = !reuseId.current && (
        !existing ||
        JSON.stringify([
          existing.provider,
          existing.protocol,
          existing.base_url,
        ]) !== target() ||
        !!key.current)
      let row = existing
      if (connectionChanged) {
        testedRevision.current = ''
        const payload = {
          name: connectionName(),
          provider: provider.current,
          protocol: selected()!.protocol,
          base_url: address.current.trim(),
          api_key:
            key.current || (savedTarget.current !== target() ? '' : null),
          enabled: true,
        }
        try {
          row = connectionId.current
            ? await api<Connection>(
                '/model-settings/connections/' + connectionId.current,
                { method: 'PATCH', body: JSON.stringify(payload) },
              )
            : await post<Connection>('/model-settings/connections', payload)
        } catch (e) {
          if (!connectionId.current && ambiguous(e)) {
            uncertain.current = 'connection'
            uncertainName.current = connectionName()
            uncertainTarget.current = target()
            throw new Error(
              '连接保存结果尚未确认。请先核对保存结果，避免创建重复连接。',
            )
          }
          throw e
        }
        rememberConnection(row)
      }
      stage.current = 1
      const payload = {
        connection_id: connectionId.current,
        name: `${selected()!.name} · ${model.current.trim()}`.slice(0, 100),
        model: model.current.trim(),
        kind: 'llm',
        api_version: apiVersion.current,
        ...latest.defaults,
      }
      const signature = JSON.stringify([payload, row!.endpoint_version])
      let revision = latest.models.find(
        (m) => m.id === modelId.current,
      )?.revision_id
      if (
        modelId.current &&
        !latest.models.find((m) => m.id === modelId.current)?.enabled
      )
        throw new Error('模型已停用，请在模型管理中检查。')
      if (!modelId.current || savedModel.current !== signature) {
        testedRevision.current = ''
        try {
          const result = modelId.current
            ? await api<{ id: string; revision_id: string }>(
                '/model-settings/models/' + modelId.current,
                { method: 'PATCH', body: JSON.stringify(payload) },
              )
            : await post<{ id: string; revision_id: string }>(
                '/model-settings/models',
                payload,
              )
          modelId.current = result.id
          revision = result.revision_id
          savedModel.current = signature
        } catch (e) {
          if (!modelId.current && ambiguous(e)) {
            uncertain.current = 'model'
            uncertainName.current = payload.name
            uncertainModel.current = payload.model
            throw new Error(
              '模型保存结果尚未确认。请先核对保存结果，避免创建重复模型。',
            )
          }
          throw e
        }
      }
      stage.current = 2
      // 用途保存失败时保留成功测试的修订，重试只保存用途，不再产生测试费用。
      if (
        testedRevision.current !== revision ||
        testedEndpoint.current !== row!.endpoint_version
      ) {
        const result = await post<{ succeeded: boolean; detail: string }>(
          '/model-settings/models/' + modelId.current + '/test',
          { kind: 'json' },
        )
        if (!result.succeeded)
          throw new Error(`配置已保存，尚未切换默认模型。${result.detail}`)
        testedRevision.current = revision!
        testedEndpoint.current = row!.endpoint_version
      }
      stage.current = 3
      latest = await api<Overview>('/model-settings')
      const checked = latest.models.find((m) => m.id === modelId.current)
      const checkedConnection = latest.connections.find(
        (c) => c.id === connectionId.current,
      )
      if (
        !checked?.enabled ||
        !checkedConnection?.enabled ||
        checked.revision_id !== testedRevision.current ||
        checkedConnection.endpoint_version !== testedEndpoint.current
      ) {
        testedRevision.current = ''
        throw new Error('配置在测试期间已变更或停用，请检查后重新测试。')
      }
      if (activateAfterTest.current) {
        await api('/model-settings/bindings', {
          method: 'PUT',
          body: JSON.stringify({ bindings: { default: modelId.current } }),
        })
      }
      stage.current = 4
      key.current = ''
      editing.current = false
      choice.current = ''
      props.onChanged()
      invalidate()
      notify(activateAfterTest.current
        ? '模型已通过 JSON 测试，已设为默认模型。'
        : '模型已通过 JSON 测试，可在模型选择中切换。')
    } catch (e) {
      handleError(e)
      props.onChanged()
    } finally {
      busy.current = false
    }
  }
  useEffect(() => {
    return () => {
      ;(() => {
        key.current = ''
      })()
    }
  }, [])
  const viewBusy = busy.current
  const viewUncertain = uncertain.current
  const viewProvider = provider.current
  const viewLocal = local()
  const viewKey = key.current
  const viewNeedsKey = needsKey()
  const viewSavedKey = savedKey.current
  const viewModel = model.current
  const viewAddress = address.current
  const viewEditAddress = editAddress.current
  const viewExplicitAddress = explicitAddress()
  const viewApiVersion = apiVersion.current
  const viewSelected = selected()
  const viewError = error.current
  const viewStage = stage.current
  const viewCurrent = current()
  const viewCurrentConnection = currentConnection()
  const viewCurrentValid = currentValid()
  const viewCurrentProbe = currentProbe()
  const viewShowForm = showForm()
  const manage = (
    <button type="button" className="text-link" aria-expanded={props.managing}
      aria-controls="model-management" onClick={props.onManage}>
      {props.managing ? '收起管理' : '管理模型'}
    </button>
  )
  return (
    <>
      <section
        className="paper quick-setup"
        aria-label="快速接入模型"
        aria-busy={viewBusy}
      >
        {!viewShowForm ? (
          <div className="connected-summary">
            <div className="section-title">
              <h2>模型选择</h2>
              <div className="model-heading-actions">
                {manage}
                <button className="button small" disabled={switching.current} onClick={start}>新增模型</button>
              </div>
            </div>
            {viewCurrent && (
              <div className="active-model">
                <span className="subtle">当前默认模型</span>
                <h3>{viewCurrent.model}</h3>
                <p className="subtle">{viewCurrentConnection?.name || '连接不可用'} · {viewCurrentValid ? '已启用' : '配置不可用'}
                  {viewCurrentValid && viewCurrentProbe
                    ? ' · JSON 测试' + (viewCurrentProbe.succeeded ? '通过' : '未通过')
                    : ''}
                </p>
                {viewCurrent.capabilities && (
                  <p className="subtle">
                    最大输入 {viewCurrent.capabilities.limits.input?.toLocaleString() ?? '未确认'}
                    {' · '}当前输出上限 {viewCurrent.max_output_tokens.toLocaleString()}
                    {viewCurrent.capabilities.limits.context && (
                      <> · 上下文 {viewCurrent.capabilities.limits.context.toLocaleString()}</>
                    )}
                  </p>
                )}
              </div>
            )}
            <div className="model-select-row">
              <Picker label="选择已保存模型"
                placeholder={available.length ? '选择已保存模型' : '暂无可用模型'}
                value={choice.current || (viewCurrentValid ? viewCurrent?.id : '') || ''}
                disabled={!available.length || switching.current}
                options={available.map(model => ({
                  id: model.id,
                  label: model.name + ' · ' + (props.data.connections.find(c => c.id === model.connection_id)?.name || ''),
                }))}
                onValueChange={id => { choice.current = id; error.current = '' }} />
              <button className="button small"
                disabled={switching.current || !choice.current || choice.current === viewCurrent?.id ||
                  !available.some(model => model.id === choice.current)}
                onClick={selectModel}>
                {switching.current ? '正在切换…' : '设为当前'}
              </button>
            </div>
            {!viewCurrentValid && viewCurrent && (
              <p className="error-panel">当前模型或连接不可用，请选择其他模型或检查模型配置。</p>
            )}
            {viewError && <p className="error-panel" role="alert">{viewError}</p>}
          </div>
        ) : (
          <form
            onSubmit={(event) => {
              event.preventDefault()
              submit()
            }}
          >
            <div className="quick-heading">
              <h2>{viewCurrent || available.length ? '新增模型' : '接入模型'}</h2>
              {manage}
            </div>
            <fieldset disabled={viewBusy || !!viewUncertain}>
              {editing.current && reusable.length > 0 && (
                <div className="field reuse-connection">
                  <span>模型连接</span>
                  <Picker label="模型连接" value={reuseId.current || 'new'}
                    disabled={viewBusy || !!viewUncertain || !!modelId.current || (!!connectionId.current && !reuseId.current)}
                    options={[{ id: 'new', label: '新建连接' }, ...reusable.map(row => ({ id: row.id, label: row.name }))]}
                    onValueChange={reuseConnection} />
                </div>
              )}
              <div className="quick-fields">
                {!reuseId.current && (
                  <>
                    <div className="field">
                      <span>厂商</span>
                      <Picker
                        triggerRef={providerInput}
                        label="厂商"
                        placeholder="选择厂商"
                        value={viewProvider}
                        required
                        disabled={viewBusy || !!viewUncertain}
                        options={props.data.presets.map((preset) => ({
                          id: preset.id,
                          label: preset.name,
                        }))}
                        onValueChange={(value) => {
                          provider.current = value
                          chooseProvider()
                        }}
                      />
                    </div>
                    <label className="field">
                      API Key
                      {viewLocal ? (
                        <span className="field-note">可免密</span>
                      ) : null}
                      <SecretInput
                        value={viewKey}
                        aria-label="API Key"
                        autoComplete="new-password"
                        required={viewNeedsKey}
                        placeholder={
                          viewSavedKey
                            ? '已安全保存，留空继续使用'
                            : viewLocal
                              ? '免密服务留空'
                              : '输入 API Key'
                        }
                        onValueChange={(value) => {
                          key.current = value
                        }}
                      />
                    </label>
                  </>
                )}
                <label className="field">
                  模型 ID
                  <input
                    value={viewModel}
                    required
                    maxLength={200}
                    placeholder="模型名或部署 ID"
                    onChange={(event) => {
                      model.current = event.currentTarget.value
                    }}
                  />
                </label>
              </div>
              {viewSelected ? (
                <Fragment>
                  {reuseId.current ? null : viewExplicitAddress || viewEditAddress ? (
                    <label className="field address-field">
                      服务地址
                      <input
                        value={viewAddress}
                        type="url"
                        required
                        maxLength={500}
                        onChange={(event) => {
                          address.current = event.currentTarget.value
                        }}
                      />
                    </label>
                  ) : (
                    <div className="address-summary">
                      <span>{viewAddress}</span>
                      <button
                        type="button"
                        className="text-link"
                        onClick={() => {
                          editAddress.current = true
                        }}
                      >
                        修改地址
                      </button>
                    </div>
                  )}
                  {viewProvider === 'azure' ? (
                    <label className="field address-field">
                      Azure API 版本
                      <input
                        value={viewApiVersion}
                        required
                        maxLength={50}
                        onChange={(event) => {
                          apiVersion.current = event.currentTarget.value
                        }}
                      />
                    </label>
                  ) : null}
                </Fragment>
              ) : null}
            </fieldset>
            {viewError ? (
              <div className="error-panel" role="alert">
                {viewError}
              </div>
            ) : null}
            {viewUncertain ? (
              <div className="button-row">
                <button
                  type="button"
                  className="button"
                  disabled={viewBusy}
                  onClick={reconcile}
                >
                  核对保存结果
                </button>
              </div>
            ) : null}
            {viewCurrent && (
              <label className="schedule-toggle activate-option">
                <input type="checkbox" checked={activateAfterTest.current} disabled={viewBusy}
                  onChange={event => { activateAfterTest.current = event.currentTarget.checked }} />
                测试通过后设为默认
              </label>
            )}
            <div className="quick-actions">
              <button
                className="button primary"
                disabled={
                  viewBusy || !!viewUncertain || !props.data.credential_ready
                }
              >
                {viewBusy ? steps[viewStage] + '…' : activateAfterTest.current ? '测试并启用' : '测试并添加'}
              </button>
              {viewCurrent || available.length ? (
                <button
                  type="button"
                  className="button ghost"
                  disabled={viewBusy}
                  onClick={cancel}
                >
                  取消
                </button>
              ) : null}
              <span className="subtle">发送少量测试文本，可能产生费用</span>
            </div>
            {viewStage >= 0 ? (
              <ol className="setup-steps" aria-live="polite">
                {(steps ?? []).map((step, index) => (
                  <li
                    key={step}
                    className={classes('', {
                      done: index < viewStage,
                      active: index === viewStage,
                    })}
                  >
                    {index < viewStage ? '✓' : index + 1} {step}
                  </li>
                ))}
              </ol>
            ) : null}
            {!props.data.credential_ready ? (
              <p className="error-panel">
                请先运行 <code>scripts/prepare-model-settings.ps1</code>{' '}
                准备模型主密钥，重启后端后刷新。
              </p>
            ) : null}
          </form>
        )}
        <p className="subtle model-scope">
          分析、关联、Wiki
          和深层回顾统一使用默认模型；自动重试保留原任务的默认修订。
        </p>
      </section>
    </>
  )
}
