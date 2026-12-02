<script setup>
// 镜头列表里的看帧自检角标：检过才出（没检过、图还没生成、没有可核对的声明都不占地方）。
// state 是详情接口 shots[].vision.frames / .videos：{ status, fail_count }。只摆结果，不代表任何审片裁决。
import { computed } from 'vue'
import { t } from '../i18n.js'

const props = defineProps({
  state: { type: Object, default: null },
  gate: { type: String, default: 'frames' },   // frames / videos
})
const WHAT = { frames: '首帧', videos: '视频' }
const view = computed(() => {
  const what = t(WHAT[props.gate] || '首帧')
  const status = props.state?.status
  if (status === 'problems') return { cls: 'bad', text: t('{what}自检 {n} 处不符', { what, n: props.state.fail_count || 0 }) }
  if (status === 'ok') return { cls: 'ok', text: t('{what}自检 ✓', { what }) }
  if (status === 'stale') return { cls: 'hint', text: t('{what}自检过时', { what }) }
  if (status === 'failed') return { cls: 'warn', text: t('{what}自检没检成', { what }) }
  return null
})
</script>

<template>
  <span v-if="view" class="small" :class="view.cls" data-test="vision-badge" :title="$t('看帧自检是模型按核对单看图的判断，不是审片裁决')">{{ view.text }}</span>
</template>
