import { reactive } from 'vue'

/** 会话内草稿：包含 File 与幂等键，切页保留，刷新/关闭即丢弃；不写浏览器存储。 */
export const captureDraft = reactive({
  text: '', title: '', notes: '', purpose: 'auto', files: [] as File[], excluded: [] as string[],
  submissionKey: crypto.randomUUID(),
})
export function clearCaptureDraft() {
  Object.assign(captureDraft, { text: '', title: '', notes: '', purpose: 'auto', files: [], excluded: [],
    submissionKey: crypto.randomUUID() })
}
