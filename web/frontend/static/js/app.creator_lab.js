// ===== app.creator_lab.js —— 08 创作工作台（CREATOR_LAB）：站外热点雷达 / 多视频横向对比 / 创作方案 =====
// 依赖 app.core.js 的 apiRequest / escapeHtml / safeUrl / formatDate / API_BASE / PAGE_EN / PAGE_NO，
// 以及 app.ui.js 的 showAppAlert / showAppConfirm / showToast，必须在二者之后加载。
// 约束：
// - 写请求带 X-Local-Token（复用 /comment/semantic/local-token），token 不进 URL / 日志。
// - 第三方热榜标题、视频标题、AI 输出一律先 escapeHtml；外链走 safeUrl 且 rel="noopener noreferrer"。
// - 动态 HTML 不写内联事件，统一 data-cl-* 属性 + 页面级事件委托。
// - Chromium 83 兼容：只用 ES2019 语法；样式里 flex 容器不写 gap。
(function () {
    'use strict';

    const API_PREFIX = '/creator-lab';
    const SOURCE_ORDER = ['bilibili', 'weibo', 'baidu', 'zhihu', 'douyin'];
    const GROUP_LABELS = { mine: '我的关键词', track: '赛道词', competitor: '竞品词' };
    const STATUS_LABELS = { ok: '正常', failed: '失败', skipped: '跳过' };
    const BRIEF_STATUS = { draft: '草稿', adopted: '已采用', archived: '已归档' };
    const GOAL_LABELS = { growth: '涨粉', engagement: '互动', conversion: '转化', reputation: '口碑' };
    const ADEQUACY_LABELS = {
        full_vision_and_transcript: '画面+字幕', vision_only: '仅画面',
        transcript_and_meta_only: '仅字幕/数据', meta_only: '仅元数据'
    };

    const state = {
        localToken: null,
        tab: 'radar',
        radar: null,
        prefs: null,
        angles: [],
        tasks: [],
        selectedTasks: [],
        comparisons: [],
        comparison: null,
        commentVideos: [],
        briefs: [],
        brief: null,
        briefSource: null,
        initialized: false
    };

    function byId(id) { return document.getElementById(id); }
    function val(id) { const el = byId(id); return el ? String(el.value || '') : ''; }
    function setHtml(id, html) { const el = byId(id); if (el) el.innerHTML = html; }
    function num(value) {
        if (value === null || value === undefined || value === '') return '—';
        const n = Number(value);
        return Number.isFinite(n) ? n.toLocaleString('zh-CN') : '—';
    }
    function extLink(url, text) {
        const href = safeUrl(url);
        const label = escapeHtml(text);
        return href ? `<a href="${href}" target="_blank" rel="noopener noreferrer">${label}</a>` : label;
    }
    // ---- token 与 API ----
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

    function apiRead(path) { return apiRequest(API_PREFIX + path, {}, false); }

    async function apiWrite(method, path, body) {
        const token = await ensureLocalToken();
        const options = { method: method, headers: token ? { 'X-Local-Token': token } : {} };
        if (body !== undefined) options.body = JSON.stringify(body);
        try {
            return await apiRequest(API_PREFIX + path, options, false);
        } catch (error) {
            if (error && error.status === 403) {
                state.localToken = null;
                const retry = await ensureLocalToken();
                options.headers = retry ? { 'X-Local-Token': retry } : {};
                return apiRequest(API_PREFIX + path, options, false);
            }
            throw error;
        }
    }

    // ---- 受限 Markdown：先整体转义，再做标题 / 列表 / 粗体 / 引用 ----
    function renderInline(escapedLine) {
        return escapedLine
            .replace(/`([^`]+)`/g, '<code>$1</code>')
            .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    }

    function renderMarkdown(text) {
        const lines = escapeHtml(text || '').split(/\r?\n/);
        const out = [];
        let listOpen = false;
        const closeList = function () { if (listOpen) { out.push('</ul>'); listOpen = false; } };
        lines.forEach(function (raw) {
            const line = raw.trim();
            if (!line) { closeList(); return; }
            if (/^\|/.test(line)) { closeList(); out.push(`<p class="cl-md-table">${line}</p>`); return; }
            let m = /^(#{1,4})\s+(.*)$/.exec(line);
            if (m) { closeList(); const lv = Math.min(5, m[1].length + 2); out.push(`<h${lv}>${renderInline(m[2])}</h${lv}>`); return; }
            m = /^&gt;\s?(.*)$/.exec(line);
            if (m) { closeList(); out.push(`<blockquote>${renderInline(m[1])}</blockquote>`); return; }
            m = /^(?:[-*]|\d+[.)])\s+(.*)$/.exec(line);
            if (m) { if (!listOpen) { out.push('<ul>'); listOpen = true; } out.push(`<li>${renderInline(m[1])}</li>`); return; }
            closeList();
            out.push(`<p>${renderInline(line)}</p>`);
        });
        closeList();
        return out.join('');
    }

    function errorText(error) { return (error && error.message) || '请求失败'; }

    // ---- Tab ----
    function tabButtons() {
        return Array.from(document.querySelectorAll('#cl-tablist [data-cl-tab]'));
    }

    function setTabStop(buttons, target) {
        buttons.forEach(function (button) { button.tabIndex = button === target ? 0 : -1; });
    }

    function switchTab(tab, { focus = false } = {}) {
        const buttons = tabButtons();
        const selected = buttons.find(function (button) { return attr(button, 'data-cl-tab') === tab; });
        if (!selected) return;
        state.tab = tab;
        setTabStop(buttons, selected);
        buttons.forEach(function (button) {
            const on = button === selected;
            button.classList.toggle('is-active', on);
            button.setAttribute('aria-selected', String(on));
            const panel = byId(attr(button, 'aria-controls'));
            if (panel) panel.hidden = !on;
        });
        if (focus) selected.focus();
        if (tab === 'radar') loadRadar();
        if (tab === 'compare') { loadTasks(); loadComparisons(); }
        if (tab === 'brief') { loadBriefs(); loadTasks(); loadComparisons(); loadCommentVideos(); renderBriefSource(); }
    }

    function onTabKeyDown(event) {
        if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        const buttons = tabButtons();
        const index = buttons.indexOf(event.target);
        if (index === -1) return;
        let next;
        switch (event.key) {
            case 'ArrowLeft': next = (index + buttons.length - 1) % buttons.length; break;
            case 'ArrowRight': next = (index + 1) % buttons.length; break;
            case 'Home': next = 0; break;
            case 'End': next = buttons.length - 1; break;
            default: return;
        }
        event.preventDefault();
        // 方向键只移动焦点；Enter / Space 由原生按钮触发点击，避免浏览时重复请求。
        setTabStop(buttons, buttons[next]);
        buttons[next].focus();
    }

    function onTabFocusOut(event) {
        if (event.currentTarget.contains(event.relatedTarget)) return;
        const buttons = tabButtons();
        const selected = buttons.find(function (button) { return attr(button, 'aria-selected') === 'true'; });
        if (selected) setTabStop(buttons, selected);
    }
    // ---- 雷达 ----
    async function loadPrefs() {
        try {
            state.prefs = (await apiRead('/prefs')).data || null;
        } catch (error) {
            state.prefs = null;
        }
        renderPrefsForm();
    }

    function renderPrefsForm() {
        const prefs = state.prefs;
        if (!prefs || typeof prefs !== 'object') return;
        const keywords = prefs.keywords && typeof prefs.keywords === 'object' ? prefs.keywords : {};
        const sources = Array.isArray(prefs.sources) ? prefs.sources : [];
        const profile = prefs.profile && typeof prefs.profile === 'object' ? prefs.profile : {};
        ['mine', 'track', 'competitor'].forEach(function (group) {
            const el = byId(`cl-kw-${group}`);
            if (el) el.value = (Array.isArray(keywords[group]) ? keywords[group] : []).join('，');
        });
        SOURCE_ORDER.forEach(function (source) {
            const el = byId(`cl-src-${source}`);
            if (el) el.checked = sources.indexOf(source) !== -1;
        });
        ['name', 'track', 'audience', 'style', 'taboo'].forEach(function (key) {
            const el = byId(`cl-profile-${key}`);
            if (el) el.value = profile[key] || '';
        });
    }

    async function savePrefs() {
        const keywords = {};
        ['mine', 'track', 'competitor'].forEach(function (group) {
            keywords[group] = val(`cl-kw-${group}`).split(/[,，\n]/).map(function (s) { return s.trim(); }).filter(Boolean);
        });
        const sources = SOURCE_ORDER.filter(function (s) { const el = byId(`cl-src-${s}`); return el && el.checked; });
        const profile = {};
        ['name', 'track', 'audience', 'style', 'taboo'].forEach(function (key) { profile[key] = val(`cl-profile-${key}`).trim(); });
        try {
            state.prefs = (await apiWrite('PUT', '/prefs', { keywords: keywords, sources: sources, profile: profile })).data;
            renderPrefsForm();
            showToast('设置已保存', { level: 'info' });
            loadRadar();
        } catch (error) {
            showAppAlert(`保存失败：${errorText(error)}`);
        }
    }

    async function loadRadar() {
        try {
            state.radar = (await apiRead('/radar')).data || null;
        } catch (error) {
            setHtml('cl-radar-board', `<p class="cl-muted">读取失败：${escapeHtml(errorText(error))}</p>`);
            return;
        }
        renderRadar();
    }

    async function refreshRadar() {
        const button = byId('cl-radar-refresh');
        if (button) button.disabled = true;
        try {
            state.radar = (await apiWrite('POST', '/radar/refresh', {})).data;
            renderRadar();
        } catch (error) {
            const detail = error && error.detail;
            if (error && error.status === 429 && detail && detail.retry_after_s) {
                showToast(`刷新太频繁，请 ${detail.retry_after_s} 秒后再试`, { level: 'warning' });
            } else {
                showAppAlert(`刷新失败：${errorText(error)}`);
            }
        } finally {
            if (button) button.disabled = false;
        }
    }

    function renderRadar() {
        const data = state.radar;
        if (!data) return;
        const labels = data.labels || {};
        const statusRow = (data.sources || []).map(function (snap) {
            const cls = snap.status === 'ok' ? 'cl-chip--ok' : (snap.status === 'failed' ? 'cl-chip--bad' : 'cl-chip--warn');
            const detail = snap.status === 'ok' ? `${snap.item_count} 条` : (snap.message || '');
            const extra = [];
            if (snap.stale) extra.push('显示的是上次成功的榜单');
            else if (snap.items && snap.items.length && !snap.fresh) extra.push('榜单已超过 10 分钟');
            if (snap.cooling_s) extra.push(`冷却中，${snap.cooling_s} 秒后可刷新`);
            const tail = extra.length ? `（${extra.join('；')}）` : '';
            return `<span class="cl-chip ${cls}">${escapeHtml(snap.source_label)}：${escapeHtml(STATUS_LABELS[snap.status] || snap.status)} · ${escapeHtml(detail)}${escapeHtml(tail)}</span>`;
        }).concat((data.never_fetched || []).map(function (s) {
            return `<span class="cl-chip">${escapeHtml(labels[s] || s)}：未抓取</span>`;
        })).join('');
        setHtml('cl-radar-status', statusRow || '<span class="cl-muted">还没有抓取过，点「刷新热榜」。</span>');

        const hits = data.hits || [];
        setHtml('cl-radar-hits', hits.length ? `<table class="cl-table"><thead><tr><th>关键词</th><th>分组</th><th>命中</th></tr></thead><tbody>${
            hits.map(function (h) {
                const list = h.hits.slice(0, 6).map(function (x) {
                    return `<div>${escapeHtml(x.source_label)} #${escapeHtml(String(x.rank))} ${extLink(x.url, x.title)}</div>`;
                }).join('');
                return `<tr><td><strong>${escapeHtml(h.keyword)}</strong></td><td>${escapeHtml(GROUP_LABELS[h.group] || h.group)}</td><td>${list}</td></tr>`;
            }).join('')}</tbody></table>` : '<p class="cl-muted">当前热榜没有命中你的关键词。</p>');

        const platformFilter = state.radarPlatform || 'all';
        const allSources = (data.sources || []).filter(function (s) { return s.items && s.items.length; });
        const visibleSources = platformFilter === 'all'
            ? allSources
            : allSources.filter(function (s) { return s.source === platformFilter; });
        const filterChips = allSources.length > 1
            ? `<div class="cl-board-filter">${[{ source: 'all', source_label: '全部平台' }].concat(allSources).map(function (s) {
                const active = s.source === platformFilter;
                return `<button type="button" class="btn btn-sm ${active ? 'btn-primary' : 'btn-secondary'}" data-cl-board-filter="${escapeHtml(s.source)}">${escapeHtml(s.source_label)}</button>`;
            }).join('')}</div>`
            : '';
        const columns = visibleSources.map(function (snap) {
            const rows = (snap.items || []).slice(0, 30).map(function (item) {
                const title = escapeHtml(item.title);
                return `<li><span class="cl-rank">${escapeHtml(String(item.rank).padStart(2, '0'))}</span>
                    <span class="cl-item-title">${extLink(item.url, item.title)}</span>
                    <span class="cl-hot">${escapeHtml(num(item.hot_value))}</span>
                    <button type="button" class="cl-link-btn" title="基于此热点出方案" aria-label="基于此热点出方案：${title}" data-cl-brief-radar="${escapeHtml(snap.snapshot_id)}" data-cl-rank="${escapeHtml(String(item.rank))}" data-cl-title="${title}"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M9 2.5H4a1.5 1.5 0 0 0-1.5 1.5v8A1.5 1.5 0 0 0 4 13.5h8a1.5 1.5 0 0 0 1.5-1.5V7"/><path d="M11.6 2.1a1.25 1.25 0 0 1 1.8 1.8L8.1 9.2l-2.1.4.4-2.1z"/></svg></button></li>`;
            }).join('');
            return `<section class="cl-board-col"><h4>${escapeHtml(snap.source_label)}<small>${escapeHtml(formatDate(snap.captured_at))}</small></h4><ol>${rows}</ol></section>`;
        }).join('');
        setHtml('cl-radar-board', columns ? `${filterChips}<div class="cl-board-grid">${columns}</div>` : '<p class="cl-muted">没有可展示的榜单。抓取失败的来源见上方状态。</p>');
    }

    async function suggestAngles() {
        const button = byId('cl-radar-angles');
        if (button) button.disabled = true;
        setHtml('cl-radar-angles-box', '<p class="cl-muted">正在生成蹭热度思路…</p>');
        try {
            const data = (await apiWrite('POST', '/radar/angles', { top_n: 10 })).data || {};
            state.angles = data.angles || [];
            setHtml('cl-radar-angles-box', state.angles.length ? state.angles.map(function (a) {
                const refs = (a.sources || []).map(function (s) { return `${escapeHtml(s.title)}`; }).join(' / ');
                return `<article class="cl-card"><h4>${escapeHtml(a.angle)}</h4>
                    <p>${escapeHtml(a.why_now)}</p>
                    <p class="cl-muted">形式：${escapeHtml(a.format || '—')} · 风险：${escapeHtml(a.risk || '—')}</p>
                    ${refs ? `<p class="cl-muted">依据：${refs}</p>` : ''}
                    <button type="button" class="btn btn-secondary btn-sm" data-cl-brief-angle="${escapeHtml(a.angle)}">按这个思路出方案</button></article>`;
            }).join('') : `<p class="cl-muted">模型没有给出可用的思路。${escapeHtml(data.raw || '')}</p>`);
        } catch (error) {
            setHtml('cl-radar-angles-box', `<p class="cl-error">${escapeHtml(errorText(error))}</p>`);
        } finally {
            if (button) button.disabled = false;
        }
    }
    // ---- 对比 ----
    async function loadTasks() {
        try {
            const data = (await apiRequest('/video-analysis/history?limit=50', {}, false)).data || {};
            state.tasks = (data.items || []).filter(function (t) { return t.status === 'completed'; });
        } catch (error) {
            state.tasks = [];
        }
        renderTaskPicker();
        renderBriefSourceOptions();
    }

    function renderTaskPicker() {
        if (!state.tasks.length) {
            setHtml('cl-compare-tasks', '<p class="cl-muted">还没有已完成的视频拆解。先到「07 视频拆解」拆几条同题材视频。</p>');
            return;
        }
        setHtml('cl-compare-tasks', state.tasks.map(function (t) {
            const checked = state.selectedTasks.indexOf(t.task_key) !== -1 ? ' checked' : '';
            return `<label class="cl-task"><input type="checkbox" data-cl-task="${escapeHtml(t.task_key)}"${checked}>
                <span><strong>${escapeHtml(t.title || t.bvid)}</strong><small>${escapeHtml(t.bvid)} · ${escapeHtml(t.author || '')}</small></span></label>`;
        }).join(''));
        const count = byId('cl-compare-count');
        if (count) count.textContent = `已选 ${state.selectedTasks.length} / 6`;
    }

    function toggleTask(key, on) {
        const idx = state.selectedTasks.indexOf(key);
        if (on && idx === -1) {
            if (state.selectedTasks.length >= 6) { showToast('最多选 6 条', { level: 'warning' }); renderTaskPicker(); return; }
            state.selectedTasks.push(key);
        }
        if (!on && idx !== -1) state.selectedTasks.splice(idx, 1);
        const count = byId('cl-compare-count');
        if (count) count.textContent = `已选 ${state.selectedTasks.length} / 6`;
    }

    async function runCompare() {
        if (state.selectedTasks.length < 2) { showAppAlert('请至少勾选 2 条视频'); return; }
        const button = byId('cl-compare-run');
        if (button) button.disabled = true;
        try {
            state.comparison = (await apiWrite('POST', '/comparisons', {
                task_keys: state.selectedTasks.slice(), title: val('cl-compare-title').trim()
            })).data;
            renderComparison();
            loadComparisons();
        } catch (error) {
            showAppAlert(`对比失败：${errorText(error)}`);
        } finally {
            if (button) button.disabled = false;
        }
    }

    async function loadComparisons() {
        try {
            state.comparisons = (await apiRead('/comparisons?limit=30')).data || [];
        } catch (error) {
            state.comparisons = [];
        }
        setHtml('cl-compare-history', state.comparisons.length ? state.comparisons.map(function (c) {
            return `<div class="cl-history-item"><button type="button" class="cl-history-open" data-cl-open-compare="${escapeHtml(c.comparison_key)}">
                <strong>${escapeHtml(c.title)}</strong><small>${escapeHtml(formatDate(c.created_at))}</small></button>
                <button type="button" class="cl-history-del" data-cl-del-compare="${escapeHtml(c.comparison_key)}">删除</button></div>`;
        }).join('') : '<p class="cl-muted">暂无对比报告。</p>');
        renderBriefSourceOptions();
    }

    async function openComparison(key) {
        try {
            state.comparison = (await apiRead(`/comparisons/${encodeURIComponent(key)}`)).data;
            renderComparison();
        } catch (error) {
            showAppAlert(`读取失败：${errorText(error)}`);
        }
    }

    async function deleteComparison(key) {
        const ok = await showAppConfirm('删除这份对比报告？', { title: '删除对比', confirmText: '删除', danger: true });
        if (!ok) return;
        try {
            await apiWrite('DELETE', `/comparisons/${encodeURIComponent(key)}`);
            if (state.comparison && state.comparison.comparison_key === key) { state.comparison = null; setHtml('cl-compare-result', ''); }
            loadComparisons();
        } catch (error) {
            showAppAlert(`删除失败：${errorText(error)}`);
        }
    }

    function renderComparison() {
        const c = state.comparison;
        if (!c) return;
        const videos = (c.matrix && c.matrix.videos) || [];
        const head = videos.map(function (v) { return `<th title="${escapeHtml(v.title)}">${escapeHtml(v.bvid)}</th>`; }).join('');
        const rows = ((c.matrix && c.matrix.metrics) || []).map(function (m) {
            const cells = videos.map(function (v) {
                const cell = m.cells[v.task_key] || {};
                const best = cell.rank === 1 ? ' class="cl-best"' : '';
                const ratio = cell.vs_median ? `<small>×${escapeHtml(String(cell.vs_median))}</small>` : '';
                return `<td${best}>${escapeHtml(num(cell.value))}${ratio}</td>`;
            }).join('');
            return `<tr><th>${escapeHtml(m.label)}</th>${cells}</tr>`;
        }).join('');
        const adequacyRow = `<tr><th>数据充分度</th>${videos.map(function (v) {
            const full = v.data_adequacy === 'full_vision_and_transcript';
            return `<td><span class="cl-chip ${full ? 'cl-chip--ok' : 'cl-chip--warn'}">${escapeHtml(ADEQUACY_LABELS[v.data_adequacy] || v.data_adequacy || '未知')}</span></td>`;
        }).join('')}</tr>`;
        const insights = c.insights || {};
        const notice = insights.notice ? `<p class="cl-notice">${escapeHtml(insights.notice)}</p>` : '';
        setHtml('cl-compare-result', `
            <div class="cl-result-head"><h3>${escapeHtml(c.title)}</h3>
                <span class="cl-chip">${c.generated_by === 'llm' ? 'AI 结论' : '仅指标矩阵'}</span>
                <button type="button" class="btn btn-secondary btn-sm" data-cl-brief-compare="${escapeHtml(c.comparison_key)}">按对比结论出方案</button></div>
            ${notice}
            <div class="cl-table-wrap"><table class="cl-table cl-matrix"><thead><tr><th>指标</th>${head}</tr></thead><tbody>${adequacyRow}${rows}</tbody></table></div>
            <p class="cl-muted">⭐ 为组内第一；×N 为相对组内中位数的倍数；— 为缺失，不参与排名。播放量未按发布时长折算，新旧视频直接比较时请留意；未读画面的视频不统计分镜段数。</p>
            <article class="cl-markdown">${renderMarkdown((c.report_markdown || '').split('\n').filter(function (l) { return !/^\|/.test(l.trim()); }).join('\n'))}</article>`);
    }
    // ---- 创作方案 ----
    function setBriefSource(source) {
        state.briefSource = source;
        renderBriefSource();
    }

    function renderBriefSource() {
        const box = byId('cl-brief-source-note');
        const typeEl = byId('cl-brief-type');
        const src = state.briefSource;
        if (typeEl && src) typeEl.value = src.type;
        if (!box) return;
        if (!src || src.type === 'manual') { box.textContent = '来源：手填主题'; return; }
        box.textContent = `来源：${src.label}`;
        renderBriefSourceOptions();
    }

    function renderBriefSourceOptions() {
        const type = val('cl-brief-type') || 'manual';
        const taskSel = byId('cl-brief-task');
        const cmpSel = byId('cl-brief-compare');
        if (taskSel) {
            taskSel.innerHTML = '<option value="">选择拆解任务</option>' + state.tasks.map(function (t) {
                return `<option value="${escapeHtml(t.task_key)}">${escapeHtml(t.bvid)} ${escapeHtml(t.title || '')}</option>`;
            }).join('');
            taskSel.hidden = type !== 'video_task';
            if (state.briefSource && state.briefSource.type === 'video_task') taskSel.value = state.briefSource.ref.task_key;
        }
        if (cmpSel) {
            cmpSel.innerHTML = '<option value="">选择对比报告</option>' + state.comparisons.map(function (c) {
                return `<option value="${escapeHtml(c.comparison_key)}">${escapeHtml(c.title)}</option>`;
            }).join('');
            cmpSel.hidden = type !== 'comparison';
            if (state.briefSource && state.briefSource.type === 'comparison') cmpSel.value = state.briefSource.ref.comparison_key;
        }
    }

    async function loadCommentVideos() {
        const sel = byId('cl-brief-comment-bvid');
        if (!sel) return;
        const cur = sel.value;
        try {
            const data = (await apiRequest('/comment/videos', {}, false)).data || {};
            state.commentVideos = Array.isArray(data.videos) ? data.videos : [];
        } catch (error) {
            state.commentVideos = [];
        }
        sel.innerHTML = '<option value="">不附加评论反馈</option>' + state.commentVideos.map(function (v) {
            return `<option value="${escapeHtml(v.bvid)}">${escapeHtml(v.bvid)} ${escapeHtml(v.title || '')}</option>`;
        }).join('');
        const target = (state.briefSource && state.briefSource.pendingCommentBvid) || cur;
        if (target && state.commentVideos.some(function (v) { return v.bvid === target; })) {
            sel.value = target;
        }
        if (state.briefSource && state.briefSource.pendingCommentBvid) {
            delete state.briefSource.pendingCommentBvid;
        }
    }

    function collectBriefRequest() {
        const type = val('cl-brief-type') || 'manual';
        const req = {
            source_type: type,
            source_ref: {},
            topic: val('cl-brief-topic').trim(),
            goal: val('cl-brief-goal') || 'growth',
            duration_s: Math.max(30, Math.min(1200, parseInt(val('cl-brief-duration') || '180', 10) || 180)),
            extra: val('cl-brief-extra').trim(),
            comment_bvid: val('cl-brief-comment-bvid').trim()
        };
        if (type === 'radar') {
            if (!state.briefSource || state.briefSource.type !== 'radar') return { error: '请先在「站外热点雷达」里点某条热点旁的「出方案」' };
            req.source_ref = state.briefSource.ref;
        } else if (type === 'video_task') {
            const key = val('cl-brief-task');
            if (!key) return { error: '请选择一条拆解任务' };
            req.source_ref = { task_key: key };
        } else if (type === 'comparison') {
            const key = val('cl-brief-compare');
            if (!key) return { error: '请选择一份对比报告' };
            req.source_ref = { comparison_key: key };
        } else if (!req.topic) {
            return { error: '请填写选题主题' };
        }
        return { req: req };
    }

    async function generateBrief() {
        const collected = collectBriefRequest();
        if (collected.error) { showAppAlert(collected.error); return; }
        const button = byId('cl-brief-run');
        if (button) button.disabled = true;
        setHtml('cl-brief-result', '<p class="cl-muted">正在生成创作方案…</p>');
        try {
            state.brief = (await apiWrite('POST', '/briefs', collected.req)).data;
            renderBrief();
            loadBriefs();
        } catch (error) {
            setHtml('cl-brief-result', `<p class="cl-error">${escapeHtml(errorText(error))}</p>`);
        } finally {
            if (button) button.disabled = false;
        }
    }

    async function loadBriefs() {
        const status = val('cl-brief-filter');
        try {
            state.briefs = (await apiRead(`/briefs?limit=50&status=${encodeURIComponent(status)}`)).data || [];
        } catch (error) {
            state.briefs = [];
        }
        setHtml('cl-brief-history', state.briefs.length ? state.briefs.map(function (b) {
            return `<div class="cl-history-item"><button type="button" class="cl-history-open" data-cl-open-brief="${escapeHtml(b.brief_key)}">
                <strong>${escapeHtml(b.title)}</strong><small>${escapeHtml(BRIEF_STATUS[b.status] || b.status)} · ${escapeHtml(formatDate(b.updated_at))}</small></button>
                <button type="button" class="cl-history-del" data-cl-del-brief="${escapeHtml(b.brief_key)}">删除</button></div>`;
        }).join('') : '<p class="cl-muted">还没有方案。</p>');
    }

    async function openBrief(key) {
        try {
            state.brief = (await apiRead(`/briefs/${encodeURIComponent(key)}`)).data;
            renderBrief();
        } catch (error) {
            showAppAlert(`读取失败：${errorText(error)}`);
        }
    }

    function listEditor(field, items, label) {
        return `<div class="form-group"><label for="cl-edit-${field}">${escapeHtml(label)}（每行一条）</label>
            <textarea id="cl-edit-${field}" class="form-control" rows="3">${escapeHtml((items || []).join('\n'))}</textarea></div>`;
    }

    function renderBrief() {
        const b = state.brief;
        if (!b) return;
        const brief = b.brief || {};
        const notice = (b.inputs && b.inputs.notice) ? `<p class="cl-notice">${escapeHtml(b.inputs.notice)}</p>` : '';
        const outline = (brief.outline || []).map(function (o) {
            return `${o.start_s === null ? '' : o.start_s}-${o.end_s === null ? '' : o.end_s}|${o.beat}|${o.content}`;
        }).join('\n');
        setHtml('cl-brief-result', `
            <div class="cl-result-head"><h3>${escapeHtml(b.title)}</h3>
                <span class="cl-chip">${b.generated_by === 'llm' ? 'AI 生成' : '填空模板'}</span>
                <span class="cl-chip">${escapeHtml(BRIEF_STATUS[b.status] || b.status)}</span>
                ${b.topic_id ? `<span class="cl-chip cl-chip--ok">已入选题库 #${escapeHtml(String(b.topic_id))}</span>` : ''}</div>
            ${notice}
            <p class="cl-muted">${escapeHtml(b.source_note || '')}${b.inputs && b.inputs.goal ? ` · 目标：${escapeHtml(GOAL_LABELS[b.inputs.goal] || b.inputs.goal)}` : ''}</p>
            <div class="cl-actions">
                <button type="button" class="btn btn-secondary btn-sm" data-cl-action="copy-brief">复制</button>
                <a class="btn btn-secondary btn-sm" href="${API_BASE}${API_PREFIX}/briefs/${encodeURIComponent(b.brief_key)}/export">导出 .md</a>
                <button type="button" class="btn btn-secondary btn-sm" data-cl-action="brief-topic">存入选题库</button>
                <button type="button" class="btn btn-secondary btn-sm" data-cl-action="brief-adopt">标记已采用</button>
                <button type="button" class="btn btn-secondary btn-sm" data-cl-action="brief-edit-toggle">编辑</button>
            </div>
            <article class="cl-markdown">${renderMarkdown(b.report_markdown)}</article>
            <form id="cl-brief-editor" class="cl-editor" hidden>
                <div class="form-group"><label for="cl-edit-title">标题</label><input id="cl-edit-title" class="form-control" maxlength="200" value="${escapeHtml(b.title)}"></div>
                <div class="form-group"><label for="cl-edit-angle">选题角度</label><textarea id="cl-edit-angle" class="form-control" rows="2">${escapeHtml(brief.angle || '')}</textarea></div>
                <div class="form-group"><label for="cl-edit-audience">目标受众</label><input id="cl-edit-audience" class="form-control" value="${escapeHtml(brief.audience || '')}"></div>
                ${listEditor('titles', brief.titles, '标题备选')}
                ${listEditor('cover_text', brief.cover_text, '封面文案')}
                <div class="form-group"><label for="cl-edit-hook">前 15 秒钩子</label><textarea id="cl-edit-hook" class="form-control" rows="3">${escapeHtml(brief.hook_script || '')}</textarea></div>
                <div class="form-group"><label for="cl-edit-outline">段落骨架（每行：开始秒-结束秒|段落作用|内容）</label>
                    <textarea id="cl-edit-outline" class="form-control" rows="5">${escapeHtml(outline)}</textarea></div>
                ${listEditor('materials', brief.materials, '素材清单')}
                ${listEditor('editing_notes', brief.editing_notes, '剪辑要点')}
                ${listEditor('interaction_design', brief.interaction_design, '互动设计')}
                ${listEditor('risks', brief.risks, '风险提示')}
                <div class="cl-actions"><button type="button" class="btn btn-primary btn-sm" data-cl-action="brief-save">保存修改</button></div>
            </form>`);
    }

    function readLines(id) {
        return val(id).split(/\r?\n/).map(function (s) { return s.trim(); }).filter(Boolean);
    }

    function readOutline() {
        return readLines('cl-edit-outline').map(function (line) {
            const parts = line.split('|');
            const range = (parts[0] || '').split('-');
            return {
                start_s: range[0] === '' ? null : Number(range[0]),
                end_s: range[1] === undefined || range[1] === '' ? null : Number(range[1]),
                beat: (parts[1] || '').trim(),
                content: parts.slice(2).join('|').trim()
            };
        });
    }

    async function updateBrief(patch) {
        const b = state.brief;
        if (!b) return;
        try {
            state.brief = (await apiWrite('PUT', `/briefs/${encodeURIComponent(b.brief_key)}`,
                Object.assign({ expected_revision: b.revision }, patch))).data;
            renderBrief();
            loadBriefs();
            showToast('已保存', { level: 'info' });
        } catch (error) {
            if (error && error.status === 409) {
                showAppAlert('这份方案已在别的窗口改过，已重新载入最新内容。');
                openBrief(b.brief_key);
                return;
            }
            showAppAlert(`保存失败：${errorText(error)}`);
        }
    }

    function saveBriefEdits() {
        updateBrief({
            title: val('cl-edit-title').trim(),
            brief: {
                angle: val('cl-edit-angle').trim(),
                audience: val('cl-edit-audience').trim(),
                titles: readLines('cl-edit-titles'),
                cover_text: readLines('cl-edit-cover_text'),
                hook_script: val('cl-edit-hook').trim(),
                outline: readOutline(),
                materials: readLines('cl-edit-materials'),
                editing_notes: readLines('cl-edit-editing_notes'),
                interaction_design: readLines('cl-edit-interaction_design'),
                risks: readLines('cl-edit-risks')
            }
        });
    }

    async function briefToTopic() {
        const b = state.brief;
        if (!b) return;
        try {
            const data = (await apiWrite('POST', `/briefs/${encodeURIComponent(b.brief_key)}/topic`)).data || {};
            showToast(data.created ? `已存入选题库（#${data.topic_id}）` : `已在选题库中（#${data.topic_id}）`, { level: 'info' });
            openBrief(b.brief_key);
        } catch (error) {
            showAppAlert(`存入失败：${errorText(error)}`);
        }
    }

    async function deleteBrief(key) {
        const ok = await showAppConfirm('删除这份方案？已存入选题库的选题不受影响。', { title: '删除方案', confirmText: '删除', danger: true });
        if (!ok) return;
        try {
            await apiWrite('DELETE', `/briefs/${encodeURIComponent(key)}`);
            if (state.brief && state.brief.brief_key === key) { state.brief = null; setHtml('cl-brief-result', ''); }
            loadBriefs();
        } catch (error) {
            showAppAlert(`删除失败：${errorText(error)}`);
        }
    }

    async function copyBrief() {
        const text = state.brief ? String(state.brief.report_markdown || '') : '';
        if (!text) return;
        try {
            await navigator.clipboard.writeText(text);
        } catch (error) {
            const ta = document.createElement('textarea');
            ta.value = text;
            document.body.appendChild(ta);
            ta.select();
            document.execCommand('copy');
            ta.remove();
        }
        showToast('方案已复制', { level: 'info' });
    }
    // ---- 事件委托与初始化 ----
    function attr(node, name) { return node && node.getAttribute ? node.getAttribute(name) : null; }

    function onPageClick(event) {
        let node = event.target;
        const page = byId('creator-lab-page');
        while (node && node !== page) {
            const tab = attr(node, 'data-cl-tab');
            if (tab) { switchTab(tab, { focus: true }); return; }
            const boardFilter = attr(node, 'data-cl-board-filter');
            if (boardFilter) { state.radarPlatform = boardFilter; renderRadar(); return; }
            const radarSnap = attr(node, 'data-cl-brief-radar');
            if (radarSnap) {
                const title = attr(node, 'data-cl-title') || '';
                setBriefSource({ type: 'radar', ref: { snapshot_id: radarSnap, rank: Number(attr(node, 'data-cl-rank')) },
                                 label: `热榜「${title}」` });
                const topic = byId('cl-brief-topic');
                if (topic && !topic.value) topic.value = '';
                switchTab('brief', { focus: true });
                return;
            }
            const angle = attr(node, 'data-cl-brief-angle');
            if (angle) {
                setBriefSource({ type: 'manual', ref: {}, label: '蹭热度思路' });
                const topic = byId('cl-brief-topic');
                if (topic) topic.value = angle.slice(0, 120);
                switchTab('brief', { focus: true });
                return;
            }
            const cmp = attr(node, 'data-cl-brief-compare');
            if (cmp) {
                setBriefSource({ type: 'comparison', ref: { comparison_key: cmp }, label: '横向对比报告' });
                switchTab('brief', { focus: true });
                return;
            }
            const openCmp = attr(node, 'data-cl-open-compare');
            if (openCmp) { openComparison(openCmp); return; }
            const delCmp = attr(node, 'data-cl-del-compare');
            if (delCmp) { deleteComparison(delCmp); return; }
            const openB = attr(node, 'data-cl-open-brief');
            if (openB) { openBrief(openB); return; }
            const delB = attr(node, 'data-cl-del-brief');
            if (delB) { deleteBrief(delB); return; }
            const action = attr(node, 'data-cl-action');
            if (action) {
                if (action === 'refresh') refreshRadar();
                else if (action === 'angles') suggestAngles();
                else if (action === 'save-prefs') savePrefs();
                else if (action === 'compare') runCompare();
                else if (action === 'brief') generateBrief();
                else if (action === 'copy-brief') copyBrief();
                else if (action === 'brief-topic') briefToTopic();
                else if (action === 'brief-adopt') updateBrief({ status: 'adopted' });
                else if (action === 'brief-save') saveBriefEdits();
                else if (action === 'brief-edit-toggle') {
                    const form = byId('cl-brief-editor');
                    if (form) form.hidden = !form.hidden;
                }
                return;
            }
            node = node.parentNode;
        }
    }

    function onPageChange(event) {
        const target = event.target;
        const taskKey = attr(target, 'data-cl-task');
        if (taskKey) { toggleTask(taskKey, Boolean(target.checked)); return; }
        if (target && target.id === 'cl-brief-type') {
            if (!state.briefSource || state.briefSource.type !== target.value) {
                state.briefSource = { type: target.value, ref: {}, label: '' };
            }
            renderBriefSource();
            renderBriefSourceOptions();
        }
        if (target && target.id === 'cl-brief-filter') loadBriefs();
    }

    function init() {
        const page = byId('creator-lab-page');
        if (!page) return;
        if (!state.initialized) {
            state.initialized = true;
            page.addEventListener('click', onPageClick);
            page.addEventListener('change', onPageChange);
            const tablist = byId('cl-tablist');
            if (tablist) {
                tablist.addEventListener('keydown', onTabKeyDown);
                tablist.addEventListener('focusout', onTabFocusOut);
            }
        }
        loadPrefs();
        switchTab(state.tab);
    }

    // 进入 08 页时懒加载：监听导航点击，不改 app.core.js 的 refreshPageOnEnter。
    document.addEventListener('click', function (event) {
        let node = event.target;
        while (node && node !== document) {
            if (attr(node, 'data-page') === 'creator-lab') { window.setTimeout(init, 0); return; }
            node = node.parentNode;
        }
    });

    function addCompareTask(taskKey) {
        if (!taskKey) return;
        if (state.selectedTasks.indexOf(taskKey) === -1) {
            if (state.selectedTasks.length >= 6) {
                showToast('对比列表已满 6 条，请先取消一条', { level: 'warning' });
            } else {
                state.selectedTasks.push(taskKey);
            }
        }
        state.tab = 'compare';
        init();
    }

    function useVideoTaskForBrief(taskKey, bvid, title) {
        if (!taskKey) return;
        setBriefSource({
            type: 'video_task',
            ref: { task_key: taskKey },
            label: `视频拆解 ${bvid || ''}${title ? '《' + title.slice(0, 30) + '》' : ''}`,
            pendingCommentBvid: bvid || ''
        });
        state.tab = 'brief';
        init();
    }

    window.CreatorLabPage = {
        init: init,
        renderMarkdown: renderMarkdown,
        switchTab: switchTab,
        addCompareTask: addCompareTask,
        useVideoTaskForBrief: useVideoTaskForBrief
    };
})();
