import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

vi.mock('../src/api.js', () => ({
  get: vi.fn(), post: vi.fn(), ep: id => `/api/episodes/storyvideo/${id}`,
}))
vi.mock('../src/store.js', () => {
  const { reactive } = require('vue')
  return {
    store: reactive({ projectId: 'SYNTH', detail: null, summary: null, cast: [], postLayers: null, gen: null }),
    loadProject: vi.fn(async () => {}), refreshProject: vi.fn(), runGenerate: vi.fn(),
    withBusy: vi.fn(async fn => fn()), capabilityCheck: vi.fn(),
  }
})
vi.mock('../src/ui.js', () => ({ confirm: vi.fn(), notice: vi.fn(), toast: vi.fn(), custom: vi.fn() }))

import Production from '../src/views/project/Production.vue'
import Project from '../src/views/Project.vue'
import { get, post } from '../src/api.js'
import { store, runGenerate } from '../src/store.js'

function fixture(title = '合成测试影片') {
  return {
    exists: true, title, description: '测试归档',
    stats: { shot_count: 2, task_count: 3, retake_count: 1, total_credits: 60 },
    format: { duration: 6.4, width: 1280, height: 720, fps: 24 },
    final_url: '/synthetic/final.mp4', audio_url: '/synthetic/audio.m4a',
    stages: [{ title: '剪辑', description: '检查后采用' }], references: [], documents: [],
    shots: [
      { id: 'A', title: '第一个测试镜头', start: 0, end: 3.2, duration: 3.2, source_duration: 4, in_point: .4, out_point: 3.6, speed: 1, model: 'example-model', prompt: '新的实际请求',
        video_url: '/synthetic/A-source.mp4', edit_url: '/synthetic/A-edit.mp4', frame_url: '/synthetic/A.png', review: '剪去了不稳定开头',
        attempts: [
          { id: 'A-original', model: 'example-model', credits: 20, selected: false, reason: '构图需要调整', video_url: '/synthetic/A-old.mp4', prompt: '旧版实际请求' },
          { id: 'A-repair', model: 'example-model', credits: 20, selected: true, reason: '采用新构图', video_url: '/synthetic/A-source.mp4', prompt: '新的实际请求' },
        ] },
      { id: 'B', title: '第二个测试镜头', start: 3.2, end: 6.4, duration: 3.2, video_url: '/synthetic/B-source.mp4', edit_url: '/synthetic/B-edit.mp4', prompt: '第二镜请求', attempts: [] },
    ],
    validation: { fullDecodeExit: 0, originalAudioBitstreamPreserved: true, blackOrFreezeEvents: [] },
  }
}
async function mountArchive(path = '/drama/p/SYNTH/shots/A') {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/drama/p/:id/:section/:shotId?', component: Production },
  ] })
  await router.push(path); await router.isReady()
  const wrapper = mount({ template: '<router-view />' }, { global: { plugins: [router] } })
  await flushPromises()
  return { wrapper, router }
}
beforeEach(() => {
  vi.clearAllMocks()
  store.projectId = 'SYNTH'; store.detail = null; store.summary = null
  get.mockResolvedValue(fixture())
})

describe('外部制作归档', () => {
  it('切换剪辑片、原片和候选时显示各自来源，换镜清理候选状态并暂停旧播放器', async () => {
    const { wrapper, router } = await mountArchive()
    expect(wrapper.get('[data-test="archive-shot-video"]').attributes('src')).toBe('/synthetic/A-edit.mp4')
    const video = wrapper.get('[data-test="archive-shot-video"]').element
    Object.defineProperty(video, 'paused', { value: false, configurable: true })
    const pause = vi.spyOn(video, 'pause').mockImplementation(() => {})
    await wrapper.get('[data-test="archive-play-source"]').trigger('click')
    expect(pause).toHaveBeenCalled()
    expect(wrapper.get('[data-test="archive-shot-video"]').attributes('src')).toBe('/synthetic/A-source.mp4')
    await wrapper.get('[data-test="archive-preview-A-original"]').trigger('click')
    expect(wrapper.get('[data-test="archive-shot-video"]').attributes('src')).toBe('/synthetic/A-old.mp4')
    expect(wrapper.get('[data-test="archive-prompt"]').text()).toContain('旧版实际请求')
    expect(wrapper.get('[data-test="archive-attempt-A-original"]').text()).toContain('构图需要调整')
    await wrapper.get('[data-test="archive-shot-B"]').trigger('click'); await flushPromises()
    expect(router.currentRoute.value.params.shotId).toBe('B')
    expect(wrapper.get('[data-test="archive-shot-video"]').attributes('src')).toBe('/synthetic/B-edit.mp4')
    expect(wrapper.get('[data-test="archive-prompt"]').text()).toContain('第二镜请求')
    expect(wrapper.find('[data-test="archive-preview-A-original"]').exists()).toBe(false)
    expect(post).not.toHaveBeenCalled(); expect(runGenerate).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('切换项目即清空旧档案，迟到的旧请求不会覆盖当前项目', async () => {
    let resolveOld
    get.mockImplementation(url => url.includes('/OLD/') ? new Promise(resolve => { resolveOld = resolve }) : Promise.resolve(fixture('当前项目')))
    const { wrapper, router } = await mountArchive('/drama/p/OLD/final')
    expect(wrapper.find('[data-test="archive-loading"]').exists()).toBe(true)
    await router.push('/drama/p/NEW/final'); await flushPromises()
    expect(wrapper.text()).toContain('当前项目')
    resolveOld(fixture('迟到的旧项目')); await flushPromises()
    expect(wrapper.text()).not.toContain('迟到的旧项目')
    expect(wrapper.get('[data-test="archive-final-video"]').attributes('style')).toContain('1280 / 720')
    wrapper.unmount()
  })

  it('普通项目没有外部档案时显示空态，不触发生成', async () => {
    get.mockResolvedValue({ exists: false })
    const { wrapper } = await mountArchive('/drama/p/SYNTH/production')
    expect(wrapper.find('[data-test="archive-empty"]').exists()).toBe(true)
    expect(wrapper.find('video').exists()).toBe(false)
    expect(post).not.toHaveBeenCalled(); expect(runGenerate).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('归档项目访问旧后期路径仍只读，不挂载生成、后期或审片页面', async () => {
    store.detail = { id: 'SYNTH', title: '归档项目', shots: [], production_archive: { exists: true, shot_count: 2, task_count: 3, retake_count: 1 } }
    store.summary = { next_step: { key: 'frames', label: '生成首帧' } }
    const router = createRouter({ history: createMemoryHistory(), routes: [
      { path: '/drama/p/:id', component: Project, children: [{ path: ':section', component: { template: '<button data-test="native-generate">生成并审片</button>' } }] },
    ] })
    await router.push('/drama/p/SYNTH/post'); await router.isReady()
    const wrapper = mount({ template: '<router-view />' }, { global: { plugins: [router] } })
    await flushPromises()
    expect(wrapper.find('[data-test="production-archive"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="native-generate"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="archive-project-status"]').exists()).toBe(true)
    const nav = wrapper.get('.ws-nav').text()
    expect(nav).toContain('生产记录'); expect(nav).not.toContain('旁白与插卡'); expect(nav).not.toContain('高级')
    expect(wrapper.find('.next button').exists()).toBe(false)
    expect(post).not.toHaveBeenCalled(); expect(runGenerate).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
