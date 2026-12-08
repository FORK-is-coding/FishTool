// ===== app.video_analysis.js —— 07 视频拆解（VIDEO_LAB）页面 =====
// 依赖 app.core.js 的 apiRequest / escapeHtml / safeUrl / parseVideoInput / formatDate / API_BASE，
// 以及 app.ui.js 的 mountAppModal / showAppAlert / showAppConfirm / showToast，必须在二者之后加载。
// 约束：
// - 写请求带 X-Local-Token（复用 /comment/semantic/local-token），token 不进 URL / 日志。
// - 接口文本一律先 escapeHtml 再拼 HTML；报告 Markdown 先整体转义，再做受限标签替换。
// - 动态生成的标记不写内联事件，统一 data-va-* 属性 + 页面级事件委托。
// - Chromium 83 兼容：只用 ES2019 语法（不用 ?. / ?? / replaceAll），样式里 flex 容器不写 gap。
(function () {
    'use strict';

    const API_PREFIX = '/video-analysis';
    const POLL_INTERVAL_MS = 1500;
    const ACTIVE_STATUSES = ['queued', 'downloading', 'extracting', 'analyzing_segments', 'analyzing_summary'];
    const ADEQUACY_LABELS = {
        full_vision_and_transcript: '画面 + 字幕完整拆解',
        vision_only: '仅画面（无 CC 字幕）',
        transcript_and_meta_only: '仅字幕与数据（未读画面）',
        meta_only: '仅元数据（无字幕、未读画面）'
    };
    const STATUS_LABELS = {
        queued: '排队中', downloading: '获取数据', extracting: '抽帧中',
        analyzing_segments: '读取画面', analyzing_summary: '生成报告',
        completed: '已完成', failed: '失败', cancelled: '已取消', interrupted: '已中断'
    };

    const state = {
        localToken: null,
        capabilities: null,
        rules: [],
        currentTask: null,
        pollToken: 0,
        pollTimer: 0,
        initialized: false
    };

    function byId(id) { return document.getElementById(id); }
    function fieldValue(id) { const el = byId(id); return el ? String(el.value || '') : ''; }
    function isActive(status) { return ACTIVE_STATUSES.indexOf(status) !== -1; }
    function num(value, digits) {
        if (value === null || value === undefined || value === '') return '—';
        const n = Number(value);
        if (!Number.isFinite(n)) return '—';
        return digits === undefined ? n.toLocaleString('zh-CN') : n.toFixed(digits);
    }
    function pct(value) { return value === null || value === undefined ? '—' : `${num(value, 2)}%`; }
    function fmtTs(seconds) {
        const sec = Math.max(0, Number(seconds) || 0);
        const m = Math.floor(sec / 60);
        return `${String(m).padStart(2, '0')}:${String(Math.floor(sec - m * 60)).padStart(2, '0')}`;
    }
    // ---- 本机 token 与 API 封装 ----
    async function ensureLocalToken() {
        if (state.localToken) return state.localToken;
        try {
            const response = await apiRequest('/comment/semantic/local-token', {}, false);
            state.localToken = (response.data || {}).token || null;
        } catch (error) {
            state.localToken = null;
        }
        return state.localToken;
    }

    async function apiRead(path) {
        return apiRequest(API_PREFIX + path, {}, false);
    }

    async function apiWrite(method, path, body) {
        const token = await ensureLocalToken();
        const headers = token ? { 'X-Local-Token': token } : {};
        const options = { method: method, headers: headers };
        if (body !== undefined) options.body = JSON.stringify(body);
        try {
            return await apiRequest(API_PREFIX + path, options, false);
        } catch (error) {
            // token 失效（服务重启）时重取一次再试。
            if (error && error.status === 403) {
                state.localToken = null;
                const retryToken = await ensureLocalToken();
                options.headers = retryToken ? { 'X-Local-Token': retryToken } : {};
                return apiRequest(API_PREFIX + path, options, false);
            }
            throw error;
        }
    }

    // ---- 受限 Markdown 渲染：先整体转义，再做标题 / 列表 / 粗体 / 行内代码 / 时间戳锚点 ----
    const TS_PATTERN = /\[(\d{1,2}):(\d{2})(?:\.\d)?\]/g;

    function renderInline(escapedLine) {
        return escapedLine
            .replace(/`([^`]+)`/g, '<code>$1</code>')
            .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
            .replace(TS_PATTERN, function (match, mm, ss) {
                const seconds = Number(mm) * 60 + Number(ss);
                return `<button type="button" class="va-ts" data-va-seek="${seconds}">${match}</button>`;
            });
    }

    function renderMarkdown(text) {
        const lines = escapeHtml(text || '').split(/\r?\n/);
        const out = [];
        let listOpen = false;
        const closeList = function () { if (listOpen) { out.push('</ul>'); listOpen = false; } };
        lines.forEach(function (raw) {
            const line = raw.trim();
            if (!line) { closeList(); return; }
            let match = /^(#{1,4})\s+(.*)$/.exec(line);
            if (match) {
                closeList();
                const level = Math.min(4, match[1].length + 1);
                out.push(`<h${level}>${renderInline(match[2])}</h${level}>`);
                return;
            }
            match = /^(?:[-*]|\d+[.)])\s+(.*)$/.exec(line);
            if (match) {
                if (!listOpen) { out.push('<ul>'); listOpen = true; }
                out.push(`<li>${renderInline(match[1])}</li>`);
                return;
            }
            closeList();
            out.push(`<p>${renderInline(line)}</p>`);
        });
        closeList();
        return out.join('');
    }

    // ---- 能力 / 规则 ----
    async function loadCapabilities() {
        const box = byId('va-capabilities');
        try {
            const response = await apiRead('/capabilities');
            state.capabilities = response.data || {};
        } catch (error) {
            state.capabilities = null;
            if (box) box.innerHTML = `<span class="va-chip va-chip--bad">能力检测失败：${escapeHtml(error.message)}</span>`;
            return;
        }
        const caps = state.capabilities;
        const chip = function (ok, okText, badText) {
            return `<span class="va-chip ${ok ? 'va-chip--ok' : 'va-chip--warn'}">${escapeHtml(ok ? okText : badText)}</span>`;
        };
        if (box) {
            box.innerHTML = [
                chip(caps.ffmpeg_available, 'ffmpeg 已就绪', '未检测到 ffmpeg：只能做字幕 / 数据拆解'),
                chip(caps.pillow_available, 'Pillow 已就绪', '缺少 Pillow：逐帧送图，不拼故事板'),
                chip(caps.llm_configured, `视觉模型：${caps.vision_model || '未设置'}`, '尚未配置大模型 API Key')
            ].join('');
        }
        const modelInput = byId('va-vision-model');
        if (modelInput && !modelInput.value && caps.vision_model_explicit) modelInput.value = caps.vision_model || '';
    }

    async function loadRules() {
        const select = byId('va-rule');
        try {
            const response = await apiRead('/rules');
            state.rules = Array.isArray(response.data) ? response.data : [];
        } catch (error) {
            state.rules = [];
        }
        if (!select) return;
        const current = select.value;
        select.innerHTML = state.rules.map(function (rule) {
            const suffix = rule.is_system ? '' : '（自定义）';
            return `<option value="${escapeHtml(rule.rule_key)}">${escapeHtml(rule.name)}${suffix}</option>`;
        }).join('') || '<option value="bili_viral_replication">B站爆款运营全维拆解（推荐）</option>';
        if (current && state.rules.some(function (r) { return r.rule_key === current; })) select.value = current;
        renderRuleHint();
    }

    function renderRuleHint() {
        const hint = byId('va-rule-hint');
        const select = byId('va-rule');
        if (!hint || !select) return;
        const rule = state.rules.filter(function (r) { return r.rule_key === select.value; })[0];
        hint.textContent = rule ? (rule.description || '') : '';
    }
    // ---- 发起 / 轮询 / 取消 ----
    async function startAnalysis() {
        const parsed = parseVideoInput(fieldValue('va-input'));
        if (!parsed.bvid) {
            showAppAlert(parsed.error || '请填写 BV 号或视频链接');
            return;
        }
        const pageNum = parseInt(fieldValue('va-page') || '1', 10);
        const maxDuration = parseInt(fieldValue('va-duration') || '300', 10);
        const fps = parseFloat(fieldValue('va-fps') || '2');
        const fallbackBox = byId('va-fallback');
        const caps = state.capabilities || {};
        if (!caps.llm_configured) {
            showAppAlert('尚未配置大模型 API Key，请先到「03 配置」页保存，或在本页下方填写独立的视觉模型端点。');
            return;
        }
        // 预估视觉调用次数：每批 8 张故事板（每张 4 帧），上限 25 次。
        const frames = Math.ceil(Math.max(30, maxDuration) * fps);
        const boards = Math.ceil(frames / 4);
        const calls = caps.ffmpeg_available ? Math.min(25, Math.ceil(boards / 8)) : 0;
        const tip = caps.ffmpeg_available
            ? `本次最多分析前 ${maxDuration} 秒，按 ${fps} fps 抽帧，预计调用视觉模型 ${calls} 次 + 汇总 1 次。是否开始？`
            : '未检测到 ffmpeg，本次只基于字幕、弹幕与互动数据拆解（调用模型 1 次）。是否开始？';
        const ok = await showAppConfirm(tip, { title: '开始视频拆解', confirmText: '开始拆解' });
        if (!ok) return;
        const button = byId('va-start');
        if (button) button.disabled = true;
        try {
            const response = await apiWrite('POST', '/tasks', {
                url_or_bvid: parsed.bvid,
                page_num: Number.isInteger(pageNum) && pageNum > 0 ? pageNum : 1,
                rule_key: fieldValue('va-rule') || 'bili_viral_replication',
                fps: fps,
                max_duration_s: maxDuration,
                allow_text_fallback: fallbackBox ? Boolean(fallbackBox.checked) : true
            });
            showTask(response.data || {});
            loadHistory();
        } catch (error) {
            showAppAlert(`发起失败：${error.message}`);
        } finally {
            if (button) button.disabled = false;
        }
    }

    function stopPolling() {
        state.pollToken += 1;
        if (state.pollTimer) { window.clearTimeout(state.pollTimer); state.pollTimer = 0; }
    }

    function schedulePoll(taskKey, token) {
        state.pollTimer = window.setTimeout(function () { pollOnce(taskKey, token); }, POLL_INTERVAL_MS);
    }

    async function pollOnce(taskKey, token) {
        if (token !== state.pollToken) return;
        if (document.hidden) { schedulePoll(taskKey, token); return; }
        let task = null;
        try {
            const response = await apiRead(`/tasks/${encodeURIComponent(taskKey)}`);
            task = response.data || null;
        } catch (error) {
            // 网络抖动不终止轮询；404 说明记录已被删除。
            if (error && error.status === 404) { stopPolling(); return; }
        }
        // 防乱序：期间切换了任务或重新发起轮询，丢弃旧结果。
        if (token !== state.pollToken) return;
        if (task) renderTask(task);
        if (!task || isActive(task.status)) schedulePoll(taskKey, token);
        else loadHistory();
    }

    function showTask(task) {
        stopPolling();
        renderTask(task);
        if (task && task.task_key && isActive(task.status)) {
            const token = state.pollToken;
            schedulePoll(task.task_key, token);
        }
    }

    async function cancelCurrent() {
        const task = state.currentTask;
        if (!task || !isActive(task.status)) return;
        const ok = await showAppConfirm('取消后已下载的视频会被删除，本次拆解不会产出报告。确定取消？',
            { title: '取消拆解', confirmText: '取消任务', cancelText: '继续执行', danger: true });
        if (!ok) return;
        try {
            const response = await apiWrite('POST', `/tasks/${encodeURIComponent(task.task_key)}/cancel`);
            showTask(response.data || task);
            loadHistory();
        } catch (error) {
            showAppAlert(`取消失败：${error.message}`);
        }
    }

    async function openTask(taskKey) {
        try {
            const response = await apiRead(`/tasks/${encodeURIComponent(taskKey)}`);
            showTask(response.data || {});
        } catch (error) {
            showAppAlert(`读取失败：${error.message}`);
        }
    }
    // ---- 渲染：进度 / 数据画像 / 分镜 / 帧 / 报告 / 复刻要点 ----
    function frameUrl(taskKey, name) {
        return `${API_BASE}${API_PREFIX}/frames/${encodeURIComponent(taskKey)}/${encodeURIComponent(name)}`;
    }

    function renderProgress(task) {
        const box = byId('va-progress');
        if (!box) return;
        const active = isActive(task.status);
        const progress = Math.max(0, Math.min(100, Number(task.progress) || 0));
        const label = STATUS_LABELS[task.status] || task.status || '';
        const errorLine = task.status === 'failed' && task.error
            ? `<p class="va-error">失败原因：${escapeHtml(task.error)}</p>` : '';
        box.innerHTML = `
            <div class="va-progress-head">
                <span class="va-status va-status--${escapeHtml(task.status || 'unknown')}">${escapeHtml(label)}</span>
                <span class="va-progress-msg">${escapeHtml(task.stage_message || '')}</span>
                ${active ? '<button type="button" class="btn btn-secondary btn-sm" data-va-action="cancel">取消</button>' : ''}
            </div>
            <div class="loading-track" aria-label="拆解进度 ${progress}%"><span style="width:${progress}%"></span></div>
            ${errorLine}`;
        box.hidden = false;
    }

    function renderMetrics(task) {
        const box = byId('va-metrics');
        if (!box) return;
        const m = task.metadata || {};
        if (!m || m.view === undefined) { box.innerHTML = ''; return; }
        const adequacy = task.data_adequacy
            ? `<span class="va-chip ${task.data_adequacy === 'full_vision_and_transcript' ? 'va-chip--ok' : 'va-chip--warn'}">${escapeHtml(ADEQUACY_LABELS[task.data_adequacy] || task.data_adequacy)}</span>`
            : '';
        const cell = function (label, value) {
            return `<div class="va-metric"><span>${escapeHtml(label)}</span><b>${escapeHtml(value)}</b></div>`;
        };
        const tags = (Array.isArray(m.viral_archetypes) ? m.viral_archetypes : [])
            .map(function (t) { return `<span class="va-chip">${escapeHtml(t)}</span>`; }).join('');
        const peaks = (Array.isArray(m.danmaku_peaks) ? m.danmaku_peaks : []).map(function (p) {
            return `<li><button type="button" class="va-ts" data-va-seek="${Number(p.start_s) || 0}">[${escapeHtml(fmtTs(p.start_s))}]</button>`
                + ` ${escapeHtml(String(p.count || 0))} 条 · ${escapeHtml((p.samples || []).join(' / '))}</li>`;
        }).join('');
        const cover = safeUrl(task.cover);
        box.innerHTML = `
            <div class="va-video-head">
                ${cover ? `<img class="va-cover" src="${cover}" alt="" referrerpolicy="no-referrer" loading="lazy">` : ''}
                <div class="va-video-meta">
                    <h3>${escapeHtml(task.title || task.bvid || '')}</h3>
                    <p>${escapeHtml(task.bvid || '')} · P${escapeHtml(String(task.page_num || 1))} · UP主 ${escapeHtml(task.author || '未知')} · 时长 ${escapeHtml(fmtTs(task.duration))}</p>
                    <div class="va-chip-row">${adequacy}${tags}</div>
                </div>
            </div>
            <div class="va-metric-grid">
                ${cell('播放', num(m.view))}${cell('点赞率', pct(m.like_rate_pct))}${cell('投币率', pct(m.coin_rate_pct))}
                ${cell('收藏率', pct(m.favorite_rate_pct))}${cell('分享率', pct(m.share_rate_pct))}${cell('弹幕/分钟', num(m.danmaku_per_min))}
            </div>
            ${peaks ? `<div class="va-peaks"><h4>弹幕高能区 Top5</h4><ul>${peaks}</ul></div>` : ''}`;
    }

    function renderTimeline(task) {
        const box = byId('va-timeline');
        if (!box) return;
        const rows = Array.isArray(task.timeline) ? task.timeline : [];
        if (!rows.length) { box.innerHTML = ''; return; }
        box.innerHTML = `<h4>分镜时间轴</h4><div class="va-timeline-list">${rows.map(function (seg) {
            return `<article class="va-seg">
                <button type="button" class="va-ts" data-va-seek="${Number(seg.start_s) || 0}">${escapeHtml(seg.time_label || fmtTs(seg.start_s))}</button>
                <span class="va-seg-type">${escapeHtml(seg.shot_type || '')}</span>
                <span class="va-seg-role">${escapeHtml(seg.hook_role || '')}</span>
                <p>${escapeHtml(seg.visual_summary || '')}</p>
                ${seg.on_screen_text ? `<p class="va-seg-text">花字：${escapeHtml(seg.on_screen_text)}</p>` : ''}
                ${seg.pacing_note ? `<p class="va-seg-note">${escapeHtml(seg.pacing_note)}</p>` : ''}
            </article>`;
        }).join('')}</div>`;
    }

    function renderFrames(task) {
        const box = byId('va-frames');
        if (!box) return;
        const frames = Array.isArray(task.frames) ? task.frames : [];
        if (!frames.length) {
            box.innerHTML = task.status === 'completed' ? '<p class="va-muted">本次没有抽帧（未安装 ffmpeg 或已降级为纯文本拆解）。</p>' : '';
            return;
        }
        // 缩略图最多 48 张，均匀抽样；点任一时间戳会在大图里显示最近的原始帧。
        const step = Math.max(1, Math.ceil(frames.length / 48));
        const fps = Number(task.fps) || 2;
        const thumbs = [];
        for (let i = 0; i < frames.length; i += step) {
            thumbs.push(`<button type="button" class="va-thumb" data-va-frame="${i}">
                <img src="${frameUrl(task.task_key, frames[i])}" alt="" loading="lazy"><span>${escapeHtml(fmtTs(i / fps))}</span></button>`);
        }
        box.innerHTML = `
            <h4>证据帧（${escapeHtml(String(frames.length))} 帧 · ${escapeHtml(String(fps))} fps）</h4>
            <figure class="va-viewer"><img id="va-viewer-img" alt="证据帧" src="${frameUrl(task.task_key, frames[0])}">
                <figcaption id="va-viewer-cap">${escapeHtml(fmtTs(0))}</figcaption></figure>
            <div class="va-thumb-strip">${thumbs.join('')}</div>`;
    }

    function showFrameIndex(index) {
        const task = state.currentTask;
        if (!task || !Array.isArray(task.frames) || !task.frames.length) return;
        const i = Math.max(0, Math.min(task.frames.length - 1, index));
        const img = byId('va-viewer-img');
        const cap = byId('va-viewer-cap');
        if (img) img.src = frameUrl(task.task_key, task.frames[i]);
        if (cap) cap.textContent = fmtTs(i / (Number(task.fps) || 2));
        const viewer = img ? img.parentNode : null;
        if (viewer && typeof viewer.scrollIntoView === 'function') viewer.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }

    function seekTo(seconds) {
        const task = state.currentTask;
        if (!task) return;
        if (!Array.isArray(task.frames) || !task.frames.length) {
            showToast(`该任务没有抽帧，无法跳到 ${fmtTs(seconds)}`, { level: 'info' });
            return;
        }
        showFrameIndex(Math.round(Number(seconds) * (Number(task.fps) || 2)));
    }

    function renderReport(task) {
        const box = byId('va-report');
        if (!box) return;
        if (task.status !== 'completed') { box.innerHTML = ''; return; }
        const rep = task.replication || {};
        const list = function (items) {
            return Array.isArray(items) && items.length
                ? `<ul>${items.map(function (x) { return `<li>${renderInline(escapeHtml(x))}</li>`; }).join('')}</ul>` : '';
        };
        const repBlock = (rep.core_formula || rep.hook_template || rep.script_skeleton || rep.editing_playbook) ? `
            <section class="va-replication">
                <h4>复刻要点</h4>
                ${rep.core_formula ? `<p><strong>母题公式</strong>：${renderInline(escapeHtml(rep.core_formula))}</p>` : ''}
                ${rep.hook_template ? `<p><strong>前 5 秒钩子模板</strong>：${renderInline(escapeHtml(rep.hook_template))}</p>` : ''}
                ${rep.script_skeleton ? `<p><strong>脚本骨架</strong></p>${list(rep.script_skeleton)}` : ''}
                ${rep.editing_playbook ? `<p><strong>剪辑与包装</strong></p>${list(rep.editing_playbook)}` : ''}
                ${rep.title_cover_synergy ? `<p><strong>标题封面协同</strong>：${renderInline(escapeHtml(rep.title_cover_synergy))}</p>` : ''}
            </section>` : '';
        box.innerHTML = `
            <div class="va-report-actions">
                <button type="button" class="btn btn-secondary btn-sm" data-va-action="copy">复制报告</button>
                <a class="btn btn-secondary btn-sm" href="${API_BASE}${API_PREFIX}/history/${encodeURIComponent(task.task_key)}/export">导出 .md</a>
                <button type="button" class="btn btn-secondary btn-sm" data-va-action="to-brief">拿去出方案</button>
                <button type="button" class="btn btn-secondary btn-sm" data-va-action="to-compare">加入对比</button>
                <span class="va-muted">约 ${escapeHtml(num(task.token_used))} tokens</span>
            </div>
            ${repBlock}
            <article class="va-markdown">${renderMarkdown(task.report_markdown)}</article>`;
    }

    function renderTask(task) {
        state.currentTask = task;
        const result = byId('va-result');
        if (result) result.hidden = false;
        renderProgress(task);
        renderMetrics(task);
        renderTimeline(task);
        renderFrames(task);
        renderReport(task);
    }
    // ---- 历史记录 ----
    async function loadHistory() {
        const box = byId('va-history');
        if (!box) return;
        const keyword = fieldValue('va-history-keyword').trim();
        let data = null;
        try {
            const response = await apiRead(`/history?limit=30&keyword=${encodeURIComponent(keyword)}`);
            data = response.data || {};
        } catch (error) {
            box.innerHTML = `<p class="va-muted">历史记录读取失败：${escapeHtml(error.message)}</p>`;
            return;
        }
        const items = Array.isArray(data.items) ? data.items : [];
        if (!items.length) {
            box.innerHTML = '<p class="va-muted">还没有拆解记录。</p>';
            return;
        }
        const currentKey = state.currentTask ? state.currentTask.task_key : '';
        box.innerHTML = items.map(function (item) {
            const label = STATUS_LABELS[item.status] || item.status || '';
            return `<div class="va-history-item${item.task_key === currentKey ? ' is-current' : ''}">
                <button type="button" class="va-history-open" data-va-open="${escapeHtml(item.task_key)}">
                    <strong>${escapeHtml(item.title || item.bvid)}</strong>
                    <span>${escapeHtml(item.bvid)} · ${escapeHtml(label)} · ${escapeHtml(formatDate(item.created_at))}</span>
                </button>
                <button type="button" class="va-history-del" data-va-delete="${escapeHtml(item.task_key)}" aria-label="删除记录">删除</button>
            </div>`;
        }).join('');
    }

    async function deleteHistory(taskKey) {
        const ok = await showAppConfirm('删除后报告与本地证据帧都会清除，无法恢复。', { title: '删除拆解记录', confirmText: '删除', danger: true });
        if (!ok) return;
        try {
            await apiWrite('DELETE', `/history/${encodeURIComponent(taskKey)}`);
            if (state.currentTask && state.currentTask.task_key === taskKey) {
                stopPolling();
                state.currentTask = null;
                const result = byId('va-result');
                if (result) result.hidden = true;
            }
            loadHistory();
        } catch (error) {
            showAppAlert(`删除失败：${error.message}`);
        }
    }

    // ---- 规则管理弹窗 ----
    function openRuleModal() {
        const backdrop = document.createElement('div');
        backdrop.className = 'app-modal-backdrop';
        backdrop.setAttribute('role', 'dialog');
        backdrop.setAttribute('aria-modal', 'true');
        backdrop.setAttribute('aria-label', '拆解规则管理');
        const rows = state.rules.map(function (rule) {
            return `<li class="va-rule-row">
                <div><strong>${escapeHtml(rule.name)}</strong>${rule.is_system ? '<span class="va-chip">系统预设</span>' : ''}
                    <p>${escapeHtml(rule.description || '')}</p></div>
                ${rule.is_system ? '' : `<button type="button" class="btn btn-secondary btn-sm" data-va-rule-delete="${escapeHtml(rule.rule_key)}">删除</button>`}
            </li>`;
        }).join('');
        backdrop.innerHTML = `
            <div class="app-modal va-rule-modal">
                <h3>拆解规则</h3>
                <ul class="va-rule-list">${rows}</ul>
                <h4>新建自定义规则</h4>
                <div class="form-group"><label for="va-rule-name">名称</label>
                    <input id="va-rule-name" class="form-control" maxlength="120" placeholder="例如：游戏区剧情向节奏拆解"></div>
                <div class="form-group"><label for="va-rule-desc">说明</label>
                    <input id="va-rule-desc" class="form-control" maxlength="500"></div>
                <div class="form-group"><label for="va-rule-template">分析维度与输出结构</label>
                    <textarea id="va-rule-template" class="form-control" rows="6" maxlength="4000"
                        placeholder="写清楚要拆哪些维度、每部分输出什么。防注入与时间戳引用要求由系统固定追加，无需填写。"></textarea></div>
                <div class="app-modal-actions">
                    <button type="button" class="btn btn-secondary" data-va-modal="close">关闭</button>
                    <button type="button" class="btn btn-primary" data-va-modal="save">保存规则</button>
                </div>
            </div>`;
        const close = mountAppModal(backdrop);
        backdrop.addEventListener('click', async function (event) {
            const target = event.target;
            if (target === backdrop) { close(); return; }
            const action = target.getAttribute && target.getAttribute('data-va-modal');
            const delKey = target.getAttribute && target.getAttribute('data-va-rule-delete');
            if (action === 'close') { close(); return; }
            if (delKey) {
                try {
                    await apiWrite('DELETE', `/rules/${encodeURIComponent(delKey)}`);
                    close();
                    await loadRules();
                    openRuleModal();
                } catch (error) {
                    showToast(`删除失败：${error.message}`, { level: 'error' });
                }
                return;
            }
            if (action === 'save') {
                const name = fieldValue('va-rule-name').trim();
                const template = fieldValue('va-rule-template').trim();
                if (!name || template.length < 10) {
                    showToast('请填写规则名称，分析要求至少 10 个字', { level: 'warning' });
                    return;
                }
                try {
                    const response = await apiWrite('POST', '/rules', {
                        name: name, description: fieldValue('va-rule-desc').trim(), prompt_template: template
                    });
                    close();
                    await loadRules();
                    const select = byId('va-rule');
                    if (select && response.data) { select.value = response.data.rule_key; renderRuleHint(); }
                } catch (error) {
                    showToast(`保存失败：${error.message}`, { level: 'error' });
                }
            }
        });
    }

    // ---- 视觉模型设置（独立保存，不影响 03 配置页的主模型） ----
    async function saveVisionConfig() {
        const model = fieldValue('va-vision-model').trim();
        const baseUrl = fieldValue('va-vision-base').trim();
        const apiKey = fieldValue('va-vision-key').trim();
        const payload = { model: model };
        const separate = byId('va-vision-separate');
        if (separate && separate.checked) {
            if (!baseUrl) { showAppAlert('勾选独立端点时请填写 Base URL'); return; }
            payload.base_url = baseUrl;
            if (apiKey) payload.api_key = apiKey;
        } else {
            // 未勾选：清除独立端点，回到复用主端点与主密钥。
            payload.base_url = '';
        }
        try {
            await apiRequest('/config/llm/vision', { method: 'POST', body: JSON.stringify(payload) }, false);
            const keyInput = byId('va-vision-key');
            if (keyInput) keyInput.value = '';
            showToast('视觉模型设置已保存', { level: 'info' });
            loadCapabilities();
        } catch (error) {
            showAppAlert(`保存失败：${error.message}`);
        }
    }

    async function loadVisionConfig() {
        try {
            const data = await apiRequest('/config/llm', {}, false);
            const cfg = data.config || {};
            const modelInput = byId('va-vision-model');
            const baseInput = byId('va-vision-base');
            const separate = byId('va-vision-separate');
            const keyHint = byId('va-vision-key-hint');
            if (modelInput) modelInput.value = cfg.vision_model || '';
            if (baseInput) baseInput.value = cfg.vision_api_base || '';
            if (separate) separate.checked = Boolean(cfg.vision_api_base);
            if (keyHint) keyHint.textContent = cfg.vision_api_key_masked ? `已保存：${cfg.vision_api_key_masked}` : '';
            toggleVisionFields();
        } catch (error) {
            // 配置读取失败不影响拆解主流程。
            console.warn('读取视觉模型配置失败', error);
        }
    }

    function toggleVisionFields() {
        const separate = byId('va-vision-separate');
        const box = byId('va-vision-separate-fields');
        if (box) box.hidden = !(separate && separate.checked);
    }

    async function copyReport() {
        const task = state.currentTask;
        const text = task ? String(task.report_markdown || '') : '';
        if (!text) return;
        try {
            await navigator.clipboard.writeText(text);
            showToast('报告已复制', { level: 'info' });
        } catch (error) {
            const textarea = document.createElement('textarea');
            textarea.value = text;
            document.body.appendChild(textarea);
            textarea.select();
            document.execCommand('copy');
            textarea.remove();
            showToast('报告已复制', { level: 'info' });
        }
    }
    function sendToCreatorLab(target) {
        const task = state.currentTask;
        if (!task || !task.task_key) return;
        if (typeof navigateTo === 'function') navigateTo('creator-lab');
        const lab = window.CreatorLabPage;
        if (!lab) return;
        if (target === 'compare' && typeof lab.addCompareTask === 'function') {
            lab.addCompareTask(task.task_key);
        } else if (typeof lab.useVideoTaskForBrief === 'function') {
            lab.useVideoTaskForBrief(task.task_key, task.bvid || '', task.title || '');
        }
    }

    function prefillBvid(bvid) {
        init();
        const input = byId('va-input');
        if (input) {
            input.value = String(bvid || '').trim();
            if (typeof input.focus === 'function') input.focus();
        }
    }

    // ---- 事件委托与初始化 ----
    function onPageClick(event) {
        let node = event.target;
        const page = byId('video-analysis-page');
        while (node && node !== page) {
            if (node.getAttribute) {
                const seek = node.getAttribute('data-va-seek');
                if (seek !== null) { seekTo(Number(seek)); return; }
                const frame = node.getAttribute('data-va-frame');
                if (frame !== null) { showFrameIndex(Number(frame)); return; }
                const open = node.getAttribute('data-va-open');
                if (open) { openTask(open); return; }
                const del = node.getAttribute('data-va-delete');
                if (del) { deleteHistory(del); return; }
                const action = node.getAttribute('data-va-action');
                if (action === 'cancel') { cancelCurrent(); return; }
                if (action === 'copy') { copyReport(); return; }
                if (action === 'to-brief') { sendToCreatorLab('brief'); return; }
                if (action === 'to-compare') { sendToCreatorLab('compare'); return; }
                if (action === 'start') { startAnalysis(); return; }
                if (action === 'rules') { openRuleModal(); return; }
                if (action === 'history') { loadHistory(); return; }
                if (action === 'save-vision') { saveVisionConfig(); return; }
            }
            node = node.parentNode;
        }
    }

    function init() {
        const page = byId('video-analysis-page');
        if (!page) return;
        if (!state.initialized) {
            state.initialized = true;
            page.addEventListener('click', onPageClick);
            const rule = byId('va-rule');
            if (rule) rule.addEventListener('change', renderRuleHint);
            const separate = byId('va-vision-separate');
            if (separate) separate.addEventListener('change', toggleVisionFields);
            const keyword = byId('va-history-keyword');
            if (keyword) keyword.addEventListener('keydown', function (event) { if (event.key === 'Enter') loadHistory(); });
            const input = byId('va-input');
            if (input) input.addEventListener('keydown', function (event) { if (event.key === 'Enter') startAnalysis(); });
        }
        loadCapabilities();
        loadRules();
        loadHistory();
        loadVisionConfig();
    }

    // 进入 07 页时懒加载：监听导航点击，不改 app.core.js 的 refreshPageOnEnter。
    document.addEventListener('click', function (event) {
        let node = event.target;
        while (node && node !== document) {
            if (node.getAttribute && node.getAttribute('data-page') === 'video-analysis') {
                window.setTimeout(init, 0);
                return;
            }
            node = node.parentNode;
        }
    });

    // 供测试与其他模块使用的最小出口（不暴露内部状态）。
    window.VideoAnalysisPage = {
        init: init,
        prefillBvid: prefillBvid,
        renderMarkdown: renderMarkdown,
        showTask: showTask,
        stopPolling: stopPolling
    };
})();
