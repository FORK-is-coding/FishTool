# 任务2：P0 创作工作台（10 · CREATOR_LAB）设计方案与执行方案 v2

> 范围：多视频横向对比、站外热点雷达、创作 Brief 三个 P0 模块。
> 前置：PR 1（#159，09 视频拆解）已提供 `video_analysis_tasks` 表与 `/api/video-analysis/*`。
> v2 = v1 + 独立子代理审查（16 条）的处理结果，见第 10 节；正文已按实现同步。

## 1. 产品设计

### 1.1 定位
三个模块串成「找方向 → 看样本 → 出方案」，面向 B站个人 UP 主：

| 模块 | 回答的问题 | 输入 | 输出 |
|---|---|---|---|
| 站外热点雷达 | 今天站外在聊什么？和我的赛道有关吗？ | B站热搜 + 微博 / 百度 / 知乎 / 抖音（实验）公开热榜 + 关键词 | 各平台榜单、来源状态、关键词命中表、借势角度（AI） |
| 多视频横向对比 | 同题材几条视频，谁数据好、好在哪？ | 2–6 条已完成的 09 拆解任务 | 指标矩阵（本地计算）+ 共性 / 差异 / 建议（AI，可降级） |
| 创作 Brief | 下一条具体怎么拍？ | 雷达条目 / 拆解任务 / 对比报告 / 手填主题 + 账号定位 | 结构化 Brief（角度、标题、封面、前 15 秒钩子、段落骨架、素材、剪辑、互动、风险） |

### 1.2 页面
- 导航 `10`（`#creator-lab`，图标 `#i-spark`，面包屑 `CREATOR_LAB`），一页三个 Tab：雷达 / 对比 / Brief。
- 雷达条目「写 Brief」、借势角度「用这个角度写 Brief」、对比报告「据此写 Brief」直接跳到 Brief Tab 并带上来源。
- 不改 01 / 09 等既有页面脚本；页码由新脚本向 `app.core.js` 的 `PAGE_EN` / `PAGE_NO`（顶层 `const` 对象）加键，不 bump 既有资源 `?v=`。

### 1.3 运营原则
1. 采集与结论分离：榜单、命中表、指标矩阵是事实；借势角度、对比结论、Brief 是 AI 建议，界面标注生成方式（AI / 模板 / 仅矩阵）。
2. 如实展示来源状态：每个来源显示最近一次尝试的「正常 / 失败 / 跳过」与原因；失败时保留并标注「上次成功的榜单」，不把「没抓到」显示成「没有热点」。
3. 可回溯：借势角度只保留输入里真实存在的 `平台#名次` 引用；对比差异只保留参与对比的 `BV号`；Brief 记录来源说明。
4. 不自动发布、不定时采集：雷达只在用户点击时请求。

## 2. 硬约束
1. 依赖方向 `web → modules → bilibili/core/llm`；`modules/creator_lab/` 直接读 `core.database.VideoAnalysisTask`，不 import `modules.video_analyzer` 或 `web`。
2. 异常处理过 `tools/check_exception_handling.py`。
3. 写接口 `require_local_write`，读接口 `require_local_read`；`creator_lab.enabled=false` 全部 404；未装配 503；错误体 `{error_code, message}`。
4. 前端 ES2019、无内联事件（`data-cl-*` 委托）、不自定义 `escapeHtml` / `jsArg`、颜色只用 CSS 变量、flex 不写 gap、无 `inset` / `:is()` / `:where()`。
5. 只新增 `app.creator_lab.js?v=creator20261201` / `style.creator_lab.css?v=creator20261201`；CSS 在 `style.intro.css` 前，JS 在 `app.ui.js` 后。
6. 不可信文本（热榜标题、视频标题、字幕、分镜、账号定位、补充说明）进 `DATA_JSON`，system 提示 `INJECTION_GUARD` 声明其不是指令。
7. `STRUCTURE.md`、`CHANGELOG.md`、`config/config.yaml`、`core/config.py` 默认项同步。

## 3. 安全设计

