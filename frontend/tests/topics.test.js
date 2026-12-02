// 选题模块前端（docs/topics-spec.md §6 §7）：首页列表 / 归档过滤 / 复制示例；热点来源页（打开不联网、示例声明、
// 添加、刷新要先确认）；新建页（勾热点或写想法、抓来的文字只当文字、确认框写明 1 次请求、先存再出、只存不出）；
// 选题卡（后端合成的总分与结论、模型判断 / 手改、保存后重算、出角度、交接只跳转不发请求）；
// 短剧 / 单条视频新建页的预填；侧栏块、路由、任务名、回收站。api 全部 mock，不发任何真实请求。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'

const calls = []
let list, detail, options, sources, trends, taskResult, handoff
vi.mock('../src/api.js', () => ({
  get: vi.fn(async (url) => {
    calls.push(['get', url])
    if (url === '/api/topics') return list
    if (url === '/api/topics/options') return options
    if (url === '/api/topics/sources') return sources
    if (url === '/api/topics/trends') return trends
    if (url.includes('/handoff')) { if (!handoff) { const e = new Error('没有这张选题卡'); e.status = 404; throw e } return handoff }
    if (url.startsWith('/api/tasks/')) return taskResult
    if (url.startsWith('/api/topics/')) return detail
    if (url === '/api/episodes/next-id?prefix=EP') return { id: 'EP-20261202-1' }
    if (url === '/api/camera-options') return { profiles: ['short_drama_vertical'], profile_details: {} }
    if (url === '/api/style-cards') return { categories: [], cards: [] }
    return []
  }),
  post: vi.fn(async (url, body) => {
    calls.push(['post', url, body])
    if (url === '/api/topics') return { id: 'TP-20261202-2', spec: { id: 'TP-20261202-2', ...body } }
    if (url.endsWith('/examples/create')) return { id: 'TP-20261202-9', example: body.name }
    if (url.endsWith('/generate')) return { task_id: 't-draft', count: body.count, cost_note: '发 1 次文本模型请求' }
    if (url.endsWith('/trends/refresh')) return { task_id: 't-fetch', count: 2, cost_note: '向 2 条来源各发 1 次联网请求；不调用模型，不花钱' }
    if (url.includes('/sources/samples/')) return { ...sources, created: true }
    if (url.startsWith('/api/scripts/jobs/')) return { job_id: 'j1', episode_id: 'EP-20261202-1' }
    if (url === '/api/topics/sources') return sources
    return { ok: true }
  }),
  put: vi.fn(async (url, body) => { calls.push(['put', url, body]); return { ...detail, spec: body } }),
  del: vi.fn(async (url) => { calls.push(['del', url]); return url.includes('/sources/') ? sources : { archived_to: '.webui_deleted/topics/x' } }),
  ep: (id) => `/api/episodes/storyvideo/${id}`,
  pollTask: vi.fn(async (id) => { calls.push(['poll', id]); return taskResult }),
  pollJob: vi.fn(async () => ({ status: 'failed', error: '测试里不真的起草' })), sleep: vi.fn(async () => {}), fileToBase64: vi.fn(async () => ''),
}))
const confirmMock = vi.fn(async () => true)
const noticeMock = vi.fn(async () => {})
const toastMock = vi.fn()
vi.mock('../src/ui.js', () => ({
  prompt: vi.fn(), confirm: (...a) => confirmMock(...a), notice: (...a) => noticeMock(...a), toast: (...a) => toastMock(...a),
  custom: vi.fn(), toasts: [], T: { role: { text: '剧本文本', image: '生图', voice: '语音', video: '视频', music: '配乐' } },
}))

import { store } from '../src/store.js'
import { routes } from '../src/router.js'
import { setLang, t } from '../src/i18n.js'
import { en } from '../src/locales/en.js'
import { KIND_LABELS, PROJECT_ROUTES, taskTarget } from '../src/tasks.js'
import { TRASH_MODULES, projectRoute } from '../src/trash.js'
import {
  safeUrl, fmtHeat, progressText, handoffLocation, loadHandoff, loadTopic, clearTopic, resetOptions, topicRoute, fetchConfirmText,
  SOURCE_KINDS, STATE_LABELS, SCORER_LABELS, MAPPING_FIELDS, DISCLAIMER,
} from '../src/topics.js'
import TopicsHome from '../src/views/topics/TopicsHome.vue'
import TopicsSources from '../src/views/topics/TopicsSources.vue'
import TopicsNew from '../src/views/topics/TopicsNew.vue'
import Topic from '../src/views/topics/Topic.vue'
import TopicCard from '../src/views/topics/TopicCard.vue'
import TopicAdvanced from '../src/views/topics/TopicAdvanced.vue'
import NewProject from '../src/views/NewProject.vue'
import ClipNew from '../src/views/clip/ClipNew.vue'
import Sidebar from '../src/components/Sidebar.vue'

const stub = { template: '<div/>' }
function stubRouter() {
  return createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', component: stub }, { path: '/settings', component: stub }, { path: '/voices/:voiceId?', component: stub }, { path: '/tasks', component: stub },
    { path: '/trash', component: stub },
    { path: '/drama', component: stub }, { path: '/drama/new', component: stub }, { path: '/drama/libraries', component: stub }, { path: '/drama/p/:id/overview', component: stub },
    { path: '/picturebook', component: stub }, { path: '/picturebook/b/:id/:sub', component: stub },
    { path: '/clip', component: stub }, { path: '/clip/new', component: stub }, { path: '/clip/c/:id/:sub', component: stub },
    ...['sticker', 'portrait', 'image'].flatMap(m => [
      { path: `/${m}`, component: stub, meta: { module: m } }, { path: `/${m}/s/:id/:sub`, component: stub, meta: { module: m } },
    ]),
    { path: '/music', component: stub }, { path: '/music/m/:id/:sub', component: stub },
    { path: '/podcast', component: stub }, { path: '/podcast/p/:id/:sub', component: stub },
    { path: '/script', component: stub }, { path: '/script/p/:id/:sub', component: stub },
    { path: '/topics', component: stub }, { path: '/topics/new', component: stub }, { path: '/topics/sources', component: stub },
    { path: '/topics/t/:id/:sub', component: stub },
  ] })
}
async function mountAt(Comp, path = '/') {
  const r = stubRouter(); await r.push(path); await r.isReady()
  const w = mount(Comp, { global: { plugins: [r] } })
  await flushPromises()
  return { w, r }
}
const posts = () => calls.filter(c => c[0] === 'post')
const writes = () => calls.filter(c => ['post', 'put', 'del'].includes(c[0]))

