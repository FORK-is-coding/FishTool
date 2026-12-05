/* 评论关键词检索、CSV 导出与脱敏 AI 归纳报告前端模块。 */
(() => {
    const el = id => document.getElementById(id);
    const panel = el('comment-search-panel');
    if (!panel) return;

    const sentimentLabels = {positive: '正面', negative: '负面', neutral: '中性', risk: '风险'};
    let page = 1, lastTotal = 0, dirty = true, reportMarkdown = '';

    function params(pageNum) {
        const p = {
            keywords: el('cs-keywords').value.trim(),
            exclude_keywords: el('cs-exclude').value.trim(),
            match_mode: el('cs-match-mode').value || 'any',
            bvid: el('cs-video').value || '',
            start_date: el('cs-start-date').value || '',
            end_date: el('cs-end-date').value || '',
            sentiment: el('cs-sentiment').value || 'all',
            sort: el('cs-sort').value || 'ctime_desc',
        };
        if (pageNum != null) {
            p.page = pageNum;
            p.page_size = 50;
        }
        return p;
    }

    function updateReportGate() {
        const btn = el('cs-report-btn');
        if (btn) btn.disabled = dirty || lastTotal <= 0;
    }

    function renderMarkdown(text) {
        const lines = escapeHtml(text || '').split(/\r?\n/);
        const out = [];
        let listOpen = false;
        const closeList = () => { if (listOpen) { out.push('</ul>'); listOpen = false; } };
        const inline = s => s.replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
        lines.forEach(raw => {
            const line = raw.trim();
            if (!line) { closeList(); return; }
            let m = /^(#{1,4})\s+(.*)$/.exec(line);
            if (m) { closeList(); const lv = Math.min(5, m[1].length + 2); out.push(`<h${lv}>${inline(m[2])}</h${lv}>`); return; }
            m = /^(?:[-*]|\d+[.)])\s+(.*)$/.exec(line);
            if (m) { if (!listOpen) { out.push('<ul>'); listOpen = true; } out.push(`<li>${inline(m[1])}</li>`); return; }
            closeList();
            out.push(`<p>${inline(line)}</p>`);
        });
        closeList();
        return out.join('');
    }

    async function loadVideos() {
        try {
            const {data} = await apiRequest('/comment/videos', {}, false);
            const cur = el('cs-video').value;
            el('cs-video').innerHTML = '<option value="">全部已采集视频</option>' +
                asArray(data && data.videos).map(v => `<option value="${escapeHtml(v.bvid)}">${escapeHtml(v.title)}</option>`).join('');
            el('cs-video').value = cur;
        } catch (error) { /* 忽略视频下拉加载错误 */ }
    }

    async function runSearch(targetPage = 1) {
        page = targetPage;
        const q = new URLSearchParams();
        const p = params(page);
        Object.keys(p).forEach(k => { if (p[k] !== '' && p[k] != null) q.set(k, String(p[k])); });
        try {
            const {data} = await apiRequest('/comment/search?' + q.toString(), {}, false);
            lastTotal = Number(data.total) || 0;
            dirty = false;
            updateReportGate();
            const s = data.summary || {};
            const sc = s.sentiment_counts || {};
            const note = s.data_adequacy === 'limited' ? ' · 样本较少，归纳仅供参考' : '';
            el('cs-summary').innerHTML =
                `命中 <strong>${lastTotal}</strong> 条 · 涉及视频 <strong>${Number(s.video_count) || 0}</strong> 个 · ` +
                `正面 ${Number(sc.positive) || 0} / 负面 ${Number(sc.negative) || 0} / 风险 ${Number(sc.risk) || 0} / 中性 ${Number(sc.neutral) || 0}（词典规则判定${note}）`;
            const rows = asArray(data.items).map(item => {
                const href = item.url ? safeUrl(item.url) : '';
                const link = href ? ` · <a href="${href}" target="_blank" rel="noopener noreferrer">原评论</a>` : '';
                const kws = asArray(item.matched_keywords).length ? ` · 命中：${escapeHtml(item.matched_keywords.join('、'))}` : '';
                return `<article class="cs-item">
                    <p class="cs-item-meta">${escapeHtml(item.video_title)} (${escapeHtml(item.bvid)}) · ${escapeHtml(sentimentLabels[item.sentiment] || item.sentiment)} · 赞 ${Number(item.like) || 0} · ${escapeHtml(item.ctime || '时间未知')}${kws}${link}</p>
                    <p>${escapeHtml(item.content)}</p>
                </article>`;
            }).join('');
            const pager = lastTotal > 0 ? `<div class="cs-pager">
                <button type="button" class="btn btn-secondary btn-sm" data-cs-action="prev" ${page <= 1 ? 'disabled' : ''}>上一页</button>
                <span>第 ${page} 页</span>
                <button type="button" class="btn btn-secondary btn-sm" data-cs-action="next" ${data.has_next ? '' : 'disabled'}>下一页</button>
            </div>` : '';
            el('cs-results').innerHTML = (rows || '<p class="text-muted">当前筛选条件没有命中评论。</p>') + pager;
        } catch (error) {
            showAppAlert(error.message);
        }
    }

    async function exportCsv() {
        const q = new URLSearchParams();
        const p = params(null);
        Object.keys(p).forEach(k => { if (p[k] !== '' && p[k] != null) q.set(k, String(p[k])); });
        const res = await fetch(`${API_BASE}/comment/search/export?${q.toString()}`);
        if (!res.ok) {
            const payload = await res.json().catch(() => ({}));
            const detail = payload && payload.detail;
            throw new Error((detail && detail.message) || detail || `导出失败 (HTTP ${res.status})`);
        }
        if (res.headers.get('X-Export-Truncated') === 'true') {
            showToast('命中记录超过 50,000 条，已导出前 50,000 条', {level: 'warning'});
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `comments_search_${Date.now()}.csv`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
    }

    async function generateReport() {
        if (dirty || lastTotal <= 0) {
            showAppAlert('请先点击「检索」并确认有命中评论后再生成归纳报告');
            return;
        }
        if (!await showAppConfirm('将命中统计与最多 120 条抽样评论的正文、时间、点赞数发送给当前配置的模型，可能产生费用。不会发送评论者 UID 或昵称字段。继续生成？')) {
            return;
        }
        const tokenResp = await apiRequest('/comment/semantic/local-token', {}, false);
        const body = Object.assign({}, params(null), {requirements: el('cs-report-req').value.trim()});
        const {data} = await apiRequest('/comment/search/report', {
            method: 'POST',
            headers: {'X-Local-Token': tokenResp.data.token},
            body: JSON.stringify(body),
        }, false);
        reportMarkdown = data.report_markdown || '';
        const limitTip = data.data_adequacy === 'limited' ? '（样本较少，仅供参考）' : '';
        el('cs-report-box').innerHTML =
            `<p><strong>AI 归纳报告</strong> · 命中 ${Number(data.total_matched)} 条，抽样 ${Number(data.sampled_count)} 条${limitTip}</p>` +
            (data.summary ? `<p><strong>摘要：</strong>${escapeHtml(data.summary)}</p>` : '') +
            `<div>${renderMarkdown(reportMarkdown)}</div>` +
            `<div class="cs-actions"><button type="button" class="btn btn-secondary btn-sm" data-cs-action="copy-report">复制报告 Markdown</button></div>`;
    }

    async function copyReport() {
        if (!reportMarkdown) return;
        try {
            if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
                await navigator.clipboard.writeText(reportMarkdown);
                showToast('报告已复制');
                return;
            }
        } catch (error) { /* 回退 execCommand */ }
        const area = document.createElement('textarea');
        area.value = reportMarkdown;
        document.body.appendChild(area);
        area.select();
        const ok = document.execCommand && document.execCommand('copy');
        area.remove();
        if (ok) showToast('报告已复制');
        else showAppAlert('复制失败，请手动选中复制');
    }

    function resetFilters() {
        ['cs-keywords', 'cs-exclude', 'cs-video', 'cs-start-date', 'cs-end-date', 'cs-report-req'].forEach(id => { el(id).value = ''; });
        el('cs-match-mode').value = 'any';
        el('cs-sentiment').value = 'all';
        el('cs-sort').value = 'ctime_desc';
        dirty = true;
        lastTotal = 0;
        reportMarkdown = '';
        updateReportGate();
        el('cs-summary').innerHTML = '';
        el('cs-report-box').innerHTML = '';
        el('cs-results').innerHTML = '<p class="text-muted">填写条件后点击「检索」查看本地已采集评论。</p>';
    }

    panel.addEventListener('input', event => {
        if (event.target && event.target.id !== 'cs-report-req') {
            dirty = true;
            updateReportGate();
        }
    });
    panel.addEventListener('change', event => {
        if (event.target && event.target.id !== 'cs-report-req') {
            dirty = true;
            updateReportGate();
        }
    });

    panel.addEventListener('click', async event => {
        const btn = event.target.closest('[data-cs-action]');
        if (!btn) return;
        const act = btn.dataset.csAction;
        btn.disabled = true;
        try {
            if (act === 'search') await runSearch(1);
            else if (act === 'prev' && page > 1) await runSearch(page - 1);
            else if (act === 'next') await runSearch(page + 1);
            else if (act === 'reset') resetFilters();
            else if (act === 'export') await exportCsv();
            else if (act === 'report') await generateReport();
            else if (act === 'copy-report') await copyReport();
        } catch (error) {
            showAppAlert(error.message);
        } finally {
            btn.disabled = false;
            updateReportGate();
        }
    });

    new MutationObserver(() => {
        if (el('comment-page').classList.contains('active')) loadVideos();
    }).observe(el('comment-page'), {attributes: true, attributeFilter: ['class']});
    if (location.hash === '#comment' || el('comment-page').classList.contains('active')) loadVideos();
})();
