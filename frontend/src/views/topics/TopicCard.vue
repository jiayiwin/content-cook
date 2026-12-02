<script setup>
// 选题卡（docs/topics-spec.md §6）：想法与热点快照、出角度（1 次文本模型请求，只追加）、逐个角度的分项分与理由、
// 手改 / 手写 / 删角度、归档标记、「用这个选题起草」。
//
// 分数怎么显示：分项分可以手改；**总分和结论是后端按权重合成的**（详情里每个角度带 total / verdict），前端不自己算——
// 改过分数、还没保存的角度显示「保存后重算」。模型给的分标「模型判断」，人改过的标「手改」。
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { store, withBusy } from '../../store.js'
import { confirm, notice, toast } from '../../ui.js'
import { t } from '../../i18n.js'
import {
  loadOptions, saveTopic, runTopicTask, handoffLocation, freeLine, specBody, safeUrl, fmtHeat, loc, verdictName, gateReason,
  SCORER_LABELS, VERDICT_CLASS,
} from '../../topics.js'

const router = useRouter()
const s = computed(() => store.topic)
const d = computed(() => store.topicDetail)
const options = ref(null)
const draft = reactive({ idea: '', note: '', angles: [] })
const dirty = ref(false)
const gen = reactive({ count: 4, note: '' })
const error = ref('')

const scoring = computed(() => options.value?.scoring || { dimensions: [], stages: [], scale: { min: 1, max: 5 }, verdicts: [] })
const dims = computed(() => scoring.value.dimensions || [])
const scale = computed(() => {
  const { min, max } = scoring.value.scale || { min: 1, max: 5 }
  return Array.from({ length: max - min + 1 }, (_, i) => min + i)
})
const weightSum = computed(() => dims.value.reduce((sum, x) => sum + Number(x.weight || 0), 0) || 1)
const limits = computed(() => options.value?.limits || { count: [2, 6], default_count: 4, points: 6 })
const formats = computed(() => options.value?.formats || [])
const busy = computed(() => !!d.value?.busy?.draft || !!store.gen)
const rowsById = computed(() => Object.fromEntries((d.value?.angles || []).map(a => [a.id, a])))
const stageOf = (id) => (scoring.value.stages || []).find(x => x.id === id) || null

function sync() {
  if (!s.value) return
  draft.idea = s.value.idea || ''
  draft.note = s.value.note || ''
  draft.angles = JSON.parse(JSON.stringify(s.value.angles || [])).map(a => ({
    ...a, pointsText: (a.points || []).join('\n'), scores: { ...(a.scores || {}) }, reasons: { ...(a.reasons || {}) },
    scored_by: { ...(a.scored_by || {}) }, scoresDirty: false,
  }))
  dirty.value = false
  error.value = ''
}
watch(s, () => { if (!dirty.value) sync() }, { immediate: true })
onMounted(async () => { options.value = await loadOptions(); gen.count = options.value.limits.default_count })

const touch = () => { dirty.value = true }
function setScore(angle, dim, value) {
  if (value === '' || value === null) { delete angle.scores[dim]; delete angle.scored_by[dim] }
  else { angle.scores[dim] = Number(value); angle.scored_by[dim] = 'hand' }
  angle.scoresDirty = true
  touch()
}

function nextAngleId() {
  const numbers = draft.angles.map(a => /^A(\d+)$/.exec(a.id)).filter(Boolean).map(m => Number(m[1]))
  return `A${Math.max(0, ...numbers) + 1}`
}
function addAngle() {
  draft.angles.push({ id: nextAngleId(), title: '', hook: '', points: [], pointsText: '', format: 'either', stage: 'unknown', scores: {}, reasons: {},
    scored_by: {}, why: '', risk: '', source: 'hand', created_at: null, scoresDirty: true })
  touch()
}
async function dropAngle(angle) {
  if (!await confirm(t('删掉角度「{name}」？保存之后就找不回来了。', { name: angle.title || angle.id }), { confirmLabel: t('删除'), danger: true })) return
  draft.angles = draft.angles.filter(a => a !== angle)
  touch()
}

function payload(extra = {}) {
  const angles = draft.angles.map(({ pointsText, scoresDirty: _dirty, ...a }) => ({
    ...a, points: String(pointsText || '').split('\n').map(x => x.trim()).filter(Boolean),
  }))
  return { ...specBody(s.value), idea: draft.idea, note: draft.note, angles, ...extra }
}

async function save(extra = {}) {
  error.value = ''
  let ok = false
  await withBusy(async () => {
    try { await saveTopic(payload(extra)); dirty.value = false; sync(); ok = true; toast(t('已保存')) }
    catch (e) { error.value = e.message }
  })
  return ok
}

async function toggleArchived() {
  await save({ archived: !s.value.archived })
}

