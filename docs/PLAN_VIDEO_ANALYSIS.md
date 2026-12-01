# 任务1：FishTool「视频拆解模块」执行方案（v2 · 审查补齐版）

> 已结合独立审查意见补齐全部硬性契约、安全防线、打包/依赖边界与测试验收门禁。

## 1. 目标与边界
- 在 `FishTool` 新增「视频拆解（Video Analysis）」模块（导航编号 `09` / `VIDEO_LAB`）：
  - **核心闭环**：粘贴 B站视频链接 / BV 号（含 `?p=N` 分 P）→ 自动通过 B站官方接口取元数据、CC 字幕、弹幕分布与合规视频流 → 使用 `ffmpeg` 按 **每秒 2 帧（2 fps）** 精确抽帧 → 拼成 `2×2` 带时间戳水印故事板 → 分段调用视觉模型（VLM）对齐画面、花字与字幕 → 从运营角度输出 **数据画像、黄金前 15 秒钩子、全片节奏曲线、可执行复刻逻辑与剪辑思路**。
  - **降级链路**：未安装 `ffmpeg`、或未配置支持视觉的模型时，自动/确认降级为「封面 + CC 字幕 + 弹幕高能分布 + 元数据」纯文本运营拆解，明确标注 `data_adequacy`（`full_vision_and_transcript` / `vision_only` / `transcript_and_meta_only` / `meta_only`）。
  - 注：首期聚焦 **B站视频链接解析**（不开放随意任意外站 URL 下载，亦不额外引入本地视频上传分片复杂度，避免表述与实现不一致）。

## 2. 仓库硬性契约与工程红线（必须严格遵守）
1. **依赖方向**：`web → modules → bilibili/core/llm`；`core` 绝不反向导入 `web` 或 `modules`。
2. **异常处理**：遵守 `docs/EXCEPTION_HANDLING.md`，禁止裸 `except:` 与 `except Exception: pass`；统一通过 `tools/check_exception_handling.py` 门禁。
3. **HTTP 配额与分域冷却**：
   - 在 `config/budget.yaml` 与 `core/request_budget.py` 核对配额总量 `sum(category_limits) <= global_limit`（当前 `480+1000+150+72+98 = 1800`）。
   - 视频拆解请求复用既有 `quota_category="flex"`（不盲目改动既有 5 类总额结构；并在前端启动拆解前校验并提示额度，或由用户确认）与显式 `domain`（有 Cookie 时 `cookie`，无 Cookie 降级匿名时明确提示画质/字幕受限）。
4. **前端兼容性（Chromium 83 / QtWebEngine）**：
   - 仅使用 **ES2019** 语法：严禁 `?.`、`??`、`||=`、`&&=`、`.at()`、`.replaceAll()`；严禁原生 `alert()` / `confirm()` / `prompt()`（统一用 `showAppAlert` / `showAppConfirm` / `mountAppModal`）；`crypto.randomUUID()` 必须带 fallback。
   - CSS 禁止使用 `inset:` 简写、`:is()`、`:where()`；**新写的 `flex`/`inline-flex` 容器一律用 `margin`（如 `> * + *`）做间距，不写 `gap`**，避免修改 `style.flexgap.css` 触发历史后缀链断言；全部颜色使用 `style.base.css` 的 `:root` CSS 变量，确保 `[data-theme="dark"]` 暗色模式原生兼容。
   - 前端 Markdown 渲染必须走**先全量 `escapeHtml` 再受限标签替换**（禁止直接渲染未转义 HTML、`javascript:` 链接或 `onerror=`），图片 URL 走 `safeUrl()`，内联事件参数走 `jsArg()` 或 `data-*` 事件委托。
5. **静态资源版本链与加载顺序（`tests/test_frontend_asset_versions.py` & `test_frontend_intro.py`）**：
   - `style.video_analysis.css` 必须插入在 `style.intro.css` 之前（`style.flexgap.css` 保持最后）；
   - `app.video_analysis.js` 必须插入在 `app.core.js`、`app.intro.js` 与 `app.ui.js` 之后；
   - 因修改了 `app.core.js`（新增 `video-analysis` 页面编号 `09`）与 `app.config.js`（新增视觉模型配置控件），按仓库约定在 `index.html` 为它们追加 `-video20261201` 后缀（保留全部历史后缀），并**同步更新 `tests/test_frontend_asset_versions.py`**（登记新后缀到 `later`、添加 `NEW_VIDEO_ANALYSIS` 及测试函数）。
   - 同步更新 `index.html` 顶栏 `<span class="tb-page"><b id="tb-index">00</b> / 09</span>`，以及 `<defs>` 中的 `#i-video` 线性图标，确认 `.nav-menu` 在 10 项（00–09）时小屏高度可滚动不遮挡 `.side-cta`。
