// 镜头页的台词识别结果：开口 / 收口时间、处置建议、入出点冲突，以及两个动作——
// 「采用建议入出点」（草稿走逐镜 PUT，制作中走 revise 的 shot_edit）、「这镜改走配音」（后期块 PUT，只加这一镜）。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'

const puts = []
const revises = []
let layers = {}
vi.mock('../src/store.js', () => {
  const { reactive } = require('vue')
  const store = reactive({ projectId: 'EP1', detail: null, cast: [], summary: null, gen: null, postLayers: null })
  return {
    store,
    refreshProject: vi.fn(async () => {}),
    withBusy: vi.fn(async (fn) => fn()),
    runGenerate: vi.fn(), retake: vi.fn(), review: vi.fn(),
    cameraOptionsFor: () => ({ shots: [] }),
    reviseEdit: vi.fn(async (mutation) => { revises.push(mutation); return { id: 'EP1-v2' } }),
  }
})
vi.mock('../src/api.js', () => ({
  get: vi.fn(async (url) => (url.endsWith('/post-layers') ? layers : { candidates: [] })),
  post: vi.fn(), del: vi.fn(), pollTask: vi.fn(),
  put: vi.fn(async (url, body) => { puts.push([url, body]); return {} }),
  ep: (id) => `/api/episodes/storyvideo/${id}`,
}))
const confirmMock = vi.fn(async () => true)
const toastMock = vi.fn()
vi.mock('../src/ui.js', async (orig) => ({ ...(await orig()), confirm: (...a) => confirmMock(...a), notice: vi.fn(), toast: (...a) => toastMock(...a) }))

import Shots from '../src/views/project/Shots.vue'
import { store } from '../src/store.js'
import { en } from '../src/locales/en.js'
import { PROBLEM_KINDS } from '../src/problems.js'

const shot = (id, extra = {}) => ({
  id, dur: 8, cast: [], ref_frame: null, camera_move: '', shot: '中景', art: 'a', motion: 'm', sfx: '', entry_state: '', exit_state: '',
  speech_mode: '', gaze: '', purpose: '', scene_type: '', readable_text: [], entry: null, exit: null, axis: null, boundary_change: '', withhold: [],
  lines: [{ who: 'a', zh: '你怎么才来？', tone: '' }], budget: null, frame_url: null, video_url: `/v/${id}.mp4`, cut_in: null, use_seconds: null,
  links: { referenced_by: [], voice_over: [], inserts_after: [], notebook_text: [] }, ...extra,
})
const asr = (extra = {}) => ({
  status: 'pass', cer: 0, expected: '你怎么才来？', heard: '你怎么才来', fresh: true, speech_start: 5.2, speech_end: 7.5,
  line_times: [{ start: 5.2, end: 7.5 }], suggest: { action: 'keep', reason: '原声可用', notes: [], dubbed: false, missing_tts: [] }, cut: null, ...extra,
})
const CUT = { speech: [5.2, 7.5], used: [0, 3], head_cut: 0, tail_cut: 4.5, cut_in: 4.85, use_seconds: 3.05, out: 7.9 }

async function mountAt(shotId) {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/drama/p/:id/shots/:shotId?', component: Shots }] })
  await router.push(`/drama/p/EP1/shots/${shotId}`)
  await router.isReady()
  const w = mount(Shots, { global: { plugins: [router] } })
  await flushPromises()
  return { w, router }
}

beforeEach(() => {
  puts.length = 0; revises.length = 0; layers = { post_graphics: {} }
  confirmMock.mockClear(); confirmMock.mockImplementation(async () => true); toastMock.mockClear()
  store.detail = { editable: true, locked: false, shots: [shot('S1', { use_seconds: 3, asr: asr({ cut: CUT }) })] }
})