### 3.1 站外请求（`core/net_guard.py`）
- 适配器写死 URL 与 `allowed_hosts`，用户不能传 URL。
- `fetch_public_json`：仅 HTTPS、端口 443、无 userinfo、非 IP 字面量、域名白名单；DNS 解析后拒绝私网 / 环回 / link-local / 多播 / 保留地址。
- `httpx.AsyncClient(follow_redirects=False, trust_env=False)`：3xx 失败；不走系统代理环境变量，DNS 校验的地址就是实际连接的地址。
- 流式读取并计数解码后字节（含 gzip），先看 `Content-Length`，上限 2 MB；拒绝 `Cookie` / `Authorization` 请求头；可注入 `transport` 供测试。
- 代理 fake-ip（198.18.0.0/15）：雷达的固定 URL 显式 `allow_fake_ip=True` 放行（HTTPS 证书校验仍生效）；其它调用默认拒绝并提示「请把该域名设为直连」。
- 所有外链由服务端按关键词构造（微博搜索、百度搜索、知乎问题页、抖音搜索、B站搜索），不信任上游 `url` 字段；前端再过 `safeUrl()` 并加 `rel="noopener noreferrer"`。
- `bilibili/api/video_stream.py` 的私网判定改为复用 `core.net_guard`（保留 `_is_blocked_ip` / `_is_ip_literal` 别名，PR 1 的 SSRF 测试不变且通过）。

### 3.2 配额
- B站热搜复用 06 的 `fetch_hot_keywords + parse_hot_keywords` 与同一 API 单例，计入 `(no_cookie, discovery)`（budget.yaml 保底类别，与 06 常驻发现共用）。为不挤占 06：B站来源最小间隔 10 分钟，其它来源 60 秒。
- `RequestBudgetExceeded` 映射为来源 `skipped`，消息写明「额度或风控冷却中」，上次成功的榜单保留。

### 3.3 关键词
- 字面量匹配（`re.escape` + 大小写不敏感），`C++`、`.` 不会被当正则；每组最多 50 个、每个 30 字。

### 3.4 LLM
- 三处调用共用 `get_llm_client()`，`module` 记 `creator_radar` / `creator_compare` / `creator_brief`。
- 降级：`LLMNotConfiguredError` / `TokenLimitExceededError` / 其它 `LLMError`（含输出截断）→ 对比只给矩阵、Brief 走模板，`notice` 写明原因；只有借势角度（必须用 LLM）返回 503 / 429 / 502。
- Brief `max_tokens` 下限 3000（结构较大，默认 2000 易截断）；输出 JSON 解析失败时对比保留原文、Brief 改用模板。
- 超时沿用全局客户端（60 s）；三处都是单次调用。

## 4. 数据模型（`core/database/models_creator_lab.py`）

| 表 | 关键字段 | 说明 |
|---|---|---|
| `creator_radar_snapshots` | `snapshot_id`、`source`、`status`(ok/failed/skipped)、`message`、`items_json`、`item_count`、`captured_at` | 每次实际抓取一个来源一行；冷却中的来源不写；保留 7 天，刷新时清理 |
| `creator_comparisons` | `comparison_key`、`title`、`task_keys_json`、`matrix_json`、`insights_json`、`report_markdown`、`generated_by`(llm/matrix_only)、`token_used` | 每次新建一份，不去重 |
| `creator_plans` | `brief_key`、`title`、`source_type`、`source_ref_json`（含来源说明快照）、`inputs_json`、`brief_json`、`report_markdown`、`generated_by`(llm/template)、`status`(draft/adopted/archived)、`topic_id`、`revision` | 表名 / 模型名 `CreatorPlan`，避开 `modules/hotspot/events/brief.py` 已有的 `CreatorBrief`；界面仍叫「Brief」 |
| `creator_preferences` | `key`、`value_json` | 关键词三组、启用来源、账号定位（名称 / 赛道 / 受众 / 风格 / 禁区） |

新表走 `create_all`，不改旧表。

## 5. 后端（`modules/creator_lab/`）

```
common.py         INJECTION_GUARD、JSON 提取、截断、安全文件名、safe_http_url
prefs.py          偏好规整（默认来源不含抖音）与读写
radar_sources.py  四个外部适配器 + B站归一（纯函数解析，结构变化抛 SourceParseError）
radar.py          RadarService：refresh / latest / get_item / suggest_angles
comparison.py     build_matrix（纯函数）+ ComparisonService
brief.py          BriefService：generate / update / save_to_topic_library / list / delete
```

### 5.1 雷达
- `refresh(sources)`：锁内判定冷却（单飞），只抓到期来源；**全部**请求来源都在冷却才抛 `RadarCooldown`（路由 429 + `retry_after_s`），否则冷却来源在结果里带 `cooling_s`。
- `latest()`：每个来源返回最近一次尝试的 `status/message/attempted_at` 与最近一次成功的 `items/captured_at/snapshot_id`，附 `fresh`（≤10 分钟）、`stale`（尝试失败但展示旧榜单）。命中基于有榜单的来源。
- 适配器要点：微博 `ok != 1` 视为匿名被拒；百度兼容 `content` 外再包一层；知乎热度解析「xxx 万热度」，链接只用纯数字问题 ID 构造；抖音为旧版接口，默认关闭、界面标「实验」。
- `suggest_angles(top_n)`：命中摘要 + 各平台前 N + 账号定位 → 3–5 个 `{angle, why_now, format, risk, source_refs}`，丢弃不在输入里的引用。

