<script setup>
// 新建选题（docs/topics-spec.md §6）：从本机缓存的热点里勾一条或几条（也可以一条不勾、只写一个想法）→
// 「出选题卡」= 先把卡存下来（不花钱），再发 1 次文本模型请求出角度；「只存下」= 不调用模型，角度自己手写。
// 打开这一页只读本机缓存，不联网；要新的热点得自己点「刷新热点」并确认。
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { store, withBusy } from '../../store.js'
import { confirm, notice } from '../../ui.js'
import { t } from '../../i18n.js'
import { relTime } from '../../tasks.js'
import {
  loadTrends, loadOptions, refreshTrends, fetchConfirmText, freeLine, createTopic, runTopicTask, topicRoute,
  safeUrl, fmtHeat, STATE_LABELS, STATE_CLASS,
} from '../../topics.js'

const router = useRouter()
const groups = ref([])
const loaded = ref(false)
const picked = reactive({})          // `${source}/${id}` → true
const form = reactive({ title: '', idea: '', note: '', language: 'zh', count: 4 })
const limits = ref({ count: [2, 6], default_count: 4, trends: 12 })
const costNote = ref('')
const costFree = ref(false)
const status = ref('')
const busy = computed(() => !!store.gen)

const keyOf = (g, item) => `${g.source}/${item.id}`
const picks = computed(() => {
  const out = []
  for (const g of groups.value) for (const item of g.items || []) if (picked[keyOf(g, item)]) out.push({ source: g.source, id: item.id })
  return out
})
const hasSources = computed(() => groups.value.length > 0)
const hasItems = computed(() => groups.value.some(g => (g.items || []).length))
const canGo = computed(() => picks.value.length > 0 || !!form.idea.trim())

async function reload() {
  try { const r = await loadTrends(); groups.value = r?.groups || [] } catch { groups.value = [] }
  loaded.value = true
  // 刷新之后旧的勾选可能已经不在缓存里了：只留还在的
  const alive = new Set(groups.value.flatMap(g => (g.items || []).map(item => keyOf(g, item))))
  for (const key of Object.keys(picked)) if (!alive.has(key)) delete picked[key]
}
onMounted(async () => {
  const options = await loadOptions()
  limits.value = options.limits
  form.count = options.limits.default_count
  costNote.value = options.cost_note
  costFree.value = !!options.cost_free
  await reload()
})

function toggle(g, item, event) {
  const key = keyOf(g, item)
  if (event.target.checked && picks.value.length >= limits.value.trends) {
    event.target.checked = false
    status.value = t('一张选题卡最多带 {n} 条热点', { n: limits.value.trends })
    return
  }
  status.value = ''
  if (event.target.checked) picked[key] = true
  else delete picked[key]
}

async function refresh() {
  if (!await confirm(fetchConfirmText(groups.value.length), { confirmLabel: t('刷新') })) return
  await refreshTrends()
  await reload()
}

function body() {
  const out = { idea: form.idea.trim(), note: form.note.trim(), language: form.language, picks: picks.value }
  if (form.title.trim()) out.title = form.title.trim()
  return out
}

async function create(andGenerate) {
  if (!canGo.value) { status.value = t('先勾一条热点，或者写一个想法'); return }
  if (andGenerate) {
    const ok = await confirm(
      t('这会先把选题卡存下来（不花钱），再发 1 次文本模型请求，出 {n} 个切入角度并分项打分。模型返回的内容没通过校验也不会自动重试。继续？', { n: form.count })
        + freeLine(costFree.value),
      { confirmLabel: t('出选题卡'), localRole: 'text' })
    if (!ok) return
  }
  status.value = t('创建中…')
  let created = null
  await withBusy(async () => {
    try { created = await createTopic(body()); status.value = '' }
    catch (e) { status.value = t('失败：{msg}', { msg: e.message }); await notice(e.message) }
  })
  if (!created) return
  router.push(topicRoute(created.id))
  if (andGenerate) await runTopicTask(created.id, { count: Number(form.count) })
}
</script>