const ID = 'TP-20261202-1'
const DIMS = [
  { id: 'timeliness', name: '热度与时效', english: 'Heat and timing', weight: 25, question: '现在还有人看吗', question_en: 'Still watched?' },
  { id: 'feasibility', name: '可制作性', english: 'Feasibility with AI visuals', weight: 25, question: '做得出来吗', question_en: 'Can it be made?' },
  { id: 'novelty', name: '新意', english: 'Freshness', weight: 20, question: '做烂了吗', question_en: 'Done to death?' },
  { id: 'cost', name: '制作成本', english: 'Production cost', weight: 15, question: '花多少', question_en: 'How much?' },
  { id: 'compliance', name: '合规风险', english: 'Compliance risk', weight: 15, question: '会不会惹麻烦', question_en: 'Any trouble?' },
]
function sampleOptions() {
  return {
    scoring: {
      note: '这是本项目自定的经验权重，不是测量结果', confidence: 'low', scale: { min: 1, max: 5 }, dimensions: DIMS,
      verdicts: [{ id: 'go', name: '建议做', english: 'Worth making', min_total: 70 }, { id: 'rework', name: '换角度', english: 'Try another angle', min_total: 50 },
        { id: 'skip', name: '不建议', english: 'Not recommended', min_total: 0 }],
      gates: [], stages: [{ id: 'rising', name: '上升期', english: 'Rising', note: '刚起来，跟得上' }, { id: 'evergreen', name: '常青', english: 'Evergreen', note: '' },
        { id: 'unknown', name: '看不出', english: 'Unclear', note: '模型拿不准' }],
    },
    formats: [{ id: 'drama', label: '短剧' }, { id: 'clip', label: '单条视频' }, { id: 'either', label: '都可以' }],
    languages: ['zh', 'en'], limits: { count: [2, 6], default_count: 4, trends: 3, angles: 40, points: 6 },
    cost_note: '发 1 次文本模型请求', examples: ['office_cat_monday'],
  }
}
const scoresOf = (over = {}) => ({ timeliness: 4, feasibility: 5, novelty: 3, cost: 5, compliance: 5, ...over })
function sampleSpec() {
  return {
    id: ID, module: 'topics', title: '周一不想上班', language: 'zh', idea: '想做一条周一的竖屏短片', note: '不要真人', archived: false,
    trends: [
      { title: '周一早高峰没人醒着', url: 'https://news.example.com/a', source: 'src1', source_name: '科技订阅', heat: 128000, heat_text: '', published_at: null, fetched_at: 1796000000 },
      { title: '坏链接的热点', url: 'javascript:alert(1)', source: 'src1', source_name: '科技订阅', heat: null, heat_text: '爆', published_at: null, fetched_at: 1796000000 },
    ],
    angles: [
      { id: 'A1', title: '一只猫替主人去上班', hook: '不拍打工人，拍他的猫', points: ['卧室：闹钟响', '地铁：猫端坐'], format: 'clip', stage: 'evergreen',
        scores: scoresOf(), reasons: { feasibility: '单只动物，没有台词' }, scored_by: { timeliness: 'model', feasibility: 'model', novelty: 'model', cost: 'model', compliance: 'model' },
        why: '做得出来', risk: '地铁那一镜人多', source: 'model', created_at: 1796000100 },
      { id: 'A2', title: '周一晨会现场还原', hook: '八个人围着长桌', points: ['会议室全景'], format: 'drama', stage: 'unknown',
        scores: scoresOf({ feasibility: 1, cost: 1 }), reasons: {}, scored_by: { timeliness: 'hand', feasibility: 'hand', novelty: 'hand', cost: 'hand', compliance: 'hand' },
        why: '', risk: '', source: 'hand', created_at: null },
    ],
    generations: [{ at: 1796000100, model: 'demo-text', backend: 'settings', angles: ['A1'], dropped: 1, note: '' }],
    output_root: `output/topics/${ID}`, project_root: 'D:/x',
  }
}
function sampleDetail(spec = sampleSpec()) {
  const summary = {
    A1: { total: 84, verdict: 'go', verdict_name: '建议做', verdict_name_en: 'Worth making', gate: null, gate_reason: '', gate_reason_en: '', missing: [] },
    A2: { total: 49, verdict: 'rework', verdict_name: '换角度', verdict_name_en: 'Try another angle', gate: 'feasibility',
      gate_reason: '可制作性打到最低分：AI 画面做不出来，先换一个做得出来的角度', gate_reason_en: 'Feasibility is at the lowest score', missing: [] },
  }
  return {
    id: spec.id, module: 'topics', title: spec.title, spec,
    angles: spec.angles.map(a => ({ ...a, ...(summary[a.id] || { total: null, verdict: null, verdict_name: '', verdict_name_en: '', gate_reason: '', missing: ['cost'] }) })),
    best: { angle: 'A1', title: '一只猫替主人去上班', total: 84, verdict: 'go', verdict_name: '建议做', verdict_name_en: 'Worth making' },
    busy: { draft: null }, cost_note: '发 1 次文本模型请求', limits: { count: [2, 6], angles: 40, trends: 12 },
  }
}
function sampleSources() {
  return {
    sources: [
      { id: 'src1', name: '科技订阅', kind: 'rss', url: 'https://feeds.example.com/rss', mapping: {}, collector: '', options: {}, sample: '', state: 'fresh', error: '', fetched_at: 1796000000, count: 12 },
      { id: 'src2', name: '热榜', kind: 'json', url: 'https://api.example.com/hot', mapping: { title: 'name' }, collector: '', options: {}, sample: 'hot_json', state: 'failed',
        error: '连不上这个来源（超时或网络不通）——过一会儿再试，或检查地址', fetched_at: null, count: 0 },
    ],
    samples: {
      disclaimer: '第三方接口，可用性没有保障，本项目未验证', disclaimer_en: 'Third-party endpoint with no availability guarantee; not verified by this project',
      samples: [
        { id: 'demo_rss', name: '示例订阅（RSS）', english: 'Sample feed (RSS)', kind: 'rss', url: 'https://feeds.example.org/rss', mapping: {}, note: '站点自己公开的订阅', note_en: 'The site\'s own feed', added: false },
        { id: 'hot_json', name: '示例热榜（JSON）', english: 'Sample board (JSON)', kind: 'json', url: 'https://api.example.com/hot', mapping: { title: 'name' }, note: '没有公开文档', note_en: 'Undocumented', added: true },
      ],
    },
    collectors: [], kinds: ['rss', 'json', 'plugin'], mapping_keys: ['items', 'title', 'url', 'heat', 'time', 'summary'],
    limits: { sources: 20, items: 50, megabytes: 2, fresh_hours: 6, min_interval: 60 },
  }
}
function sampleTrends() {
  return {
    groups: [
      { source: 'src1', name: '科技订阅', kind: 'rss', state: 'fresh', error: '', fetched_at: 1796000000, attempted_at: 1796000000, count: 3, items: [
        { id: 'i1', source: 'src1', title: '周一早高峰没人醒着', url: 'https://news.example.com/a', heat: 128000, heat_text: '', published_at: null, summary: '一句摘要' },
        { id: 'i2', source: 'src1', title: '<img src=x onerror=alert(1)>带标签的标题', url: 'javascript:alert(1)', heat: null, heat_text: '爆', published_at: null, summary: '' },
        { id: 'i3', source: 'src1', title: '第三条', url: '', heat: 900, heat_text: '', published_at: null, summary: '' },
      ] },
      { source: 'src2', name: '热榜', kind: 'json', state: 'failed', error: '来源返回了 HTTP 503，没有给出内容', fetched_at: null, attempted_at: 1796000500, count: 1, items: [
        { id: 'j1', source: 'src2', title: '热榜第一', url: 'https://hot.example.net/1', heat: 5, heat_text: '', published_at: null, summary: '' },
      ] },
    ],
    total: 4, fresh_hours: 6, busy: null,
  }
}

