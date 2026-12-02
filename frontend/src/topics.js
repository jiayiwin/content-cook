// 选题模块（docs/topics-spec.md §6）的前端胶水：接口前缀、选题卡列表与当前卡的加载、热点来源与热点缓存、
// 两个后台任务（抓热点 / 出选题卡）的轮询、「用这个选题起草」的跳转与预填。视图只认这里的形状。
//
// 两条纪律写在这里而不是散在各页：
// * **联网只在点了之后**：loadSources / loadTrends 只读本机缓存；会联网的只有 refreshTrends，调用前各页都先弹确认框。
// * **抓来的东西是数据**：标题 / 摘要一律走 {{ }} 文本插值（不用 v-html），链接先过 safeUrl——只有 http / https 才渲染成可点的链接。
import { get, post, put, del, pollTask } from './api.js'
import { store } from './store.js'
import { notice, toast } from './ui.js'
import { t, isEn } from './i18n.js'

export const TOPICS_API = '/api/topics'
export const tp = (id) => `${TOPICS_API}/${encodeURIComponent(id)}`
export const topicRoute = (id, sub = 'card') => `/topics/t/${id}/${sub}`
export const EXAMPLE_NAME = 'office_cat_monday'
export const DISCLAIMER = '第三方接口，可用性没有保障，本项目未验证'

export const SOURCE_KINDS = { rss: 'RSS / Atom 订阅', json: 'JSON 接口 + 字段映射', plugin: '插件采集器' }
export const STATE_LABELS = { fresh: '新鲜', stale: '过期', failed: '抓取失败', never: '还没抓过' }
export const STATE_CLASS = { fresh: 'ok', stale: 'warn', failed: 'bad', never: '' }
// JSON 来源的字段映射：items 是列表在哪，其余是每一条里各取哪个字段（点分路径）
export const MAPPING_FIELDS = [
  { key: 'items', label: '列表在哪（留空 = 整个返回就是列表）', placeholder: 'data.list' },
  { key: 'title', label: '标题（必填）', placeholder: 'title' },
  { key: 'url', label: '链接', placeholder: 'url' },
  { key: 'heat', label: '热度', placeholder: 'stat.view' },
  { key: 'time', label: '时间', placeholder: 'pubdate' },
  { key: 'summary', label: '摘要', placeholder: 'desc' },
]
export const SCORER_LABELS = { model: '模型判断', hand: '手改' }
// 结论 → 颜色：建议做 = 绿，换角度 = 黄，不建议 = 红（结论的名字来自随包数据，这里只管颜色）
export const VERDICT_CLASS = { go: 'ok', rework: 'warn', skip: 'bad' }

// 随包数据（维度 / 分档 / 阶段 / 示例来源）自带中英两份名字：按界面语言取，后端不翻这些键
export const loc = (row, zh = 'name', en = 'english') => (row ? ((isEn() && row[en]) || row[zh] || '') : '')
export const verdictName = (row) => (row ? ((isEn() && row.verdict_name_en) || row.verdict_name || '') : '')
export const gateReason = (row) => (row ? ((isEn() && row.gate_reason_en) || row.gate_reason || '') : '')

// 只有 http / https 的绝对地址才当链接；别的（javascript:、data:、相对地址…）一律当没有
export function safeUrl(url) {
  const text = String(url || '').trim()
  return /^https?:\/\/[^\s]+$/i.test(text) ? text : ''
}

export function fmtHeat(item) {
  if (item?.heat !== null && item?.heat !== undefined && item?.heat !== '') {
    const n = Number(item.heat)
    if (Number.isFinite(n)) {
      // 大数按语言的习惯缩写：中文「12.8 万」，英文「128k」「1.3M」（量词不一样，不走字典）
      if (isEn()) return n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : (n >= 1e4 ? `${Math.round(n / 1e3)}k` : String(n))
      return n >= 10000 ? `${(n / 10000).toFixed(n >= 100000 ? 0 : 1)} 万` : String(n)
    }
  }
  return String(item?.heat_text || '')
}

