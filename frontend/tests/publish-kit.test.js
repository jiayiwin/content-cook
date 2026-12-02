// 成片页 · 发布稿卡（components/PublishKit.vue + publishkit.js）：选平台、逐平台编辑与实时计数、保存走后期块那条路、
// 检查结果、审核勾选与过时提示、AI 起草（先确认 1 次请求，草稿要点「填入」才进表单）。api 全部 mock，数据都是合成的。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import finalSource from '../src/views/project/Final.vue?raw'

const calls = []
let payload
let draftAfterTask
vi.mock('../src/api.js', () => ({
  get: vi.fn(async (url) => { calls.push(['get', url]); return url.endsWith('/publish') ? payload : {} }),
  post: vi.fn(async (url, body) => {
    calls.push(['post', url, body])
    if (url.endsWith('/publish/draft')) return { task_id: 't1', cost_note: '发 1 次文本模型请求', platforms: body.platforms }
    if (url.endsWith('/publish/review')) {
      payload = { ...payload, states: { ...payload.states, [body.platform]: { ...payload.states[body.platform], reviewed: body.reviewed, stale: false,
        status: body.reviewed ? 'ready' : 'pending_review', status_text: body.reviewed ? '已审核，可以拿去提交' : '待审核' } } }
      return payload
    }
    return {}
  }),
  put: vi.fn(async (url, body) => { calls.push(['put', url, body]); return { status: 'saved', changed_keys: ['publish'] } }),
  del: vi.fn(), ep: (id) => `/api/episodes/storyvideo/${id}`,
  pollTask: vi.fn(async (id) => { calls.push(['poll', id]); if (draftAfterTask) payload = { ...payload, draft: draftAfterTask }; return { status: 'succeeded', result: {} } }),
}))
vi.mock('../src/store.js', () => {
  const { reactive } = require('vue')
  return { store: reactive({ projectId: 'EP1', gen: null }) }
})
const confirmMock = vi.fn(async () => true)
const toastMock = vi.fn()
vi.mock('../src/ui.js', () => ({ confirm: (...a) => confirmMock(...a), notice: vi.fn(), toast: (...a) => toastMock(...a), T: {} }))

import PublishKit from '../src/components/PublishKit.vue'
import { put, post } from '../src/api.js'
import { blockFromForm, charCount, descriptionCount, effectiveLimit, entryFromRow, liveCounts, parseTags, rowFromEntry } from '../src/publishkit.js'

const limit = (value, confidence = value === null ? '未填' : '中', basis = '合成的依据') => ({ value, confidence, basis })
const limits = (over = {}) => ({ title_min: limit(null), title_max: limit(null), description_max: limit(null), tags_max: limit(null), tag_max_chars: limit(null),
  video_aspects: limit(null), video_min_seconds: limit(null), video_max_seconds: limit(null), cover_aspects: limit(null), ...over })
const TABLE = { note: '经验值，以平台发布页当时的提示为准。', platforms: [
  { id: 'douyin', label: '抖音', title: 'optional', tags_inline: true, limits: limits({ title_max: limit(30), description_max: limit(1000, '中', '网页端简介栏的计数器（凭记忆）') }) },
  { id: 'bilibili', label: 'B站', title: 'required', tags_inline: false, limits: limits({ title_max: limit(80, '高'), tags_max: limit(10) }) },
  { id: 'tiktok', label: 'TikTok', title: 'none', tags_inline: true, limits: limits() },
] }
const okState = (over = {}) => ({ id: 'douyin', label: '抖音', status: 'pending_review', status_text: '待审核', reviewed: false, stale: false, reviewed_at: '',
  warnings: [], problems: [], limits: {}, counts: { title: 8, description: 20, tags: 2 }, cover: null, cover_url: null, ...over })

function base(over = {}) {
  return { id: 'EP1', locked: false, table: TABLE, table_error: '', platforms: {}, states: {}, final: null,
    covers: { poster: { available: false, url: null }, frames: ['S1', 'S2'] }, draft: null, cost_note: '发 1 次文本模型请求', task_id: null, ...over }
}
const SAVED = { title: '烧掉的信又回来了', description: '凌晨一点，门口多了一封信。', tags: ['短剧', '悬疑'] }
const FINAL = { kind: 'final', file: 'EP1_final.mp4', width: 1080, height: 1920, duration: 61.2 }

