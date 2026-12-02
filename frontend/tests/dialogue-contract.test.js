// 台词契约：① 镜头编辑器的台词行多一格「开口秒」（回读、保存时随台词一起发、留空发 null、越界 / 倒序先在界面拦下）；
// ② 「开始制作」前的确认框点名台词确定装不下的镜，点了才带 force 发 prepare；③ 生成确认框在花钱前点名同一批镜。
// api / store 全 mock，不碰真后端；弹窗用真的 ui.js（modal.current），不替用户做决定。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'

const calls = []
let check = null
vi.mock('../src/store.js', () => {
  const { reactive } = require('vue')
  const store = reactive({ projectId: 'EP1', detail: null, cast: [], summary: null, gen: null, postLayers: null })
  return {
    store,
    loadProject: vi.fn(async () => {}),
    refreshProject: vi.fn(async () => { calls.push(['refresh']) }),
    withBusy: vi.fn(async (fn) => fn()),
    runGenerate: vi.fn(), retake: vi.fn(), review: vi.fn(),
    cameraOptionsFor: () => ({ shots: [] }),
    reviseEdit: vi.fn(async (mutation) => { calls.push(['revise', mutation]); return null }),
    capabilityCheck: vi.fn(async () => check),
  }
})
vi.mock('../src/api.js', () => ({
  get: vi.fn(async () => ({ candidates: [] })), del: vi.fn(), pollTask: vi.fn(),
  post: vi.fn(async (url, body) => { calls.push(['post', url, body]); return {} }),
  put: vi.fn(async (url, body) => { calls.push(['put', url, body]); return {} }),
  ep: (id) => `/api/episodes/storyvideo/${id}`,
}))

import Shots from '../src/views/project/Shots.vue'
import Project from '../src/views/Project.vue'
import ModalHost from '../src/components/ModalHost.vue'
import { store } from '../src/store.js'
import { custom, modal } from '../src/ui.js'

const shot = (id, extra = {}) => ({
  id, dur: 6, cast: ['lin'], ref_frame: null, camera_move: '', shot: '中景', art: 'a', motion: 'm', sfx: '', entry_state: '', exit_state: '',
  speech_mode: '', gaze: '', purpose: '', scene_type: '', readable_text: [], entry: null, exit: null, axis: null, boundary_change: '', withhold: [], lines: [],
  budget: null, frame_url: null, video_url: null, links: { referenced_by: [], voice_over: [], inserts_after: [], notebook_text: [] }, ...extra,
})
const LINES = [{ who: 'lin', zh: '你怎么才来？', tone: '压着火', at: 1.5 }, { who: 'lin', zh: '路上堵车了。', tone: '', at: null }]
const GATE_ISSUE = { level: 'error', role: 'dialogue', shots: ['S1'], shot_id: 'S1', over_seconds: 1.67, message: 'S1 的台词 30 字按正常语速（4.5 字/秒）从第 0 秒说起也要 6.67 秒，本镜只有 5 秒，超出 1.67 秒——生成出来台词会被截掉；拆成两镜、删词，或把本镜时长加到 8 秒以上' }

async function mountShot(shotId) {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/drama/p/:id/shots/:shotId?', component: Shots }] })
  await router.push(`/drama/p/EP1/shots/${shotId}`)
  await router.isReady()
  const w = mount(Shots, { global: { plugins: [router] } })
  await flushPromises()
  return w
}
const saveButton = (w) => w.findAll('button').find((b) => b.text() === '保存这一镜' || b.text() === '保存并预告费用')
const puts = () => calls.filter(([k]) => k === 'put')

beforeEach(() => {
  calls.length = 0
  check = null
  modal.current = null
  store.cast = [{ id: 'lin', name: '林夏', kind: 'character' }]
  store.summary = null
  store.detail = { id: 'EP1', editable: true, locked: false, shots: [shot('S1', { lines: LINES }), shot('S2')] }
})