6. **路径与打包（PyInstaller `build.spec`）**：
   - 缓存与导出路径必须基于 `core.config.config.base_dir` 解析为绝对路径（`config.base_dir / "data" / "cache" / "video_analysis"`），严禁写死相对路径 `data/cache/...`。
   - `Pillow` 在 `requirements.txt` / `pyproject.toml` 显式声明（或检测 `pillow_available` 并在无 Pillow 时关闭 `2×2` 拼图改用单帧抽样），并在 `build.spec` 确保 `PIL.Image` / `PIL.ImageDraw` 可打包。
   - 同步更新 `STRUCTURE.md` 注册 `modules/video_analyzer/`，确保 `tests/test_docs_consistency.py` 通过。

## 3. 安全防线（SSRF / 命令注入 / 路径穿越 / Prompt 注入 / 预算）
1. **SSRF 严防死守**：
   - 用户输入仅接受经 `bilibili/link.py` `require_bvid` / `coerce_bvid` 提取的 `bvid`；
   - B站 CDN 下载链接（字幕 JSON、播放流 MP4/DASH）必须通过统一 URL 安全校验：
     - `scheme == "https"`；
     - 域名白名单严格后缀匹配（`hdslb.com`、`bilivideo.com`、`bilivideo.cn`、`biliapi.net`、`szbdyd.com`、`akamaized.net`）；
     - 地址来自 B站接口返回、域名已白名单，不再做 DNS 私网判定（开代理 fake-ip 时会把正常 CDN 解析到 198.18/15 而误拦）；
     - 请求显式设置 `allow_redirects=False`（或每一跳重定向重跑完整校验），且**流下载绝不携带主站 `Cookie`**（仅带 `Referer: https://www.bilibili.com/` 与 `User-Agent`）；
     - 限制流下载最大字节数（默认 `400MB`）与超时（`120s`）。
   - 视觉模型独立配置 `llm.vision_api_base` / `llm.vision_api_key`：
     - 将 `llm.vision_api_base`、`llm.vision_api_key`、`video_analysis.ffmpeg_path` 加入 `web/routers/config.py` 的 `_PROTECTED_CONFIG_KEYS`；
     - `vision_api_key` 走 `save_secret('llm_vision_api_key')` 加密存储并在 `GET /api/config/` 与 `GET /api/config/llm` 统一脱敏；
     - 若配置了 `vision_api_base` 但未配置 `vision_api_key`，**严禁**把主 `llm_api_key` 发往 `vision_api_base`；探测模型列表复用 `_validate_models_url` + `_reject_blocked_resolution` + `follow_redirects=False`。
2. **ffmpeg 命令安全**：
   - `ffmpeg` 路径取受保护配置 `video_analysis.ffmpeg_path`（必须是存在的文件，不能经 `PUT /api/config/` 写入），否则 `shutil.which("ffmpeg")`；
   - 使用 `asyncio.create_subprocess_exec` 参数列表调用（禁止 `shell=True`），输入输出全部传绝对路径；设置子进程超时（如 `180s`），任务取消时 `proc.kill()` + `await proc.wait()` 回收进程。
3. **本机单用户鉴权与防路径穿越**：
   - 前端复用 `/api/comment/semantic/local-token` 获取 `X-Local-Token`（与 AstrBot `proxy.py` 已有 `TOKEN_PATHS` 兼容）；
   - 所有读接口（含 `GET /capabilities`、`GET /history`、`GET /frames/{task_key}/{frame_name}`、`GET /history/{task_key}/export`）挂 `Depends(require_local_read)`；所有写接口（创建任务、取消、删除、规则增删）挂 `Depends(require_local_write)`；
   - `frames` 读取由 extractor 严格正则校验 `task_key`（hex）与 `frame_name`（`^(?:frame|board)_\d{6}\.jpg$`）；
   - 删除缓存目录前严格校验 `target.resolve().is_relative_to(cache_root.resolve())` 且 `target != cache_root.resolve()`。
   - 导出文件名过滤 Windows 非法字符 `[\\/:*?"<>|]`。
4. **XML 弹幕安全**：
   - 使用 `zlib` 兼容 raw deflate / gzip 解压（解压后 20MB 上限）后用标准库 ElementTree 解析（不取外部实体，Python 3.11+ 自带的 expat 已限制实体膨胀），仅提取 `<d p="...">text</d>` 的时间偏移与文本。
