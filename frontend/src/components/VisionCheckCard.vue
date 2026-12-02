<script setup>
// 看帧自检卡：挂在共用的模型审稿卡（ModelReviewCard）上——成本确认、起任务、轮询、过时横幅、接上在跑的任务都是它的，
// 这里只管自检自己的东西：检哪一道（首帧 / 视频）、这次检哪几镜、结果怎么摆。
//
// 两种用法：
// - 镜头列表（不给 shotId）：整批入口。「检没检过的（N 镜）」只检没检过 / 已过时 / 上次没检成的，「全部重检（M 镜）」是有图的都重来；
//   结果区只列有不符或没检成的镜，镜号链到镜头页。
// - 镜头页侧栏（给 shotId，gate 固定）：这一镜的逐条结果 + 「检这一镜」。
//
// 一镜一次请求：确认框里的成本说明来自接口算好的那句（「发 N 次文本模型请求（N 镜，一镜一次，带图）」/ 本机来源「不花钱」），
// POST 时把确认框对应的那几镜原样传回去，发出去的请求数不会比确认的多。结果只摆出来：不记重拍，不改审片裁决。
import { computed, ref, watch } from 'vue'
import { store } from '../store.js'
import { t } from '../i18n.js'
import ModelReviewCard from './ModelReviewCard.vue'

const props = defineProps({
  gate: { type: String, default: '' },      // 固定检哪一道（frames / videos）；空 = 卡上自己切
  shotId: { type: String, default: '' },    // 只管这一镜；空 = 整集
  refreshKey: { type: String, default: '' }, // 父页面看到这一镜的自检状态变了（图重出、别处刚检完）就换个值，卡重新拉一次
})
const card = ref(null)
// 自己正在跑的时候不拉：跑完它自己会拉
watch(() => props.refreshKey, () => { if (card.value && !card.value.running) card.value.load() })

const GATES = { frames: '首帧', videos: '视频' }
const OUTCOMES = { pass: '对上了', fail: '不符', unsure: '看不出' }
const LABELS = {
  run: '开始自检', rerun: '重新检', confirm: '开始自检', running: '自检中…', runningFor: '自检中…已经 {s} 秒（可以切走）',
  failed: '看帧自检失败：', done: '看帧自检完成', stale: '图重出过或声明改过，自检结果过时', empty: '还没检过',
}
const HINT = '让能看图的文本模型按程序出的核对单看每一镜：出场人数、声明的可读文字、有没有不该出现的字、先不揭示的东西露没露、景别视角是不是反了。模型只说看到了什么，对不对由程序和你的声明比。'
const CONFIRM = '看帧自检（{what}）：{note}。\n\n模型按核对单逐条看图作答，程序再拿答案和你的声明比对。结果只摆出来给你看——不记重拍，不改任何审片裁决。'
const FOOTER = '这是模型看图的判断，会看错；「看不出」不算问题。重拍与否由你在审片里决定。'
const ACTIVE = 'background:var(--accent-bg);border-color:var(--accent);color:var(--accent-strong)'

const picked = ref(props.gate || 'frames')
const gate = computed(() => props.gate || picked.value)
const query = computed(() => `?gate=${gate.value}` + (props.shotId ? `&shot=${encodeURIComponent(props.shotId)}` : ''))
const EMPTY = { shots: [], cost_note: '' }
const plan = (data, name) => (Array.isArray(data?.plans?.[name]?.shots) ? data.plans[name] : EMPTY)
// 这次 run：把确认框对应的那几镜原样发回去（only_pending=false：范围已经由镜号定死了）
const optsFor = (p) => ({ body: { gate: gate.value, shots: p.shots, only_pending: false }, note: p.cost_note, vars: { what: t(GATES[gate.value]) } })
// 过时横幅上的「重新检」：有待检的就检待检的，没有就全部重检
const runOptions = (data) => optsFor(plan(data, 'pending').shots.length ? plan(data, 'pending') : plan(data, 'all'))
const progress = (task) => (task?.progress?.total ? t('自检中…已检 {done}/{total} 镜（可以切走）', task.progress) : '')
const rows = (data) => (Array.isArray(data?.shots) ? data.shots : [])
const flagged = (data) => rows(data).filter(r => r.status === 'problems' || r.status === 'failed')
const fails = (row) => (row.items || []).filter(i => i.outcome === 'fail')
const one = (data) => rows(data).find(r => r.id === props.shotId) || null
const stamp = (model, sec) => [model, sec ? new Date(sec * 1000).toLocaleString() : ''].filter(Boolean).join(' · ')
const frameTimes = (row) => (row.images || []).filter(i => typeof i.at === 'number').map(i => `${i.at}s`).join(' / ')
</script>

