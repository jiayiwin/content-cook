// 看帧自检：整批入口（成本确认写明发几次请求、取消不发、POST 把确认的那几镜原样发回去、进度、过时横幅）、
// 镜头页这一镜的逐条结果、镜头列表的角标；挂在共用的 ModelReviewCard 上（别的审稿卡不受影响由各自的测试守着）。
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises, enableAutoUnmount } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'

const calls = []
const state = { reply: {}, confirm: true, task: { status: 'succeeded', result: {} }, tick: { status: 'running' } }
vi.mock('../src/api.js', () => ({
  get: vi.fn(async (url) => {
    calls.push(['get', url])
    if (url.includes('/vision-check')) {
      const gate = url.includes('gate=videos') ? 'videos' : 'frames'
      return JSON.parse(JSON.stringify(state.reply[gate] || state.reply.frames))
    }
    return { candidates: [] }
  }),
  put: vi.fn(async () => ({})), del: vi.fn(async () => ({})),
  post: vi.fn(async (url, body) => { calls.push(['post', url, body]); return { task_id: 'T1', cost_note: 'x', shots: body?.shots || [], requests: (body?.shots || []).length } }),
  pollTask: vi.fn(async (id, onTick) => { calls.push(['poll', id]); onTick?.(state.tick, 3); return state.task }),
  ep: (id) => `/api/episodes/storyvideo/${id}`,
}))
vi.mock('../src/store.js', () => {
  const { reactive } = require('vue')
  const store = reactive({ projectId: 'EP1', detail: null, cast: [], summary: null, gen: null, postLayers: null })
  return {
    store,
    refreshProject: vi.fn(async () => { calls.push(['refresh']) }),
    withBusy: vi.fn(async (fn) => fn()),
    runGenerate: vi.fn(), retake: vi.fn(), review: vi.fn(),
    cameraOptionsFor: () => ({ shots: [] }),
    reviseEdit: vi.fn(async () => null),
  }
})
vi.mock('../src/ui.js', async () => {
  const real = await vi.importActual('../src/ui.js')
  return {
    ...real,
    notice: vi.fn(async (m) => calls.push(['notice', m])),
    toast: vi.fn((m) => calls.push(['toast', m])),
    confirm: vi.fn(async (m, opts) => { calls.push(['confirm', m, opts]); return state.confirm }),
  }
})

import VisionCheckCard from '../src/components/VisionCheckCard.vue'
import VisionBadge from '../src/components/VisionBadge.vue'
import Shots from '../src/views/project/Shots.vue'
import { store } from '../src/store.js'
import { KIND_LABELS } from '../src/tasks.js'
import { PROBLEM_KINDS } from '../src/problems.js'
import { en } from '../src/locales/en.js'

const NOTE2 = '发 2 次文本模型请求（2 镜，一镜一次，带图）'
const NOTE3 = '发 3 次文本模型请求（3 镜，一镜一次，带图）'
const NOTE1 = '发 1 次文本模型请求（1 镜，一镜一次，带图）'
const FAIL = {
  id: 'people', kind: 'people', label: '出场人数', outcome: 'fail', code: 'more', observed: '2', why: '右侧多出一个背影',
  message: '看帧自检（模型判断）：本镜声明出场 1 个角色，模型在首帧里数出 2 个，依据「右侧多出一个背影」',
}
const PASS = { id: 'no_text', kind: 'no_text', label: '画面无文字', outcome: 'pass', code: '', observed: '', why: '没有看到字' }
const UNSURE = { id: 'size', kind: 'size', label: '景别', outcome: 'unsure', code: '', observed: '', why: '太暗' }
const row = (id, status, extra = {}) => ({ id, gate: 'frames', status, asked: 2, checked_at: null, items: [], images: [], stats: null, error: null, model: '', fail_count: 0, ...extra })
const FRESH = {
  gate: 'frames', review: null, stale: false, note: '', blocked: false, problems: [], task_id: null, cost_note: NOTE2,
  shots: [row('S01', 'none'), row('S02', 'none'), row('S03', 'no_image')],
  plans: { pending: { shots: ['S01', 'S02'], cost_note: NOTE2 }, all: { shots: ['S01', 'S02'], cost_note: NOTE2 } },
}
const CHECKED = {
  ...FRESH, cost_note: NOTE3,
  review: { created_at: 1757550000, model: 'vision-m', checked: 3, stale: 0, fail_count: 1, failed: 1 },
  shots: [
    row('S01', 'ok', { checked_at: 1757550000, model: 'vision-m', items: [{ ...PASS, id: 'people', label: '出场人数' }, PASS] }),
    row('S02', 'problems', { checked_at: 1757550000, model: 'vision-m', fail_count: 1, items: [FAIL, PASS, UNSURE], stats: { asked: 4, answered: 3, dropped: 1, missing: 1, failed: 1, unsure: 1 }, images: [{ at: null }] }),
    row('S03', 'failed', { checked_at: 1757550000, error: '被服务商限流（Error code: 429）' }),
  ],
  plans: { pending: { shots: ['S03'], cost_note: NOTE1 }, all: { shots: ['S01', 'S02', 'S03'], cost_note: NOTE3 } },
}
const clone = (x) => JSON.parse(JSON.stringify(x))
// 用完就卸：上一条用例挂着的镜头页会跟着 store.detail 变化重渲染、再发请求，混进下一条的断言里
enableAutoUnmount(afterEach)