describe('镜头编辑器 · 台词行的开口秒', () => {
  it('每句台词一格开口秒：回读已有值，没写的留空；下面有一行说明', async () => {
    const w = await mountShot('S1')
    const inputs = w.findAll('[data-test="line-at"]')
    expect(inputs.length).toBe(2)
    expect(inputs[0].element.value).toBe('1.5')
    expect(inputs[1].element.value).toBe('')
    expect(inputs[0].attributes('placeholder')).toBe('开口秒')
    expect(w.find('[data-test="line-at-hint"]').text()).toContain('模型不一定守')
    // 没台词的镜：没有这一格，也没有说明
    const empty = await mountShot('S2')
    expect(empty.findAll('[data-test="line-at"]').length).toBe(0)
    expect(empty.find('[data-test="line-at-hint"]').exists()).toBe(false)
  })

  it('保存：开口秒随台词一起发（数字）；清空发 null', async () => {
    const w = await mountShot('S1')
    const inputs = w.findAll('[data-test="line-at"]')
    await inputs[1].setValue('4')
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(puts().length).toBe(1)
    expect(puts()[0][1]).toBe('/api/episodes/storyvideo/EP1/shots/S1')
    expect(puts()[0][2].lines.map((l) => l.at)).toEqual([1.5, 4])
    expect(puts()[0][2].lines[0]).toMatchObject({ who: 'lin', zh: '你怎么才来？', tone: '压着火' })
    await inputs[0].setValue('')
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(puts()[1][2].lines.map((l) => l.at)).toEqual([null, 4])
  })

  it('超出本镜时长、或后一句比前一句早：界面先拦下，不发请求', async () => {
    const w = await mountShot('S1')
    const inputs = w.findAll('[data-test="line-at"]')
    await inputs[1].setValue('6')
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(puts().length).toBe(0)
    expect(w.text()).toContain('开口秒要在 0 和本镜时长（6 秒）之间')
    await inputs[1].setValue('1')
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(puts().length).toBe(0)
    expect(w.text()).toContain('开口秒要按台词顺序从早到晚')
    await inputs[1].setValue('3')
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(puts().length).toBe(1)
  })

  it('制作中改开口秒：走「保存为新版本」那条路，开口秒在改动里', async () => {
    store.detail = { id: 'EP1', editable: false, locked: true, shots: [shot('S1', { lines: LINES })] }
    const w = await mountShot('S1')
    await w.findAll('[data-test="line-at"]')[1].setValue('4.5')
    await saveButton(w).trigger('click')
    await flushPromises()
    expect(puts().length).toBe(0)
    const revise = calls.find(([k]) => k === 'revise')
    expect(revise[1]).toMatchObject({ kind: 'shot_edit', shot_id: 'S1' })
    expect(revise[1].lines.map((l) => l.at)).toEqual([1.5, 4.5])
  })
})

async function mountProject() {
  const gate = { total: 2, done: 0, missing: [], passed: [], pending: [], retake: [], stale: [] }
  store.summary = { frames: gate, videos: gate, final: { exists: false, kind: null, decision: null }, next_step: { key: 'start', label: '开始制作', hint: '' } }
  const r = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/drama/p/:id', component: Project, children: [{ path: 'overview', component: { template: '<div/>' } }] },
  ] })
  await r.push('/drama/p/EP1/overview'); await r.isReady()
  const w = mount({ template: '<router-view />' }, { global: { plugins: [r] } })
  await flushPromises()
  return w
}
const posts = () => calls.filter(([k]) => k === 'post').map(([, url]) => url)