<template>
  <ModelReviewCard ref="card" :key="`${gate}:${shotId}`" title="看帧自检" path="vision-check" :query="query" :group-labels="{}" test-prefix="vision-check"
                   :name="$t(GATES[gate])" :hint="shotId ? '' : HINT" :confirm-text="CONFIRM" :footer="FOOTER" :labels="LABELS"
                   :run-options="runOptions" :progress="progress">
    <template #actions="{ run, running, data }">
      <span class="row" style="gap:6px">
        <template v-if="!props.gate">
          <button v-for="(name, id) in GATES" :key="id" class="btn sm" :style="gate === id ? ACTIVE : ''" :disabled="running"
                  @click="picked = id" :data-test="`vision-check-gate-${id}`">{{ $t(name) }}</button>
        </template>
        <button v-if="shotId" class="btn sm primary" :disabled="running || !!data?.blocked || !plan(data, 'all').shots.length" @click="run(optsFor(plan(data, 'all')))"
                data-test="vision-check-run">{{ one(data)?.checked_at ? $t('重新检这一镜') : $t('检这一镜') }}</button>
        <template v-else>
          <button class="btn sm primary" :disabled="running || !!data?.blocked || !plan(data, 'pending').shots.length" @click="run(optsFor(plan(data, 'pending')))"
                  data-test="vision-check-run">{{ $t('检没检过的（{n} 镜）', { n: plan(data, 'pending').shots.length }) }}</button>
          <button class="btn sm" :disabled="running || !!data?.blocked || !plan(data, 'all').shots.length" @click="run(optsFor(plan(data, 'all')))"
                  data-test="vision-check-run-all">{{ $t('全部重检（{n} 镜）', { n: plan(data, 'all').shots.length }) }}</button>
        </template>
      </span>
    </template>

    <template #result="{ data, review, running }">
      <!-- 镜头页：这一镜的逐条结果 -->
      <template v-if="shotId">
        <template v-if="one(data)">
          <p v-if="one(data).status === 'none'" class="hint small" data-test="vision-check-empty">{{ $t('这一镜还没检过') }}</p>
          <p v-else-if="one(data).status === 'no_items'" class="hint small" data-test="vision-check-empty">{{ $t('这一镜没有能在图上核对的声明') }}</p>
          <p v-else-if="one(data).status === 'stale'" class="hint small" data-test="vision-check-empty">{{ $t('上次的结果对不上现在的图或声明，不再显示') }}</p>
          <p v-else-if="one(data).status === 'failed'" class="small warn" data-test="vision-check-error">{{ $t('上次没检成：') }}{{ one(data).error }}</p>
          <template v-else-if="one(data).items?.length">
            <p class="hint small" style="margin:4px 0" data-test="vision-check-meta">{{ stamp(one(data).model, one(data).checked_at) }}<template v-if="frameTimes(one(data))"> · {{ $t('看的是视频里这几帧：') }}{{ frameTimes(one(data)) }}</template></p>
            <div v-for="it in one(data).items" :key="it.id" class="small" style="margin:5px 0" data-test="vision-check-item">
              <span class="pill small" :class="it.outcome === 'fail' ? 'bad' : it.outcome === 'pass' ? 'ok' : ''">{{ $t(OUTCOMES[it.outcome] || it.outcome) }}</span> {{ it.label }}
              <div v-if="it.outcome === 'fail'" style="margin-top:2px" data-test="vision-check-fail">{{ it.message }}</div>
              <template v-else>
                <div v-if="it.observed" class="hint" style="margin-top:2px">{{ $t('模型看到：') }}{{ it.observed }}</div>
                <div v-if="it.why" class="hint" style="margin-top:2px">{{ $t('依据：') }}{{ it.why }}</div>
              </template>
            </div>
            <p v-if="one(data).stats?.missing || one(data).stats?.dropped" class="hint small" data-test="vision-check-skipped">{{ $t('模型漏答 {missing} 条，另有 {dropped} 条回答不合格被丢掉', one(data).stats) }}</p>
          </template>
        </template>
      </template>
      <!-- 镜头列表：整批的概况 + 有不符 / 没检成的镜 -->
      <template v-else>
        <p v-if="review" class="hint small" style="margin:6px 0" data-test="vision-check-meta">
          {{ stamp(review.model, review.created_at) }} · {{ $t('检过 {checked} 镜，{fails} 处不符', { checked: review.checked, fails: review.fail_count }) }}
          <template v-if="review.failed"> · {{ $t('{n} 镜没检成', { n: review.failed }) }}</template>
          <template v-if="review.stale"> · {{ $t('{n} 镜的结果过时', { n: review.stale }) }}</template>
        </p>
        <p v-else-if="!running" class="hint small" data-test="vision-check-empty">{{ $t('还没检过') }}</p>
        <div v-for="row in flagged(data)" :key="row.id" class="small" style="margin:6px 0" data-test="vision-check-shot">
          <router-link :to="`/drama/p/${store.projectId}/shots/${row.id}`" class="pill mono" :class="row.status === 'failed' ? 'warn' : 'bad'">{{ row.id }}</router-link>
          <div v-if="row.status === 'failed'" class="warn" style="margin-top:2px" data-test="vision-check-error">{{ $t('没检成：') }}{{ row.error }}</div>
          <div v-for="it in fails(row)" :key="it.id" style="margin-top:2px" data-test="vision-check-fail">{{ it.message }}</div>
        </div>
        <p v-if="review && review.checked && !flagged(data).length" class="small ok" data-test="vision-check-clean">{{ $t('检过的镜里没发现和声明不符的地方') }}</p>
      </template>
    </template>
  </ModelReviewCard>
</template>
