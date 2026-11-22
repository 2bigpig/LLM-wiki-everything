<script setup lang="ts">
import CaptureForm from './CaptureForm.vue'
</script>

<template>
  <div class="capture-page">
    <div class="page-heading"><div><span class="eyebrow">留住当下</span><h1>记录内容</h1><p>想法、链接、截图和文件，一起留下</p></div></div>
    <CaptureForm />
    <p class="capture-draft-note">切换页面可继续当前草稿，刷新或关闭页面后不保留</p>
  </div>
</template>
