<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { store } from '../../store.js'
import { get, ep } from '../../api.js'
import { t } from '../../i18n.js'

// 外部制作的真实归档独立读取：不调用生成、审片或运行时，也不把导入记录冒充工作台里的任务。
const route = useRoute(); const router = useRouter()
const projectId = computed(() => route.params.id || store.projectId)
const archive = ref(null); const loading = ref(false); const error = ref('')
const selectedId = ref(''); const mediaChoice = ref('edit')
const filmPlayer = ref(null); const shotPlayer = ref(null); const audioPlayer = ref(null)
let sequence = 0
function stopPlayback() {
  for (const element of [filmPlayer.value, shotPlayer.value, audioPlayer.value]) {
    if (element && !element.paused) element.pause()
  }
}
function focusPlayer(kind) {
  for (const [name, element] of [['film', filmPlayer.value], ['shot', shotPlayer.value], ['audio', audioPlayer.value]]) {
    if (name !== kind && element && !element.paused) element.pause()
  }
}
onBeforeUnmount(() => { sequence++; stopPlayback() })

async function load() {
  const current = ++sequence; const id = projectId.value
  stopPlayback(); archive.value = null; selectedId.value = ''; mediaChoice.value = 'edit'; error.value = ''
  if (!id) return
  loading.value = true
  try {
    const result = await get(`${ep(id)}/production`)
    if (current !== sequence) return
    archive.value = result
    const shots = result?.shots || []
    selectedId.value = shots.some(s => s.id === route.params.shotId) ? route.params.shotId : (shots[0]?.id || '')
  } catch (e) {
    if (current === sequence) error.value = e.message
  } finally { if (current === sequence) loading.value = false }
}
watch(projectId, load, { immediate: true })
const section = computed(() => {
  const tail = route.path.split('/').filter(Boolean)[3]
  return ['cast', 'shots', 'final', 'production'].includes(tail) ? tail : 'overview'
})
watch(() => route.params.shotId, (id) => {
  if (id && (archive.value?.shots || []).some(s => s.id === id)) selectedId.value = id
})
watch([selectedId, section], () => { stopPlayback(); mediaChoice.value = 'edit' })
watch(mediaChoice, stopPlayback)
const shots = computed(() => archive.value?.shots || [])
const shot = computed(() => shots.value.find(s => s.id === selectedId.value) || shots.value[0] || null)
const attempts = computed(() => shot.value?.attempts || [])
const activeAttempt = computed(() => attempts.value.find(a => `attempt:${a.id}` === mediaChoice.value) || null)
const activeVideo = computed(() => {
  if (!shot.value) return ''
  if (activeAttempt.value) return activeAttempt.value.video_url || ''
  return mediaChoice.value === 'source' ? shot.value.video_url : (shot.value.edit_url || shot.value.video_url)
})
const activePrompt = computed(() => activeAttempt.value?.prompt || shot.value?.prompt || '')
const stats = computed(() => archive.value?.stats || {})
const format = computed(() => archive.value?.format || {})
const aspect = computed(() => {
  const f = format.value
  return Number(f.width) > 0 && Number(f.height) > 0 ? `${f.width} / ${f.height}` : '16 / 9'
})
const title = computed(() => ({ overview: '制作概览', cast: '人物与场景', shots: '镜头回看', production: '生产记录', final: '成片' })[section.value])
const showFilm = computed(() => ['overview', 'final'].includes(section.value))
const showShots = computed(() => ['shots', 'production'].includes(section.value))
const validation = computed(() => archive.value?.validation || {})
const validationRows = computed(() => [
  { title: '完整解码', value: validation.value.fullDecodeExit === 0 ? '无解码错误' : '未记录', ok: validation.value.fullDecodeExit === 0 },
  { title: '原歌曲音轨', value: validation.value.originalAudioBitstreamPreserved === true ? '原音轨保持一致' : '未记录', ok: validation.value.originalAudioBitstreamPreserved === true },
  { title: '黑帧与停帧', value: Array.isArray(validation.value.blackOrFreezeEvents) ? (validation.value.blackOrFreezeEvents.length ? '有检查记录待查看' : '未检测到异常') : '未记录', ok: Array.isArray(validation.value.blackOrFreezeEvents) && !validation.value.blackOrFreezeEvents.length },
])
const finite = value => value != null && value !== '' && Number.isFinite(Number(value))
const seconds = value => finite(value) ? `${Number(value).toFixed(2).replace(/0$/, '').replace(/\.0$/, '')}s` : '—'
const credits = value => finite(value) ? `${Number(value).toLocaleString()} ${t('积分')}` : t('未记录')
const timecode = value => {
  if (!finite(value)) return '—'
  const n = Math.max(0, Number(value)); const minutes = Math.floor(n / 60)
  return `${String(minutes).padStart(2, '0')}:${(n % 60).toFixed(1).padStart(4, '0')}`
}
const reviewText = value => {
  if (!value) return ''
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map(reviewText).filter(Boolean).join('\n')
  return value.reason || value.note || value.description || value.summary || ''
}
function selectShot(id) {
  stopPlayback(); selectedId.value = id
  if (section.value === 'shots') router.replace(`/drama/p/${encodeURIComponent(projectId.value)}/shots/${encodeURIComponent(id)}`)
}
function chooseMedia(value) { stopPlayback(); mediaChoice.value = value }
const projectLink = sub => `/drama/p/${encodeURIComponent(projectId.value)}/${sub}`
const modelName = model => ({ 'gemini-omni-flash-preview': 'Gemini Omni Flash', 'viduq3-pro': 'Vidu Q3', 'kling-v3-omni': 'Kling 3.0 Omni' })[model] || model || t('未记录')
</script>