function router() {
  return createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div/>' } }, { path: '/drama/p/:id/shots/:shotId?', component: { template: '<div/>' } }] })
}
async function mountCard(props = {}) {
  const w = mount(VisionCheckCard, { props, global: { plugins: [router()] } })
  await flushPromises()
  return w
}
const posts = () => calls.filter(c => c[0] === 'post')
const gets = () => calls.filter(c => c[0] === 'get' && c[1].includes('/vision-check')).map(c => c[1])

beforeEach(() => {
  calls.length = 0
  state.reply = { frames: clone(FRESH) }
  state.confirm = true
  state.task = { status: 'succeeded', result: {} }
  state.tick = { status: 'running' }
  store.projectId = 'EP1'
  store.detail = null
})

describe('看帧自检 · 整批入口', () => {
  it('还没检过：写明做法；按钮上是这次会检几镜；确认框写明发几次请求、不记重拍；取消不发请求', async () => {
    state.confirm = false
    const w = await mountCard()
    expect(gets()).toEqual(['/api/episodes/storyvideo/EP1/vision-check?gate=frames'])
    const card = w.find('[data-test="vision-check-card"]')
    expect(card.text()).toContain('看帧自检')
    expect(card.text()).toContain('模型只说看到了什么，对不对由程序和你的声明比')
    expect(card.find('[data-test="vision-check-empty"]').text()).toBe('还没检过')
    expect(card.find('[data-test="vision-check-footer"]').text()).toContain('重拍与否由你在审片里决定')
    expect(card.find('[data-test="vision-check-run"]').text()).toBe('检没检过的（2 镜）')
    expect(card.find('[data-test="vision-check-run-all"]').text()).toBe('全部重检（2 镜）')
    await card.find('[data-test="vision-check-run"]').trigger('click')
    await flushPromises()
    const asked = calls.find(c => c[0] === 'confirm')
    expect(asked[1]).toContain(`看帧自检（首帧）：${NOTE2}。`)
    expect(asked[1]).toContain('不记重拍，不改任何审片裁决')
    expect(asked[2].confirmLabel).toBe('开始自检')
    expect(posts()).toEqual([])
  })

  it('确认后把确认的那几镜原样 POST 回去，轮询时显示已检几镜，跑完重新拉结果并刷新项目', async () => {
    state.tick = { status: 'running', progress: { done: 1, total: 2 } }
    const w = await mountCard()
    let seen = ''
    const { pollTask } = await import('../src/api.js')
    pollTask.mockImplementationOnce(async (id, onTick) => {
      calls.push(['poll', id]); onTick(state.tick, 3); await flushPromises()
      seen = w.find('[data-test="vision-check-running"]').text()
      state.reply.frames = clone(CHECKED)
      return state.task
    })
    await w.find('[data-test="vision-check-run"]').trigger('click')
    await flushPromises()
    expect(posts()).toEqual([['post', '/api/episodes/storyvideo/EP1/vision-check', { gate: 'frames', shots: ['S01', 'S02'], only_pending: false }]])
    expect(seen).toBe('自检中…已检 1/2 镜（可以切走）')
    expect(calls.some(c => c[0] === 'toast' && c[1] === '看帧自检完成')).toBe(true)
    expect(calls.some(c => c[0] === 'refresh')).toBe(true)
    expect(gets().length).toBe(2)
    expect(w.find('[data-test="vision-check-meta"]').text()).toContain('检过 3 镜，1 处不符')
  })

  it('结果只列有不符 / 没检成的镜：镜号链到镜头页，句子是接口给的那句', async () => {
    state.reply.frames = clone(CHECKED)
    const w = await mountCard()
    const meta = w.find('[data-test="vision-check-meta"]').text()
    expect(meta).toContain('vision-m')
    expect(meta).toContain('1 镜没检成')
    const shots = w.findAll('[data-test="vision-check-shot"]')
    expect(shots.map(s => s.find('a').text())).toEqual(['S02', 'S03'])
    expect(shots[0].find('a').attributes('href')).toBe('/drama/p/EP1/shots/S02')
    expect(shots[0].find('[data-test="vision-check-fail"]').text()).toBe(FAIL.message)
    expect(shots[1].find('[data-test="vision-check-error"]').text()).toContain('被服务商限流')
    expect(w.find('[data-test="vision-check-clean"]').exists()).toBe(false)
    // 两个按钮各说各的量：待检 1 镜、全部 3 镜；全部重检的确认框说的是 3 次
    expect(w.find('[data-test="vision-check-run"]').text()).toBe('检没检过的（1 镜）')
    await w.find('[data-test="vision-check-run-all"]').trigger('click')
    await flushPromises()
    expect(calls.find(c => c[0] === 'confirm')[1]).toContain(NOTE3)
    expect(posts()[0][2]).toEqual({ gate: 'frames', shots: ['S01', 'S02', 'S03'], only_pending: false })
  })

  it('都检过且没有不符：给一句结论；没有待检的镜时「检没检过的」按钮不可点', async () => {
    const clean = clone(CHECKED)
    clean.shots = [clean.shots[0]]
    clean.review = { ...clean.review, checked: 1, fail_count: 0, failed: 0 }
    clean.plans = { pending: { shots: [], cost_note: '' }, all: { shots: ['S01'], cost_note: NOTE1 } }
    state.reply.frames = clean
    const w = await mountCard()
    expect(w.find('[data-test="vision-check-clean"]').text()).toBe('检过的镜里没发现和声明不符的地方')
    expect(w.find('[data-test="vision-check-run"]').attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="vision-check-run-all"]').attributes('disabled')).toBeUndefined()
  })

  it('过时：横幅用接口的话，「重新检」只检待检的那几镜', async () => {
    const stale = clone(CHECKED)
    stale.stale = true
    stale.note = '有 1 镜的图重出过或声明改过，自检结果过时——重新检一次'
    stale.shots[0].status = 'stale'
    stale.plans.pending = { shots: ['S01', 'S03'], cost_note: NOTE2 }
    state.reply.frames = stale
    const w = await mountCard()
    const banner = w.find('[data-test="vision-check-stale"]')
    expect(banner.text()).toContain('有 1 镜的图重出过或声明改过')
    await banner.find('[data-test="vision-check-rerun"]').trigger('click')
    await flushPromises()
    expect(calls.find(c => c[0] === 'confirm')[1]).toContain(NOTE2)
    expect(posts()[0][2]).toEqual({ gate: 'frames', shots: ['S01', 'S03'], only_pending: false })
  })

  it('切到视频：换一道闸重新拉；打开时已有任务在跑就接着轮询', async () => {
    state.reply.videos = { ...clone(FRESH), gate: 'videos', task_id: 'T9' }
    const w = await mountCard()
    await w.find('[data-test="vision-check-gate-videos"]').trigger('click')
    await flushPromises()
    expect(gets()[1]).toBe('/api/episodes/storyvideo/EP1/vision-check?gate=videos')
    expect(w.find('[data-test="vision-check-card-name"]').text()).toBe('视频')
    expect(calls.some(c => c[0] === 'poll' && c[1] === 'T9')).toBe(true)
    expect(posts()).toEqual([])
  })

  it('任务失败弹出原因；POST 被拒（没配模型 / 不支持看图）也把接口的话给人看', async () => {
    state.task = { status: 'failed', error: '「模型设置」里的文本模型不支持看图——换一个支持图片输入的模型再试' }
    const w = await mountCard()
    await w.find('[data-test="vision-check-run"]').trigger('click')
    await flushPromises()
    const failed = calls.find(c => c[0] === 'notice')
    expect(failed[1]).toContain('看帧自检失败：')
    expect(failed[1]).toContain('不支持看图')
    calls.length = 0
    const { post } = await import('../src/api.js')
    post.mockImplementationOnce(async () => { throw new Error('还没有可用的文本模型') })
    await w.find('[data-test="vision-check-run"]').trigger('click')
    await flushPromises()
    expect(calls.find(c => c[0] === 'notice')[1]).toBe('还没有可用的文本模型')
    expect(calls.some(c => c[0] === 'poll')).toBe(false)
  })

  it('现在发不了带图的请求（没配文本模型 / 文本来源不带图）：横幅说清去哪配，按钮不可点', async () => {
    state.reply.frames = { ...clone(FRESH), blocked: true, note: '「模型设置」里的文本模型不支持看图——换一个支持图片输入的模型再试' }
    const w = await mountCard()
    expect(w.find('[data-test="vision-check-stale"]').text()).toContain('不支持看图')
    expect(w.find('[data-test="vision-check-run"]').attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="vision-check-run-all"]').attributes('disabled')).toBeDefined()
  })
})

