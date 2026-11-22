<script setup lang="ts">
/** 时间框负责手输，滚轮仅产生合法的 24 小时时间；不引入日期或第三方选择器。 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId } from 'vue'
import Icon from './Icon.vue'

const props = defineProps<{ label: string; disabled?: boolean }>()
const value = defineModel<string>({ required: true })
const id = useId(), root = ref<HTMLElement>(), hours = ref<HTMLElement>(), minutes = ref<HTMLElement>()
const open = ref(false), touched = ref(false)
const normalize = (text: string) => text.trim().replace('：', ':')
const valid = computed(() => /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(normalize(value.value)))
const error = computed(() => !valid.value && (touched.value || value.value.length > 0)
  ? '请输入有效时间（00:00–23:59）' : '')
const parts = computed(() => valid.value ? normalize(value.value).split(':').map(Number) : [0, 0])
const columns = [{ name: '小时', count: 24 }, { name: '分钟', count: 60 }]
const pad = (number: number) => String(number).padStart(2, '0')
const rowHeight = 36

function commit() {
  touched.value = true
  if (valid.value) value.value = normalize(value.value)
}
async function toggle() {
  open.value = !open.value
  if (!open.value) return
  await nextTick()
  // 上下各留两行空白，使 00、23、59 也能停在滚轮中心。
  ;[hours.value, minutes.value].forEach((column, index) => {
    if (column) column.scrollTop = parts.value[index]! * rowHeight
  })
  hours.value?.focus({ preventScroll: true })
}
function choose(column: number, number: number, align = true) {
  if (props.disabled) return
  const next = [...parts.value]
  next[column] = Math.max(0, Math.min(columns[column]!.count - 1, number))
  value.value = next.map(pad).join(':')
  if (align) (column === 0 ? hours.value : minutes.value)?.scrollTo({ top: next[column]! * rowHeight })
}
function scroll(column: number, event: Event) {
  choose(column, Math.round((event.target as HTMLElement).scrollTop / rowHeight), false)
}
function key(column: number, event: KeyboardEvent) {
  const targets: Record<string, number> = { ArrowUp: parts.value[column]! - 1,
    ArrowDown: parts.value[column]! + 1, Home: 0, End: columns[column]!.count - 1 }
  if (event.key in targets) { event.preventDefault(); choose(column, targets[event.key]!) }
}
function closeOutside(event: PointerEvent) {
  if (!root.value?.contains(event.target as Node)) open.value = false
}
function leave(event: FocusEvent) {
  if (!root.value?.contains(event.relatedTarget as Node | null)) open.value = false
}
onMounted(() => document.addEventListener('pointerdown', closeOutside))
onBeforeUnmount(() => document.removeEventListener('pointerdown', closeOutside))
</script>

<template>
  <div ref="root" class="field time-picker" @focusout="leave" @keydown.esc.stop.prevent="open = false">
    <label :for="id">{{ label }}</label>
    <div class="time-input">
      <input :id="id" v-model="value" type="text" placeholder="HH:mm" required autocomplete="off" :spellcheck="false"
        pattern="(?:[01][0-9]|2[0-3])[:：][0-5][0-9]" :disabled="disabled" :aria-invalid="!!error"
        :aria-describedby="error ? id + '-error' : undefined" @focus="open = false" @blur="commit" />
      <button type="button" :disabled="disabled" :aria-label="label + '滚轮选择'" :aria-expanded="open"
        :aria-controls="id + '-wheels'" @click="toggle"><Icon name="clock" :size="18" /></button>
    </div>
    <p v-if="error" :id="id + '-error'" class="time-error" role="alert">{{ error }}</p>
    <div v-if="open" :id="id + '-wheels'" class="time-wheel-panel">
      <div v-for="(column, index) in columns" :key="column.name" class="wheel-track">
        <span class="wheel-caption">{{ column.name }}</span>
        <div class="wheel-window">
          <div :ref="element => { if (index === 0) hours = element as HTMLElement; else minutes = element as HTMLElement }"
            class="wheel-column" role="listbox" :tabindex="disabled ? -1 : 0" :aria-label="label + column.name"
            :aria-activedescendant="`${id}-${index}-${parts[index]}`" @scroll="scroll(index, $event)" @keydown="key(index, $event)">
            <div v-for="number in column.count" :id="`${id}-${index}-${number - 1}`" :key="number" role="option"
              class="wheel-option" :aria-selected="parts[index] === number - 1" @click="choose(index, number - 1)">{{ pad(number - 1) }}</div>
          </div>
        </div>
      </div>
      <button type="button" class="wheel-done" @click="open = false">完成</button>
    </div>
  </div>
</template>

<style scoped>
.time-picker { position:relative; min-width:0; }
.time-input { position:relative; margin-top:8px; }
.time-input input { margin-top:0; padding-right:42px; font-variant-numeric:tabular-nums; }
.time-input input[aria-invalid='true'] { border-color:var(--danger); }
.time-input > button { position:absolute; inset:1px 1px 1px auto; width:38px; display:grid; place-items:center; border-radius:0 7px 7px 0; color:var(--secondary); }
.time-input > button:hover { background:var(--surface); color:var(--accent); }
.time-error { margin:6px 0 0; font-size:12px; color:var(--danger); line-height:1.5; }
.time-wheel-panel { position:absolute; top:100%; left:0; right:0; z-index:5; display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:4px; padding:8px 4px; background:var(--paper); border:1px solid var(--line-strong); border-radius:8px; }
.wheel-caption { display:block; text-align:center; font-size:12px; color:var(--muted); }
.wheel-window { position:relative; }
.wheel-window::before { content:''; position:absolute; top:72px; left:2px; right:2px; height:36px; background:var(--accent-soft); border-radius:4px; pointer-events:none; }
.wheel-column { position:relative; height:180px; padding:72px 0; overflow-y:auto; scroll-snap-type:y mandatory; overscroll-behavior:contain; scrollbar-width:none; }
.wheel-column::-webkit-scrollbar { display:none; }
.wheel-option { height:36px; display:grid; place-items:center; scroll-snap-align:center; color:var(--secondary); cursor:pointer; }
.wheel-option[aria-selected='true'] { color:var(--accent); font-weight:500; }
.wheel-done { grid-column:1 / -1; padding:6px; color:var(--accent); }
@media(pointer:coarse) { .time-input > button { width:44px; }.time-input input { padding-right:46px; }.wheel-done { min-height:44px; } }
</style>