<template>
  <div class="ws-content" data-test="production-archive">
    <div class="ws-center archive-page">
      <div v-if="loading" class="empty" data-test="archive-loading">{{ $t('读取制作记录…') }}</div>
      <div v-else-if="error" class="note bad" role="alert">{{ error }} <button class="btn sm" @click="load">{{ $t('重试') }}</button></div>
      <div v-else-if="!archive?.exists" class="empty" data-test="archive-empty">{{ $t('这个项目还没有外部制作归档。') }}</div>
      <template v-else>
        <header class="archive-heading">
          <div><div class="archive-eyebrow">{{ $t('制作归档') }} <span>· {{ $t('只读回看') }}</span></div><h2>{{ $t(title) }}</h2></div>
          <span class="pill">{{ format.width }} × {{ format.height }} <template v-if="format.fps"> · {{ format.fps }} fps</template></span>
        </header>
        <p v-if="archive.description && section === 'overview'" class="archive-description">{{ archive.description }}</p>

        <section v-if="showFilm" class="card archive-film" data-test="archive-film">
          <div class="row between archive-section-title"><div><h3>{{ archive.title }}</h3><span class="hint">{{ timecode(format.duration) }} <template v-if="stats.shot_count"> · {{ $t('{n} 个镜头', { n: stats.shot_count }) }}</template></span></div><a v-if="archive.final_url" class="btn sm" :href="archive.final_url" download>{{ $t('下载 mp4') }}</a></div>
          <video v-if="archive.final_url" ref="filmPlayer" :key="`${projectId}:final`" :src="archive.final_url" :poster="shots[0]?.frame_url" :style="{ aspectRatio: aspect }" class="archive-player" controls preload="metadata" data-test="archive-final-video" @play="focusPlayer('film')"></video>
          <p v-else class="hint">{{ $t('归档里没有成片文件。') }}</p>
          <details v-if="archive.audio_url" class="fold archive-audio"><summary>{{ $t('试听原歌曲音轨') }}</summary><audio ref="audioPlayer" :src="archive.audio_url" controls preload="none" data-test="archive-audio" @play="focusPlayer('audio')"></audio></details>
        </section>

        <div v-if="section === 'overview' || section === 'production'" class="archive-stats" data-test="archive-stats">
          <div><strong>{{ stats.shot_count ?? shots.length }}</strong><span>{{ $t('成片镜头') }}</span></div>
          <div><strong>{{ stats.task_count ?? '—' }}</strong><span>{{ $t('生成记录') }}</span></div>
          <div><strong>{{ stats.retake_count ?? '—' }}</strong><span>{{ $t('补拍镜头') }}</span></div>
          <div><strong>{{ finite(stats.total_credits) ? Number(stats.total_credits).toLocaleString() : '—' }}</strong><span>{{ $t('生成总积分') }}</span></div>
        </div>

        <section v-if="(section === 'overview' || section === 'production') && archive.stages?.length" class="card">
          <div class="row between archive-section-title"><h3>{{ $t('从创作到成片') }}</h3><span class="hint">{{ $t('保留实际生产过程') }}</span></div>
          <ol class="archive-stages"><li v-for="(stage, i) in archive.stages" :key="i"><span class="archive-step mono">{{ String(i + 1).padStart(2, '0') }}</span><div><b>{{ stage.title }}</b><p>{{ stage.description }}</p></div></li></ol>
        </section>

        <div v-if="section === 'overview'" class="archive-shortcuts">
          <router-link :to="projectLink('shots')" class="card"><b>{{ $t('逐镜回看') }} <span>↗</span></b><p class="hint">{{ $t('原始视频、剪辑选段与每个镜头的提示词') }}</p></router-link>
          <router-link :to="projectLink('production')" class="card"><b>{{ $t('查看生产记录') }} <span>↗</span></b><p class="hint">{{ $t('模型、补拍、取舍原因和剪辑参数') }}</p></router-link>
        </div>

        <section v-if="showShots && shots.length" class="archive-explorer" data-test="archive-explorer">
          <nav class="archive-shot-list" :aria-label="$t('选择镜头')">
            <button v-for="(item, i) in shots" :key="item.id" class="archive-shot-option" :class="{ active: shot?.id === item.id }" :aria-pressed="shot?.id === item.id" :data-test="`archive-shot-${item.id}`" @click="selectShot(item.id)">
              <img v-if="item.frame_url" :src="item.frame_url" alt="" loading="lazy" />
              <span class="archive-shot-index mono" v-else>{{ String(i + 1).padStart(2, '0') }}</span>
              <span><b>{{ item.title || item.id }}</b><small class="mono">{{ timecode(item.start) }}–{{ timecode(item.end) }}</small></span>
              <span v-if="(item.attempts || []).length > 1" class="archive-take-mark" :title="$t('有补拍记录')">{{ item.attempts.length }}</span>
            </button>
          </nav>
          <div v-if="shot" :key="shot.id" class="card archive-shot-detail" data-test="archive-shot-detail">
            <div class="row between archive-section-title"><div><span class="hint mono">{{ shot.id }} · {{ timecode(shot.start) }}–{{ timecode(shot.end) }}</span><h3>{{ shot.title }}</h3></div><span class="pill">{{ seconds(shot.duration) }}</span></div>
            <div class="row archive-media-tabs" role="group" :aria-label="$t('播放版本')">
              <button v-if="shot.edit_url" class="btn sm" :class="{ primary: mediaChoice === 'edit' }" :aria-pressed="mediaChoice === 'edit'" data-test="archive-play-edit" @click="chooseMedia('edit')">{{ $t('剪辑选段') }}</button>
              <button v-if="shot.video_url" class="btn sm" :class="{ primary: mediaChoice === 'source' || (mediaChoice === 'edit' && !shot.edit_url) }" :aria-pressed="mediaChoice === 'source'" data-test="archive-play-source" @click="chooseMedia('source')">{{ $t('生成原片') }}</button>
              <span v-if="activeAttempt" class="pill">{{ activeAttempt.selected ? $t('已采用的版本') : $t('候选版本') }} · {{ modelName(activeAttempt.model) }}</span>
            </div>
            <video v-if="activeVideo" ref="shotPlayer" :key="`${projectId}:${shot.id}:${mediaChoice}`" :src="activeVideo" :poster="shot.frame_url" controls preload="metadata" class="archive-player" :style="{ aspectRatio: aspect }" data-test="archive-shot-video" @play="focusPlayer('shot')"></video>
            <div class="archive-edit-info">
              <div><span>{{ $t('生成时长') }}</span><b>{{ seconds(shot.source_duration) }}</b></div>
              <div><span>{{ $t('取用范围') }}</span><b>{{ seconds(shot.in_point) }}–{{ seconds(shot.out_point) }}</b></div>
              <div><span>{{ $t('成片时长') }}</span><b>{{ seconds(shot.duration) }}</b></div>
              <div><span>{{ $t('播放速度') }}</span><b>{{ finite(shot.speed) ? Number(shot.speed).toFixed(2) + '×' : '—' }}</b></div>
            </div>
            <p v-if="reviewText(shot.review)" class="note info archive-review" data-test="archive-review">{{ reviewText(shot.review) }}</p>
            <div class="row archive-model"><span class="hint">{{ $t('采用模型') }}</span><b>{{ modelName(shot.model) }}</b></div>
            <details class="fold archive-fold" data-test="archive-prompt"><summary>{{ $t('实际生成提示词') }}</summary><pre class="prompt">{{ activePrompt || $t('未记录') }}</pre></details>
            <details v-if="attempts.length" class="fold archive-fold" :open="attempts.length > 1" data-test="archive-attempts">
              <summary>{{ $t('生成与补拍记录') }} <span class="hint"> · {{ attempts.length }} {{ $t('个版本') }}</span></summary>
              <div v-for="(attempt, i) in attempts" :key="attempt.id" class="archive-attempt" :class="{ chosen: attempt.selected }" :data-test="`archive-attempt-${attempt.id}`">
                <div class="row between"><div class="row"><b>{{ $t('第 {n} 版', { n: i + 1 }) }}</b><span class="pill" :class="{ ok: attempt.selected }">{{ attempt.selected ? $t('成片采用') : $t('保留作对比') }}</span></div><span class="hint">{{ credits(attempt.credits) }}</span></div>
                <p class="archive-attempt-model">{{ modelName(attempt.model) }}</p>
                <p v-if="attempt.reason" class="hint archive-reason">{{ attempt.reason }}</p>
                <div class="row"><button v-if="attempt.video_url" class="btn sm" :class="{ primary: mediaChoice === `attempt:${attempt.id}` }" :data-test="`archive-preview-${attempt.id}`" @click="chooseMedia(`attempt:${attempt.id}`)">{{ $t('回看这个版本') }}</button><span v-else class="hint">{{ attempt.status || $t('无视频文件') }}</span></div>
                <details v-if="attempt.request_id" class="fold archive-request"><summary>{{ $t('任务记录') }}</summary><p class="mono small">{{ attempt.request_id }}</p></details>
              </div>
            </details>
            <details v-if="shot.crop || shot.request_id" class="fold archive-fold"><summary>{{ $t('剪辑与来源细节') }}</summary><p v-if="shot.crop" class="hint">{{ $t('裁切区域') }}：<span class="mono">{{ shot.crop.join(' × ') }}</span></p><p v-if="shot.request_id" class="hint">{{ $t('采用任务') }}：<span class="mono">{{ shot.request_id }}</span></p></details>
          </div>
        </section>

        <section v-if="section === 'cast'" class="archive-references" data-test="archive-references">
          <article v-for="reference in archive.references || []" :key="reference.id" class="card archive-reference">
            <a v-if="reference.url" :href="reference.url" target="_blank" rel="noopener"><img :src="reference.url" :alt="reference.title" loading="lazy" /></a>
            <div class="row between"><h3>{{ reference.title }}</h3><span v-if="reference.kind" class="pill">{{ reference.kind }}</span></div><p class="hint">{{ reference.description }}</p>
          </article>
          <p v-if="!archive.references?.length" class="hint">{{ $t('没有归档参考图。') }}</p>
        </section>

        <section v-if="section === 'final'" class="card archive-validation" data-test="archive-validation">
          <h3>{{ $t('成片技术检查') }}</h3><p class="hint">{{ $t('这里展示归档的检查结果，供回看时核对。') }}</p>
          <div class="archive-checks"><div v-for="row in validationRows" :key="row.title"><span>{{ $t(row.title) }}</span><b :class="{ ok: row.ok }">{{ $t(row.value) }}</b></div></div>
          <details class="fold"><summary>{{ $t('查看检查明细') }}</summary><pre class="prompt">{{ JSON.stringify(validation, null, 2) }}</pre></details>
        </section>

        <section v-if="archive.documents?.length && section !== 'shots' && section !== 'cast'" class="card archive-documents" data-test="archive-documents">
          <h3>{{ $t('制作资料') }}</h3><div class="archive-document-grid"><a v-for="document in archive.documents" :key="document.id" :href="document.url" target="_blank" rel="noopener"><span><b>{{ document.title }}</b><small>{{ document.kind }}</small></span><span aria-hidden="true">↗</span></a></div>
        </section>
        <p class="archive-footnote hint">{{ $t('本页保留外部制作的实际记录，可回看素材与结果。') }}</p>
      </template>
    </div>
  </div>