describe('看帧自检 · 镜头页的这一镜', () => {
  const single = (id) => {
    const reply = clone(CHECKED)
    reply.shots = reply.shots.filter(s => s.id === id)
    reply.plans = { pending: { shots: [], cost_note: '' }, all: { shots: [id], cost_note: NOTE1 } }
    return reply
  }

  it('逐条摆结果：不符的给接口那句，对上的 / 看不出的给模型看到什么和依据；漏答与丢掉的回答有数', async () => {
    state.reply.frames = single('S02')
    const w = await mountCard({ shotId: 'S02', gate: 'frames' })
    expect(gets()).toEqual(['/api/episodes/storyvideo/EP1/vision-check?gate=frames&shot=S02'])
    expect(w.find('[data-test="vision-check-gate-videos"]').exists()).toBe(false)     // 闸是固定的，不给切
    const items = w.findAll('[data-test="vision-check-item"]')
    expect(items.map(i => i.find('.pill').text())).toEqual(['不符', '对上了', '看不出'])
    expect(items[0].find('[data-test="vision-check-fail"]').text()).toBe(FAIL.message)
    expect(items[1].text()).toContain('画面无文字')
    expect(items[1].text()).toContain('依据：没有看到字')
    expect(w.find('[data-test="vision-check-skipped"]').text()).toBe('模型漏答 1 条，另有 1 条回答不合格被丢掉')
    const run = w.find('[data-test="vision-check-run"]')
    expect(run.text()).toBe('重新检这一镜')
    await run.trigger('click')
    await flushPromises()
    expect(calls.find(c => c[0] === 'confirm')[1]).toContain(`看帧自检（首帧）：${NOTE1}。`)
    expect(posts()[0][2]).toEqual({ gate: 'frames', shots: ['S02'], only_pending: false })
  })

  it('没检过 / 没检成 / 没图：各说各的话，没图时按钮不可点', async () => {
    const none = clone(FRESH)
    none.shots = [none.shots[0]]
    none.plans = { pending: { shots: ['S01'], cost_note: NOTE1 }, all: { shots: ['S01'], cost_note: NOTE1 } }
    state.reply.frames = none
    let w = await mountCard({ shotId: 'S01', gate: 'frames' })
    expect(w.find('[data-test="vision-check-empty"]').text()).toBe('这一镜还没检过')
    expect(w.find('[data-test="vision-check-run"]').text()).toBe('检这一镜')
    state.reply.frames = single('S03')
    w = await mountCard({ shotId: 'S03', gate: 'frames' })
    expect(w.find('[data-test="vision-check-error"]').text()).toContain('上次没检成：被服务商限流')
    const gone = clone(FRESH)
    gone.shots = [row('S03', 'no_image')]
    gone.plans = { pending: { shots: [], cost_note: '' }, all: { shots: [], cost_note: '' } }
    state.reply.frames = gone
    w = await mountCard({ shotId: 'S03', gate: 'frames' })
    expect(w.find('[data-test="vision-check-run"]').attributes('disabled')).toBeDefined()
    expect(w.findAll('[data-test="vision-check-item"]').length).toBe(0)
  })

  it('视频：说明看的是哪几帧；父页面的状态变了就重新拉一次', async () => {
    const reply = single('S02')
    reply.gate = 'videos'
    reply.shots[0].images = [{ at: 0.3 }, { at: 1 }, { at: 1.7 }]
    state.reply.videos = reply
    const w = await mountCard({ shotId: 'S02', gate: 'videos', refreshKey: 'problems' })
    expect(w.find('[data-test="vision-check-meta"]').text()).toContain('看的是视频里这几帧：0.3s / 1s / 1.7s')
    expect(gets().length).toBe(1)
    await w.setProps({ refreshKey: 'stale' })
    await flushPromises()
    expect(gets()).toEqual(Array(2).fill('/api/episodes/storyvideo/EP1/vision-check?gate=videos&shot=S02'))
  })
})

