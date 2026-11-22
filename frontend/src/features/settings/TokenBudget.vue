<script setup lang="ts">
/** 审批幂等键随请求内容固定；网络结果不确定时复用同一请求，不重复追加额度。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, date, type TokenActivityData, type Usage } from '../../api'
import { invalidate, notify, refreshVersion } from '../../state'
import { watch } from 'vue'
import TokenActivity from './TokenActivity.vue'

const usage = ref<Usage | null>(null), error = ref(''), busy = ref(false), approvalOpen = ref(false)
const extra = ref(1000000), reason = ref(''), confirmed = ref(false)
const approvalDay = ref('')
const activity = ref<TokenActivityData | null>(null), activityError = ref('')
const names: Record<string, string> = { day: '今日', week: '本周', month: '本月', year: '本年', all: '累计' }
const percent = computed(() => usage.value ? Math.min(100, usage.value.used_tokens / usage.value.limit * 100) : 0)
let timer: ReturnType<typeof setInterval>, alive = true, signature = '', requestId = ''
async function load() {
  const results = await Promise.allSettled([api<Usage>('/usage'), api<TokenActivityData>('/usage/activity')])
  if (!alive) return
  if (results[0].status === 'fulfilled') { usage.value = results[0].value; error.value = '' }
  else error.value = (results[0].reason as Error).message
  if (results[1].status === 'fulfilled' && Array.isArray(results[1].value.days)) {
    activity.value = results[1].value; activityError.value = ''
  } else activityError.value = 'Token 活动暂未读取，请确认后端已更新并重启。'
}
async function approve() {
  if (busy.value || !usage.value || !confirmed.value) return
  const payload = { day: approvalDay.value, additional_tokens: extra.value, reason: reason.value.trim() }
  const nextSignature = JSON.stringify(payload)
  if (signature !== nextSignature) { signature = nextSignature; requestId = crypto.randomUUID() }
  busy.value = true; error.value = ''
  try {
    const result = await api<Usage>('/usage/approvals', { method: 'POST', body: JSON.stringify({ ...payload, id: requestId }) })
    if (!alive) return
    usage.value = result; approvalOpen.value = false; confirmed.value = false; reason.value = ''
    signature = ''; requestId = ''; invalidate(); notify('已批准当天追加额度，等待任务将按执行时段继续处理。')
  } catch (e) { if (alive) error.value = (e as Error).message }
  finally { busy.value = false }
}
function toggleApproval() {
  approvalOpen.value = !approvalOpen.value
  if (approvalOpen.value) { approvalDay.value = usage.value!.daily.day; confirmed.value = false }
}
watch(refreshVersion, () => { if (!busy.value) void load() })
onMounted(() => { void load(); timer = setInterval(() => { if (!document.hidden && !busy.value) void load() }, 10000) })
onBeforeUnmount(() => { alive = false; clearInterval(timer) })
</script>

<template>
  <section id="token-budget" class="paper token-budget" aria-label="Token 额度与统计">
    <div class="section-title"><h2>模型用量</h2><button class="button small" :disabled="busy" @click="load">刷新用量</button></div>
    <p class="subtle">所有整理阶段使用同一默认模型；额度按 {{ usage?.daily?.timezone || 'Asia/Shanghai' }} 每日重置，周从周一开始。</p>
    <div v-if="error" class="error-panel" role="alert">{{ error }}</div>
    <template v-if="usage?.daily">
      <div v-if="usage.daily.blocked" class="budget-warning" role="alert"><strong>今日 Token 额度不足，需要人工处理</strong><p>新的 LLM 请求已暂停，原件与已完成结果保留。可审批当天追加额度，或等待次日恢复基础额度。</p><p v-if="usage.daily.required_tokens">被拦截请求需预留 {{ usage.daily.required_tokens.toLocaleString() }} Tokens；今日剩余 {{ usage.daily.remaining_tokens.toLocaleString() }}。</p></div>
      <TokenActivity :data="activity" :error="activityError" @retry="load" />
      <p class="daily-total">今日 {{ usage.used_tokens.toLocaleString() }} / {{ usage.limit.toLocaleString() }} Tokens</p>
      <div class="usage-bar" role="progressbar" aria-label="今日 Token 预算使用比例" :aria-valuenow="Math.round(percent)" aria-valuemin="0" aria-valuemax="100"><i :style="{ width: percent + '%' }" /></div>
      <p class="subtle">每日基础 {{ usage.daily.base_limit.toLocaleString() }} · 今日已批追加 {{ usage.daily.approved_tokens.toLocaleString() }} · 剩余 {{ usage.daily.remaining_tokens.toLocaleString() }} Tokens</p>
      <p class="subtle">今日实际 usage {{ usage.daily.actual_tokens.toLocaleString() }} · 预留／待确认 {{ usage.daily.estimated_tokens.toLocaleString() }} Tokens</p>
      <dl class="period-totals"><div v-for="(name, key) in names" :key="key"><dt>{{ name }}</dt><dd>{{ usage.periods[key]?.used_tokens.toLocaleString() || '0' }}<small v-if="usage.periods[key]?.estimated_tokens">含预留 {{ usage.periods[key]?.estimated_tokens.toLocaleString() }}</small></dd></div></dl>
      <p class="subtle">按请求发起日归属用量。请求前预留输入和最大输出，厂商返回实际 usage 后更新；无法确认的用量保留预估。本地 BGE 不计云端 Tokens，这不是厂商余额。</p>
      <button class="button" :aria-expanded="approvalOpen" :disabled="busy" @click="toggleApproval">{{ approvalOpen ? '收起审批' : '审批当天追加额度' }}</button>
      <form v-if="approvalOpen" class="approval-form" @submit.prevent="approve">
        <div class="approval-fields"><label class="field">追加 Tokens<input v-model.number="extra" type="number" min="1" max="1000000000000" step="1" required :disabled="busy" /></label><label class="field">审批原因<input v-model="reason" required maxlength="500" placeholder="填写此次追加的原因" :disabled="busy" /></label></div>
        <label class="approval-confirm"><input v-model="confirmed" type="checkbox" required :disabled="busy" />确认批准 {{ approvalDay }} 当天追加 {{ Number(extra).toLocaleString() }} Tokens，次日失效</label>
        <p class="subtle">开发期记录为本机审批操作，尚无登录用户身份。</p>
        <button class="button primary" :disabled="busy || !confirmed || !reason.trim()">{{ busy ? '审批中…' : '确认批准' }}</button>
      </form>
      <details v-if="usage.approvals.length" class="approval-history"><summary>审批记录</summary><ol><li v-for="item in usage.approvals" :key="item.id"><strong>{{ item.day }} · +{{ item.additional_tokens.toLocaleString() }} Tokens</strong><p>{{ item.reason }}</p><small>本机审批 · {{ date(item.created_at) }} · {{ item.timezone }}</small></li></ol></details>
    </template>
  </section>
</template>

<style scoped>
.token-budget { padding:24px; margin-top:24px; scroll-margin-top:90px; }.section-title { gap:12px; flex-wrap:wrap; }.daily-total { margin:20px 0 8px; font-size:18px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }.token-budget .usage-bar { margin:0 0 12px; }.budget-warning { margin:16px 0; padding:16px; background:var(--accent-soft); }.budget-warning p { margin:8px 0 0; }.period-totals { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:16px; margin:24px 0; }.period-totals dt { color:var(--muted); font-size:12px; }.period-totals dd { margin:6px 0 0; overflow-wrap:anywhere; font-variant-numeric:tabular-nums; }.period-totals small { display:block; color:var(--muted); margin-top:4px; }.approval-form { padding-top:20px; }.approval-fields { display:grid; grid-template-columns:1fr 2fr; gap:16px; }.approval-confirm { display:flex; gap:8px; align-items:center; margin-bottom:12px; }.approval-history { border-top:1px solid var(--line); padding-top:16px; margin-top:20px; }.approval-history ol { padding-left:20px; }.approval-history li { padding:8px 0; overflow-wrap:anywhere; }.approval-history p { margin:4px 0; }.approval-history small { color:var(--muted); }
@media(max-width:600px) { .token-budget { padding:20px; }.period-totals { grid-template-columns:repeat(2,minmax(0,1fr)); }.approval-fields { grid-template-columns:1fr; gap:0; } }
</style>