beforeEach(() => {
  calls.length = 0
  confirmMock.mockReset(); confirmMock.mockResolvedValue(true)
  noticeMock.mockClear(); toastMock.mockClear()
  setLang('zh')
  resetOptions()
  list = [
    { id: ID, module: 'topics', status: 'ok', title: '周一不想上班', archived: false, language: 'zh', trends: 2, angles: 2,
      best: { angle: 'A1', title: '一只猫替主人去上班', total: 84, verdict: 'go', verdict_name: '建议做', verdict_name_en: 'Worth making' } },
    { id: 'TP-20261201-1', module: 'topics', status: 'ok', title: '旧的选题', archived: true, language: 'zh', trends: 0, angles: 1, best: null },
    { id: 'TP-BROKEN', module: 'topics', status: 'error', error: 'title 不能为空' },
  ]
  detail = sampleDetail()
  options = sampleOptions()
  sources = sampleSources()
  trends = sampleTrends()
  handoff = null
  taskResult = { status: 'succeeded', result: { added: ['A3'], dropped: [], angles: 3 } }
  clearTopic(); store.gen = null
  store.topics = []; store.topicsLoaded = false
  store.modules = [
    { id: 'drama', name: '短剧', english: 'Short drama', route: '/drama', status: 'ready', available: true, project_count: 1 },
    { id: 'topics', name: '选题', english: 'Topics', icon: '🧭', route: '/topics', status: 'ready', available: true, project_count: 2 },
  ]
  store.modulesLoaded = true
  store.episodes = []; store.episodesLoaded = true
  store.books = []; store.booksLoaded = true
  store.clips = []; store.clipsLoaded = true
  store.musics = []; store.musicsLoaded = true
  store.podcasts = []; store.podcastsLoaded = true
  store.scripts = []; store.scriptsLoaded = true
  store.sets = { sticker: [], portrait: [], image: [] }; store.setsLoaded = { sticker: true, portrait: true, image: true }
  store.health = { roles: { text: { configured: true } } }
})

describe('topics · 胶水', () => {
  it('safeUrl 只认 http / https；fmtHeat 数字缩写、非数字原样', () => {
    expect(safeUrl('https://news.example.com/a?x=1')).toBe('https://news.example.com/a?x=1')
    for (const bad of ['javascript:alert(1)', 'data:text/html,x', '//news.example.com/a', '/relative', 'ftp://x.example.com', 'https://a b', '', null]) {
      expect(safeUrl(bad)).toBe('')
    }
    expect(fmtHeat({ heat: 128000 })).toBe('13 万')
    expect(fmtHeat({ heat: 12800 })).toBe('1.3 万')
    expect(fmtHeat({ heat: 900 })).toBe('900')
    expect(fmtHeat({ heat: null, heat_text: '爆' })).toBe('爆')
    expect(fmtHeat({})).toBe('')
    setLang('en')
    expect(fmtHeat({ heat: 128000 })).toBe('128k')
    expect(fmtHeat({ heat: 2500000 })).toBe('2.5M')
  })

  it('列表摘要、交接地址、预填内容的取法', async () => {
    expect(progressText(list[0])).toBe('热点 2 · 角度 2 · 84 · 建议做')
    expect(progressText(list[1])).toBe('热点 0 · 角度 1 · 已归档')
    expect(handoffLocation('drama', ID, 'A1')).toEqual({ path: '/drama/new', query: { topic: ID, angle: 'A1' } })
    expect(handoffLocation('clip', ID, 'A2')).toEqual({ path: '/clip/new', query: { topic: ID, angle: 'A2' } })
    // 地址里没带选题：不发请求
    expect(await loadHandoff({})).toBe(null)
    expect(await loadHandoff({ topic: ID })).toBe(null)
    expect(calls).toEqual([])
    // 卡已经不在了：当作没有预填，不抛
    expect(await loadHandoff({ topic: ID, angle: 'A1' })).toBe(null)
    handoff = { topic_id: ID, angle_id: 'A1', title: '一只猫替主人去上班', direction: '选题：一只猫替主人去上班', hook: '', points: [], format: 'clip', language: 'zh' }
    expect((await loadHandoff({ topic: ID, angle: 'A1' })).title).toBe('一只猫替主人去上班')
    expect(calls.at(-1)).toEqual(['get', `/api/topics/${ID}/handoff?angle=A1`])
    expect(fetchConfirmText(3)).toContain('向 3 条来源各发 1 次联网请求')
    expect(fetchConfirmText(3)).toContain('不花钱')
  })

  it('路由、任务名、回收站、最近项目地址都登记了', () => {
    const paths = routes.map(r => r.path)
    for (const p of ['/topics', '/topics/new', '/topics/sources', '/topics/t/:id']) expect(paths).toContain(p)
    const shell = routes.find(r => r.path === '/topics/t/:id')
    expect(shell.children.map(c => c.path)).toEqual(['', 'card', 'advanced'])
    expect(shell.children[0].redirect({ params: { id: ID } })).toBe(`/topics/t/${ID}/card`)
    expect(topicRoute(ID)).toBe(`/topics/t/${ID}/card`)
    expect(KIND_LABELS['topics-fetch']).toBe('抓取热点')
    expect(KIND_LABELS['topics-draft']).toBe('出选题卡')
    expect(PROJECT_ROUTES.topics(ID)).toBe(`/topics/t/${ID}/card`)
    // 抓热点这个任务不属于哪张卡：任务中心别给它拼一个打不开的项目地址
    expect(taskTarget({ kind: 'topics-fetch', module: 'topics', episode_id: 'trends' })).toBe(null)
    expect(taskTarget({ kind: 'topics-draft', module: 'topics', episode_id: ID })).toEqual({ id: ID, url: `/topics/t/${ID}/card`, kind: 'project' })
    expect(TRASH_MODULES.topics.label).toBe('选题')
    expect(projectRoute('topics', ID)).toBe(`/topics/t/${ID}/card`)
  })

  it('对照表里的中文都有英文', () => {
    const labels = [...Object.values(SOURCE_KINDS), ...Object.values(STATE_LABELS), ...Object.values(SCORER_LABELS),
      ...MAPPING_FIELDS.map(f => f.label), DISCLAIMER, KIND_LABELS['topics-fetch'], KIND_LABELS['topics-draft'], TRASH_MODULES.topics.label]
    for (const zh of labels) expect(en[zh], zh).toBeTruthy()
    setLang('en')
    expect(t('出选题卡（发 1 次文本模型请求）')).toBe('Generate angles (sends 1 text model request)')
    expect(progressText(list[0])).toBe('2 trends · 2 angles · 84 · Worth making')
  })
})

