<script setup lang="ts">
/** 日历日期全部由后端计费时区提供；仅在前端按周合并及计算历史累计，不使用浏览器本地日期。 */
import { computed, nextTick, ref, useId, watch } from 'vue'
import type { TokenActivityData, TokenActivityValue } from '../../api'

const props = defineProps<{ data: TokenActivityData | null; error?: string }>()
const emit = defineEmits<{ retry: [] }>()
type Mode = 'day' | 'week' | 'cumulative'
type Cell = TokenActivityValue & { date: string; end: string; available: boolean }
const id = useId(), mode = ref<Mode>('day'), selected = ref(-1), scroller = ref<HTMLElement>(), grid = ref<HTMLElement>()
const modes: { id: Mode; name: string }[] = [{ id: 'day', name: '每日' }, { id: 'week', name: '每周' }, { id: 'cumulative', name: '累计' }]
const empty = () => ({ used_tokens: 0, actual_tokens: 0, estimated_tokens: 0, call_count: 0 })
const addDate = (date: string, days: number) => new Date(Date.parse(date + 'T00:00:00Z') + days * 86400000).toISOString().slice(0, 10)
const formatDate = (date: string) => date.replaceAll('-', '/')
const leading = computed(() => props.data ? (new Date(props.data.start + 'T00:00:00Z').getUTCDay() + 6) % 7 : 0)
const columns = computed(() => props.data ? Math.ceil((leading.value + props.data.days.length) / 7) : 53)
const cells = computed<Cell[]>(() => {
  if (!props.data) return []
  const running = { ...props.data.prior }
  const days = props.data.days.map(day => {
    for (const key of Object.keys(running) as (keyof TokenActivityValue)[]) running[key] += day[key]
    return { ...day, ...(mode.value === 'cumulative' ? running : {}), end: day.date, available: day.date <= props.data!.today }
  })
  // 年初按周一对齐，跨年占位不计入本年的用量或周汇总。
  for (let offset = leading.value; offset > 0; offset--) {
    const date = addDate(props.data.start, -offset)
    days.splice(leading.value - offset, 0, { ...empty(), date, end: date, available: false })
  }
  if (mode.value === 'week') {
    const weeks: Cell[] = []
    for (let offset = 0; offset < days.length; offset += 7) {
      const group = days.slice(offset, offset + 7), week = group.filter(day => day.available), value = empty()
      for (const day of week) for (const key of Object.keys(value) as (keyof TokenActivityValue)[]) value[key] += day[key]
      weeks.push({ ...value, date: week[0]?.date || group[0]!.date,
        end: week.at(-1)?.date || group.at(-1)!.date, available: week.length > 0 })
    }
    return weeks
  }
  // 未来日期留空，不画成0用量；末周补齐七行保持月份与列对齐。
  while (days.length % 7) {
    const date = addDate(days.at(-1)!.date, 1)
    days.push({ ...empty(), date, end: date, available: false })
  }
  return days
})
const maximum = computed(() => Math.max(0, ...cells.value.filter(cell => cell.available).map(cell => cell.used_tokens)))
const active = computed(() => cells.value[selected.value])
const firstAvailable = computed(() => cells.value.findIndex(cell => cell.available))
const lastAvailable = computed(() => cells.value.reduce((last, cell, index) => cell.available ? index : last, -1))
const hasUsage = computed(() => props.data?.days.some(day => day.used_tokens > 0))
function level(value: number) { return value > 0 && maximum.value > 0 ? Math.max(1, Math.ceil(value / maximum.value * 4)) : 0 }
function describe(cell: Cell) {
  const period = mode.value === 'week' ? `${formatDate(cell.date)}–${formatDate(cell.end)}`
    : `${mode.value === 'cumulative' ? '截至 ' : ''}${formatDate(cell.date)}`
  return `${period} · ${mode.value === 'cumulative' ? '累计 ' : ''}${cell.used_tokens.toLocaleString()} Tokens · 实际 ${cell.actual_tokens.toLocaleString()} · 预留／待确认 ${cell.estimated_tokens.toLocaleString()} · ${cell.call_count.toLocaleString()} 次调用`
}
const months = computed(() => {
  const result: { name: string; column: number }[] = []
  if (!props.data) return result
  props.data.days.forEach((day, index) => {
    if (day.date.endsWith('-01') || index === 0 && Number(day.date.slice(8)) <= 7) {
      result.push({ name: Number(day.date.slice(5, 7)) + '月', column: Math.floor((index + leading.value) / 7) + 1 })
    }
  })
  return result
})
async function resetView() {
  selected.value = lastAvailable.value
  await nextTick()
  if (scroller.value) scroller.value.scrollLeft = 0
}
// 用量刷新不重置用户正在查看的日期，只有范围或统计方式变化才回到最近日期。
watch([() => props.data?.start, () => props.data?.end, () => props.data?.today, mode], resetView, { immediate: true })
function move(event: KeyboardEvent, index: number) {
  const step = mode.value === 'week' ? 1 : 7
  const offsets: Record<string, number> = { ArrowLeft: -step, ArrowRight: step, ArrowUp: -1, ArrowDown: 1 }
  if (!(event.key in offsets) && event.key !== 'Home' && event.key !== 'End') return
  event.preventDefault()
  const last = lastAvailable.value
  const target = event.key === 'Home' ? firstAvailable.value : event.key === 'End' ? last
    : Math.max(firstAvailable.value, Math.min(last, index + offsets[event.key]!))
  selected.value = target
  ;(grid.value?.querySelector(`[data-index="${target}"]`) as HTMLButtonElement | null)?.focus()
}
</script>