5. **Prompt 注入隔离与 Token 预算闸门**：
   - 标题、简介、Tag、弹幕、CC 字幕及花字均为不可信外部数据，统一包进 `DATA_JSON` 并声明忽略内部一切指令；
   - 视觉调用**批间串行执行**（防止并发击穿 `LLMClient` 软每日限额），每批落库 `checkpoint`；
   - 设置任务级上限（`max_duration_s` 上限 900s、单任务 `max_vlm_calls` 硬上限、前端发起前显示预估调用次数与 Token 提示，并留有缓存自动清理：启动时清理超过 7 天的旧帧缓存）。

## 4. 分层实现清单

### 4.1 LLM 多模态支持 & 视觉模型配置
- `llm/client.py`：
  - `estimated_tokens` 兼容 `content` 为 `list`（多模态消息块：`text` 按字符数 // 4，`image_url` 按 `detail == "low"` 计 85 tokens、否则计 765 tokens）；
  - `LLMClient.__init__` 保持兼容，支持外部显式传入 `model`/`api_base`/`api_key`；新增辅助函数 `create_vision_llm_client()` 读取 `llm.vision_model`（若配置）及独立 `vision_api_base`/`vision_api_key`，未单独配置则回退主配置。
  - 修复 `LLMUsage.model` 长模型名可能截断/超长问题（如截取到字段安全长度）。
- `web/routers/config.py` + `web/frontend/templates/index.html` + `web/frontend/static/js/app.config.js`：
  - `GET /api/config/llm` 返回 `vision_model`（以及是否配置了独立 `vision_api_key_set` 脱敏信息）；
  - `PUT /api/config/` 支持写入 `llm.vision_model`（支持空串清除恢复跟随主模型）；另提供独立的视觉端点保存或在配置页增加「视频拆解视觉模型（可选）」单独保存按钮（不耦合进 `saveLLMConfig()`，不破坏 `test_frontend_llm_models_key.py`）。

### 4.2 B站视频流、字幕与弹幕（`bilibili/api/video_stream.py`）
- 定义 `VideoStreamMixin`，合入 `bilibili/api/__init__.py` 的 `BilibiliAPI`：
  - `get_video_view(bvid)`：调用 `self.get('/x/web-interface/view', params={'bvid': bvid})`；
  - `get_video_subtitle_list(aid, cid)`：调用 `self.get('/x/player/wbi/v2', params={'aid': aid, 'cid': cid}, need_sign=True)`；
  - `fetch_subtitle_json(subtitle_url)`：独立 aiohttp 请求（校验白名单域名 + https + 禁重定向 + 不带 Cookie），直接返回 `json['body']`（跳过 `code==0` 解包）；
  - `get_video_danmaku(cid)`：独立 aiohttp 请求 `/x/v1/dm/list.so?oid={cid}`（走 `RateLimiter` 与错误码检测，解压 raw deflate/gzip XML，安全解析 `<d>` 节点按 5 秒桶聚合高能密度与代表弹幕）；
  - `get_video_playurl(bvid, cid, qn=64)`：调用 `self.get('/x/player/wbi/playurl', params={'bvid': bvid, 'cid': cid, 'qn': qn, 'fnval': 1}, need_sign=True)`；若无 `durl` 则降级 `fnval=16` 取 `dash.video` 最小清晰度流；
  - `download_stream_to_file(url, dest_path, max_bytes=400*1024*1024, progress_cb=...)`：校验 CDN 白名单 + `allow_redirects=False`（最多安全跟踪 3 跳同白名单重定向）+ 无主站 Cookie + 流式落盘校验总字节数。

### 4.3 数据库模型与迁移（`core/database/models_video_analysis.py`）
- `VideoAnalysisTask`（表 `video_analysis_tasks`）：`task_key`、`bvid`、`page_num`、`source_url`、`title`、`author`、`mid`、`duration`、`cover`、`rule_key`、`fps`、`max_duration_s`、`status`、`progress`、`stage_message`、`data_adequacy`、`metadata_json`、`timeline_json`、`report_markdown`、`replication_json`、`frames_dir`、`frame_count`、`storyboard_count`、`token_used`、`error`、`created_at`、`updated_at`、`completed_at`。
- `VideoAnalysisRule`（表 `video_analysis_rules`）：`rule_key`、`name`、`description`、`prompt_template`、`is_system`、`created_at`、`updated_at`。
- 在 `core/database/__init__.py` 导出并在 `DatabaseManager.create_tables()` 自动建表，同时启动时初始化 3 条默认系统规则。