async function mountKit() {
  const w = mount(PublishKit)
  await flushPromises()
  return w
}
const puts = () => calls.filter(c => c[0] === 'put')
const posts = (tail) => calls.filter(c => c[0] === 'post' && c[1].endsWith(tail))

beforeEach(() => {
  calls.length = 0
  payload = base()
  draftAfterTask = null
  confirmMock.mockReset(); confirmMock.mockResolvedValue(true)
  toastMock.mockReset()
})

describe('publishkit.js：字数口径与表单 ↔ publish 块', () => {
  it('字数按字符数算（去首尾空白）；话题写在简介里的平台把「#a #b」连同隔开的一格算进简介', () => {
    expect(charCount('  她以为烧掉的信  ')).toBe(7)
    expect(charCount('a😀b')).toBe(3)          // 按字符（码点）数，跟后端 len() 同口径
    expect(parseTags('短剧 #悬疑，＃反转、 逆袭,,')).toEqual(['短剧', '悬疑', '反转', '逆袭'])
    expect(descriptionCount('凌晨一点。', ['短剧', '悬疑'], true)).toBe(5 + 1 + '#短剧 #悬疑'.length)
    expect(descriptionCount('凌晨一点。', ['短剧', '悬疑'], false)).toBe(5)
    expect(descriptionCount('', ['短剧'], true)).toBe(3)
  })

  it('上限三格：留空 = 用表里的值，0 = 不检查，数字 = 覆盖；界面不认识的覆盖键原样带回去', () => {
    const platform = TABLE.platforms[0]
    const row = rowFromEntry({ ...SAVED, memo: '周五发', cover: { kind: 'frame', shot: 'S2' },
      limits: { title_max: 40, description_max: null, video_aspects: ['9:16', '3:4'] }, reviewed: { hash: 'h', at: 't' } })
    expect(row.limits).toEqual({ title_max: '40', description_max: '0', tags_max: '' })
    expect(row.tagsText).toBe('短剧 悬疑')
    expect(row.cover).toBe('frame:S2')
    expect(effectiveLimit(platform, row, 'title_max')).toBe(40)
    expect(effectiveLimit(platform, row, 'description_max')).toBe(null)
    expect(effectiveLimit(platform, row, 'tags_max')).toBe(null)       // 表里没填
    const entry = entryFromRow(row)
    expect(entry).toEqual({ ...SAVED, memo: '周五发', cover: { kind: 'frame', shot: 'S2' }, limits: { title_max: 40, description_max: null, video_aspects: ['9:16', '3:4'] } })
    expect(entry.reviewed).toBeUndefined()                               // 审核标记不从表单走
    row.limits.title_max = ''; row.limits.description_max = ''; row.cover = 'poster'; row.tagsText = '#一个'
    expect(entryFromRow(row)).toEqual({ title: SAVED.title, description: SAVED.description, tags: ['一个'], memo: '周五发', cover: { kind: 'poster' }, limits: { video_aspects: ['9:16', '3:4'] } })
    expect(blockFromForm({ douyin: rowFromEntry({}), bilibili: rowFromEntry({ title: 'x' }) })).toEqual({ platforms: { douyin: {}, bilibili: { title: 'x' } } })
    const live = liveCounts(platform, rowFromEntry({ title: '她'.repeat(34), description: 'x' }))
    expect(live.title).toMatchObject({ n: 34, max: 30, over: true })
    expect(live.description).toMatchObject({ n: 1, max: 1000, over: false })
    expect(live.tags).toMatchObject({ n: 0, max: null, over: false })
  })
})

