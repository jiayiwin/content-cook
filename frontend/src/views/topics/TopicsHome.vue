<script setup>
// 选题模块首页（docs/topics-spec.md §6）：选题卡列表（热点数 / 角度数 / 最高分与结论 / 是否归档）+ 新建 + 热点来源 + 复制示例。
// 打开这一页不联网：列表读的是本机的选题卡文件。
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { store, withBusy } from '../../store.js'
import { notice } from '../../ui.js'
import { t } from '../../i18n.js'
import { loadTopics, createFromExample, topicRoute, verdictName, VERDICT_CLASS } from '../../topics.js'

const router = useRouter()
const status = ref('')
const showArchived = ref(false)
onMounted(() => { if (!store.topicsLoaded) loadTopics() })
const all = computed(() => store.topics || [])
const archivedCount = computed(() => all.value.filter(r => r.archived).length)
const rows = computed(() => all.value.filter(r => showArchived.value || !r.archived))

async function copyExample() {
  status.value = t('复制中…')
  await withBusy(async () => {
    try {
      const r = await createFromExample()
      status.value = ''
      router.push(topicRoute(r.id))
    } catch (e) { status.value = t('失败：{msg}', { msg: e.message }); await notice(e.message) }
  })
}
</script>

<template>
  <div class="page narrow" data-test="topics-home">
    <div class="row between" style="margin-bottom:12px">
      <div>
        <h2 style="font-size:20px">🧭 {{ $t('选题') }}</h2>
        <p class="hint">{{ $t('开拍之前先看一眼现在大家在聊什么：热点来源你自己配，点了才抓；挑几条热点（或者直接写一个想法），让文本模型出几个切入角度并分项打分，挑中的带去起草。') }}</p>
      </div>
      <div class="row">
        <button class="btn primary" data-test="topics-new" @click="router.push('/topics/new')">{{ $t('+ 新建选题') }}</button>
        <button class="btn" data-test="topics-sources" @click="router.push('/topics/sources')">{{ $t('🛰 热点来源') }}</button>
        <button class="btn" data-test="topics-example" @click="copyExample">{{ $t('复制示例（不花钱）') }}</button>
      </div>
    </div>
    <div v-if="status" class="status" style="margin-bottom:8px">{{ status }}</div>
    <label v-if="archivedCount" class="row small" style="gap:6px;margin-bottom:8px" data-test="topics-show-archived">
      <input type="checkbox" v-model="showArchived" /> {{ $t('显示已归档的（{n}）', { n: archivedCount }) }}
    </label>
    <div v-if="rows.length" class="stack" data-test="topics-list">
      <router-link v-for="r in rows" :key="r.id" class="card" :to="topicRoute(r.id)" style="display:flex;gap:14px;align-items:center;text-decoration:none;color:inherit;padding:12px 14px" data-test="topics-row">
        <span style="width:52px;height:52px;flex:none;border-radius:var(--r-sm);background:var(--panel3);display:flex;align-items:center;justify-content:center;font-size:22px">🧭</span>
        <span style="flex:1;min-width:0">
          <b>{{ r.title || r.id }}</b>
          <span v-if="r.status === 'error'" class="pill bad">{{ $t('文件有问题') }}</span>
          <span v-if="r.archived" class="pill" data-test="topics-archived">{{ $t('已归档') }}</span>
          <div class="hint mono">{{ r.id }}</div>
          <div v-if="r.status === 'error'" class="hint small">{{ r.error }}</div>
          <div v-else class="chips" style="margin-top:4px">
            <span class="pill">{{ $t('热点 {n}', { n: r.trends || 0 }) }}</span>
            <span class="pill">{{ $t('角度 {n}', { n: r.angles || 0 }) }}</span>
            <span v-if="r.best" class="pill" :class="VERDICT_CLASS[r.best.verdict]" data-test="topics-best">{{ $t('最高 {n} 分', { n: r.best.total }) }} · {{ verdictName(r.best) }}</span>
          </div>
        </span>
      </router-link>
    </div>
    <div v-else-if="store.topicsLoaded" class="card" data-test="topics-empty">
      <h3>{{ $t('还没有选题卡') }}</h3>
      <p class="hint">{{ $t('三条路：先去「热点来源」配一两条来源再抓热点；或者「新建选题」直接写一个想法；或者「复制示例」拿一张现成的卡看看长什么样（不花钱）。') }}</p>
    </div>
    <div v-else class="empty">{{ $t('读取列表…') }}</div>
  </div>
</template>