describe('topics · 首页', () => {
  it('列出选题卡：热点数 / 角度数 / 最高分与结论；已归档的默认收起；坏文件说原因', async () => {
    const { w } = await mountAt(TopicsHome, '/topics')
    expect(calls).toEqual([['get', '/api/topics']])                        // 打开首页只读列表
    let rows = w.findAll('[data-test="topics-row"]')
    expect(rows.length).toBe(2)
    expect(rows[0].attributes('href')).toBe(`/topics/t/${ID}/card`)
    expect(rows[0].text()).toContain('周一不想上班')
    expect(rows[0].text()).toContain('热点 2')
    expect(rows[0].text()).toContain('角度 2')
    expect(rows[0].find('[data-test="topics-best"]').text()).toBe('最高 84 分 · 建议做')
    expect(rows[0].find('[data-test="topics-best"]').classes()).toContain('ok')
    expect(rows[1].text()).toContain('title 不能为空')
    await w.find('[data-test="topics-show-archived"] input').setValue(true)
    rows = w.findAll('[data-test="topics-row"]')
    expect(rows.length).toBe(3)
    expect(rows[1].find('[data-test="topics-archived"]').exists()).toBe(true)
  })

  it('空状态；「新建选题」「热点来源」「复制示例」', async () => {
    list = []
    const { w, r } = await mountAt(TopicsHome, '/topics')
    expect(w.find('[data-test="topics-empty"]').exists()).toBe(true)
    await w.find('[data-test="topics-new"]').trigger('click'); await flushPromises()
    expect(r.currentRoute.value.path).toBe('/topics/new')
    await w.find('[data-test="topics-sources"]').trigger('click'); await flushPromises()
    expect(r.currentRoute.value.path).toBe('/topics/sources')
    await w.find('[data-test="topics-example"]').trigger('click'); await flushPromises()
    expect(posts()).toEqual([['post', '/api/topics/examples/create', { name: 'office_cat_monday' }]])
    expect(r.currentRoute.value.path).toBe('/topics/t/TP-20261202-9/card')
  })
})