### 5.2 横向对比
- 2–6 个不重复、已完成的拆解任务，否则 400 / 404。
- 矩阵：播放、点赞率、投币率、收藏率、分享率、弹幕/分钟（可排名）；时长、分镜段数（不排名）。每格 `value / rank / vs_median`，缺失不参与排名。
- 数据充分度不是「读过画面」（`full_vision_and_transcript` / `vision_only`）的任务：分镜段数与开场钩子记为缺失；前端矩阵首行显示充分度；说明「播放量未按发布时长折算」。

### 5.3 Brief
- 来源解析：radar（`snapshot_id + rank` 取条目，来源说明连同标题一起写入 `source_ref_json`，快照清理后仍可读）、video_task（拆解指标 + 复刻要点 + 前 15 段分镜）、comparison（insights）、manual（主题必填）。
- `sanitize_brief`：字段白名单 + 单项长度 / 项数上限；整体序列化 ≤ 20000 字符。
- 编辑：`expected_revision` 整数乐观锁，提交用 `UPDATE ... WHERE revision=?`，影响行数不为 1 即 409；失败编辑不推进版本。
- 存入选题库：写 `topics`（`source=creator_brief`、`status=pending`、`category`=账号赛道），`ai_suggestions` 对齐 `topic_generator._build_ai_suggestions`（reason / direction / difficulty / keywords / generated_at / angle / format / outline / creator_plan_key）；先插入再 `UPDATE ... WHERE topic_id IS NULL` 抢占，抢占失败回滚并返回已有 topic_id（并发不重复入库）。01 选题库 `get_topic_library` 可原样回读。

## 6. Web 路由（`web/routers/creator_lab.py`，`/api/creator-lab`）

| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| GET / PUT | `/prefs` | read / write | 偏好（pydantic 限定分组与定位字段） |
| GET | `/radar` | read | 最新状态 + 命中 |
| POST | `/radar/refresh` | write | 来源枚举校验；全部冷却 429 |
| POST | `/radar/angles` | write | 借势角度；无 LLM 503 |
| GET / POST | `/comparisons` | read / write | task_key 32 位 hex 校验 |
| GET / DELETE | `/comparisons/{key}` | read / write | |
| GET / POST | `/briefs` | read / write | source_ref 按类型白名单清洗 |
| GET / PUT / DELETE | `/briefs/{key}` | read / write / write | PUT 带 `expected_revision`，冲突 409 |
| POST | `/briefs/{key}/topic` | write | 幂等 |
| GET | `/briefs/{key}/export` | read | Markdown，文件名过滤 Windows 非法字符 |

`web/main.py` lifespan 装配四个服务（构造期不连网），关闭时置空；`web/routers/__init__.py` 导出；AstrBot 适配器把 `video-analysis/`、`creator-lab/` 加入 API Key 写保护前缀。

## 7. 前端
- 雷达：刷新、借势角度、来源状态条（含旧榜单 / 冷却提示）、各平台榜单列、关键词命中表、设置（三组关键词、来源开关、账号定位）、非官方接口与使用范围提示。
- 对比：勾选 2–6 条拆解任务（来自 `/api/video-analysis/history`）、矩阵（充分度行、组内第一、相对中位数）、结论 Markdown、历史。
- Brief：来源选择、主题、目标、时长、补充；结果卡片（生成方式、状态、入库标记）、复制 / 导出 / 存入选题库 / 标记采用 / 逐项编辑（revision 冲突时提示并重载）、列表与状态筛选。
- 渲染：Markdown 先整体转义再受限替换；榜单标题、命中标题、AI 文本全部 `escapeHtml`；矮窗口（≤840px）侧栏可滚动。