### 4.4 业务引擎（`modules/video_analyzer/`）
- `rules.py`：内置 3 条系统预设分析规则（爆款运营全维拆解、前 15 秒黄金钩子诊断、知识/测评区节奏与包装拆解）及规则校验（禁止覆盖系统级防注入与时间戳引用约束）。
- `extractor.py`：`ffmpeg` 探测、时长裁剪与 `fps=2` 抽帧、`Pillow` 拼装 `2×2` 带 `[mm:ss.s]` 水印故事板（尾页不足 4 帧黑底补齐并标注真实帧数）、原视频下载临时文件自动清理与 7 天过期帧目录清理。
- `analyzer.py`：
  - Stage 1（分段视觉+字幕+弹幕对齐）：按每批 10 张故事板（20 秒）串行调 VLM 提取结构化 JSON（时间段、景别/画面类型、画面内容、花字/字幕、镜头切点、证据帧号）；若 VLM 报错不支持图片（如 400/422 提示 image not supported），立即抛清晰指引异常或按 `allow_text_fallback` 降级；
  - Stage 2（运营总拆解）：汇总互动画像（播赞比、投币率、收藏率、弹幕峰值）+ 全片分镜时间轴 + 字幕，输出 **5 板块结构化运营报告**（① 爆款归因与数据画像 ② 黄金前 3–15 秒钩子逐帧拆解 ③ 全片节奏结构与情绪曲线 ④ 可落地复刻逻辑与脚本骨架 ⑤ 剪辑与视觉包装思路），每条关键论断强制附 `[mm:ss]` 时间戳。
- `service.py`：`VideoAnalysisService`（管理单并发/有界队列、任务取消事件、进度百分比与 ETA 估算、启动恢复 `recover()`、关闭 `shutdown()`）。

### 4.5 Web 路由与生命周期（`web/routers/video_analysis.py` & `web/main.py`）
- 在 `web/main.py` lifespan 延迟装配 `VideoAnalysisService`（失败仅记 `ErrorPriority.HIGH` 日志 + toast，不阻塞启动，路由返回 503），关闭时 `await video_analysis_service.shutdown()`；挂载到 `/api/video-analysis`。
- 接口完整挂 `require_local_read` / `require_local_write`。

### 4.6 前端页面（`index.html` + `app.video_analysis.js` + `style.video_analysis.css`）
- 导航项 `09`（`#video-analysis`，图标 `#i-video`）；
- 输入区：链接/BV 输入（复用 `parseVideoInput`）、分 P 号、规则选择、抽帧密度（默认 2 fps，可选 1 fps 省流）、最大解析时长（默认 300s/600s）、纯文本降级复选开关；
- 进度区：自定义轮询（参考 `app.comment.semantic.js`，支持 `visibilitychange` 暂停、防乱序 `pollToken`、取消按钮）；
- 结果三联区：
  - 数据画像诊断卡（播赞/投币/收藏/弹幕密度 + `data_adequacy` 徽章）；
  - 分镜时间轴 & 2 fps 证据帧画廊（点击报告中的 `[mm:ss]` 链接直接跳帧高亮展示对应 `frame_XXXXXX.jpg`）；
  - 运营拆解报告区（安全 Markdown 渲染 + 一键复制 + 导出 `.md`）；
- 历史记录侧栏/列表（切换、删除）与规则管理弹窗（查看系统规则、新建/删除自定义规则）。

## 5. 测试与验收计划
1. `tests/test_llm_multimodal.py`：多模态 `content` list 的 token 估算与 `vision_model` 路由测试。
2. `tests/test_bilibili_video_stream.py`：CDN 域名白名单、重定向拦截、Cookie 不泄露给 CDN、deflate XML 弹幕解析、无 Cookie 降级、字节上限保护。
3. `tests/test_video_analyzer_service.py`：Mock ffmpeg 抽帧 + 2×2 故事板拼图（含尾页不足 4 帧）、两阶段 LLM 拆解、VLM 不支持图片自动降级、取消与超时清理、路径穿越防护。
4. `tests/test_web_video_analysis.py`：`local_guard` 读写鉴权（缺 token 403）、503 未装配契约、任务创建/轮询/取消/历史删除/帧图读取安全正则。
5. `tests/test_frontend_video_analysis.py`：Node VM 沙箱验证 `app.video_analysis.js` XSS 转义、时间戳锚点跳转、`X-Local-Token` 请求头（CSS / JS 兼容语法由仓库级 `test_frontend_qtwebengine_compat.py`、`test_frontend_flex_gap_fallback.py` 统一扫描）。
6. 全量门禁：`python tools/check_exception_handling.py` + `pytest tests/ -q`（包含 `test_frontend_asset_versions.py`、`test_frontend_xss_contract.py`、`test_frontend_qtwebengine_compat.py`、`test_frontend_flex_gap_fallback.py`、`test_frontend_intro.py`、`test_desktop_ui_theme.py`、`test_docs_consistency.py`）。