describe('topics · 热点来源', () => {
  it('打开页面只读来源表，不联网；状态、失败原因、示例声明都摆出来', async () => {
    const { w } = await mountAt(TopicsSources, '/topics/sources')
    expect(calls).toEqual([['get', '/api/topics/sources']])
    const rows = w.findAll('[data-test="source-row"]')
    expect(rows.length).toBe(2)
    expect(rows[0].find('[data-test="source-state"]').text()).toBe('新鲜')
    expect(rows[0].text()).toContain('上次抓到 12 条')
    expect(rows[1].find('[data-test="source-state"]').text()).toBe('抓取失败')
    expect(rows[1].find('[data-test="source-state"]').classes()).toContain('bad')
    expect(rows[1].find('[data-test="source-error"]').text()).toContain('连不上这个来源')
    expect(w.find('[data-test="samples-disclaimer"]').text()).toContain('第三方接口，可用性没有保障，本项目未验证')
    expect(w.find('[data-test="samples-disclaimer"]').text()).toContain('不是默认开启的来源')
    const samples = w.findAll('[data-test="sample-row"]')
    expect(samples.length).toBe(2)
    for (const s of samples) expect(s.text()).toContain('第三方接口，可用性没有保障，本项目未验证')   // 每一条都标
    expect(samples[0].find('[data-test="sample-add"]').text()).toBe('添加')
    expect(samples[1].find('[data-test="sample-add"]').attributes('disabled')).toBeDefined()
    expect(samples[1].find('[data-test="sample-add"]').text()).toBe('已添加')
    // 没装插件：种类里不列「插件采集器」
    expect(w.findAll('[data-test="source-kind"] option').map(o => o.attributes('value'))).toEqual(['rss', 'json'])
  })

  it('添加示例只是登记：POST 示例接口，不发刷新', async () => {
    const { w } = await mountAt(TopicsSources, '/topics/sources')
    await w.findAll('[data-test="sample-add"]')[0].trigger('click'); await flushPromises()
    expect(posts()).toEqual([['post', '/api/topics/sources/samples/demo_rss', undefined]])
    expect(String(toastMock.mock.calls.at(-1)[0])).toContain('点「刷新」才会联网')
  })

  it('添加 JSON 来源：带字段映射（只带填了的项）；后端拒绝时把原因写在表单下', async () => {
    const { w } = await mountAt(TopicsSources, '/topics/sources')
    await w.find('[data-test="source-name"]').setValue(' 我的热榜 ')
    await w.find('[data-test="source-kind"]').setValue('json')
    expect(w.find('[data-test="source-mapping"]').exists()).toBe(true)
    await w.find('[data-test="source-url"]').setValue('https://api.example.com/board')
    await w.find('[data-test="mapping-items"]').setValue('data.list')
    await w.find('[data-test="mapping-title"]').setValue('name')
    await w.find('[data-test="mapping-heat"]').setValue(' stat.view ')
    await w.find('[data-test="source-add"]').trigger('click'); await flushPromises()
    expect(posts()).toEqual([['post', '/api/topics/sources', {
      name: '我的热榜', kind: 'json', url: 'https://api.example.com/board', mapping: { items: 'data.list', title: 'name', heat: 'stat.view' },
    }]])
    const api = await import('../src/api.js')
    api.post.mockImplementationOnce(async () => { throw new Error('来源地址指向本机或内网：热点来源只能是公网地址') })
    await w.find('[data-test="source-name"]').setValue('内网')
    await w.find('[data-test="source-url"]').setValue('http://192.168.1.2/rss')
    await w.find('[data-test="source-add"]').trigger('click'); await flushPromises()
    expect(w.find('[data-test="source-add-error"]').text()).toContain('只能是公网地址')
  })

  it('刷新要先确认：确认框写明发几次联网请求、不花钱；不确认就一个请求都不发', async () => {
    const { w } = await mountAt(TopicsSources, '/topics/sources')
    confirmMock.mockResolvedValueOnce(false)
    await w.find('[data-test="sources-refresh-all"]').trigger('click'); await flushPromises()
    expect(String(confirmMock.mock.calls[0][0])).toContain('向 2 条来源各发 1 次联网请求')
    expect(String(confirmMock.mock.calls[0][0])).toContain('不花钱')
    expect(String(confirmMock.mock.calls[0][0])).toContain('不会自动重试')
    expect(writes()).toEqual([])
    // 确认了：起任务、轮询、刷新来源表
    taskResult = { status: 'succeeded', result: { fetched: [{ id: 'src1', count: 9 }], skipped: [], failed: [{ id: 'src2', error: '连不上' }] } }
    await w.find('[data-test="sources-refresh-all"]').trigger('click'); await flushPromises()
    expect(posts()).toEqual([['post', '/api/topics/trends/refresh', { source_ids: null, force: false }]])
    expect(calls.some(c => c[0] === 'poll' && c[1] === 't-fetch')).toBe(true)
    expect(String(toastMock.mock.calls.at(-1)[0])).toBe('抓取完成：成功 1 条来源，失败 1，刚抓过跳过 0')
    expect(calls.filter(c => c[0] === 'get' && c[1] === '/api/topics/sources').length).toBe(2)
    // 只刷一条
    calls.length = 0
    await w.findAll('[data-test="source-refresh"]')[1].trigger('click'); await flushPromises()
    expect(String(confirmMock.mock.calls.at(-1)[0])).toContain('向 1 条来源各发 1 次联网请求')
    expect(posts()[0]).toEqual(['post', '/api/topics/trends/refresh', { source_ids: ['src2'], force: false }])
  })

  it('删除来源要确认', async () => {
    const { w } = await mountAt(TopicsSources, '/topics/sources')
    await w.findAll('[data-test="source-delete"]')[0].trigger('click'); await flushPromises()
    expect(String(confirmMock.mock.calls.at(-1)[0])).toContain('删掉来源「科技订阅」')
    expect(calls.some(c => c[0] === 'del' && c[1] === '/api/topics/sources/src1')).toBe(true)
  })
})

describe('topics · 新建', () => {
  it('打开只读本机缓存；抓来的标题只当文字，javascript: 链接不渲染成链接；失败的来源说原因', async () => {
    const { w } = await mountAt(TopicsNew, '/topics/new')
    expect(calls.map(c => c[1]).sort()).toEqual(['/api/topics/options', '/api/topics/trends'])
    expect(calls.every(c => c[0] === 'get')).toBe(true)
    const groups = w.findAll('[data-test="trend-group"]')
    expect(groups.length).toBe(2)
    expect(groups[0].find('[data-test="trend-state"]').text()).toBe('新鲜')
    expect(groups[1].find('[data-test="trend-state"]').text()).toBe('抓取失败')
    expect(groups[1].find('[data-test="trend-error"]').text()).toContain('HTTP 503')
    const items = groups[0].findAll('[data-test="trend-item"]')
    expect(items.length).toBe(3)
    // 带标签的标题：原样当文字显示，页面上没有多出一个 img 元素
    expect(items[1].find('[data-test="trend-title"]').text()).toBe('<img src=x onerror=alert(1)>带标签的标题')
    expect(w.find('img').exists()).toBe(false)
    expect(items[0].find('[data-test="trend-link"]').attributes('href')).toBe('https://news.example.com/a')
    expect(items[0].find('[data-test="trend-link"]').attributes('rel')).toBe('noopener noreferrer')
    expect(items[1].find('[data-test="trend-link"]').exists()).toBe(false)
    expect(items[2].find('[data-test="trend-link"]').exists()).toBe(false)
    expect(items[0].text()).toContain('热度 13 万')
    expect(items[1].text()).toContain('热度 爆')
    expect(w.find('[data-test="topic-cost-note"]').text()).toContain('发 1 次文本模型请求')
    expect(w.find('[data-test="topic-cost-note"]').text()).toContain('不是数据')
  })

  it('什么都没勾也没写：不建卡；没配来源时给去处', async () => {
    trends = { groups: [], total: 0 }
    const { w } = await mountAt(TopicsNew, '/topics/new')
    expect(w.find('[data-test="trends-no-sources"]').text()).toContain('还没有配置热点来源')
    expect(w.find('[data-test="trends-refresh"]').exists()).toBe(false)
    await w.find('[data-test="topic-generate"]').trigger('click'); await flushPromises()
    expect(w.find('[data-test="topic-status"]').text()).toBe('先勾一条热点，或者写一个想法')
    expect(confirmMock).not.toHaveBeenCalled()
    expect(writes()).toEqual([])
  })

  it('出选题卡：确认框写明 1 次文本模型请求；不确认什么都不发；确认后先存卡再出角度', async () => {
    const { w, r } = await mountAt(TopicsNew, '/topics/new')
    const checks = w.findAll('[data-test="trend-check"]')
    await checks[0].setValue(true)
    await checks[3].setValue(true)
    await w.find('[data-test="topic-idea"]').setValue('  想做一条周一的片子 ')
    await w.find('[data-test="topic-note"]').setValue('不要真人')
    await w.find('[data-test="topic-count"]').setValue('3')
    confirmMock.mockResolvedValueOnce(false)
    await w.find('[data-test="topic-generate"]').trigger('click'); await flushPromises()
    const [message, opts] = confirmMock.mock.calls[0]
    expect(String(message)).toContain('发 1 次文本模型请求')
    expect(String(message)).toContain('出 3 个切入角度')
    expect(String(message)).toContain('不会自动重试')
    expect(String(message)).not.toContain('不花钱。')                      // 远端文本模型：不说不花钱
    expect(opts.localRole).toBe('text')                                   // 探到本机有能用的文本模型时多一行建议
    expect(writes()).toEqual([])
    await w.find('[data-test="topic-generate"]').trigger('click'); await flushPromises()
    expect(posts()).toEqual([
      ['post', '/api/topics', { idea: '想做一条周一的片子', note: '不要真人', language: 'zh', picks: [{ source: 'src1', id: 'i1' }, { source: 'src2', id: 'j1' }] }],
      ['post', '/api/topics/TP-20261202-2/generate', { count: 3 }],
    ])
    expect(calls.filter(c => c[0] === 'poll').length).toBe(1)             // 一次任务，没有重试
    expect(r.currentRoute.value.path).toBe('/topics/t/TP-20261202-2/card')
    expect(String(toastMock.mock.calls.at(-1)[0])).toBe('出了 1 个角度')
  })

  it('只存下：建卡但不调用模型，也不弹花钱确认；最多勾几条有上限', async () => {
    const { w, r } = await mountAt(TopicsNew, '/topics/new')
    const checks = w.findAll('[data-test="trend-check"]')
    for (const c of checks) await c.setValue(true)                         // 上限是 3（options.limits.trends），第 4 条勾不上
    expect(w.find('[data-test="topic-status"]').text()).toBe('一张选题卡最多带 3 条热点')
    expect(checks[3].element.checked).toBe(false)
    await w.find('[data-test="topic-title"]').setValue('我的选题')
    await w.find('[data-test="topic-save-only"]').trigger('click'); await flushPromises()
    expect(confirmMock).not.toHaveBeenCalled()
    expect(posts()).toEqual([['post', '/api/topics', { idea: '', note: '', language: 'zh', title: '我的选题',
      picks: [{ source: 'src1', id: 'i1' }, { source: 'src1', id: 'i2' }, { source: 'src1', id: 'i3' }] }]])
    expect(r.currentRoute.value.path).toBe('/topics/t/TP-20261202-2/card')
  })

  it('刷新热点先确认；校验没过丢了几个要说出来', async () => {
    const { w } = await mountAt(TopicsNew, '/topics/new')
    confirmMock.mockResolvedValueOnce(false)
    await w.find('[data-test="trends-refresh"]').trigger('click'); await flushPromises()
    expect(String(confirmMock.mock.calls[0][0])).toContain('向 2 条来源各发 1 次联网请求')
    expect(writes()).toEqual([])
    await w.find('[data-test="topic-idea"]').setValue('只有想法')
    taskResult = { status: 'succeeded', result: { added: ['A1', 'A2'], dropped: [{ index: 3, reason: '没有要点' }], angles: 2 } }
    await w.find('[data-test="topic-generate"]').trigger('click'); await flushPromises()
    expect(String(toastMock.mock.calls.at(-1)[0])).toBe('出了 2 个角度；另有 1 个没通过结构校验，丢掉了（没有再发请求）')
    // 任务失败：把后端的人话原因摆出来
    taskResult = { status: 'failed', error: '模型返回的 2 个角度都没通过校验（第 1 个：没有要点）——再试一次，或换文本模型' }
    await w.find('[data-test="topic-generate"]').trigger('click'); await flushPromises()
    expect(String(noticeMock.mock.calls.at(-1)[0])).toContain('都没通过校验')
  })
})

