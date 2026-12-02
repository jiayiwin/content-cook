# 选题模块契约

「选题」把「看热点 → 出几个切入角度并打分 → 带去起草」放在起草之前。设计取舍见 DESIGN §64，与 Easel 的对照见 [easel-gap.md](easel-gap.md)。

## 1. 热点来源

- 来源由用户自己配，存在设置目录的 `topic_sources.json`：`{id, name, kind, url, mapping, collector, options, sample}`，最多 20 条，没有放凭据的地方。
- `kind`：
  - `rss`：RSS 2.0 / 1.0 / Atom；
  - `json`：返回 JSON 的接口 + 字段映射 `mapping`（`items` 是列表路径，`title` 必填，`url` / `heat` / `time` / `summary` 可选，点分路径）；
  - `plugin`：插件登记的采集器 `collector` + 自由的 `options`（见 [plugins.md](plugins.md) 的 `add_trend_collector`）。
- 保存时只做不联网的检查；域名解析发生在抓取那一刻。
- 示例来源 `skills/ai-topic/scripts/sample_sources.json` **只是清单，不是默认开启的来源**：界面上列出来，点「添加」才登记，添加不抓取。每条带「第三方接口，可用性没有保障，本项目未验证」；其中直接读平台网页自用接口的两条另有说明。

## 2. 抓取与缓存

- **只在用户点「刷新热点」后联网**（后台任务 `topics-fetch`）；每条来源 1 次 GET，不带凭据，不重试；60 秒内不重复抓；不自动刷新、不定时。
- 只认 http / https，地址里不许带账号密码。指向本机、私网、保留地址或内网名字的一律拒绝；连接前解析域名，任一地址不是公网就拒；跳转手动跟、最多 3 跳、每跳重查；连上之后再查对端地址。
  - 解析结果落在 `198.18.0.0/15` 时放行（透明代理的 fake-ip 模式会把所有域名解析到这一段）；地址栏直接写这一段的 IP 仍然拒绝。
  - 走系统代理时域名由代理解析，这一层检查覆盖不到。
- 上限：响应 2 MB、每条来源 50 条、标题 200 字、摘要 300 字、总时限 20 秒。
- 抓来的标题与摘要去掉标签和控制字符，只当纯文本；链接只留 http(s)。
- 条目 `{id, title, url, heat, heat_text, published_at, summary}`；缓存在设置目录的 `topic_trends.json`。
- 来源状态：`never` / `fresh`（6 小时内）/ `stale` / `failed`（保留上次成功的条目和一句人话原因，不把对方返回的原文摆出来）。

## 3. 打分

- 数据：随包 `skills/ai-topic/scripts/scoring_dimensions.json`；设置目录下有 `topic_scoring.json` 就用它（随包文件升级时会被换掉）。
- 五个维度与权重：热度与时效 25、可制作性 25、新意 20、制作成本 15、合规风险 15。**这是本项目自定的经验权重，不是测量结果。**
- 合成：每维 `(分 - 最低) / (最高 - 最低)`，按权重加权平均 × 100，四舍五入；分档取够得着的最高一档（≥70 建议做 / ≥50 换角度 / 其余不建议）；否决规则只把结论往差的方向拉（合规最低分 → 不建议；可制作性最低分 → 至多换角度）。有维度没打分就不合成。
- 总分与结论由程序现算，不写进项目文件。模型给的热度、新意、话题阶段是判断不是事实，界面上标「模型判断」；人改过的标「手改」。

## 4. 选题卡 `content/topics/<ID>.json`

编号 `TP-YYYYMMDD-n`。字段：`id / module / title / language / idea / note / archived / trends[]（建卡时从缓存拷的快照）/ angles[] / generations[]`。

角度：`id（A1…）/ title / hook / points[] / format（drama | clip | either）/ stage / scores{维度: 整数} / reasons{} / scored_by{维度: model | hand} / why / risk / source（model | hand）/ created_at`。

- 「出选题卡」发**恰好 1 次**文本模型请求（任务 `topics-draft`），确认框写明次数，本机模型写不花钱。
- 模型输出过结构校验：角度必须有非空标题、至少一条要点、每个维度一个刻度内的整数分；不合格的角度丢弃并计数，全不合格则任务失败，都不重试。模型自己算的总分和结论不读。
- 只追加不覆盖：新角度追加在后，追加前重读盘上最新一份；出卡期间保存与删除返回 409。

## 5. 接口（前缀 `/api/topics`）

`GET|POST /sources`、`POST /sources/samples/{id}`、`PUT|DELETE /sources/{id}`、`GET /trends`、`POST /trends/refresh`、`GET ''`、`GET /next-id`、`GET /options`、`POST ''`（`picks: [{source, id}]` 从缓存拷快照，不调用模型）、`POST /examples/create`、`GET|PUT|DELETE /{id}`、`POST /{id}/generate {count?, note?}`、`GET /{id}/handoff?angle=`。

## 6. 界面与交接

- 路由：`/topics`、`/topics/new`、`/topics/sources`、`/topics/t/:id/{card,advanced}`。
- 交接只预填：`/drama/new?topic=&angle=` 预填项目名与大致方向；`/clip/new?topic=&angle=` 预填片名，切入点和要点摆在旁边参考。新建页只往空着的输入框里放，不发起起草。

## 7. 不做

发布、账号画像、需要登录的数据、执行用户上传的采集脚本、自动刷新。

## 8. 未验证

真实文本模型出的角度与分数是否靠谱；走系统代理时的抓取；示例来源只在 2026-12-02 各抓通过一次，之后的可用性没有保障。
