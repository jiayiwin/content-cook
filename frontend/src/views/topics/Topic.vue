<script setup>
// 选题卡外壳（docs/topics-spec.md §6）：左栏导航（选题卡 / 高级），顶部摘要（热点 n · 角度 n · 最高分与结论）；正文是子路由。
import { computed, watch } from 'vue'
import { useRoute } from 'vue-router'
import { store } from '../../store.js'
import { notice } from '../../ui.js'
import { t } from '../../i18n.js'
import { loadTopic, topicRoute, verdictName, VERDICT_CLASS } from '../../topics.js'

const route = useRoute()
watch(() => route.params.id, (id) => {
  if (!id || !route.path.startsWith('/topics/t/')) return
  loadTopic(id).catch(e => notice(t('打开失败：{msg}', { msg: e.message })))
}, { immediate: true })

const s = computed(() => store.topic)
const d = computed(() => store.topicDetail)
const best = computed(() => d.value?.best || null)
</script>

<template>
  <div v-if="!s" class="page"><div class="empty">{{ $t('打开中…') }}</div></div>
  <div v-else class="ws" data-test="topic-shell">
    <nav class="ws-nav">
      <div class="head">
        <h2>{{ s.title || s.id }}</h2>
        <div class="id">{{ s.id }}<span v-if="s.archived"> · {{ $t('已归档') }}</span></div>
      </div>
      <router-link class="nav" :to="topicRoute(s.id, 'card')">{{ $t('选题卡') }} <span class="n">{{ (s.angles || []).length }}</span></router-link>
      <router-link class="nav" :to="topicRoute(s.id, 'advanced')">{{ $t('高级') }}</router-link>
    </nav>
    <div class="ws-main">
      <div class="ws-top">
        <div class="prog" data-test="topic-progress">
          <span>{{ $t('热点') }} <b>{{ (s.trends || []).length }}</b></span>
          <span>{{ $t('角度') }} <b>{{ (s.angles || []).length }}</b></span>
          <span v-if="best">{{ $t('最高') }} <b>{{ best.total }}</b> <span class="pill" :class="VERDICT_CLASS[best.verdict]">{{ verdictName(best) }}</span></span>
        </div>
        <div class="next">
          <span v-if="store.gen" class="status">{{ store.gen.text }}</span>
          <span v-else class="hint">🧭 {{ $t('选题') }}</span>
        </div>
      </div>
      <router-view />
    </div>
  </div>
</template>
