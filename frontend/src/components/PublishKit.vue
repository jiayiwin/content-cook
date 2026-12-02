<script setup>
// 发布稿（人工发布包）：成片页上的一张卡。选平台 → 逐平台写标题 / 简介 / 话题标签 / 封面 / 备注（边写边数字数）→ 保存 →
// 看检查结果 → 审核勾选；可选「AI 起草」（1 次文本模型请求，草稿要点「填入」才进表单）。
// 这里不发布任何东西：不登录、不上传、不打开平台网页——准备好的文字和封面随交付包导出，人自己去平台发布页提交。
// 保存走后期块的那条路（PUT …/post-layers 的 publish 键：草稿直接写，冻结后走 amend）；规则与检查都在后端。
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { store } from '../store.js'
import { confirm, toast } from '../ui.js'
import { t } from '../i18n.js'
import { get, post, put, ep, pollTask } from '../api.js'
import { blockFromForm, liveCounts, rowFromEntry, parseTags, tableLimit, EDITABLE_LIMITS } from '../publishkit.js'

const data = ref(null)          // GET …/publish 的原样
const form = reactive({})       // {平台: 表单行}；有这个键 = 选了这个平台
const active = ref('')          // 正在编辑的平台
const error = ref('')
const saving = ref(false)
const drafting = ref(false)
let savedSnapshot = '{"platforms":{}}'

const platforms = computed(() => data.value?.table?.platforms || [])
const platformById = computed(() => Object.fromEntries(platforms.value.map(p => [p.id, p])))
const selected = computed(() => platforms.value.filter(p => form[p.id]))
const current = computed(() => platformById.value[active.value] || null)
const row = computed(() => form[active.value] || null)
const state = computed(() => data.value?.states?.[active.value] || null)
const counts = computed(() => (current.value && row.value) ? liveCounts(current.value, row.value) : null)
const dirty = computed(() => JSON.stringify(blockFromForm(form)) !== savedSnapshot)
const draft = computed(() => data.value?.draft || null)
const draftRow = computed(() => draft.value?.platforms?.[active.value] || null)
const frames = computed(() => data.value?.covers?.frames || [])
const posterReady = computed(() => !!data.value?.covers?.poster?.available)
const final = computed(() => data.value?.final || null)

const LIMIT_LABELS = { title_max: '标题字数上限', description_max: '简介字数上限', tags_max: '话题标签个数上限' }
const limitInfo = (key) => current.value?.limits?.[key] || { value: null, confidence: '未填', basis: '' }
const limitPlaceholder = (key) => { const v = tableLimit(current.value, key); return v === null ? t('表里没填，不检查') : String(v) }
// 计数旁边那几个字：有上限「12 / 30」，没上限只报数
const countText = (c, unit) => c.max ? `${c.n} / ${c.max}` : t(unit === 'tags' ? '{n} 个（没有上限可查）' : '{n} 字（没有上限可查）', { n: c.n })
const statusClass = (st) => !st ? '' : st.status === 'ready' ? 'ok' : st.status === 'has_problems' ? 'bad' : 'warn'
const coverPreview = computed(() => {
  const value = row.value?.cover || ''
  if (value === 'poster') return data.value?.covers?.poster?.url || ''
  if (value.startsWith('frame:')) return `${ep(store.projectId)}/artifact/frame/${encodeURIComponent(value.slice(6))}`
  return ''
})
const fmtTime = (ts) => ts ? new Date(ts * 1000).toISOString().replace('T', ' ').slice(0, 16) : ''

function resetForm(payload) {
  for (const key of Object.keys(form)) delete form[key]
  for (const [pid, entry] of Object.entries(payload?.platforms || {})) form[pid] = rowFromEntry(entry)
  savedSnapshot = JSON.stringify(blockFromForm(form))
  if (!form[active.value]) active.value = Object.keys(form)[0] || ''
}
// keepForm：只刷新服务端算的东西（状态、成片、封面、AI 草稿），不动正在改的表单
function apply(payload, { keepForm = false } = {}) {
  data.value = payload
  if (!keepForm) resetForm(payload)
}
async function load(opts = {}) {
  if (!store.projectId) return
  try { apply(await get(`${ep(store.projectId)}/publish`), opts); error.value = '' } catch (e) { error.value = e.message }
}

function toggle(pid) {
  if (form[pid]) { delete form[pid]; if (active.value === pid) active.value = Object.keys(form)[0] || '' }
  else { form[pid] = rowFromEntry({}); active.value = pid }
}