async function generate() {
  if (dirty.value && !(await save())) return     // 出角度是往盘上那一份追加：没保存的改动先存，免得两边对不上
  const ok = await confirm(
    t('这会发 1 次文本模型请求，再出 {n} 个切入角度并分项打分，追加在后面；现有的角度一个不动。模型返回的内容没通过校验也不会自动重试。继续？', { n: gen.count })
      + freeLine(d.value?.cost_free),
    { confirmLabel: t('出角度'), localRole: 'text' })
  if (!ok) return
  const body = { count: Number(gen.count) }
  if (gen.note.trim()) body.note = gen.note.trim()
  await runTopicTask(s.value.id, body)
}

// 用这个选题起草：只带着选题跳到新建页预填，不发起任何请求。有没保存的改动先存（预填内容是后端按盘上那一份拼的）
async function handoff(target, angle) {
  if (dirty.value && !(await save())) return
  if (!angle.title.trim()) { await notice(t('这个角度还没有标题，先填上再带去起草')); return }
  router.push(handoffLocation(target, s.value.id, angle.id))
}
</script>

<template>
  <div class="ws-content" v-if="s">
    <div class="ws-center" style="max-width:900px" data-test="topic-card">
      <div class="card">
        <div class="row between">
          <h3>{{ $t('想法与热点') }}</h3>
          <div class="row">
            <button class="btn sm" data-test="topic-archive-toggle" @click="toggleArchived">{{ s.archived ? $t('取消归档') : $t('归档这张卡') }}</button>
            <button class="btn primary sm" :disabled="!dirty || busy" data-test="topic-save" @click="save()">{{ $t('保存改动') }}</button>
          </div>
        </div>
        <div class="field"><label>{{ $t('想法') }}</label><textarea v-model="draft.idea" data-test="card-idea" @input="touch"></textarea></div>
        <div class="field"><label>{{ $t('额外要求（会进提示词）') }}</label><input v-model="draft.note" data-test="card-note" @input="touch" /></div>
        <div v-if="(s.trends || []).length" data-test="card-trends">
          <div class="hint small" style="margin-bottom:4px">{{ $t('建卡时勾的热点（当时的快照，之后刷新热点不会改它）') }}</div>
          <div v-for="(tr, i) in s.trends" :key="i" class="small" style="padding:2px 0" data-test="card-trend">
            · <span>{{ tr.title }}</span>
            <span v-if="tr.source_name" class="hint"> — {{ tr.source_name }}</span>
            <span v-if="fmtHeat(tr)" class="pill" style="margin-left:6px">{{ $t('热度 {v}', { v: fmtHeat(tr) }) }}</span>
            <a v-if="safeUrl(tr.url)" :href="safeUrl(tr.url)" target="_blank" rel="noopener noreferrer" class="hint" style="margin-left:6px">{{ $t('原文 ↗') }}</a>
          </div>
        </div>
        <div v-if="error" class="note bad" style="margin-top:8px" data-test="card-error">{{ error }}</div>
      </div>

      <div class="card" data-test="card-generate">
        <h3>{{ $t('让模型出角度') }}</h3>
        <div class="row" style="align-items:flex-end">
          <div class="field" style="width:140px;margin-bottom:0">
            <label>{{ $t('出几个角度（{lo}–{hi}）', { lo: limits.count[0], hi: limits.count[1] }) }}</label>
            <input v-model.number="gen.count" type="number" :min="limits.count[0]" :max="limits.count[1]" data-test="gen-count" />
          </div>
          <div class="field" style="flex:1;min-width:200px;margin-bottom:0">
            <label>{{ $t('这一次的额外要求（可选）') }}</label>
            <input v-model="gen.note" data-test="gen-note" :placeholder="$t('例如：换成反着讲的角度')" />
          </div>
          <button class="btn spend" :disabled="busy" data-test="gen-run" @click="generate">{{ $t('出角度（发 1 次文本模型请求）') }}</button>
        </div>
        <p class="hint" style="margin-top:6px" data-test="gen-cost-note">{{ d?.cost_note }}{{ $t('；新的角度追加在后面，不覆盖已有的；不自动重试。') }}</p>
      </div>

      <div class="card" data-test="card-scoring">
        <h3>{{ $t('分数怎么来的') }}</h3>
        <p class="hint">{{ $t('每个角度按下面几个维度各打 {lo}–{hi} 分，总分由程序按权重合成（不采信模型自己算的总分）。权重是本项目自定的经验值，不是测量结果；想改就把随包的 scoring_dimensions.json 复制成设置目录下的 topic_scoring.json 再改。标着「模型判断」的分数是模型凭印象给的——它没有任何平台的播放数据。',
          { lo: scale[0], hi: scale[scale.length - 1] }) }}</p>
        <div class="chips" style="margin-top:6px">
          <span v-for="x in dims" :key="x.id" class="pill" :title="loc(x, 'question', 'question_en')" data-test="dimension-pill">{{ loc(x) }} · {{ Math.round(100 * x.weight / weightSum) }}%</span>
        </div>
      </div>

      <div v-if="!draft.angles.length" class="card" data-test="card-no-angles">
        <p class="hint">{{ $t('还没有角度。点上面的「出角度」让模型出几个，或者点下面的「手写一个角度」。') }}</p>
      </div>

      <div v-for="a in draft.angles" :key="a.id" class="card" data-test="angle-card">
        <div class="row between">
          <div class="row" style="flex:1;min-width:0">
            <b class="mono">{{ a.id }}</b>
            <template v-if="rowsById[a.id] && !a.scoresDirty && rowsById[a.id].total !== null && rowsById[a.id].total !== undefined">
              <span class="pill" :class="VERDICT_CLASS[rowsById[a.id].verdict]" data-test="angle-verdict">{{ verdictName(rowsById[a.id]) }}</span>
              <span class="pill" data-test="angle-total">{{ $t('{n} 分', { n: rowsById[a.id].total }) }}</span>
            </template>
            <span v-else-if="a.scoresDirty" class="pill warn" data-test="angle-total-pending">{{ $t('保存后重算') }}</span>
            <span v-else class="pill" data-test="angle-unscored">{{ $t('分数没打全') }}</span>
            <span class="pill" data-test="angle-source">{{ a.source === 'model' ? $t('模型出的') : $t('手写的') }}</span>
          </div>
          <div class="row">
            <button class="btn sm" data-test="angle-to-drama" @click="handoff('drama', a)">{{ $t('用这个选题起草短剧 →') }}</button>
            <button class="btn sm" data-test="angle-to-clip" @click="handoff('clip', a)">{{ $t('做成单条视频 →') }}</button>
            <button class="btn sm" data-test="angle-drop" @click="dropAngle(a)">{{ $t('删') }}</button>
          </div>
        </div>
        <div v-if="rowsById[a.id] && !a.scoresDirty && gateReason(rowsById[a.id])" class="note bad small" style="margin-top:6px" data-test="angle-gate">{{ gateReason(rowsById[a.id]) }}</div>
        <div class="field" style="margin-top:8px"><label>{{ $t('选题') }}</label><input v-model="a.title" data-test="angle-title" @input="touch" /></div>
        <div class="field"><label>{{ $t('切入角度（跟别人做的哪里不一样）') }}</label><textarea v-model="a.hook" data-test="angle-hook" @input="touch"></textarea></div>
        <div class="field"><label>{{ $t('要点（一行一条：拍什么）') }}</label><textarea v-model="a.pointsText" data-test="angle-points" style="min-height:84px" @input="touch"></textarea></div>
        <div class="grid2">
          <div class="field">
            <label>{{ $t('更适合做成') }}</label>
            <select v-model="a.format" data-test="angle-format" @change="touch"><option v-for="f in formats" :key="f.id" :value="f.id">{{ f.label }}</option></select>
          </div>
          <div class="field">
            <label>{{ $t('话题处在哪个阶段') }}{{ a.source === 'model' ? $t('（模型判断）') : '' }}</label>
            <select v-model="a.stage" data-test="angle-stage" @change="touch"><option v-for="st in scoring.stages" :key="st.id" :value="st.id">{{ loc(st) }}</option></select>
            <div v-if="stageOf(a.stage)?.note" class="hint small">{{ stageOf(a.stage).note }}</div>
          </div>
        </div>
        <div data-test="angle-scores">
          <div v-for="x in dims" :key="x.id" class="row small" style="gap:8px;padding:3px 0;align-items:flex-start;flex-wrap:nowrap" data-test="score-row">
            <span style="width:110px;flex:none" :title="loc(x, 'question', 'question_en')">{{ loc(x) }}</span>
            <select :value="a.scores[x.id] ?? ''" :data-test="`score-${x.id}`" style="width:64px;flex:none" @change="setScore(a, x.id, $event.target.value)">
              <option value="">—</option>
              <option v-for="n in scale" :key="n" :value="n">{{ n }}</option>
            </select>
            <span v-if="a.scores[x.id] !== undefined" class="pill" :class="{ warn: a.scored_by[x.id] === 'model' }" style="flex:none" data-test="score-by">{{ $t(SCORER_LABELS[a.scored_by[x.id]] || '手改') }}</span>
            <input v-model="a.reasons[x.id]" :placeholder="$t('一句理由')" style="flex:1;min-width:0" data-test="score-reason" @input="touch" />
          </div>
        </div>
        <div class="grid2" style="margin-top:6px">
          <div class="field"><label>{{ $t('一句话：值不值得做') }}</label><input v-model="a.why" data-test="angle-why" @input="touch" /></div>
          <div class="field"><label>{{ $t('最可能翻车的地方') }}</label><input v-model="a.risk" data-test="angle-risk" @input="touch" /></div>
        </div>
      </div>

      <div class="row" style="margin-top:10px">
        <button class="btn" data-test="angle-add" @click="addAngle">{{ $t('+ 手写一个角度') }}</button>
        <button class="btn primary" :disabled="!dirty || busy" data-test="topic-save-bottom" @click="save()">{{ $t('保存改动') }}</button>
        <span v-if="dirty" class="status">{{ $t('有没保存的改动') }}</span>
      </div>
    </div>
  </div>
</template>