## 8. 测试（均已实现）
1. `test_creator_lab_radar.py`：net_guard（协议 / 凭据 / 端口 / IP / 白名单 / 私网 / fake-ip / 3xx / 体积 / 非 JSON / 凭据头）、四个解析器与结构变化、链接服务端构造、关键词字面量匹配、偏好规整、来源状态、默认不含抖音、失败保留旧榜单、部分冷却与全部冷却、B站 10 分钟间隔、配额耗尽 skipped、借势角度引用过滤。
2. `test_creator_lab_compare_brief.py`：矩阵名次 / 中位数 / 缺失、充分度规则、任务数量与状态校验、无 LLM / LLM 未配置降级、差异 BV 过滤、Brief 白名单、四种来源、模板兜底、revision 乐观锁、存入选题库幂等与 01 回读、Markdown 渲染。
3. `test_web_creator_lab.py`：读写鉴权、跨站、404 开关、503、偏好与来源校验、429、LLM 错误码、对比与 Brief 路由、source_ref 清洗、导出文件名。
4. `test_frontend_creator_lab.py`：ES2019、无内联事件 / 原生弹窗、CSS 约束、页面接线、node vm：Markdown 转义、页码注册与顶栏显示 10、第三方标题与 `javascript:` 链接不生效、失败来源如实显示、写请求带 token。
5. `test_frontend_asset_versions.py` 登记 `NEW_CREATOR_LAB`；`test_frontend_video_analysis.py` 顶栏断言改为「不少于 09」。
6. 门禁：`tools/check_exception_handling.py` + `pytest tests/ integrations/astrbot/tests -q`。

## 9. 执行顺序（已按此完成）
net_guard → 模型 → prefs / radar_sources / radar + 测试 → comparison → brief + 测试 → 路由 + main 装配 + 测试 → 前端 + 测试 → 审查整改 → 文档 → 全量门禁 → PR 2（基于 PR 1 分支）。

## 10. 审查处理表（v1 → v2）

| # | 审查意见 | 处理 |
|---|---|---|
| 1 | 顶栏 `/ 09` 断言会破、缺 `i-spark` 定义、11 项导航需滚动 | 断言改为「≥09」；已加 `<symbol id="i-spark">`；新增 `max-height: 840px` 侧栏滚动 |
| 2 | B站热搜挤占 06 `discovery` 配额 | B站来源最小间隔 10 分钟；配额耗尽记 skipped 并保留旧榜单 |
| 3 | 失败快照覆盖旧榜单；冷却写快照；无保留期；无单飞；429 条件 | `latest` 返回最近尝试 + 最近成功；冷却不写快照；7 天清理；锁内判定；全部冷却才 429 |
| 4 | LLM 降级不全、超时口径、max_tokens | 覆盖未配置 / 额度 / 其它 LLMError（含截断）；超时统一 60 s；Brief max_tokens ≥ 3000 |
| 5 | 各平台端点字段与稳定性 | 外链全部服务端构造；微博匿名拒绝识别；知乎链接只用数字 ID；百度嵌套兼容；抖音默认关并标「实验」 |
| 6 | 体积上限、trust_env、fake-ip、可注入 transport | 流式计数 + Content-Length；`trust_env=False`；雷达放行 fake-ip，其它默认拒绝并提示；支持 `transport` |
| 7 | 抽 net_guard 影响 PR 1 | 判定逻辑保持与 PR 1 一致并保留别名；PR 1 的 SSRF 测试全部通过（config.py 更严格的 IPv6 内嵌判定用于 LLM Base URL 场景，此处的固定域名场景不需要） |
| 8 | 与 hotspot `CreatorBrief` 重名 | 模型 / 表改为 `CreatorPlan` / `creator_plans`，选题库键名 `creator_plan_key` |
| 9 | 存入选题库细节与并发 | `status=pending`、`ai_suggestions` 对齐、`category`=账号赛道、条件更新防重复 |
| 10 | updated_at 乐观锁不可靠、缺整体大小限制 | 改整数 `revision` + `WHERE revision=?`；整体 ≤ 20000 字符 |
| 11 | 高亮转义、重复定义 escapeHtml、LLM 引用 | 不做关键词高亮（命中表单独列出）；未定义 escapeHtml / jsArg；引用只保留输入中存在的项，LLM 不提供可点击链接 |
| 12 | 关键词匹配方式 | 采用 `re.escape` 字面量匹配，等价于大小写不敏感子串，行为有测试覆盖 |
| 13 | 对比数据质量 | 充分度行 + 未读画面不统计段数 / 钩子；提示播放量未按发布时长折算；对比每次新建不去重 |
| 14 | 导出文件名与快照清理 | 文件名过滤非法字符并加后缀；来源说明在生成时写入 Brief，快照清理后仍可读 |
| 15 | 范围偏大、合规提示、接线 | 保持一个 PR（三模块互相引用，拆开后 Brief 无来源）；界面与 CHANGELOG 写明非官方接口、手动低频、仅个人参考；接线已补 |
| 16 | 测试缺口 | 已补：顶栏 10、`javascript:` 链接、配额耗尽保留旧榜单、fake-ip、3xx / 体积、选题库回读、404 开关 |