async function mountCard() {
  await loadTopic(ID)
  return mountAt(TopicCard, `/topics/t/${ID}/card`)
}

describe('topics · 选题卡', () => {
  it('外壳：标题、角度数、最高分与结论', async () => {
    const { w } = await mountAt(Topic, `/topics/t/${ID}/card`)
    expect(calls).toContainEqual(['get', `/api/topics/${ID}`])
    expect(w.find('[data-test="topic-shell"]').text()).toContain('周一不想上班')
    expect(w.find('[data-test="topic-progress"]').text()).toContain('84')
    expect(w.find('[data-test="topic-progress"]').text()).toContain('建议做')
    expect(w.findAll('a.nav').map(a => a.attributes('href'))).toEqual([`/topics/t/${ID}/card`, `/topics/t/${ID}/advanced`])
  })

  it('总分与结论来自后端；模型给的分标「模型判断」，否决原因摆出来；热点快照的坏链接不成链接', async () => {
    const { w } = await mountCard()
    const cards = w.findAll('[data-test="angle-card"]')
    expect(cards.length).toBe(2)
    expect(cards[0].find('[data-test="angle-total"]').text()).toBe('84 分')
    expect(cards[0].find('[data-test="angle-verdict"]').text()).toBe('建议做')
    expect(cards[0].find('[data-test="angle-verdict"]').classes()).toContain('ok')
    expect(cards[0].find('[data-test="angle-source"]').text()).toBe('模型出的')
    expect(cards[0].findAll('[data-test="score-by"]').map(x => x.text())).toEqual(Array(5).fill('模型判断'))
    expect(cards[0].text()).toContain('（模型判断）')                       // 阶段也是模型判断
    expect(cards[1].find('[data-test="angle-verdict"]').text()).toBe('换角度')
    expect(cards[1].find('[data-test="angle-gate"]').text()).toContain('可制作性打到最低分')
    expect(cards[1].findAll('[data-test="score-by"]').map(x => x.text())).toEqual(Array(5).fill('手改'))
    expect(cards[1].find('[data-test="angle-source"]').text()).toBe('手写的')
    // 说明卡：权重、经验值、模型判断不是数据
    const legend = w.find('[data-test="card-scoring"]')
    expect(legend.text()).toContain('总分由程序按权重合成')
    expect(legend.text()).toContain('不是测量结果')
    expect(legend.text()).toContain('没有任何平台的播放数据')
    expect(legend.findAll('[data-test="dimension-pill"]').map(x => x.text())).toEqual(['热度与时效 · 25%', '可制作性 · 25%', '新意 · 20%', '制作成本 · 15%', '合规风险 · 15%'])
    const trendRows = w.findAll('[data-test="card-trend"]')
    expect(trendRows[0].find('a').attributes('href')).toBe('https://news.example.com/a')
    expect(trendRows[1].find('a').exists()).toBe(false)
    expect(w.find('[data-test="gen-cost-note"]').text()).toContain('发 1 次文本模型请求')
    expect(w.find('[data-test="topic-save"]').attributes('disabled')).toBeDefined()
  })

  it('手改分数：这一项标成「手改」，总分显示「保存后重算」（前端不自己算）；保存整份 PUT', async () => {
    const { w } = await mountCard()
    const card = w.findAll('[data-test="angle-card"]')[0]
    await card.find('[data-test="score-novelty"]').setValue('5')
    expect(card.find('[data-test="angle-total-pending"]').text()).toBe('保存后重算')
    expect(card.find('[data-test="angle-total"]').exists()).toBe(false)
    expect(card.findAll('[data-test="score-by"]').map(x => x.text())).toEqual(['模型判断', '模型判断', '手改', '模型判断', '模型判断'])
    await card.find('[data-test="angle-title"]').setValue('一只猫替主人去上班（改）')
    await card.find('[data-test="angle-points"]').setValue('卧室：闹钟响\n\n  工位：猫睡着了  ')
    await w.find('[data-test="card-idea"]').setValue('改过的想法')
    await w.find('[data-test="topic-save"]').trigger('click'); await flushPromises()
    const put = calls.find(c => c[0] === 'put')
    expect(put[1]).toBe(`/api/topics/${ID}`)
    const body = put[2]
    expect(body.idea).toBe('改过的想法')
    expect(body.output_root).toBeUndefined()
    const a1 = body.angles[0]
    expect(a1.title).toBe('一只猫替主人去上班（改）')
    expect(a1.points).toEqual(['卧室：闹钟响', '工位：猫睡着了'])
    expect(a1.scores.novelty).toBe(5)
    expect(a1.scored_by).toEqual({ timeliness: 'model', feasibility: 'model', novelty: 'hand', cost: 'model', compliance: 'model' })
    expect('pointsText' in a1 || 'scoresDirty' in a1 || 'total' in a1 || 'verdict' in a1).toBe(false)
    expect(body.angles[1]).toEqual(sampleSpec().angles[1])                  // 没碰的角度原样
  })

  it('手写角度、清掉一项分、删角度、归档标记', async () => {
    const { w } = await mountCard()
    await w.find('[data-test="angle-add"]').trigger('click')
    let cards = w.findAll('[data-test="angle-card"]')
    expect(cards.length).toBe(3)
    await cards[2].find('[data-test="angle-title"]').setValue('闹钟的第五次努力')
    await cards[2].find('[data-test="score-cost"]').setValue('4')
    await cards[0].find('[data-test="score-cost"]').setValue('')
    await cards[1].find('[data-test="angle-drop"]').trigger('click'); await flushPromises()
    expect(String(confirmMock.mock.calls.at(-1)[0])).toContain('删掉角度「周一晨会现场还原」')
    await w.find('[data-test="topic-save-bottom"]').trigger('click'); await flushPromises()
    const body = calls.find(c => c[0] === 'put')[2]
    expect(body.angles.map(a => a.id)).toEqual(['A1', 'A3'])
    expect(body.angles[1]).toMatchObject({ id: 'A3', title: '闹钟的第五次努力', source: 'hand', scores: { cost: 4 }, scored_by: { cost: 'hand' } })
    expect('cost' in body.angles[0].scores || 'cost' in body.angles[0].scored_by).toBe(false)
    calls.length = 0
    await w.find('[data-test="topic-archive-toggle"]').trigger('click'); await flushPromises()
    expect(calls.find(c => c[0] === 'put')[2].archived).toBe(true)
  })

  it('出角度：确认框写明 1 次请求、只追加、不重试；不确认不发', async () => {
    const { w } = await mountCard()
    await w.find('[data-test="gen-count"]').setValue('2')
    await w.find('[data-test="gen-note"]').setValue('换成反着讲的')
    confirmMock.mockResolvedValueOnce(false)
    await w.find('[data-test="gen-run"]').trigger('click'); await flushPromises()
    const [message, opts] = confirmMock.mock.calls[0]
    expect(String(message)).toContain('发 1 次文本模型请求')
    expect(String(message)).toContain('再出 2 个切入角度')
    expect(String(message)).toContain('现有的角度一个不动')
    expect(String(message)).toContain('不会自动重试')
    expect(opts.localRole).toBe('text')
    expect(writes()).toEqual([])
    await w.find('[data-test="gen-run"]').trigger('click'); await flushPromises()
    expect(posts()).toEqual([['post', `/api/topics/${ID}/generate`, { count: 2, note: '换成反着讲的' }]])
    expect(calls.filter(c => c[0] === 'poll').length).toBe(1)
    expect(calls.filter(c => c[0] === 'get' && c[1] === `/api/topics/${ID}`).length).toBe(2)   // 出完刷新一次
  })

  it('文本模型是本机的：确认框多写一句不花钱（新建页与选题卡都一样）', async () => {
    detail = { ...sampleDetail(), cost_note: '本地生成，不花钱（1 次请求）', cost_free: true }
    options = { ...sampleOptions(), cost_note: '本地生成，不花钱（1 次请求）', cost_free: true }
    confirmMock.mockResolvedValue(false)
    const card = await mountCard()
    await card.w.find('[data-test="gen-run"]').trigger('click'); await flushPromises()
    expect(String(confirmMock.mock.calls.at(-1)[0])).toContain('发 1 次文本模型请求')
    expect(String(confirmMock.mock.calls.at(-1)[0])).toContain('在本机上跑：这次请求不花钱')
    expect(card.w.find('[data-test="gen-cost-note"]').text()).toContain('本地生成，不花钱（1 次请求）')
    const fresh = await mountAt(TopicsNew, '/topics/new')
    await fresh.w.find('[data-test="topic-idea"]').setValue('只有想法')
    await fresh.w.find('[data-test="topic-generate"]').trigger('click'); await flushPromises()
    expect(String(confirmMock.mock.calls.at(-1)[0])).toContain('在本机上跑：这次请求不花钱')
    expect(fresh.w.find('[data-test="topic-cost-note"]').text()).toContain('本地生成，不花钱（1 次请求）')
    expect(writes()).toEqual([])
  })

  it('有没保存的改动时出角度：先保存再发（出角度是往盘上那一份追加）', async () => {
    const { w } = await mountCard()
    await w.find('[data-test="card-note"]').setValue('竖屏')
    await w.find('[data-test="gen-run"]').trigger('click'); await flushPromises()
    const kinds = writes().map(c => `${c[0]} ${c[1]}`)
    expect(kinds).toEqual([`put /api/topics/${ID}`, `post /api/topics/${ID}/generate`])
  })

  it('用这个选题起草：只带着选题跳到新建页，不发任何写请求', async () => {
    const { w, r } = await mountCard()
    const cards = w.findAll('[data-test="angle-card"]')
    await cards[0].find('[data-test="angle-to-drama"]').trigger('click'); await flushPromises()
    expect(r.currentRoute.value.path).toBe('/drama/new')
    expect(r.currentRoute.value.query).toEqual({ topic: ID, angle: 'A1' })
    await cards[1].find('[data-test="angle-to-clip"]').trigger('click'); await flushPromises()
    expect(r.currentRoute.value.path).toBe('/clip/new')
    expect(r.currentRoute.value.query).toEqual({ topic: ID, angle: 'A2' })
    expect(writes()).toEqual([])
  })

  it('高级：JSON 保存、出卡记录、删除收进回收站', async () => {
    await loadTopic(ID)
    const { w, r } = await mountAt(TopicAdvanced, `/topics/t/${ID}/advanced`)
    expect(JSON.parse(w.find('[data-test="json-text"]').element.value).output_root).toBeUndefined()
    expect(w.find('[data-test="generation-row"]').text()).toContain('demo-text')
    expect(w.find('[data-test="generation-row"]').text()).toContain('丢掉 1 个没过校验的')
    await w.find('[data-test="json-text"]').setValue('{not json')
    await w.find('[data-test="json-save"]').trigger('click'); await flushPromises()
    expect(w.find('[data-test="json-error"]').text()).toContain('不是合法的 JSON')
    expect(calls.some(c => c[0] === 'put')).toBe(false)
    await w.find('[data-test="topic-delete"]').trigger('click'); await flushPromises()
    expect(String(confirmMock.mock.calls.at(-1)[0])).toContain('「回收站」里恢复')
    expect(calls.some(c => c[0] === 'del' && c[1] === `/api/topics/${ID}`)).toBe(true)
    expect(r.currentRoute.value.path).toBe('/topics')
  })
})