describe('PublishKit：发布稿卡', () => {
  it('进页面拉发布稿；说明里写清不代发、AI 标注由人定、上限是经验值；没选平台时只有提示', async () => {
    const w = await mountKit()
    expect(calls.some(c => c[0] === 'get' && c[1] === '/api/episodes/storyvideo/EP1/publish')).toBe(true)
    const text = w.find('[data-test="publish-card"]').text()
    expect(text).toContain('这里不登录、不上传、不替你发布')
    expect(w.find('[data-test="publish-ai-label"]').text()).toContain('ai_disclosure.md')
    expect(text).toContain('上限是经验值，以平台发布页当时的提示为准')
    for (const word of ['已发布', '发布成功', '一键发布']) expect(text).not.toContain(word)
    expect(w.findAll('[data-test^="publish-chip-"]').length).toBe(3)
    expect(w.find('[data-test="publish-empty"]').exists()).toBe(true)
    expect(w.find('[data-test="publish-editor"]').exists()).toBe(false)
    expect(w.find('[data-test="publish-save"]').attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="publish-ai-draft"]').attributes('disabled')).toBeDefined()
  })

  it('选平台 → 逐平台编辑：字数实时计数、超限提示；保存走 PUT post-layers 的 publish 键', async () => {
    const w = await mountKit()
    await w.find('[data-test="publish-pick-douyin"]').setValue(true)
    expect(w.find('[data-test="publish-editor"]').exists()).toBe(true)
    expect(w.find('[data-test="publish-unsaved"]').exists()).toBe(true)
    await w.find('[data-test="publish-title"]').setValue('她'.repeat(34))
    expect(w.find('[data-test="publish-title-count"]').text()).toContain('34 / 30')
    expect(w.find('[data-test="publish-title-over"]').text()).toContain('超出 4 字')
    await w.find('[data-test="publish-title"]').setValue('烧掉的信又回来了')
    expect(w.find('[data-test="publish-title-count"]').text()).toContain('8 / 30')
    expect(w.find('[data-test="publish-title-over"]').exists()).toBe(false)
    await w.find('[data-test="publish-description"]').setValue('凌晨一点。')
    await w.find('[data-test="publish-tags"]').setValue('#短剧 悬疑')
    expect(w.find('[data-test="publish-description-count"]').text()).toContain(`${5 + 1 + '#短剧 #悬疑'.length} / 1000`)
    expect(w.find('[data-test="publish-tags-count"]').text()).toContain('2 个（没有上限可查）')
    await w.find('[data-test="publish-cover"]').setValue('frame:S2')
    expect(w.find('[data-test="publish-cover-preview"]').attributes('src')).toBe('/api/episodes/storyvideo/EP1/artifact/frame/S2')
    await w.find('[data-test="publish-memo"]').setValue('周五晚八点发')
    // 第二个平台：B站（标题必填、有单独标签栏、标签有数量上限）；TikTok 没有标题栏
    await w.find('[data-test="publish-pick-bilibili"]').setValue(true)
    expect(w.text()).toContain('标题（这个平台必填）')
    await w.find('[data-test="publish-tags"]').setValue(Array.from({ length: 12 }, (_, i) => `t${i}`).join(','))
    expect(w.find('[data-test="publish-tags-count"]').text()).toContain('12 / 10')
    expect(w.find('[data-test="publish-tags-over"]').text()).toContain('超出 2 个')
    await w.find('[data-test="publish-pick-tiktok"]').setValue(true)
    expect(w.find('[data-test="publish-title"]').exists()).toBe(false)
    expect(w.find('[data-test="publish-no-title"]').exists()).toBe(true)
    await w.find('[data-test="publish-pick-tiktok"]').setValue(false)      // 取消勾选 = 不要这个平台
    // 保存：一次 PUT，带整个 publish 块；之后重新拉一遍
    payload = base({ platforms: { douyin: { ...SAVED, cover: { kind: 'frame', shot: 'S2' }, memo: '周五晚八点发' }, bilibili: { tags: ['t0'] } },
      states: { douyin: okState(), bilibili: okState({ id: 'bilibili', label: 'B站' }) } })
    await w.find('[data-test="publish-save"]').trigger('click')
    await flushPromises()
    expect(puts().length).toBe(1)
    expect(puts()[0][1]).toBe('/api/episodes/storyvideo/EP1/post-layers')
    expect(puts()[0][2]).toEqual({ publish: { platforms: {
      douyin: { title: '烧掉的信又回来了', description: '凌晨一点。', tags: ['短剧', '悬疑'], cover: { kind: 'frame', shot: 'S2' }, memo: '周五晚八点发' },
      bilibili: { tags: Array.from({ length: 12 }, (_, i) => `t${i}`) },
    } } })
    expect(toastMock).toHaveBeenCalledWith('发布稿已保存')
    expect(calls.filter(c => c[0] === 'get' && c[1].endsWith('/publish')).length).toBe(2)
    expect(w.find('[data-test="publish-save"]').attributes('disabled')).toBeDefined()   // 存完不再是「有改动」
  })

  it('已保存的稿子：显示检查问题卡与状态；有改动没保存 / 没有成片时不能勾已审核', async () => {
    payload = base({ platforms: { douyin: { ...SAVED, title: '她'.repeat(34) } },
      states: { douyin: okState({ status: 'has_problems', status_text: '有未解决的检查问题',
        problems: [{ scope: 'episode', target: '', kind: 'publish', impact: '发布稿（抖音）标题 34 字，超过上限 30 字', fix: '删掉 4 字，或在「按发布页改上限」里填平台当时提示的数' }] }) } })
    const w = await mountKit()
    expect(w.find('[data-test="publish-title"]').element.value).toBe('她'.repeat(34))
    expect(w.findAll('[data-test="publish-problem"]').length).toBe(1)
    expect(w.find('[data-test="publish-problem"]').text()).toContain('标题 34 字，超过上限 30 字')
    expect(w.find('[data-test="publish-problem"]').text()).toContain('删掉 4 字')
    expect(w.find('[data-test="publish-status-douyin"]').text()).toBe('有未解决的检查问题')
    expect(w.find('[data-test="publish-no-final"]').exists()).toBe(true)
    expect(w.find('[data-test="publish-reviewed"]').attributes('disabled')).toBeDefined()   // 还没有成片
    // 上限可以按发布页改：置信度与依据就摆在旁边；填 40 → 实时计数按 40 算
    expect(w.find('[data-test="publish-limits"]').text()).toContain('置信度 中')
    expect(w.find('[data-test="publish-basis-description_max"]').text()).toBe('网页端简介栏的计数器（凭记忆）')
    expect(w.find('[data-test="publish-limit-title_max"]').attributes('placeholder')).toBe('30')
    expect(w.find('[data-test="publish-limit-tags_max"]').attributes('placeholder')).toBe('表里没填，不检查')
    await w.find('[data-test="publish-limit-title_max"]').setValue('40')
    expect(w.find('[data-test="publish-title-count"]').text()).toContain('34 / 40')
    expect(w.find('[data-test="publish-title-over"]').exists()).toBe(false)
    expect(w.find('[data-test="publish-dirty"]').exists()).toBe(true)
    await w.find('[data-test="publish-save"]').trigger('click')
    await flushPromises()
    expect(puts()[0][2].publish.platforms.douyin.limits).toEqual({ title_max: 40 })
  })

  it('审核勾选：稿子存好、有成片才能勾；勾了发 review；之后改了稿子 / 封面 / 成片显示「要重新审核」', async () => {
    payload = base({ platforms: { douyin: SAVED }, states: { douyin: okState() }, final: FINAL })
    const w = await mountKit()
    expect(w.find('[data-test="publish-final"]').text()).toContain('1080×1920')
    expect(w.find('[data-test="publish-clean"]').exists()).toBe(true)
    const box = w.find('[data-test="publish-reviewed"]')
    expect(box.attributes('disabled')).toBeUndefined()
    expect(box.element.checked).toBe(false)
    await box.setValue(true)
    await flushPromises()
    expect(posts('/publish/review')[0][2]).toEqual({ platform: 'douyin', reviewed: true })
    expect(w.find('[data-test="publish-status"]').text()).toBe('已审核，可以拿去提交')
    expect(w.find('[data-test="publish-reviewed"]').element.checked).toBe(true)
    // 表单一改动，勾选框就锁住（审的是盘上那一份）
    await w.find('[data-test="publish-title"]').setValue('换个标题')
    expect(w.find('[data-test="publish-reviewed"]').attributes('disabled')).toBeDefined()
    // 服务端说过时了（稿子 / 封面 / 成片变过）
    payload = base({ platforms: { douyin: SAVED }, final: FINAL,
      states: { douyin: okState({ reviewed: false, stale: true, status_text: '审核之后改过，待重新审核' }) } })
    const w2 = await mountKit()
    expect(w2.find('[data-test="publish-stale"]').exists()).toBe(true)
    expect(w2.find('[data-test="publish-status"]').text()).toBe('审核之后改过，待重新审核')
    expect(w2.find('[data-test="publish-reviewed"]').element.checked).toBe(false)
    // 没标上（接口报错）：错误显示在卡里，勾选框退回去
    post.mockImplementationOnce(async () => { throw new Error('还没有成片：审核看的是稿子、封面和成片这一整份——先合成成片，再标为已审核') })
    await w2.find('[data-test="publish-reviewed"]').setValue(true)
    await flushPromises()
    expect(w2.find('[data-test="publish-error"]').text()).toContain('还没有成片')
    expect(w2.find('[data-test="publish-reviewed"]').element.checked).toBe(false)
  })

  it('AI 起草：确认框写明发 1 次请求和哪几个平台；取消不发；草稿不自动填入，点「填入」才进表单且不截断', async () => {
    const w = await mountKit()
    await w.find('[data-test="publish-pick-douyin"]').setValue(true)
    await w.find('[data-test="publish-pick-bilibili"]').setValue(true)
    await w.find('[data-test="publish-chip-douyin"]').trigger('click')
    await w.find('[data-test="publish-title"]').setValue('人写的标题')
    confirmMock.mockResolvedValueOnce(false)
    await w.find('[data-test="publish-ai-draft"]').trigger('click')
    await flushPromises()
    expect(confirmMock.mock.calls[0][0]).toContain('发 1 次文本模型请求')
    expect(confirmMock.mock.calls[0][0]).toContain('2 个平台（抖音、B站）')
    expect(confirmMock.mock.calls[0][0]).toContain('不会自动重试')
    expect(posts('/publish/draft').length).toBe(0)
    // 确认 → 一次起草请求（只带勾选的平台）→ 轮询 → 只刷新服务端的东西，表单里人写的字还在
    draftAfterTask = { created_at: 1767225600, model: 'demo-text', stale: false, note: '', missing: ['bilibili'], platforms: {
      douyin: { title: '信'.repeat(40), description: '她以为烧掉的信，又回到了门口。', tags: ['短剧', '悬疑'], warnings: ['x'],
        problems: [{ impact: '发布稿（抖音）标题 40 字，超过上限 30 字', fix: '' }] } } }
    await w.find('[data-test="publish-ai-draft"]').trigger('click')
    await flushPromises()
    expect(posts('/publish/draft').length).toBe(1)
    expect(posts('/publish/draft')[0][2]).toEqual({ platforms: ['douyin', 'bilibili'] })
    expect(calls.some(c => c[0] === 'poll' && c[1] === 't1')).toBe(true)
    expect(w.find('[data-test="publish-title"]').element.value).toBe('人写的标题')        // 没被草稿冲掉
    expect(puts().length).toBe(0)                                                          // 起草不保存任何东西
    const draft = w.find('[data-test="publish-draft"]')
    expect(draft.text()).toContain('demo-text')
    expect(draft.text()).toContain('只是草稿')
    expect(draft.find('[data-test="publish-draft-problem"]').text()).toContain('标题 40 字，超过上限 30 字')
    // 填入：表单里已经有字，要先确认；填进去的是原样 40 个字（超限由计数标红，不截断）
    await draft.find('[data-test="publish-draft-fill"]').trigger('click')
    await flushPromises()
    expect(confirmMock.mock.calls[2][0]).toContain('会用 AI 草稿替换「抖音」')
    expect(w.find('[data-test="publish-title"]').element.value).toBe('信'.repeat(40))
    expect(w.find('[data-test="publish-title-over"]').text()).toContain('超出 10 字')
    expect(w.find('[data-test="publish-tags"]').element.value).toBe('短剧 悬疑')
    expect(puts().length).toBe(0)                                                          // 填入也不保存，要人点保存
    // 没给出稿子的平台说清楚
    await w.find('[data-test="publish-chip-bilibili"]').trigger('click')
    expect(w.find('[data-test="publish-draft-missing"]').exists()).toBe(true)
  })

  it('起草接口报错 / 任务失败：原因显示在卡里；保存失败也一样，表单不丢', async () => {
    const w = await mountKit()
    await w.find('[data-test="publish-pick-douyin"]').setValue(true)
    await w.find('[data-test="publish-title"]').setValue('人写的标题')
    post.mockImplementationOnce(async () => { throw new Error('还没有可用的文本模型：在「模型设置」里给「剧本文本」选一个来源并填密钥') })
    await w.find('[data-test="publish-ai-draft"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="publish-error"]').text()).toContain('还没有可用的文本模型')
    put.mockImplementationOnce(async () => { throw new Error('改动没通过校验，没有写盘：publish.platforms.douyin.title 要是文字') })
    await w.find('[data-test="publish-save"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-test="publish-error"]').text()).toContain('没有写盘')
    expect(w.find('[data-test="publish-title"]').element.value).toBe('人写的标题')
  })
})

describe('成片页只挂一处', () => {
  it('Final.vue 里发布稿是一个独立组件，只有一处挂载', () => {
    expect(finalSource.match(/<PublishKit\b/g).length).toBe(1)
    expect(finalSource.match(/PublishKit/g).length).toBe(3)   // 一行 import（名字出现两次）+ 一处标签
  })
})