describe('开始制作 · 台词时长硬门', () => {
  it('有镜的台词确定装不下：先弹检查框点名；「先去改」什么都不发', async () => {
    check = { issues: [], errors: 0, warnings: 0, dialogue: { errors: 1, issues: [GATE_ISSUE] } }
    const w = await mountProject()
    const host = mount(ModalHost)
    await w.find('.next .btn').trigger('click')
    await flushPromises()
    expect(modal.current.view).toBe('capability')
    const rows = host.findAll('[data-test="dialogue-gate-issue"]')
    expect(rows.length).toBe(1)
    expect(rows[0].text()).toContain('S1 的台词 30 字')
    expect(rows[0].text()).toContain('超出 1.67 秒')
    expect(host.find('[data-test="dialogue-gate-hint"]').text()).toContain('这 1 镜的台词')
    const go = host.find('[data-test="capability-go"]')
    expect(go.text()).toBe('强制开始制作')
    expect(go.classes()).toContain('danger')
    // 能力检查那句「标 ✗ 的是……必定被拒的参数」不出现：这次没有能力问题
    expect(host.text()).not.toContain('必定被拒的参数')
    modal.current.resolve(false)
    await flushPromises()
    expect(posts()).toEqual([])
  })

  it('点「强制开始制作」：带 force 发 prepare', async () => {
    check = { issues: [], errors: 0, warnings: 0, dialogue: { errors: 1, issues: [GATE_ISSUE] } }
    const w = await mountProject()
    const host = mount(ModalHost)
    await w.find('.next .btn').trigger('click')
    await flushPromises()
    await host.find('[data-test="capability-go"]').trigger('click')
    await flushPromises()
    expect(posts()).toEqual(['/api/episodes/storyvideo/EP1/prepare?force=true'])
  })

  it('台词都装得下：还是原来那句确认，prepare 不带 force', async () => {
    check = { issues: [], errors: 0, warnings: 0, dialogue: { errors: 0, issues: [] } }
    const w = await mountProject()
    await w.find('.next .btn').trigger('click')
    await flushPromises()
    expect(modal.current.view).not.toBe('capability')
    modal.current.resolve(true)
    await flushPromises()
    expect(posts()).toEqual(['/api/episodes/storyvideo/EP1/prepare'])
  })

  it('只有能力提醒、没有台词问题：检查框照旧，不带 force', async () => {
    check = { issues: [{ level: 'warn', role: 'video', message: '视频模型还没配置——去「模型设置」' }], errors: 0, warnings: 1, dialogue: { errors: 0, issues: [] } }
    const w = await mountProject()
    const host = mount(ModalHost)
    await w.find('.next .btn').trigger('click')
    await flushPromises()
    expect(host.findAll('[data-test="dialogue-gate-issue"]').length).toBe(0)
    const go = host.find('[data-test="capability-go"]')
    expect(go.text()).toBe('开始制作')
    await go.trigger('click')
    await flushPromises()
    expect(posts()).toEqual(['/api/episodes/storyvideo/EP1/prepare'])
  })
})

describe('生成确认框 · 花钱前点名', () => {
  const estimate = (extra = {}) => ({ pending_count: 1, already_have_count: 0, items: [{ shot_id: 'S1', model: 'x', duration: 5 }], ...extra })

  it('这一批里有台词确定装不下的镜：红字点名，确认按钮写明「台词会被截」', async () => {
    const host = mount(ModalHost)
    custom({ view: 'estimate', through: 'videos', only: null, estimate: estimate({ dialogue_overflow: [{ shot_id: 'S1', over_seconds: 1.67, message: GATE_ISSUE.message }] }) })
    await flushPromises()
    const box = host.find('[data-test="estimate-dialogue-overflow"]')
    expect(box.exists()).toBe(true)
    expect(box.classes()).toContain('bad')
    expect(box.text()).toContain('这 1 镜的台词确定装不下本镜时长')
    expect(box.text()).toContain('S1 的台词 30 字')
    expect(host.text()).toContain('台词会被截，仍然生成')
    expect(host.text()).not.toContain('确认生成，开始花钱')
    modal.current.resolve(false)
  })

  it('没有这样的镜（或老后端没给这个字段）：确认框跟以前一样', async () => {
    const host = mount(ModalHost)
    custom({ view: 'estimate', through: 'videos', only: null, estimate: estimate({ dialogue_overflow: [] }) })
    await flushPromises()
    expect(host.find('[data-test="estimate-dialogue-overflow"]').exists()).toBe(false)
    expect(host.text()).toContain('确认生成，开始花钱')
    modal.current.resolve(false)
    await flushPromises()
    custom({ view: 'estimate', through: 'frames', only: null, estimate: estimate() })
    await flushPromises()
    expect(host.find('[data-test="estimate-dialogue-overflow"]').exists()).toBe(false)
    expect(host.text()).toContain('确认生成，开始花钱')
    modal.current.resolve(false)
  })
})
