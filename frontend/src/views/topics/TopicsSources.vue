<script setup>
// 热点来源（docs/topics-spec.md §1 §6）：我的来源（状态 / 上次抓取 / 条数 / 失败原因）、添加（RSS / JSON + 字段映射 / 插件采集器）、
// 随包的示例来源（要自己点「添加」，每条都带同一句声明）。
// 这一页自己不联网：打开、添加、删除都只动本机的来源表；只有点「刷新」并确认之后才会向来源发请求。
import { computed, onMounted, reactive, ref } from 'vue'
import { store, withBusy } from '../../store.js'
import { confirm, notice, toast } from '../../ui.js'
import { t, isEn } from '../../i18n.js'
import { relTime } from '../../tasks.js'
import {
  loadSources, addSource, addSample, deleteSource, refreshTrends, fetchConfirmText, loc,
  SOURCE_KINDS, STATE_LABELS, STATE_CLASS, MAPPING_FIELDS, DISCLAIMER,
} from '../../topics.js'

const data = ref(null)
const status = ref('')
const blank = () => ({ name: '', kind: 'rss', url: '', collector: '', mapping: { items: '', title: '', url: '', heat: '', time: '', summary: '' } })
const form = reactive(blank())

const sources = computed(() => data.value?.sources || [])
const samples = computed(() => data.value?.samples?.samples || [])
const disclaimer = computed(() => (isEn() && data.value?.samples?.disclaimer_en) || data.value?.samples?.disclaimer || t(DISCLAIMER))
const collectors = computed(() => data.value?.collectors || [])
const limits = computed(() => data.value?.limits || { sources: 20, items: 50, megabytes: 2, fresh_hours: 6, min_interval: 60 })
const kinds = computed(() => Object.keys(SOURCE_KINDS).filter(k => k !== 'plugin' || collectors.value.length))
const busy = computed(() => !!store.gen)

async function reload() {
  try { data.value = await loadSources() } catch (e) { await notice(e.message) }
}
onMounted(reload)

async function submit() {
  const body = { name: form.name.trim(), kind: form.kind }
  if (form.kind === 'plugin') body.collector = form.collector
  else body.url = form.url.trim()
  if (form.kind === 'json') body.mapping = Object.fromEntries(Object.entries(form.mapping).map(([k, v]) => [k, String(v || '').trim()]).filter(([, v]) => v))
  status.value = ''
  await withBusy(async () => {
    try {
      data.value = await addSource(body)
      Object.assign(form, blank())
      toast(t('已添加。还没有抓取——点「刷新」才会联网'))
    } catch (e) { status.value = e.message }
  })
}

async function useSample(s) {
  await withBusy(async () => {
    try {
      const r = await addSample(s.id)
      data.value = r
      toast(r.created ? t('已添加「{name}」。还没有抓取——点「刷新」才会联网', { name: loc(s) }) : t('「{name}」已经在你的来源里了', { name: loc(s) }))
    } catch (e) { await notice(e.message) }
  })
}

async function remove(s) {
  if (!await confirm(t('删掉来源「{name}」？它抓过的热点缓存也一起清掉；已经存进选题卡的热点不受影响。', { name: s.name }), { confirmLabel: t('删除'), danger: true })) return
  await withBusy(async () => {
    try { data.value = await deleteSource(s.id) } catch (e) { await notice(e.message) }
  })
}

// 刷新：先确认「发几次联网请求、不花钱」，确认了才发
async function refresh(ids = null) {
  const n = ids ? ids.length : sources.value.length
  if (!n) { await notice(t('还没有来源——先在下面添加一条')); return }
  if (!await confirm(fetchConfirmText(n), { confirmLabel: t('刷新') })) return
  await refreshTrends(ids)
  await reload()
}
</script>