</template>

<style scoped>
.archive-page { max-width: 1180px; padding: 24px 28px 36px; }
.archive-heading { display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:20px; }
.archive-heading h2 { font-size:25px;margin-top:5px; }
.archive-eyebrow { font-size:11px;font-weight:600;letter-spacing:.08em;color:var(--accent-strong); }
.archive-eyebrow span { color:var(--dim);font-weight:400; }
.archive-description { max-width:850px;color:var(--dim);line-height:1.8;margin:-5px 0 20px;white-space:pre-line; }
.archive-section-title { margin-bottom:12px; }
.archive-section-title h3 { margin:0;font-size:17px; }
.archive-player { display:block;width:100%;max-height:65vh;object-fit:contain;border-radius:var(--r-sm);background:#171b17; }
.archive-audio { margin-top:12px; }
.archive-audio audio { display:block;width:100%;height:36px;margin-top:8px; }
.archive-stats { display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:1px;margin:18px 0;background:var(--border);border:1px solid var(--border);border-radius:var(--r-md);overflow:hidden; }
.archive-stats > div { padding:17px 20px;background:var(--panel);display:flex;flex-direction:column;gap:3px; }
.archive-stats strong { font-family:var(--display);font-size:28px;font-weight:600;line-height:1.2; }
.archive-stats span { color:var(--dim);font-size:11px; }
.archive-stages { list-style:none;padding:0;margin:14px 0 0;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px 28px; }
.archive-stages li { display:flex;gap:12px; }
.archive-step { color:var(--accent);font-size:11px;line-height:24px;flex:none; }
.archive-stages b { font-size:13px; }
.archive-stages p { margin:4px 0 0;color:var(--dim);font-size:12px;line-height:1.7;white-space:pre-line; }
.archive-shortcuts { display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:14px; }
.archive-shortcuts a { text-decoration:none;color:var(--text); }
.archive-shortcuts .card { margin:0; }
.archive-shortcuts b { display:flex;justify-content:space-between; }
.archive-shortcuts b span { color:var(--accent); }
.archive-shortcuts p { margin:6px 0 0; }
.archive-explorer { display:grid;grid-template-columns:226px minmax(0,1fr);align-items:start;gap:16px;margin-top:18px; }
.archive-shot-list { max-height:75vh;overflow:auto;position:sticky;top:0;display:flex;flex-direction:column;gap:3px; }
.archive-shot-option { display:flex;align-items:center;gap:9px;padding:8px;background:transparent;border:1px solid transparent;border-radius:var(--r-sm);text-align:left;cursor:pointer;width:100%;color:var(--text); }
.archive-shot-option:hover { background:var(--panel2); }
.archive-shot-option.active { background:var(--panel);border-color:var(--accent); }
.archive-shot-option img { width:57px;height:36px;object-fit:cover;border-radius:2px;flex:none; }
.archive-shot-option > span:not(.archive-take-mark) { min-width:0; }
.archive-shot-option b { display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:12px; }
.archive-shot-option small { display:block;font-size:9px;color:var(--dim);margin-top:3px; }
.archive-shot-index { color:var(--faint);padding:0 8px; }
.archive-take-mark { margin-left:auto;color:var(--accent);font-size:10px;border:1px solid var(--border);border-radius:3px;padding:0 4px; }
.archive-shot-detail { min-width:0;padding:18px; }
.archive-shot-detail .archive-section-title h3 { margin-top:4px; }
.archive-media-tabs { margin:12px 0 10px; }
.archive-edit-info { display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:15px 0; }
.archive-edit-info div { padding:9px 0;border-top:1px solid var(--border-soft); }
.archive-edit-info span { display:block;font-size:10px;color:var(--dim);margin-bottom:3px; }
.archive-edit-info b { font-family:var(--mono);font-size:12px;font-weight:500; }
.archive-review { margin:0 0 14px;white-space:pre-line; }
.archive-model { font-size:12px;margin:14px 0 8px; }
.archive-fold { border-top:1px solid var(--border-soft);padding:8px 0; }
.archive-attempt { margin-top:10px;border:1px solid var(--border);border-radius:var(--r-sm);padding:12px;background:var(--panel2); }
.archive-attempt.chosen { border-left:3px solid var(--accent); }
.archive-attempt .row b { font-size:12px; }
.archive-attempt-model { font-size:12px;margin:7px 0 3px; }
.archive-reason { margin:6px 0 10px;white-space:pre-line; }
.archive-request { margin-top:8px;overflow-wrap:anywhere; }
.archive-request p { margin:5px 0 0;color:var(--dim); }
.archive-references { display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px; }
.archive-reference { margin:0;min-width:0; }
.archive-reference a { display:block;margin:-16px -18px 14px;background:var(--panel2); }
.archive-reference img { display:block;width:100%;max-height:400px;object-fit:contain; }
.archive-reference h3 { margin:0; }
.archive-reference p { margin-bottom:0;white-space:pre-line; }
.archive-validation { margin-top:16px; }
.archive-checks { display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin:18px 0; }
.archive-checks span,.archive-checks b { display:block;font-size:12px; }
.archive-checks span { color:var(--dim);margin-bottom:5px; }
.archive-documents { margin-top:18px; }
.archive-document-grid { display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 24px; }
.archive-document-grid a { display:flex;justify-content:space-between;align-items:center;gap:12px;padding:10px 0;border-bottom:1px solid var(--border-soft);text-decoration:none;font-size:12px; }
.archive-document-grid b { font-weight:500; }
.archive-document-grid small { display:block;color:var(--dim);font-size:10px;margin-top:2px; }
.archive-footnote { margin:20px 0 0;font-size:11px; }
@media(max-width:1100px) { .archive-page { padding:20px; }.archive-explorer { grid-template-columns:180px minmax(0,1fr);gap:10px; }.archive-shot-option img { width:44px;height:30px; }.archive-edit-info { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media(max-width:780px) { .archive-heading { align-items:start; }.archive-heading .pill { font-size:9px; }.archive-stats { grid-template-columns:repeat(2,minmax(0,1fr)); }.archive-stages,.archive-shortcuts,.archive-references,.archive-document-grid { grid-template-columns:1fr; }.archive-explorer { display:block; }.archive-shot-list { position:static;max-height:180px;margin-bottom:12px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr)); }.archive-checks { grid-template-columns:1fr; } }
</style>