// ---- 选项（GET /api/topics/options）：打分维度与分档、形态、上限、出卡的 cost_note。全局只拉一次
let optionsCache = null
export async function loadOptions({ force = false } = {}) {
  if (!force && optionsCache) return optionsCache
  let r
  try { r = await get(`${TOPICS_API}/options`) } catch { r = null }
  optionsCache = {
    scoring: r?.scoring || { dimensions: [], verdicts: [], gates: [], stages: [], scale: { min: 1, max: 5 }, note: '' },
    formats: r?.formats || [],
    languages: r?.languages || ['zh', 'en'],
    limits: r?.limits || { count: [2, 6], default_count: 4, trends: 12, angles: 40, points: 6 },
    cost_note: r?.cost_note || '',
    cost_free: !!r?.cost_free,
    examples: r?.examples || [],
  }
  return optionsCache
}
export const cachedOptions = () => optionsCache
export function resetOptions() { optionsCache = null }

// ---- 列表 / 当前选题卡（store.topics / store.topic / store.topicDetail）
export async function loadTopics() {
  let rows
  try { rows = await get(TOPICS_API) } catch { rows = [] }
  store.topics = Array.isArray(rows) ? rows : (rows?.items || [])
  store.topicsLoaded = true
  return store.topics
}

// GET /api/topics/{id} 是 detail 外壳：{id, spec, angles:[{...角度, total, verdict, verdict_name, gate_reason, missing}], best, busy, cost_note, limits}
export async function loadTopic(id, { keep = false } = {}) {
  if (!keep) { store.topic = null; store.topicDetail = null }
  store.topicId = id
  const detail = await get(tp(id))
  if (store.topicId !== id) return   // 用户已经切走
  store.topicDetail = detail
  store.topic = detail?.spec ? { ...detail.spec, id: detail.spec.id || detail.id || id } : detail
}

export async function refreshTopic() {
  if (!store.topicId) return
  await loadTopic(store.topicId, { keep: true })
  loadTopics().catch(() => {})
}

export function clearTopic() { store.topicId = null; store.topic = null; store.topicDetail = null }

// 删除 = 收进回收站（后端归档到 .webui_deleted/topics/）
export async function archiveTopic(id) {
  await del(tp(id))
  await loadTopics()
  if (store.topicId === id) clearTopic()
}

export async function createFromExample(name = EXAMPLE_NAME) {
  const r = await post(`${TOPICS_API}/examples/create`, { name })
  await loadTopics()
  return r
}

export async function createTopic(body) {
  const r = await post(TOPICS_API, body)
  await loadTopics()
  return r
}

// 项目文件的可保存形状：去掉后端附带的目录字段
export function specBody(spec = store.topic) {
  const { output_root: _o, project_root: _r, ...rest } = spec || {}
  return rest
}

export async function saveTopic(spec) {
  const r = await put(tp(spec.id), specBody(spec))
  store.topicDetail = r
  store.topic = r?.spec ? { ...r.spec, id: r.spec.id || spec.id } : r
  loadTopics().catch(() => {})
  return r
}

// ---- 侧栏 / 列表里的一行摘要
export function progressText(row) {
  const parts = [t('热点 {n}', { n: Number(row?.trends || 0) }), t('角度 {n}', { n: Number(row?.angles || 0) })]
  if (row?.best) parts.push(`${row.best.total} · ${verdictName(row.best)}`)
  if (row?.archived) parts.push(t('已归档'))
  return parts.join(' · ')
}

// ---- 热点来源（只读本机文件）
export const loadSources = () => get(`${TOPICS_API}/sources`)
export const addSource = (body) => post(`${TOPICS_API}/sources`, body)
export const addSample = (id) => post(`${TOPICS_API}/sources/samples/${encodeURIComponent(id)}`)
export const deleteSource = (id) => del(`${TOPICS_API}/sources/${encodeURIComponent(id)}`)
// ---- 热点（只读本机缓存，不联网）
export const loadTrends = () => get(`${TOPICS_API}/trends`)