<template>
  <section class="token-activity" aria-label="Token 活动">
    <div class="activity-heading"><h3 :id="id">Token 活动</h3><div class="activity-tabs" role="group" aria-label="Token 活动统计方式"><button v-for="tab in modes" :key="tab.id" type="button" :aria-pressed="mode === tab.id" @click="mode = tab.id">{{ tab.name }}</button></div></div>
    <p v-if="error" class="activity-error" role="status">{{ error }} <button type="button" class="text-link" @click="emit('retry')">重试</button></p>
    <template v-if="data">
      <div ref="scroller" class="activity-scroll" :aria-labelledby="id">
        <div class="activity-calendar">
          <div class="calendar-body"><div ref="grid" class="activity-grid" :class="{ weekly: mode === 'week' }" :style="{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }" role="group" :aria-label="mode === 'week' ? '每格一周的 Token 热力图' : mode === 'cumulative' ? '按日期累计的 Token 热力图' : '每格一天的 Token 热力图'">
            <!-- 仅指针移动更新悬停日期，避免键盘滚动触发 mouseenter 抢走选择。 -->
            <button v-for="(cell, index) in cells" :key="cell.date" type="button" class="activity-cell" :data-level="level(cell.used_tokens)" :data-index="index" :disabled="!cell.available" :tabindex="selected === index ? 0 : -1" :aria-label="cell.available ? describe(cell) : '未来日期'" :title="cell.available ? describe(cell) : undefined" :class="{ selected: selected === index, future: !cell.available }" @pointermove="selected = index" @focus="selected = index" @click="selected = index" @keydown="move($event, index)" />
          </div></div>
          <div class="activity-months" aria-hidden="true" :style="{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }"><span v-for="month in months" :key="month.column" :style="{ gridColumn: month.column }">{{ month.name }}</span></div>
        </div>
      </div>
      <div class="activity-footer"><p>{{ data.start.slice(0, 4) }}年 · {{ mode === 'week' ? '每格一周' : mode === 'cumulative' ? '历史累计至对应日期' : '每格一天' }}<span v-if="!hasUsage && mode !== 'cumulative'"> · 暂无 Token 用量</span></p><div class="activity-legend" aria-label="颜色从浅到深表示用量从少到多，相对当前视图"><span>少</span><i v-for="value in [0, 1, 2, 3, 4]" :key="value" :data-level="value" /><span>多</span></div></div>
      <p class="activity-detail" aria-live="polite">{{ active?.available ? describe(active) : '悬停、点击或使用方向键查看用量' }}</p>
    </template>
    <p v-else-if="!error" class="activity-loading" role="status">正在读取 Token 活动…</p>
  </section>
</template>

<style scoped>
/* 同一蓝色的深浅只编码用量；零值灰色、未来日期留空，不使用演示数据补色。 */
.token-activity { padding:16px; margin:20px 0 24px; background:var(--surface); border-radius:16px; min-width:0; }
.activity-heading { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:12px; margin-bottom:16px; }.activity-heading h3 { font-size:16px; font-weight:500; margin:0; }
.activity-tabs { display:flex; padding:3px; border-radius:24px; background:color-mix(in srgb,var(--line) 65%,var(--surface)); }.activity-tabs button { padding:4px 14px; min-height:30px; border-radius:20px; font-size:13px; color:var(--secondary); }.activity-tabs button[aria-pressed='true'] { background:var(--paper); color:var(--ink); }
.activity-scroll { max-width:100%; overflow-x:auto; scrollbar-width:thin; padding:2px; }.activity-calendar { min-width:760px; }.calendar-body { min-height:140px; display:flex; align-items:center; }.activity-grid { display:grid; grid-auto-flow:column; grid-template-rows:repeat(7,auto); gap:3px; width:100%; }.activity-grid.weekly { grid-template-rows:auto; }
.activity-cell { padding:0; border:0; width:100%; aspect-ratio:1; min-width:0; border-radius:4px; }.activity-cell.future { visibility:hidden; }.activity-cell.selected { outline:1px solid var(--accent); outline-offset:1px; }.activity-cell:focus-visible { outline:2px solid var(--ink); outline-offset:1px; }
[data-level='0'] { background:color-mix(in srgb,var(--line) 75%,var(--surface)); }[data-level='1'] { background:color-mix(in srgb,var(--accent) 18%,var(--paper)); }[data-level='2'] { background:color-mix(in srgb,var(--accent) 38%,var(--paper)); }[data-level='3'] { background:color-mix(in srgb,var(--accent) 65%,var(--paper)); }[data-level='4'] { background:var(--accent); }
.activity-months { display:grid; gap:3px; margin-top:12px; height:22px; color:var(--secondary); font-size:12px; }.activity-months span { grid-row:1; white-space:nowrap; }
.activity-footer { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px; margin-top:12px; }.activity-footer p,.activity-detail,.activity-loading,.activity-error { font-size:12px; color:var(--secondary); margin:0; }.activity-legend { display:flex; align-items:center; gap:4px; font-size:12px; color:var(--secondary); }.activity-legend i { width:12px; height:12px; border-radius:3px; }.activity-detail { margin-top:8px; min-height:22px; overflow-wrap:anywhere; font-variant-numeric:tabular-nums; }.activity-error { margin-bottom:12px; color:var(--danger); }
@media(max-width:600px) { .token-activity { padding:12px; }.activity-tabs button { padding:4px 12px; }.activity-detail { min-height:44px; }.activity-calendar { min-width:760px; } }
@media(pointer:coarse) { .activity-tabs button { min-height:40px; } }
</style>
