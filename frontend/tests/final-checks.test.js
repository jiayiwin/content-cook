// 成片自动验收卡（components/FinalChecksCard.vue）：一键跑、逐项结果、过时提示；它不替人裁决。
// api 全 mock：判据都在后端（tests/test_final_checks.py），这里只测界面怎么摆。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'

const state = vi.hoisted(() => ({ status: {}, task: { status: 'succeeded', result: {} } }))

vi.mock('../src/api.js', () => ({
  get: vi.fn(async (url) => {
    if (url.endsWith('/final-checks')) return state.status
    if (url.endsWith('/export')) return { packages: [] }
    return {}
  }),
  post: vi.fn(async () => ({ task_id: 'T1' })), put: vi.fn(), del: vi.fn(),
  ep: (id) => `/api/episodes/storyvideo/${id}`,
  pollTask: vi.fn(async () => state.task),
}))
vi.mock('../src/store.js', () => {
  const { reactive } = require('vue')
  const store = reactive({
    projectId: 'EP1', summary: null, gen: null,
    detail: { id: 'EP1', final_url: '/api/episodes/storyvideo/EP1/artifact/final/final', final_kind: 'post', final_path: 'output/x.mp4',
              final_size_bytes: 1000, final_qc_decision: null, has_post_layers: true, final_checks: null },
  })
  return { store, runGenerate: vi.fn(), review: vi.fn(async () => ({})), withBusy: vi.fn(async (fn) => fn()), refreshProject: vi.fn(async () => {}) }
})
vi.mock('../src/ui.js', async (orig) => ({
  ...(await orig()), prompt: vi.fn(), confirm: vi.fn(async () => true), notice: vi.fn(), toast: vi.fn(),
}))

import FinalChecksCard from '../src/components/FinalChecksCard.vue'
import Final from '../src/views/project/Final.vue'
import { get, post, pollTask } from '../src/api.js'
import { store, refreshProject, review } from '../src/store.js'
import { notice, toast } from '../src/ui.js'
import { en } from '../src/locales/en.js'
import { kindLabel } from '../src/tasks.js'
import { PROBLEM_KINDS } from '../src/problems.js'

const CHECKS = [
  { id: 'decode', label: '能完整解码' }, { id: 'spec', label: '规格对得上' }, { id: 'duration', label: '时长对得上时间线' },
  { id: 'loudness', label: '响度' }, { id: 'black', label: '黑场' }, { id: 'freeze', label: '画面冻结' },
]
const empty = () => ({ id: 'EP1', kind: 'post', file: 'EP1_post.mp4', exists: true, ffmpeg_ok: true, result: null, stale: false, note: '',
                       running_task: null, checks: CHECKS, cost_note: '本机 ffmpeg 检查，不花钱、不联网' })
const checked = (over = {}) => ({
  ...empty(),
  result: {
    kind: 'post', file: 'EP1_post.mp4', verdict: 'fail', checked_at: 1780000000, elapsed_seconds: 3.42,
    summary: { pass: 2, warn: 1, fail: 1, skipped: 1, total: 5 },
    checks: [
      { id: 'decode', label: '能完整解码', status: 'pass', message: '从头到尾解码没有报错，解出 432 帧画面', notes: [], hint: '' },
      { id: 'spec', label: '规格对得上', status: 'pass', message: '180×320、24 帧/秒，有音轨，与交付设置一致', notes: [], hint: '' },
      { id: 'duration', label: '时长对得上时间线', status: 'skipped', message: '这份后期合成版和合成清单 post.json 对不上', notes: [], hint: '' },
      { id: 'black', label: '黑场', status: 'fail', message: '有 1 段黑场，最长 2.5 秒', notes: ['0:02.0–0:04.5 有 2.5 秒黑场（镜 S2）'],
        hint: '看一下这几处的源片：是模型出了黑帧，还是那一镜没接上；重出那一镜后重新合成' },
      { id: 'freeze', label: '画面冻结', status: 'warn', message: '有 1 段画面长时间不动，最长 3.0 秒', notes: ['0:06.0–0:09.0 画面有 3.0 秒完全不动'], hint: '静态镜头是正常的' },
    ],
  },
  ...over,
})