// 出选题卡的确认框末尾那一句：文本模型配的是本机来源时写明不花钱（后端给 cost_free），否则什么都不加
export const freeLine = (costFree) => (costFree ? `\n\n${t('现在配的文本模型在本机上跑：这次请求不花钱。')}` : '')

// 确认框里那句话：发几次联网请求、不花钱。n = 要抓几条来源
export const fetchConfirmText = (n) =>
  t('这会向 {n} 条来源各发 1 次联网请求（只在你点了之后才联网；不调用模型，不花钱）。失败不会自动重试。继续？', { n })

// 抓热点（后台任务 topics-fetch）：返回任务结果 {fetched, skipped, failed}；起不来 / 轮询出错返回 null（已弹过 notice）
export async function refreshTrends(sourceIds = null, { force = false } = {}) {
  let created
  try { created = await post(`${TOPICS_API}/trends/refresh`, { source_ids: sourceIds, force }) } catch (e) { await notice(e.message); return null }
  const label = t('抓取热点')
  store.gen = { text: `${label}…` }
  try {
    const task = await pollTask(created.task_id, (_t, sec) => { store.gen = { text: t('{label}…已经 {s} 秒（可以切走）', { label, s: sec }) } }, 1000)
    if (task.status === 'failed') { await notice(t('{label}失败：', { label }) + '\n\n' + (task.error || '')); return null }
    const r = task.result || {}
    const ok = r.fetched?.length ?? 0, bad = r.failed?.length ?? 0, skipped = r.skipped?.length ?? 0
    toast(t('抓取完成：成功 {a} 条来源，失败 {c}，刚抓过跳过 {s}', { a: ok, c: bad, s: skipped }), bad ? { kind: 'warn', ttl: 6000 } : {})
    return r
  } catch (e) { await notice(e.message); return null } finally { store.gen = null }
}

// 出选题卡（后台任务 topics-draft，1 次文本模型请求）：返回 task；起不来返回 null（已弹过 notice）
export async function runTopicTask(id, body) {
  let created
  try { created = await post(`${tp(id)}/generate`, body || {}) } catch (e) { await notice(e.message); return null }
  if (created.cost_note) toast(String(created.cost_note), { kind: 'warn', ttl: 6000 })
  const label = t('出选题卡')
  store.gen = { text: `${label}…` }
  try {
    const task = await pollTask(created.task_id, (_t, sec) => { store.gen = { text: t('{label}…已经 {s} 秒（可以切走）', { label, s: sec }) } })
    if (task.status === 'failed') { await notice(t('{label}失败：', { label }) + '\n\n' + (task.error || '')); return task }
    const r = task.result || {}
    const added = r.added?.length ?? 0, dropped = r.dropped?.length ?? 0
    toast(dropped
      ? t('出了 {a} 个角度；另有 {d} 个没通过结构校验，丢掉了（没有再发请求）', { a: added, d: dropped })
      : t('出了 {a} 个角度', { a: added }), dropped ? { kind: 'warn', ttl: 7000 } : {})
    return task
  } catch (e) { await notice(e.message); return null } finally { store.gen = null; await refreshTopic().catch(() => {}) }
}

// ---- 交接：「用这个选题起草」→ 短剧 / 单条视频的新建页，带 ?topic=&angle=；新建页用 loadHandoff 取预填内容。
// 只预填，不发起起草。
export const HANDOFF_TARGETS = { drama: '/drama/new', clip: '/clip/new' }
export function handoffLocation(target, topicId, angleId) {
  return { path: HANDOFF_TARGETS[target] || HANDOFF_TARGETS.drama, query: { topic: topicId, angle: angleId } }
}
// 新建页 onMounted 调：地址里没有 topic / angle，或者取不到（卡删了），都返回 null——预填失败不能拦住新建
export async function loadHandoff(query) {
  const topic = String(query?.topic || '').trim()
  const angle = String(query?.angle || '').trim()
  if (!topic || !angle) return null
  try { return await get(`${tp(topic)}/handoff?angle=${encodeURIComponent(angle)}`) } catch { return null }
}