describe('看帧自检 · 角标与接线', () => {
  it('角标：检过才出，不符 / 通过 / 过时 / 没检成各一种说法', () => {
    const text = (state_, gate = 'frames') => {
      const w = mount(VisionBadge, { props: { state: state_, gate } })
      return w.find('[data-test="vision-badge"]').exists() ? w.find('[data-test="vision-badge"]').text() : null
    }
    expect(text({ status: 'problems', fail_count: 2 })).toBe('首帧自检 2 处不符')
    expect(text({ status: 'ok', fail_count: 0 }, 'videos')).toBe('视频自检 ✓')
    expect(text({ status: 'stale', fail_count: 0 })).toBe('首帧自检过时')
    expect(text({ status: 'failed', fail_count: 0 })).toBe('首帧自检没检成')
    for (const quiet of [null, { status: 'none' }, { status: 'no_image' }, { status: 'no_items' }]) expect(text(quiet)).toBe(null)
  })

  const shot = (id, extra = {}) => ({
    id, dur: 4, cast: [], ref_frame: null, camera_move: '', shot: '中景', art: 'a', motion: 'm', sfx: '', entry_state: '', exit_state: '',
    speech_mode: '', gaze: '', purpose: '', readable_text: [], entry: null, exit: null, axis: null, boundary_change: '', withhold: [], lines: [],
    budget: null, frame_url: null, video_url: null, vision: null, links: { referenced_by: [], voice_over: [], inserts_after: [], notebook_text: [] }, ...extra,
  })
  async function mountShots(path) {
    const r = createRouter({ history: createMemoryHistory(), routes: [{ path: '/drama/p/:id/shots/:shotId?', component: Shots }] })
    await r.push(path)
    await r.isReady()
    const w = mount(Shots, { global: { plugins: [r] } })
    await flushPromises()
    return w
  }

  it('镜头列表：有首帧才出整批入口，每镜的角标读详情里的 vision', async () => {
    store.detail = { editable: false, locked: true, shots: [shot('S1'), shot('S2')] }
    let w = await mountShots('/drama/p/EP1/shots')
    expect(w.find('[data-test="vision-check-card"]').exists()).toBe(false)
    expect(gets()).toEqual([])                                                     // 没图：一个请求都不发
    store.detail = { editable: false, locked: true, shots: [
      shot('S1', { frame_url: '/f/S1', vision: { frames: { status: 'problems', fail_count: 1 }, videos: { status: 'no_image', fail_count: 0 } } }),
      shot('S2', { frame_url: '/f/S2', video_url: '/v/S2', vision: { frames: { status: 'ok', fail_count: 0 }, videos: { status: 'stale', fail_count: 0 } } }),
      shot('S3', { frame_url: '/f/S3' }),
    ] }
    w = await mountShots('/drama/p/EP1/shots')
    expect(w.find('[data-test="vision-check-card"]').exists()).toBe(true)
    expect(w.findAll('[data-test="vision-badge"]').map(b => b.text())).toEqual(['首帧自检 1 处不符', '首帧自检 ✓', '视频自检过时'])
  })

  it('镜头页：审首帧 / 审视频下面各挂这一镜的自检，只问这一镜', async () => {
    state.reply.videos = { ...clone(FRESH), gate: 'videos' }
    store.detail = { editable: false, locked: true, shots: [shot('S1', { frame_url: '/f/S1', video_url: '/v/S1' }), shot('S2')] }
    const w = await mountShots('/drama/p/EP1/shots/S1')
    expect(w.findAll('[data-test="vision-check-card"]').length).toBe(2)
    expect(gets().sort()).toEqual([
      '/api/episodes/storyvideo/EP1/vision-check?gate=frames&shot=S1',
      '/api/episodes/storyvideo/EP1/vision-check?gate=videos&shot=S1',
    ])
    expect(posts()).toEqual([])                                                    // 打开页面不花钱
  })

  it('任务中心与问题卡的名字、英文字典', () => {
    expect(KIND_LABELS['vision-check']).toBe('看帧自检')
    expect(PROBLEM_KINDS.vision).toBe('看帧')
    for (const key of ['看帧自检', '看帧', '检没检过的（{n} 镜）', '全部重检（{n} 镜）', '检这一镜', '对上了', '不符', '看不出', '{what}自检 {n} 处不符']) {
      expect(en[key], key).toBeTruthy()
    }
  })
})