const mountCard = async () => {
  const w = mount(FinalChecksCard, { props: { detail: store.detail } })
  await flushPromises()
  return w
}

beforeEach(() => {
  state.status = empty()
  state.task = { status: 'succeeded', result: { verdict: 'pass' } }
  store.gen = null
  vi.clearAllMocks()
})

describe('成片自动验收卡', () => {
  it('还没验收过：说清楚会量什么、不花钱、不替人裁决，按钮是「开始验收」', async () => {
    const w = await mountCard()
    expect(get).toHaveBeenCalledWith('/api/episodes/storyvideo/EP1/final-checks')
    expect(w.find('[data-test="final-checks-verdict"]').text()).toBe('还没验收')
    const hint = w.find('[data-test="final-checks-empty"]').text()
    expect(hint).toContain('能完整解码、规格对得上')
    expect(hint).toContain('不花钱、不联网')
    expect(hint).toContain('不替你裁决')
    expect(w.find('[data-test="final-checks-run"]').text()).toBe('开始验收')
    expect(w.find('[data-test="final-checks-alert"]').exists()).toBe(false)
  })

  it('逐项结果：不通过的排最前并标红点名，提醒 / 没跑其次，没跑的不算通过', async () => {
    state.status = checked()
    const w = await mountCard()
    expect(w.find('[data-test="final-checks-verdict"]').text()).toBe('有不通过的项')
    const alert = w.find('[data-test="final-checks-alert"]')
    expect(alert.text()).toContain('自动验收有 1 项不通过：黑场')
    expect(alert.text()).toContain('要不要放行仍由你决定')
    const order = w.findAll('tr').map((tr) => tr.attributes('data-test'))
    expect(order).toEqual(['final-check-black', 'final-check-freeze', 'final-check-duration', 'final-check-decode', 'final-check-spec'])
    const black = w.find('[data-test="final-check-black"]')
    expect(black.find('.pill').text()).toBe('不通过')
    expect(black.text()).toContain('0:02.0–0:04.5 有 2.5 秒黑场（镜 S2）')
    expect(black.text()).toContain('重出那一镜后重新合成')
    expect(w.find('[data-test="final-check-duration"] .pill').text()).toBe('没跑')
    const summary = w.find('[data-test="final-checks-summary"]').text()
    expect(summary).toContain('5 项：通过 2 · 提醒 1 · 不通过 1 · 没跑 1')
    expect(summary).toContain('没跑的项不算通过')
    expect(summary).toContain('用时 3.4 秒')
    expect(w.find('[data-test="final-checks-run"]').text()).toBe('重新验收')
  })

  it('结果过时：标出来、说原因，旧的「不通过」不再当成现在的结论', async () => {
    state.status = checked({ stale: true, note: '成片在这次验收之后重新合成过（或被换过），结果过时了——重新验收一次' })
    const w = await mountCard()
    expect(w.find('[data-test="final-checks-verdict"]').text()).toBe('结果过时')
    expect(w.find('[data-test="final-checks-stale"]').text()).toContain('重新合成过')
    expect(w.find('[data-test="final-checks-alert"]').exists()).toBe(false)
    expect(w.find('table').attributes('style')).toContain('opacity')
  })

  it('一键跑：起后台任务、等它跑完、重新拉结果，并刷新项目（不通过的项要进问题卡）', async () => {
    const w = await mountCard()
    state.status = checked()                       // 跑完之后服务端有结果了
    await w.find('[data-test="final-checks-run"]').trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/episodes/storyvideo/EP1/final-checks', {})
    expect(pollTask).toHaveBeenCalledWith('T1', expect.any(Function))
    expect(toast).toHaveBeenCalledWith('验收完成')
    expect(refreshProject).toHaveBeenCalled()
    expect(store.gen).toBe(null)
    expect(w.find('[data-test="final-checks-verdict"]').text()).toBe('有不通过的项')
    expect(review).not.toHaveBeenCalled()          // 验收从不替人记裁决
  })

  it('任务失败 / 起不来：把原因说出来，不留在「在跑」的状态', async () => {
    state.task = { status: 'failed', error: '还没有成片——先合成装配版或后期合成版，再做自动验收' }
    const w = await mountCard()
    await w.find('[data-test="final-checks-run"]').trigger('click')
    await flushPromises()
    expect(notice.mock.calls[0][0]).toContain('还没有成片')
    expect(toast).not.toHaveBeenCalled()
    expect(store.gen).toBe(null)

    post.mockRejectedValueOnce(new Error('后期合成正在跑——等它出片之后再验收（出片后会自动验收一次）'))
    await w.find('[data-test="final-checks-run"]').trigger('click')
    await flushPromises()
    expect(notice.mock.calls[1][0]).toContain('后期合成正在跑')
    expect(pollTask).toHaveBeenCalledTimes(1)
  })

  it('进页面时验收正好在跑：接着等那个任务，不另起一个', async () => {
    state.status = { ...empty(), running_task: 'T9' }
    pollTask.mockImplementationOnce(async () => { state.status = checked(); return state.task })   // 等完之后服务端不再报在跑
    const w = await mountCard()
    expect(pollTask).toHaveBeenCalledTimes(1)
    expect(pollTask).toHaveBeenCalledWith('T9', expect.any(Function))
    expect(post).not.toHaveBeenCalled()
    expect(w.find('[data-test="final-checks-verdict"]').text()).toBe('有不通过的项')
  })

  it('没有 ffmpeg：按钮不能点，说明原因', async () => {
    state.status = { ...empty(), ffmpeg_ok: false }
    const w = await mountCard()
    expect(w.find('[data-test="final-checks-run"]').attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="final-checks-noffmpeg"]').text()).toContain('没有找到 ffmpeg / ffprobe')
  })

  it('成片页：验收卡紧挨着「成片通过」，接口没给内容也不崩', async () => {
    state.status = {}
    const r = createRouter({ history: createMemoryHistory(), routes: [
      { path: '/', component: { template: '<div/>' } }, { path: '/drama/p/:id/shots', component: { template: '<div/>' } },
      { path: '/drama/p/:id/post', component: { template: '<div/>' } },
    ] })
    await r.push('/'); await r.isReady()
    const w = mount(Final, { global: { plugins: [r] } })
    await flushPromises()
    const card = w.find('[data-test="final-checks-card"]')
    expect(card.exists()).toBe(true)
    expect(w.findAll('button').map((b) => b.text())).toContain('成片通过')
    // 在成片那张卡里、「成片通过」之后、重拍提示之前
    const html = w.html()
    expect(html.indexOf('成片通过')).toBeLessThan(html.indexOf('data-test="final-checks-card"'))
    expect(html.indexOf('data-test="final-checks-card"')).toBeLessThan(html.indexOf('data-test="final-retake-hint"'))
  })

  it('英文：卡上的文案、任务中心的种类名、问题卡的分类名都有翻译', () => {
    for (const key of ['自动验收', '开始验收', '重新验收', '还没验收', '结果过时', '全部通过', '有提醒', '有不通过的项', '没跑全',
      '提醒', '不通过', '没跑', '验收完成', '验收没跑成：', '没跑的项不算通过', '成片自动验收', '成片验收']) {
      expect(en[key], key).toBeTruthy()
    }
    expect(kindLabel('final-check')).toBe('成片自动验收')
    expect(PROBLEM_KINDS.finalcheck).toBe('成片验收')
  })
})
