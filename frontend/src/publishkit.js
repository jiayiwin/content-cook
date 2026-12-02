// 发布稿（人工发布包）的前端胶水：字数口径、话题标签的拆法、表单 ↔ PUT …/post-layers 的 publish 块。
// 规则本身在后端（src/storyvideo/publish.py）——这里只为了「边打字边数」和拼请求体，口径跟后端一致：
// 字数 = 去掉首尾空白后的字符数（一个汉字、字母、标点各算 1）；话题写在简介里的平台，「#a #b」连同中间隔开的一格也算进简介。

// 界面上能直接改的三个上限（别的键——画幅、时长、单个标签字数——只能在项目文件里覆盖，保存时原样带回去）
export const EDITABLE_LIMITS = ['title_max', 'description_max', 'tags_max']

const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v)

export const charCount = (text) => Array.from(String(text ?? '').trim()).length

// 「短剧 #反转，逆袭」→ ['短剧', '反转', '逆袭']：空白、逗号、顿号都算分隔；开头的 #（半角 / 全角）去掉，# 由导出时加
export function parseTags(text) {
  return String(text ?? '').split(/[\s,，、]+/).map(tag => tag.replace(/^[#＃]+/, '').trim()).filter(Boolean)
}

export const tagsLine = (tags) => (tags || []).map(tag => `#${tag}`).join(' ')

// 简介占的字数：话题写在简介里的平台把标签那一行也算进去
export function descriptionCount(description, tags, inline) {
  const body = charCount(description)
  const tagChars = inline ? Array.from(tagsLine(tags)).length : 0
  return body + tagChars + (body && tagChars ? 1 : 0)
}

// 约束表里一个平台某项上限的值（没填 = null）
export function tableLimit(platform, key) {
  const value = platform?.limits?.[key]?.value
  return value === undefined ? null : value
}

// 实际生效的上限：表单里覆盖过的优先——留空 = 用表里的值，0 = 不检查这一项
export function effectiveLimit(platform, row, key) {
  const typed = row?.limits?.[key]
  if (typed === '' || typed === null || typed === undefined) return tableLimit(platform, key)
  const number = Number(typed)
  return Number.isFinite(number) && number > 0 ? Math.floor(number) : null
}

// 封面下拉的值 ↔ spec 里的 cover：'' = 不选，'poster' = 海报，'frame:S1' = 某一镜首帧
export function coverValue(cover) {
  if (!isObj(cover)) return ''
  if (cover.kind === 'poster') return 'poster'
  return cover.kind === 'frame' && cover.shot ? `frame:${cover.shot}` : ''
}
export function coverFromValue(value) {
  if (value === 'poster') return { kind: 'poster' }
  if (String(value || '').startsWith('frame:')) return { kind: 'frame', shot: value.slice(6) }
  return null
}

// 接口里的一份稿子 → 表单行。上限三格：没覆盖 = ''，覆盖成 null（不检查）= '0'，其余原数；entry 原样留着，保存时不认识的键带回去
export function rowFromEntry(entry) {
  const e = isObj(entry) ? entry : {}
  const limits = {}
  for (const key of EDITABLE_LIMITS) {
    const has = isObj(e.limits) && Object.prototype.hasOwnProperty.call(e.limits, key)
    limits[key] = !has ? '' : (e.limits[key] === null ? '0' : String(e.limits[key]))
  }
  return { title: e.title || '', description: e.description || '', tagsText: (e.tags || []).join(' '), cover: coverValue(e.cover),
           memo: e.memo || '', limits, original: e }
}

// 表单行 → 存盘的一份稿子（审核标记不在这里：它只由「标为已审核」那个动作写）
export function entryFromRow(row) {
  const out = {}
  if (String(row.title || '').trim()) out.title = row.title
  if (String(row.description || '').trim()) out.description = row.description
  const tags = parseTags(row.tagsText)
  if (tags.length) out.tags = tags
  const cover = coverFromValue(row.cover)
  if (cover) out.cover = cover
  if (String(row.memo || '').trim()) out.memo = row.memo
  const limits = { ...(isObj(row.original?.limits) ? row.original.limits : {}) }
  for (const key of EDITABLE_LIMITS) {
    const typed = row.limits?.[key]
    if (typed === '' || typed === null || typed === undefined) { delete limits[key]; continue }
    const number = Number(typed)
    limits[key] = Number.isFinite(number) && number > 0 ? Math.floor(number) : null
  }
  if (Object.keys(limits).length) out.limits = limits
  return out
}

// 整张表单 → PUT 的 publish 块（一个平台都没选 = 空的 platforms，后端会把整块删掉）
export function blockFromForm(form) {
  const platforms = {}
  for (const [pid, row] of Object.entries(form || {})) platforms[pid] = entryFromRow(row)
  return { platforms }
}

// 一个平台的三项实时计数：{title, description, tags}，各是 {n, max, min?, over}
export function liveCounts(platform, row) {
  const tags = parseTags(row?.tagsText)
  const inline = platform?.tags_inline !== false
  const title = charCount(row?.title)
  const description = descriptionCount(row?.description, tags, inline)
  const titleMax = effectiveLimit(platform, row, 'title_max')
  // 标题下限界面上不能改：项目文件里覆盖过就用覆盖的值（null = 不检查），否则用表里的
  const saved = row?.original?.limits
  const titleMin = isObj(saved) && Object.prototype.hasOwnProperty.call(saved, 'title_min') ? saved.title_min : tableLimit(platform, 'title_min')
  const descriptionMax = effectiveLimit(platform, row, 'description_max')
  const tagsMax = effectiveLimit(platform, row, 'tags_max')
  return {
    title: { n: title, max: titleMax, min: titleMin, over: !!titleMax && title > titleMax, under: !!titleMin && title > 0 && title < titleMin },
    description: { n: description, max: descriptionMax, over: !!descriptionMax && description > descriptionMax, withTags: inline && tags.length > 0 },
    tags: { n: tags.length, max: tagsMax, over: !!tagsMax && tags.length > tagsMax },
  }
}
