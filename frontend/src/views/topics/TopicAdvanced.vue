<script setup>
// 高级（docs/topics-spec.md §6）：整份选题卡 JSON 直接改（PUT 整体保存，校验不过就报原因）、历次出卡记录、删除 = 收进回收站。
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { store, withBusy } from '../../store.js'
import { confirm, notice, toast } from '../../ui.js'
import { t } from '../../i18n.js'
import { absTime } from '../../tasks.js'
import { specBody, saveTopic, archiveTopic } from '../../topics.js'

const router = useRouter()
const s = computed(() => store.topic)
const text = ref('')
const dirty = ref(false)
const error = ref('')
function sync() { if (!s.value) return; text.value = JSON.stringify(specBody(s.value), null, 2); dirty.value = false }
watch(s, () => { if (!dirty.value) sync() }, { immediate: true })
const generations = computed(() => [...(s.value?.generations || [])].reverse())

async function save() {
  error.value = ''
  let parsed
  try { parsed = JSON.parse(text.value) } catch (e) { error.value = t('不是合法的 JSON：{err}', { err: e.message }); return }
  await withBusy(async () => {
    try { await saveTopic({ ...parsed, id: s.value.id }); dirty.value = false; sync(); toast(t('已保存')) }
    catch (e) { error.value = e.message }
  })
}

async function remove() {
  if (!await confirm(t('删除「{id}」？\n\n项目文件和生成过的产物会一起收进回收站，删除后可在「回收站」里恢复。', { id: s.value.id }), { confirmLabel: t('删除'), danger: true })) return
  await withBusy(async () => {
    try { await archiveTopic(s.value.id); toast(t('已删除（可在「回收站」里恢复）')); router.push('/topics') } catch (e) { await notice(e.message) }
  })
}
</script>

<template>
  <div class="ws-content" v-if="s">
    <div class="ws-center" style="max-width:860px" data-test="topic-advanced">
      <h3 style="font-size:16px;margin-bottom:8px">{{ $t('高级') }}</h3>
      <div class="card">
        <div class="row between">
          <h3>{{ $t('项目文件（JSON）') }}</h3>
          <button class="btn primary sm" :disabled="!dirty" data-test="json-save" @click="save">{{ $t('保存') }}</button>
        </div>
        <p class="hint">{{ $t('整张选题卡就是这一份文件（content/topics/{id}.json）：想法、热点快照、角度与分项分、出卡记录。总分和结论不在文件里——每次打开按权重现算。', { id: s.id }) }}</p>
        <textarea v-model="text" @input="dirty = true" class="mono" style="width:100%;min-height:420px;margin-top:6px;font-size:12px" data-test="json-text"></textarea>
        <div v-if="error" class="note bad" style="margin-top:6px" data-test="json-error">{{ error }}</div>
      </div>
      <div class="card" data-test="topic-generations">
        <h3>{{ $t('出卡记录') }}</h3>
        <p v-if="!generations.length" class="hint">{{ $t('还没有调用过模型。') }}</p>
        <div v-for="(g, i) in generations" :key="i" class="small" style="padding:3px 0" data-test="generation-row">
          {{ absTime(g.at) }} · {{ g.model || $t('（模型名没记下）') }} · {{ $t('出了 {n} 个角度', { n: (g.angles || []).length }) }}<span v-if="g.dropped"> · {{ $t('丢掉 {n} 个没过校验的', { n: g.dropped }) }}</span>
        </div>
      </div>
      <div class="card">
        <h3>{{ $t('删除') }}</h3>
        <p class="hint">{{ $t('收进回收站，可以恢复。已经带去起草的短剧 / 单条视频不受影响——带过去的只是一段文字。') }}</p>
        <div class="row" style="margin-top:8px"><button class="btn danger" data-test="topic-delete" @click="remove">{{ $t('删除这张选题卡') }}</button></div>
      </div>
    </div>
  </div>
</template>