describe('topics · 交接预填', () => {
  const HANDOFF = {
    topic_id: ID, topic_title: '周一不想上班', angle_id: 'A1', title: '一只猫替主人去上班', hook: '不拍打工人，拍他的猫',
    points: ['卧室：闹钟响', '地铁：猫端坐'], format: 'clip', language: 'zh',
    direction: '选题：一只猫替主人去上班\n切入角度：不拍打工人，拍他的猫\n要点：\n- 卧室：闹钟响\n- 地铁：猫端坐\n（来自选题卡 TP-20261202-1 / A1）',
  }

  it('短剧新建页：项目名和大致方向预填好，但不自动起草', async () => {
    handoff = HANDOFF
    const { w } = await mountAt(NewProject, `/drama/new?topic=${ID}&angle=A1`)
    expect(calls).toContainEqual(['get', `/api/topics/${ID}/handoff?angle=A1`])
    expect(w.find('[data-test="from-topic"]').text()).toContain(`已从选题卡 ${ID} 的角度「一只猫替主人去上班」预填`)
    expect(w.find('[data-test="from-topic"]').text()).toContain('不会自动开始起草')
    expect(w.find('[data-test="from-topic"] a').attributes('href')).toBe(`/topics/t/${ID}/card`)
    expect(w.find('input[placeholder="如「加班夜的许愿」"]').element.value).toBe('一只猫替主人去上班')
    expect(w.find('textarea[placeholder^="故事方向"]').element.value).toBe(HANDOFF.direction)
    expect(posts()).toEqual([])                                             // 一个起草请求都没发
    // 点了「生成草稿」才发，带的就是预填的那两样
    await w.find('[data-test="submit-draft"]').trigger('click'); await flushPromises()
    const draft = posts().find(c => c[1] === '/api/scripts/jobs/draft')[2]
    expect(draft.title).toBe('一只猫替主人去上班')
    expect(draft.direction).toBe(HANDOFF.direction)
  })

  it('短剧新建页：没带选题时不请求预填，只给一行去「选题」的提示；卡不在了也照常能新建', async () => {
    const plain = await mountAt(NewProject, '/drama/new')
    expect(calls.some(c => String(c[1]).includes('/handoff'))).toBe(false)
    expect(plain.w.find('[data-test="from-topic"]').exists()).toBe(false)
    expect(plain.w.find('[data-test="topics-hint"] a').attributes('href')).toBe('/topics')
    handoff = null
    const gone = await mountAt(NewProject, `/drama/new?topic=${ID}&angle=A9`)
    expect(gone.w.find('[data-test="from-topic"]').exists()).toBe(false)
    expect(gone.w.find('textarea[placeholder^="故事方向"]').element.value).toBe('')
  })

  it('单条视频新建页：片名预填，切入点和要点摆在旁边参考；不建项目', async () => {
    handoff = HANDOFF
    const { w } = await mountAt(ClipNew, `/clip/new?topic=${ID}&angle=A1`)
    expect(w.find('[data-test="clip-title"]').element.value).toBe('一只猫替主人去上班')
    expect(w.find('[data-test="from-topic"]').text()).toContain('预填了片名')
    expect(w.find('[data-test="from-topic-hook"]').text()).toBe('不拍打工人，拍他的猫')
    expect(w.findAll('[data-test="from-topic-points"] li').map(x => x.text())).toEqual(['卧室：闹钟响', '地铁：猫端坐'])
    expect(posts()).toEqual([])
    const plain = await mountAt(ClipNew, '/clip/new')
    expect(plain.w.find('[data-test="from-topic"]').exists()).toBe(false)
    expect(plain.w.find('[data-test="clip-title"]').element.value).toBe('')
  })
})

describe('topics · 侧栏', () => {
  it('侧栏有选题这一块：只列没归档的卡，删除收进回收站', async () => {
    store.topics = list.slice(0, 2); store.topicsLoaded = true
    const { w, r } = await mountAt(Sidebar, '/')
    const block = w.find('[data-test="sidebar-module-topics"]')
    expect(block.exists()).toBe(true)
    expect(block.find('[data-test="module-header"]').text()).toContain('选题')
    expect(block.find('[data-test="module-header"]').text()).toContain('1')
    await block.find('[data-test="module-header"]').trigger('click')
    const rows = w.findAll('[data-test="topics-list"] .proj')
    expect(rows.length).toBe(1)
    expect(rows[0].attributes('href')).toBe(`/topics/t/${ID}/card`)
    expect(rows[0].text()).toContain('热点 2 · 角度 2 · 84 · 建议做')
    await w.find('[data-test="topics-list"] .del').trigger('click'); await flushPromises()
    expect(String(confirmMock.mock.calls.at(-1)[0])).toContain('「回收站」里恢复')
    expect(calls.some(c => c[0] === 'del' && c[1] === `/api/topics/${ID}`)).toBe(true)
    expect(r.currentRoute.value.path).toBe('/')
  })
})