async function save() {
  error.value = ''
  saving.value = true
  try {
    await put(`${ep(store.projectId)}/post-layers`, { publish: blockFromForm(form) })
    toast(t('发布稿已保存'))
    await load()
  } catch (e) { error.value = e.message } finally { saving.value = false }
}

async function setReviewed(event) {
  error.value = ''
  const box = event.target
  try { apply(await post(`${ep(store.projectId)}/publish/review`, { platform: active.value, reviewed: box.checked }), { keepForm: true }) }
  catch (e) {
    error.value = e.message
    box.checked = !!state.value?.reviewed   // 没标上：勾选框退回盘上的状态（值没变，Vue 不会替我们改 DOM）
  }
}

async function aiDraft() {
  error.value = ''
  const ids = selected.value.map(p => p.id)
  if (!ids.length) { error.value = t('先勾选至少一个平台，再起草'); return }
  const ok = await confirm(t('{cost}：为勾选的 {n} 个平台（{names}）各起草一份发布稿。不会自动重试；草稿不会自己填进表单，要你点「填入」再改、再审。继续？',
    { cost: data.value?.cost_note || t('发 1 次文本模型请求'), n: ids.length, names: selected.value.map(p => p.label).join('、') }), { confirmLabel: t('AI 起草') })
  if (!ok) return
  let created
  try { created = await post(`${ep(store.projectId)}/publish/draft`, { platforms: ids }) } catch (e) { error.value = e.message; return }
  drafting.value = true
  const label = t('起草发布稿')
  store.gen = { text: `${label}…` }
  try {
    const task = await pollTask(created.task_id, (_t, sec) => { store.gen = { text: t('{label}…已经 {s} 秒（可以切走）', { label, s: sec }) } })
    if (task.status === 'failed') { error.value = task.error; return }
    toast(t('AI 草稿已写好，点「填入」再改'))
  } catch (e) { error.value = e.message   // 服务重启 / 任务记录没了：轮询抛错也要落到卡上
  } finally { store.gen = null; drafting.value = false; await load({ keepForm: true }) }
}

async function fillDraft() {
  const d = draftRow.value
  if (!d || !row.value) return
  const has = row.value.title.trim() || row.value.description.trim() || parseTags(row.value.tagsText).length
  if (has && !(await confirm(t('会用 AI 草稿替换「{name}」现在的标题、简介和话题标签（封面、备注不动；替换后还没保存）。继续？', { name: current.value.label }), { confirmLabel: t('填入') }))) return
  row.value.title = d.title || ''
  row.value.description = d.description || ''
  row.value.tagsText = (d.tags || []).join(' ')
}

onMounted(load)
watch(() => store.projectId, () => { active.value = ''; load() })
</script>

