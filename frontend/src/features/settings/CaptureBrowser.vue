<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, post } from '../../api'

interface BrowserState { status: string; enabled: boolean; message: string }
const state = ref<BrowserState | null>(null), busy = ref(false), error = ref('')
onMounted(async () => {
  try { state.value = await api<BrowserState>('/capture-browser') }
  catch (e) { error.value = (e as Error).message }
})
async function check() {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { state.value = await post<BrowserState>('/capture-browser/check') }
  catch (e) { error.value = (e as Error).message; if (state.value) state.value.status = 'awaiting_authorization' }
  finally { busy.value = false }
}
</script>
<template>
  <section class="paper browser-connection" aria-labelledby="capture-browser-title">
    <div class="section-title"><div><h2 id="capture-browser-title">已登录网页读取</h2><p>复用你正在使用的 Edge，读取需要登录的社媒正文和音轨</p></div><span class="topic" role="status">{{ busy ? '等待浏览器授权…' : state?.status === 'connected' ? '已连接' : state?.status === 'awaiting_authorization' ? '等待授权' : '未连接' }}</span></div>
    <p>在 Edge 打开 <code>edge://inspect/#remote-debugging</code>，允许此浏览器实例的远程调试，再检查连接并确认浏览器提示。无需退出或重新登录。</p>
    <p class="subtle">只采集你提交的内容，不关闭日常浏览器；遇验证码请在 Edge 手动处理，再到收藏中重试。公开网页和上传文件无需连接。</p>
    <p v-if="error" class="warning-text" role="alert">{{ error }}</p>
    <button class="button" :disabled="busy || state?.enabled === false" @click="check">{{ busy ? '正在检查…' : '检查 Edge 连接' }}</button>
    <p v-if="state?.enabled === false" class="subtle">开发者已在公共配置中关闭此功能。</p>
  </section>
</template>
<style scoped>
.browser-connection { padding:24px; margin:24px 0; }.browser-connection h2 { font-size:16px; margin:0 0 6px; }.browser-connection p { font-size:13px; line-height:1.7; overflow-wrap:anywhere; margin:12px 0; }.browser-connection .section-title p { margin:0; color:var(--muted); }.browser-connection .section-title { align-items:flex-start; gap:12px; }.browser-connection code { user-select:all; }
@media(max-width:600px) { .browser-connection { padding:18px; }.browser-connection .section-title { flex-wrap:wrap; } }
</style>