<template>
  <div class="page narrow" data-test="topics-sources">
    <div class="row between" style="margin-bottom:12px">
      <div>
        <h2 style="font-size:20px">🛰 {{ $t('热点来源') }}</h2>
        <p class="hint">{{ $t('来源由你自己配置，存在这台电脑上。这里不会自动刷新、也不会在后台定时抓：只有你点了「刷新」并确认之后才联网，每条来源发 1 次请求。') }}</p>
      </div>
      <div class="row">
        <router-link class="btn" to="/topics/new">{{ $t('去挑热点 →') }}</router-link>
        <button class="btn primary" :disabled="busy || !sources.length" data-test="sources-refresh-all" @click="refresh()">{{ $t('刷新全部') }}</button>
      </div>
    </div>
    <div v-if="store.gen" class="status" style="margin-bottom:8px">{{ store.gen.text }}</div>

    <div class="card" data-test="sources-mine">
      <h3>{{ $t('我的来源') }} <span class="hint">{{ sources.length }}/{{ limits.sources }}</span></h3>
      <div v-if="!sources.length" class="hint" data-test="sources-empty">{{ $t('还没有来源。可以从下面的示例里添加，或者自己填一条 RSS 订阅 / JSON 接口。') }}</div>
      <div v-for="s in sources" :key="s.id" class="row between" style="padding:8px 0;border-top:1px solid var(--border)" data-test="source-row">
        <span style="flex:1;min-width:0">
          <b>{{ s.name }}</b>
          <span class="pill">{{ $t(SOURCE_KINDS[s.kind] || s.kind) }}</span>
          <span class="pill" :class="STATE_CLASS[s.state]" data-test="source-state">{{ $t(STATE_LABELS[s.state] || s.state) }}</span>
          <div class="hint mono small">{{ s.kind === 'plugin' ? s.collector : s.url }}</div>
          <div v-if="s.kind === 'plugin' && s.collector_loaded === false" class="hint small bad">{{ $t('提供这个采集器的插件没有加载') }}</div>
          <div v-if="s.fetched_at" class="hint small">{{ $t('上次抓到 {n} 条 · {when}', { n: s.count, when: relTime(s.fetched_at) }) }}</div>
          <div v-if="s.error" class="hint small" style="color:var(--bad)" data-test="source-error">{{ s.error }}</div>
        </span>
        <span class="row">
          <button class="btn sm" :disabled="busy" data-test="source-refresh" @click="refresh([s.id])">{{ $t('刷新') }}</button>
          <button class="btn sm" data-test="source-delete" @click="remove(s)">{{ $t('删除') }}</button>
        </span>
      </div>
    </div>

    <div class="card" data-test="sources-add">
      <h3>{{ $t('添加来源') }}</h3>
      <div class="grid2">
        <div class="field"><label>{{ $t('名字') }}</label><input v-model="form.name" data-test="source-name" :placeholder="$t('如「科技订阅」')" /></div>
        <div class="field">
          <label>{{ $t('种类') }}</label>
          <select v-model="form.kind" data-test="source-kind"><option v-for="k in kinds" :key="k" :value="k">{{ $t(SOURCE_KINDS[k]) }}</option></select>
        </div>
        <div v-if="form.kind !== 'plugin'" class="field span2">
          <label>{{ $t('地址（只接受 http / https 的公网地址；不能带账号密码）') }}</label>
          <input v-model="form.url" data-test="source-url" placeholder="https://" />
        </div>
        <div v-else class="field span2">
          <label>{{ $t('采集器（由插件提供）') }}</label>
          <select v-model="form.collector" data-test="source-collector">
            <option value="">{{ $t('（选一个）') }}</option>
            <option v-for="c in collectors" :key="c.id" :value="c.id">{{ c.label }}（{{ c.plugin }}）</option>
          </select>
        </div>
      </div>
      <div v-if="form.kind === 'json'" data-test="source-mapping">
        <p class="hint" style="margin-bottom:6px">{{ $t('字段映射：用点分路径说清楚每一样在返回的 JSON 里的位置（如 data.list、stat.view）。') }}</p>
        <div class="grid2">
          <div v-for="f in MAPPING_FIELDS" :key="f.key" class="field">
            <label>{{ $t(f.label) }}</label>
            <input v-model="form.mapping[f.key]" :data-test="`mapping-${f.key}`" :placeholder="f.placeholder" />
          </div>
        </div>
      </div>
      <div class="row">
        <button class="btn primary" data-test="source-add" @click="submit">{{ $t('添加') }}</button>
        <span class="hint">{{ $t('添加只是登记，不会联网。') }}</span>
      </div>
      <div v-if="status" class="note bad" style="margin-top:8px" data-test="source-add-error">{{ status }}</div>
    </div>

    <div class="card" data-test="sources-samples">
      <h3>{{ $t('示例来源') }}</h3>
      <div class="note" data-test="samples-disclaimer">⚠ {{ disclaimer }}{{ $t('——这些都不是默认开启的来源，要用哪条自己点「添加」。') }}</div>
      <div v-for="s in samples" :key="s.id" class="row between" style="padding:8px 0;border-top:1px solid var(--border)" data-test="sample-row">
        <span style="flex:1;min-width:0">
          <b>{{ loc(s) }}</b> <span class="pill">{{ $t(SOURCE_KINDS[s.kind] || s.kind) }}</span>
          <div class="hint mono small">{{ s.url }}</div>
          <div class="hint small">{{ loc(s, 'note', 'note_en') }}</div>
          <div class="hint small">{{ disclaimer }}</div>
        </span>
        <button class="btn sm" :disabled="s.added" data-test="sample-add" @click="useSample(s)">{{ s.added ? $t('已添加') : $t('添加') }}</button>
      </div>
    </div>

    <div class="card">
      <h3>{{ $t('这里做了什么限制') }}</h3>
      <p class="hint">{{ $t('每条来源最多留 {items} 条、响应最多读 {mb} MB、同一条来源 {sec} 秒内不重复抓；抓到的标题和摘要只当文字显示，链接只留 http / https；地址指向本机或内网的一律拒绝。抓过 {hours} 小时之后标「过期」，但不会自动重抓。别的来源形状可以写成插件（docs/plugins.md）。',
        { items: limits.items, mb: limits.megabytes, sec: limits.min_interval, hours: limits.fresh_hours }) }}</p>
    </div>
  </div>
</template>