<template>
  <div class="card" style="margin-top:12px" data-test="publish-card">
    <div class="row between" style="margin-bottom:6px">
      <b>{{ $t('发布稿') }}</b>
      <span class="hint" v-if="final" data-test="publish-final">{{ $t('成片 {w}×{h} · {s} 秒', { w: final.width || '?', h: final.height || '?', s: final.duration ? final.duration.toFixed(1) : '?' }) }}</span>
    </div>
    <p class="hint">{{ $t('把发到各平台要用的标题、简介、话题标签和封面在这里准备好、审过，随交付包一起导出；由你自己去平台的发布页提交——这里不登录、不上传、不替你发布。') }}</p>
    <p class="hint" data-test="publish-ai-label">{{ $t('平台通常要求给 AI 生成的内容打标：怎么标由你按平台当时的规定决定，工具清单与说明见交付包里的 ai_disclosure.md。') }}</p>
    <p class="hint">{{ $t('字数与标签上限是经验值，以平台发布页当时的提示为准；表里没填的项不检查。检查在本机做，不花钱。') }}</p>
    <p class="hint" v-if="data?.table_error" data-test="publish-table-error" style="color:var(--danger)">{{ data.table_error }}</p>

    <div class="row" style="flex-wrap:wrap;gap:6px;margin-top:8px" data-test="publish-platforms">
      <span v-for="p in platforms" :key="p.id" class="chip" :data-test="`publish-chip-${p.id}`"
            :style="active === p.id ? 'border-color:var(--accent);color:var(--text)' : ''" @click="form[p.id] ? (active = p.id) : toggle(p.id)">
        <input type="checkbox" :checked="!!form[p.id]" :aria-label="p.label" :data-test="`publish-pick-${p.id}`" @click.stop @change="toggle(p.id)" />
        {{ p.label }}
        <span v-if="data?.states?.[p.id]" class="pill" :class="statusClass(data.states[p.id])" :data-test="`publish-status-${p.id}`">{{ data.states[p.id].status_text }}</span>
      </span>
    </div>
    <p class="hint" v-if="!selected.length" data-test="publish-empty">{{ $t('还没选平台：勾上要发的平台，每个平台各写一份。') }}</p>

    <div v-if="current && row" style="margin-top:10px" data-test="publish-editor">
      <div class="field" v-if="current.title !== 'none'">
        <label>{{ current.title === 'required' ? $t('标题（这个平台必填）') : $t('标题') }}
          <span data-test="publish-title-count" :style="counts.title.over || counts.title.under ? 'color:var(--danger)' : ''">· {{ countText(counts.title, 'chars') }}</span>
          <span v-if="counts.title.over" data-test="publish-title-over" style="color:var(--danger)"> · {{ $t('超出 {n} 字', { n: counts.title.n - counts.title.max }) }}</span>
          <span v-if="counts.title.under" style="color:var(--danger)"> · {{ $t('不到下限 {n} 字', { n: counts.title.min }) }}</span>
        </label>
        <input v-model="row.title" data-test="publish-title" />
      </div>
      <p class="hint" v-else data-test="publish-no-title">{{ $t('这个平台没有单独的标题栏：想放的那句话写进简介开头。') }}</p>
      <div class="field">
        <label>{{ $t('简介') }}
          <span data-test="publish-description-count" :style="counts.description.over ? 'color:var(--danger)' : ''">· {{ countText(counts.description, 'chars') }}</span>
          <span v-if="counts.description.withTags"> · {{ $t('含话题标签') }}</span>
          <span v-if="counts.description.over" data-test="publish-description-over" style="color:var(--danger)"> · {{ $t('超出 {n} 字', { n: counts.description.n - counts.description.max }) }}</span>
        </label>
        <textarea v-model="row.description" rows="4" data-test="publish-description"></textarea>
      </div>
      <div class="field">
        <label>{{ current.tags_inline === false ? $t('标签（用空格或逗号隔开；这个平台有单独的标签栏）') : $t('话题标签（用空格或逗号隔开，不用写 #；这个平台的话题写在简介里）') }}
          <span data-test="publish-tags-count" :style="counts.tags.over ? 'color:var(--danger)' : ''">· {{ countText(counts.tags, 'tags') }}</span>
          <span v-if="counts.tags.over" data-test="publish-tags-over" style="color:var(--danger)"> · {{ $t('超出 {n} 个', { n: counts.tags.n - counts.tags.max }) }}</span>
        </label>
        <input v-model="row.tagsText" data-test="publish-tags" />
      </div>
      <div class="row" style="gap:12px;align-items:flex-start;flex-wrap:wrap">
        <div class="field" style="min-width:200px;flex:1">
          <label>{{ $t('封面') }}</label>
          <select v-model="row.cover" data-test="publish-cover">
            <option value="">{{ $t('不选（到平台发布页上从视频里挑一帧）') }}</option>
            <option value="poster" :disabled="!posterReady && row.cover !== 'poster'">{{ posterReady ? $t('海报（最新一张）') : $t('海报（还没有，先在上面生成）') }}</option>
            <option v-for="sid in frames" :key="sid" :value="`frame:${sid}`">{{ $t('{shot} 的首帧', { shot: sid }) }}</option>
            <option v-if="row.cover.startsWith('frame:') && !frames.includes(row.cover.slice(6))" :value="row.cover">{{ $t('{shot} 的首帧（文件不在了）', { shot: row.cover.slice(6) }) }}</option>
          </select>
        </div>
        <img v-if="coverPreview" :src="coverPreview" alt="" data-test="publish-cover-preview" style="width:72px;aspect-ratio:9/16;object-fit:cover;border-radius:4px;border:1px solid var(--border)" />
      </div>
      <div class="field">
        <label>{{ $t('备注（给去提交的人看：发布时间、合集、要 @ 谁；会进导出的文字）') }}</label>
        <textarea v-model="row.memo" rows="2" data-test="publish-memo"></textarea>
      </div>

      <details class="fold" style="margin:4px 0 8px" data-test="publish-limits">
        <summary>{{ $t('按发布页改上限') }}</summary>
        <p class="hint">{{ $t('平台发布页上提示的数跟这里不一样，就以它为准填进来：留空 = 用表里的值，0 = 不检查这一项。只影响这个项目。') }}</p>
        <div class="row" style="gap:12px;flex-wrap:wrap">
          <div class="field" v-for="key in EDITABLE_LIMITS" :key="key" style="width:200px">
            <label :title="limitInfo(key).basis">{{ $t(LIMIT_LABELS[key]) }} · {{ $t('置信度') }} {{ $t(limitInfo(key).confidence) }}</label>
            <input type="number" min="0" v-model="row.limits[key]" :placeholder="limitPlaceholder(key)" :data-test="`publish-limit-${key}`" />
            <span class="hint" :data-test="`publish-basis-${key}`">{{ limitInfo(key).basis }}</span>
          </div>
        </div>
      </details>

      <div v-if="draftRow" class="hint" data-test="publish-draft" style="border:1px dashed var(--border);border-radius:var(--r-md);padding:8px;margin-bottom:8px">
        <div class="row between">
          <span>{{ $t('AI 草稿（{model} · {time}）：只是草稿，要你改、你审。', { model: draft.model || '?', time: fmtTime(draft.created_at) }) }}</span>
          <button class="btn sm" data-test="publish-draft-fill" @click="fillDraft">{{ $t('填入') }}</button>
        </div>
        <div v-if="draft.note" data-test="publish-draft-stale" style="color:var(--warn)">{{ draft.note }}</div>
        <div v-if="draftRow.title"><b>{{ draftRow.title }}</b></div>
        <div style="white-space:pre-wrap">{{ draftRow.description }}</div>
        <div v-if="(draftRow.tags || []).length">{{ draftRow.tags.map(tag => '#' + tag).join(' ') }}</div>
        <div v-for="(c, i) in draftRow.problems || []" :key="i" data-test="publish-draft-problem" style="color:var(--danger)">{{ c.impact }}</div>
      </div>
      <p class="hint" v-else-if="draft && (draft.missing || []).includes(active)" data-test="publish-draft-missing">{{ $t('上次 AI 起草没有给出这个平台能用的稿子——再起草一次，或自己写。') }}</p>

      <div data-test="publish-checks" style="margin-bottom:8px">
        <template v-if="state">
          <p class="hint" v-if="dirty" data-test="publish-dirty">{{ $t('表单有改动还没保存：下面的检查结果和审核状态是按上次保存的那一份算的。') }}</p>
          <div v-for="(c, i) in state.problems" :key="i" class="row" style="gap:6px;align-items:flex-start;margin:3px 0" data-test="publish-problem">
            <span class="pill bad" style="flex-shrink:0">{{ $t('发布稿') }}</span>
            <span>{{ c.impact }}<span v-if="c.fix" class="hint"> —— {{ c.fix }}</span></span>
          </div>
          <p class="hint" v-if="!state.problems.length" data-test="publish-clean">{{ $t('没有发现超限（按约束表里填了的项查过）。') }}</p>
        </template>
        <p class="hint" v-else data-test="publish-unsaved">{{ $t('这个平台的稿子还没保存过：保存后才有检查结果，才能审核。') }}</p>
        <p class="hint" v-if="!final" data-test="publish-no-final">{{ $t('还没有成片：画幅和时长两项查不了，也还不能标为已审核。') }}</p>
      </div>

      <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center">
        <label :title="$t('记的是这一刻的稿子、封面和成片；之后三样里任何一样变了，会自动回到待审核。')">
          <input type="checkbox" data-test="publish-reviewed" :checked="!!state?.reviewed" :disabled="!state || dirty || !final"
                 @change="setReviewed" />
          {{ $t('已审核：我看过这份稿子、封面和成片') }}
        </label>
        <span v-if="state" class="pill" :class="statusClass(state)" data-test="publish-status">{{ state.status_text }}</span>
        <span v-if="state?.stale" class="hint" data-test="publish-stale" style="color:var(--warn)">{{ $t('审核之后稿子、封面或成片改过——看一遍再重新勾选。') }}</span>
      </div>
    </div>

    <div class="row" style="margin-top:10px;gap:8px;flex-wrap:wrap">
      <button class="btn sm primary" :disabled="saving || !dirty" data-test="publish-save" @click="save">{{ $t('保存发布稿') }}</button>
      <button class="btn sm" :disabled="!!store.gen || drafting || !selected.length" data-test="publish-ai-draft" @click="aiDraft">{{ $t('AI 起草') }}</button>
      <span class="hint">{{ $t('AI 起草{cost}，为勾选的平台各写一份草稿；不会自动填入。', { cost: data?.cost_note ? '：' + data.cost_note : '' }) }}</span>
    </div>
    <p class="hint" v-if="data?.locked">{{ $t('项目已开始制作也能改发布稿：它不进任何提示词，不会让任何镜或成片重出。') }}</p>
    <p class="hint" v-if="error" data-test="publish-error" style="color:var(--danger)">{{ error }}</p>
  </div>
</template>
