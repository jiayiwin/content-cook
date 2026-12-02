<script setup>
// 成片自动验收：成片出来之后程序先量一遍（能不能完整解码、规格 / 时长、响度、长静音、黑场、纯色、画面冻结……）。
// 判据全在后端（storyvideo.final_checks），这里只负责：一键跑、逐项摆结果、提示过时。
// 它不替人裁决——不会自动通过，也不拦「成片通过」；所以放在成片审片按钮的正下方，「不通过」的项标红摆在最上面。
import { computed, onMounted, ref, watch } from 'vue'
import { get, post, ep, pollTask } from '../api.js'
import { store, refreshProject } from '../store.js'
import { notice, toast } from '../ui.js'
import { t } from '../i18n.js'

const props = defineProps({ detail: { type: Object, required: true } })

const status = ref(null)
const error = ref('')
const running = ref(false)

const STATUS = { pass: ['通过', 'ok'], warn: ['提醒', 'warn'], fail: ['不通过', 'bad'], skipped: ['没跑', ''] }
const VERDICT = { pass: ['全部通过', 'ok'], warn: ['有提醒', 'warn'], fail: ['有不通过的项', 'bad'], incomplete: ['没跑全', 'warn'] }
const statusLabel = (s) => t((STATUS[s] || STATUS.skipped)[0])
const statusClass = (s) => (STATUS[s] || STATUS.skipped)[1]

const result = computed(() => status.value?.result || null)
const stale = computed(() => !!status.value?.stale)
const rows = computed(() => result.value?.checks || [])
const failed = computed(() => (stale.value ? [] : rows.value.filter((r) => r.status === 'fail')))
// 不通过的排最前，其次提醒、没跑，通过的收在最后
const ORDER = { fail: 0, warn: 1, skipped: 2, pass: 3 }
const sorted = computed(() => [...rows.value].sort((a, b) => (ORDER[a.status] ?? 9) - (ORDER[b.status] ?? 9)))
const verdict = computed(() => VERDICT[result.value?.verdict] || null)
const summary = computed(() => result.value?.summary || {})
const names = computed(() => (status.value?.checks || []).map((c) => c.label).join('、'))
const checkedAt = computed(() => (result.value?.checked_at ? new Date(result.value.checked_at * 1000).toLocaleString() : ''))
const canRun = computed(() => !running.value && !store.gen && status.value?.ffmpeg_ok !== false)

async function load() {
  const id = props.detail?.id
  if (!id) return
  try {
    status.value = await get(`${ep(id)}/final-checks`)
    error.value = ''
  } catch (e) { error.value = e.message }
  // 进页面时验收正好在跑（刚点过、或另一个窗口点的）：接着等它
  if (status.value?.running_task && !running.value) follow(status.value.running_task)
}

async function follow(taskId) {
  const label = t('成片自动验收')
  running.value = true
  store.gen = { text: `${label}…` }
  try {
    const task = await pollTask(taskId, (_t, sec) => { store.gen = { text: t('{label}…已经 {s} 秒（可以切走）', { label, s: sec }) } })
    if (task.status === 'failed') { await notice(t('验收没跑成：') + '\n\n' + task.error); return }
    toast(t('验收完成'))
  } catch (e) { await notice(t('验收没跑成：') + '\n\n' + e.message)
  } finally {
    store.gen = null
    running.value = false
    await load()
    refreshProject().catch(() => {})   // 「不通过」的项要进概览的问题卡
  }
}

async function run() {
  let created
  try { created = await post(`${ep(props.detail.id)}/final-checks`, {}) } catch (e) { await notice(e.message); return }
  await follow(created.task_id)
}

onMounted(load)
// 换项目、成片重出（字节数变了）、合成时顺手验收过一遍（验收时间变了）：重新拉
watch(() => [props.detail?.id, props.detail?.final_size_bytes, props.detail?.final_checks?.checked_at], load)
</script>

<template>
  <div data-test="final-checks-card" style="margin-top:12px;padding-top:10px;border-top:1px solid var(--border)">
    <div class="row between" style="margin-bottom:4px">
      <div>
        <b>{{ $t('自动验收') }}</b>
        <span v-if="verdict && !stale" class="pill" :class="verdict[1]" data-test="final-checks-verdict" style="margin-left:6px">{{ $t(verdict[0]) }}</span>
        <span v-else-if="result && stale" class="pill warn" data-test="final-checks-verdict" style="margin-left:6px">{{ $t('结果过时') }}</span>
        <span v-else-if="status && !result" class="pill" data-test="final-checks-verdict" style="margin-left:6px">{{ $t('还没验收') }}</span>
      </div>
      <button class="btn sm" :disabled="!canRun" data-test="final-checks-run" @click="run">{{ result ? $t('重新验收') : $t('开始验收') }}</button>
    </div>

    <p v-if="failed.length" class="bad" data-test="final-checks-alert" style="margin:6px 0;font-weight:600">
      {{ $t('自动验收有 {n} 项不通过：{labels}。要不要放行仍由你决定——它不会替你点「成片通过」，也不会拦你。', { n: failed.length, labels: failed.map((r) => r.label).join('、') }) }}
    </p>
    <p v-if="result && stale" class="hint warn" data-test="final-checks-stale">{{ status.note || $t('结果过时了——重新验收一次') }}</p>
    <p v-if="status && status.ffmpeg_ok === false" class="hint warn" data-test="final-checks-noffmpeg">{{ $t('没有找到 ffmpeg / ffprobe，验收跑不了（界面顶部有下载提示）。') }}</p>
    <p v-if="error" class="hint bad" data-test="final-checks-error">{{ error }}</p>

    <p v-if="!result" class="hint" data-test="final-checks-empty">
      {{ $t('成片交给人看之前，先让程序量一遍：{names}。本机 ffmpeg 检查，不花钱、不联网；它不替你裁决。', { names }) }}
    </p>
    <template v-else>
      <p class="hint" data-test="final-checks-summary">
        {{ $t('{total} 项：通过 {pass} · 提醒 {warn} · 不通过 {fail} · 没跑 {skipped}', { total: summary.total ?? rows.length, pass: summary.pass ?? 0, warn: summary.warn ?? 0, fail: summary.fail ?? 0, skipped: summary.skipped ?? 0 }) }}
        <span v-if="summary.skipped"> · {{ $t('没跑的项不算通过') }}</span>
        <span v-if="checkedAt"> · {{ $t('{time} 验收，用时 {s} 秒', { time: checkedAt, s: Number(result.elapsed_seconds || 0).toFixed(1) }) }}</span>
      </p>
      <table class="tbl" style="width:100%;margin-top:4px" :style="stale ? 'opacity:.6' : ''">
        <tbody>
          <tr v-for="r in sorted" :key="r.id" :data-test="`final-check-${r.id}`">
            <td style="white-space:nowrap;vertical-align:top;width:1%"><span class="pill" :class="statusClass(r.status)">{{ statusLabel(r.status) }}</span></td>
            <td style="white-space:nowrap;vertical-align:top;width:1%"><b>{{ r.label }}</b></td>
            <td>
              <div :class="r.status === 'fail' ? 'bad' : ''">{{ r.message }}</div>
              <ul v-if="(r.notes || []).length" style="margin:2px 0 0 16px">
                <li v-for="(n, i) in r.notes" :key="i" class="hint">{{ n }}</li>
              </ul>
              <div v-if="r.hint" class="hint">→ {{ r.hint }}</div>
            </td>
          </tr>
        </tbody>
      </table>
    </template>
  </div>
</template>