describe('镜头页 · 台词识别的时间与建议', () => {
  it('显示开口 / 收口、片中用哪一段、建议与入出点冲突', async () => {
    const { w } = await mountAt('S1')
    expect(w.find('[data-test="asr-times"]').text()).toContain('开口 5.2s · 收口 7.5s')
    expect(w.find('[data-test="asr-times"]').text()).toContain('片中入点 自动、用 3s')
    expect(w.find('[data-test="asr-suggest"]').text()).toContain('原声可用')
    expect(w.find('[data-test="asr-cut"]').text()).toContain('台词在 5.2–7.5 秒，片中只用了 0–3 秒')
    expect(w.find('[data-test="asr-cut"]').text()).toContain('建议入点 4.85 秒、片中时长 3.05 秒（出点 7.9 秒）')
    expect(w.find('[data-test="asr-dub"]').exists()).toBe(false)
    expect(w.find('[data-test="asr-stale"]').exists()).toBe(false)
  })

  it('老报告没有时间字段：只显示原来那一行，不出时间和入出点', async () => {
    store.detail = { editable: true, locked: false, shots: [shot('S1', { asr: { status: 'pass', cer: 0, expected: '你怎么才来？', heard: '你怎么才来' } })] }
    const { w } = await mountAt('S1')
    expect(w.text()).toContain('台词识别：')
    expect(w.find('[data-test="asr-times"]').exists()).toBe(false)
    expect(w.find('[data-test="asr-cut"]').exists()).toBe(false)
    expect(w.find('[data-test="asr-suggest"]').exists()).toBe(false)
  })

  it('视频重出过：只说识别结果过时了，不给时间、建议和动作', async () => {
    store.detail = { editable: true, locked: false, shots: [shot('S1', { asr: asr({ fresh: false, speech_start: null, speech_end: null, line_times: null, suggest: null }) })] }
    const { w } = await mountAt('S1')
    expect(w.find('[data-test="asr-stale"]').text()).toContain('重跑一次台词识别')
    expect(w.find('[data-test="asr-times"]').exists()).toBe(false)
    expect(w.find('[data-test="asr-adopt-cut"]').exists()).toBe(false)
  })

  it('采用建议入出点（草稿）：确认框说明不花钱，逐镜 PUT 只带 cut_in / use_seconds', async () => {
    const { w } = await mountAt('S1')
    await w.find('[data-test="asr-adopt-cut"]').trigger('click')
    await flushPromises()
    expect(confirmMock.mock.calls[0][0]).toContain('只改剪辑，不重新生成，不花钱')
    expect(puts).toEqual([['/api/episodes/storyvideo/EP1/shots/S1', { cut_in: 4.85, use_seconds: 3.05 }]])
    expect(revises).toEqual([])
  })

  it('采用建议入出点（制作中）：走 revise 的 shot_edit，不直接写', async () => {
    store.detail = { editable: false, locked: true, shots: [shot('S1', { use_seconds: 3, asr: asr({ cut: CUT }) })] }
    const { w, router } = await mountAt('S1')
    await w.find('[data-test="asr-adopt-cut"]').trigger('click')
    await flushPromises()
    expect(confirmMock.mock.calls[0][0]).toContain('会保存为一个新版本')
    expect(revises).toEqual([{ kind: 'shot_edit', shot_id: 'S1', cut_in: 4.85, use_seconds: 3.05 }])
    expect(puts).toEqual([])
    expect(router.currentRoute.value.fullPath).toBe('/drama/p/EP1-v2/shots/S1')
  })

  it('取消确认：什么都不发', async () => {
    confirmMock.mockImplementation(async () => false)
    const { w } = await mountAt('S1')
    await w.find('[data-test="asr-adopt-cut"]').trigger('click')
    await flushPromises()
    expect(puts).toEqual([]); expect(revises).toEqual([])
  })

  it('这镜改走配音：把这一镜加进配音镜，原有的配音设置和别的后期块不动', async () => {
    const suggest = { action: 'dub', reason: '有人声但念错了（字错率 0.8）：画面留着，这镜改走配音', notes: ['先去角色页给阿宁绑一个 TTS 音色，不绑的话后期合成会被拦下'], dubbed: false, missing_tts: ['阿宁'] }
    store.detail = { editable: true, locked: false, shots: [shot('S2', { asr: asr({ status: 'fail', cer: 0.8, suggest }) })] }
    layers = { post_graphics: { dubbing: { mode: 'shots', shots: ['S1'], duck: 0.2 }, silence: [{ shot: 'S1', at: 0, dur: 1 }] } }
    const { w } = await mountAt('S2')
    expect(w.find('[data-test="asr-suggest"]').text()).toContain('这镜改走配音')
    expect(w.find('[data-test="asr-suggest"]').text()).toContain('先去角色页给阿宁绑一个 TTS 音色')
    await w.find('[data-test="asr-dub"]').trigger('click')
    await flushPromises()
    expect(confirmMock.mock.calls[0][0]).toContain('不重新生成视频，不发请求')
    expect(confirmMock.mock.calls[0][0]).toContain('给阿宁绑一个 TTS 音色')
    expect(puts).toEqual([['/api/episodes/storyvideo/EP1/post-layers', {
      post_graphics: { dubbing: { mode: 'shots', shots: ['S1', 'S2'], duck: 0.2 }, silence: [{ shot: 'S1', at: 0, dur: 1 }] },
    }]])
  })

  it('配音没开时只配这一镜；全集已经在配音就不再写', async () => {
    const suggest = { action: 'dub', reason: 'x', notes: [], dubbed: false, missing_tts: [] }
    store.detail = { editable: true, locked: false, shots: [shot('S2', { asr: asr({ status: 'fail', cer: 0.8, suggest }) })] }
    const first = await mountAt('S2')
    await first.w.find('[data-test="asr-dub"]').trigger('click')
    await flushPromises()
    expect(puts[0][1]).toEqual({ post_graphics: { dubbing: { mode: 'shots', shots: ['S2'], duck: 0.15 } } })
    puts.length = 0
    layers = { post_graphics: { dubbing: { mode: 'all' } } }
    const second = await mountAt('S2')
    await second.w.find('[data-test="asr-dub"]').trigger('click')
    await flushPromises()
    expect(puts).toEqual([])
    expect(toastMock).toHaveBeenCalled()
  })

  it('已经在走配音的镜、建议重拍的镜不给「改走配音」按钮', async () => {
    const dubbed = { action: 'dub', reason: 'x', notes: ['这一镜已经在走配音，成片里配音会盖过原声'], dubbed: true, missing_tts: [] }
    store.detail = { editable: true, locked: false, shots: [shot('S1', { asr: asr({ status: 'fail', suggest: dubbed }) }),
      shot('S2', { asr: asr({ status: 'silent', suggest: { action: 'retake', reason: '该说话没说（没识别到人声）：画面里的嘴没动，配音会穿帮，建议重拍', notes: [], dubbed: false, missing_tts: [] } }) })] }
    const a = await mountAt('S1')
    expect(a.w.find('[data-test="asr-dub"]').exists()).toBe(false)
    const b = await mountAt('S2')
    expect(b.w.find('[data-test="asr-suggest"]').text()).toContain('重拍')
    expect(b.w.find('[data-test="asr-dub"]').exists()).toBe(false)
  })
})

describe('台词识别时间 · 文案', () => {
  it('新分类「剪辑」前后端一致，这一项的界面文案都有英文', () => {
    expect(PROBLEM_KINDS.edit).toBe('剪辑')
    for (const key of ['剪辑', '原声可用', '先听一遍', '这镜改走配音', '采用建议入出点', '开口 {a}s · 收口 {b}s', '建议：', '改走配音', '到镜尾',
      '建议改走配音：{shots}', '建议重拍：{shots}', '入出点会截掉台词：{shots}（镜头页可以一键采用建议值）']) {
      expect(en[key], key).toBeTruthy()
      expect(/[一-鿿]/.test(en[key]), key).toBe(false)
    }
  })
})