<template>
  <div class="page narrow" data-test="topics-new-page">
    <h2 style="font-size:20px">{{ $t('新建选题') }}</h2>
    <p class="hint">{{ $t('勾几条你想蹭的热点，或者直接写一个想法（两样都有更好）。存下来不花钱；让模型出角度才发请求。') }}</p>

    <div class="card" data-test="trend-picker">
      <div class="row between">
        <h3>{{ $t('热点（本机缓存）') }} <span class="hint">{{ $t('已勾 {n}/{max}', { n: picks.length, max: limits.trends }) }}</span></h3>
        <div class="row">
          <router-link class="btn sm" to="/topics/sources">{{ $t('管理来源') }}</router-link>
          <button v-if="hasSources" class="btn sm" :disabled="busy" data-test="trends-refresh" @click="refresh">{{ $t('刷新热点') }}</button>
        </div>
      </div>
      <div v-if="store.gen" class="status">{{ store.gen.text }}</div>
      <div v-if="loaded && !hasSources" class="hint" data-test="trends-no-sources">
        {{ $t('还没有配置热点来源。') }}<router-link to="/topics/sources">{{ $t('去「热点来源」添加一条 →') }}</router-link>{{ $t('不配也行：下面直接写想法。') }}
      </div>
      <div v-else-if="loaded && !hasItems" class="hint" data-test="trends-empty">{{ $t('来源配好了，但还没抓过——点「刷新热点」（会联网，不花钱）。') }}</div>
      <div v-for="g in groups" :key="g.source" style="margin-top:10px" data-test="trend-group">
        <div class="row" style="gap:6px">
          <b>{{ g.name }}</b>
          <span class="pill" :class="STATE_CLASS[g.state]" data-test="trend-state">{{ $t(STATE_LABELS[g.state] || g.state) }}</span>
          <span v-if="g.fetched_at" class="hint small">{{ $t('抓于 {when}', { when: relTime(g.fetched_at) }) }}</span>
        </div>
        <div v-if="g.error" class="hint small" style="color:var(--bad)" data-test="trend-error">{{ g.error }}</div>
        <label v-for="item in g.items" :key="item.id" class="row small" style="gap:8px;align-items:flex-start;padding:4px 0;flex-wrap:nowrap" data-test="trend-item">
          <input type="checkbox" :checked="!!picked[keyOf(g, item)]" data-test="trend-check" @change="toggle(g, item, $event)" />
          <span style="flex:1;min-width:0">
            <span data-test="trend-title">{{ item.title }}</span>
            <span v-if="fmtHeat(item)" class="pill" style="margin-left:6px">{{ $t('热度 {v}', { v: fmtHeat(item) }) }}</span>
            <a v-if="safeUrl(item.url)" :href="safeUrl(item.url)" target="_blank" rel="noopener noreferrer" class="hint" style="margin-left:6px" data-test="trend-link">{{ $t('原文 ↗') }}</a>
            <div v-if="item.summary" class="hint small">{{ item.summary }}</div>
          </span>
        </label>
      </div>
    </div>

    <div class="card">
      <h3>{{ $t('你的想法') }}</h3>
      <div class="field">
        <label>{{ $t('想做什么（可以只写这个，不勾热点）') }}</label>
        <textarea v-model="form.idea" data-test="topic-idea" :placeholder="$t('例如：想做一条 20 秒的竖屏短片，主角最好不是人')"></textarea>
      </div>
      <div class="grid2">
        <div class="field"><label>{{ $t('标题（可选，不填就用想法的第一行）') }}</label><input v-model="form.title" data-test="topic-title" /></div>
        <div class="field"><label>{{ $t('额外要求（可选，会进提示词）') }}</label><input v-model="form.note" data-test="topic-note" :placeholder="$t('例如：不要真人，竖屏，30 秒以内')" /></div>
        <div class="field">
          <label>{{ $t('出几个角度（{lo}–{hi}）', { lo: limits.count[0], hi: limits.count[1] }) }}</label>
          <input v-model.number="form.count" type="number" :min="limits.count[0]" :max="limits.count[1]" data-test="topic-count" />
        </div>
        <div class="field">
          <label>{{ $t('角度用什么语言写') }}</label>
          <select v-model="form.language" data-test="topic-language"><option value="zh">{{ $t('中文') }}</option><option value="en">English</option></select>
        </div>
      </div>
    </div>

    <div class="row" style="margin-top:10px">
      <button class="btn spend" :disabled="busy" data-test="topic-generate" @click="create(true)">{{ $t('出选题卡（发 1 次文本模型请求）') }}</button>
      <button class="btn" :disabled="busy" data-test="topic-save-only" @click="create(false)">{{ $t('只存下，不调用模型') }}</button>
      <button class="btn" @click="router.push('/topics')">{{ $t('取消') }}</button>
      <span v-if="status" class="status" data-test="topic-status">{{ status }}</span>
    </div>
    <p v-if="costNote" class="hint" style="margin-top:6px" data-test="topic-cost-note">{{ costNote }}{{ $t('；模型给的热度和新意是它的判断，不是数据。') }}</p>
  </div>
</template>
