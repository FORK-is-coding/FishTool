/* 评论预警中心：所有写操作由用户触发。 */
(() => {
    const el = id => document.getElementById(id);
    const center = el('alerts-center');
    if (!center) return;
    const labels = {unhandled: '待处理', new: '新预警', watch: '观察', confirmed: '已确认', ignored: '已忽略', all: '全部'};
    const levels = {high: '高', medium: '中', low: '低'};
    const fields = {
        custom_keywords: ['关注词'], noise_rules: ['降噪词'], context_hints: ['复核参考口径'],
        negative_ratio_threshold: ['负面占比', 0.05, 0.95, 0.01], comment_surge_threshold: ['突增倍数', 1.1, 20, 0.01],
        risk_count_threshold: ['风险条数', 1, 100, 1], dedupe_window_hours: ['合并窗口（小时，0 为关闭）', 0, 168, 1],
    };
    let status = 'unhandled', revision = 0, timer, items = [];
    const button = (action, text) => `<button type="button" class="btn btn-secondary btn-sm" data-co-action="${action}">${text}</button>`;
    const words = text => text.split(/[,，\n]/).map(s => s.trim()).filter(Boolean);

    async function write(path, method, data) {
        const token = await apiRequest('/comment/semantic/local-token', {}, false);
        return apiRequest('/comment/' + path, {method, headers: {'X-Local-Token': token.data.token}, body: JSON.stringify(data)}, false);
    }
    function card(a) {
        const d = a.details || {}, r = a.llm_review;
        const evidence = asArray(d.samples).map(s => `<li>${escapeHtml(s.content)}</li>`).join('');
        const review = r ? `<p><b>AI 复核 · ${r.is_incident ? '可能为事件' : '未判为事件'}</b> ${escapeHtml(r.nature)} · ${escapeHtml(levels[r.severity])}</p><p>${escapeHtml(r.summary)}<br>${escapeHtml(r.rationale)}<br>建议：${escapeHtml(r.suggested_action)}</p>` : '';
        return `<article class="co-card" data-co-id="${Number(a.id)}"><h3>${escapeHtml(a.message)}</h3>
            <p>${escapeHtml(a.video_title)} · ${escapeHtml(a.bvid)} · ${escapeHtml(levels[a.level] || a.level)}级 · ${escapeHtml(labels[a.status])} · 触发 ${Number(a.hit_count)} 次</p>
            <p>最近触发 ${escapeHtml(a.last_triggered_at || '未知')} · 触发值 ${escapeHtml(a.trigger_value == null ? '—' : a.trigger_value)} / 阈值 ${escapeHtml(a.threshold == null ? '—' : a.threshold)}</p>
            ${evidence ? `<details><summary>查看评论样本</summary><ul>${evidence}</ul></details>` : ''}
            ${a.note ? `<p>备注：${escapeHtml(a.note)}</p>` : ''}${review}
            <div class="co-controls">${['new','watch','confirmed','ignored'].filter(k => k !== a.status).map(k => button(k, {new:'重新打开',watch:'观察',confirmed:'确认',ignored:'忽略'}[k])).join('')}
            ${button('note','编辑备注')}${button('noise','加降噪词并忽略')}${button('review','AI 复核')}</div></article>`;
    }
    async function overview() {
        const serial = ++revision, bvid = el('co-video').value;
        const query = new URLSearchParams({status, bvid, level: el('co-level').value});
        try {
            const {data} = await apiRequest('/comment/alerts/overview?' + query, {}, false);
            if (serial !== revision) return;
            items = data.items;
            el('co-tabs').innerHTML = Object.keys(labels).map(k => `<button type="button" class="btn btn-sm ${k === status ? 'btn-primary' : 'btn-secondary'}" aria-pressed="${k === status}" data-co-tab="${k}">${labels[k]} ${Number(data.counts[k === 'all' ? 'total' : k])}</button>`).join('');
            if (typeof window.syncCommentAlertsTabBadge === 'function' && data.counts) {
                window.syncCommentAlertsTabBadge(data.counts.unhandled);
            }
            el('co-video').innerHTML = '<option value="">全部视频</option>' + data.videos.map(v => `<option value="${escapeHtml(v.bvid)}">${escapeHtml(v.title)}</option>`).join('');
            el('co-video').value = bvid;
            if (bvid && !el('co-video').value) return overview();
            el('alerts-list').innerHTML = items.map(card).join('') || '<p>当前筛选下没有预警。</p>';
        } catch (error) { if (serial === revision) el('alerts-list').textContent = '读取预警失败：' + error.message; }
    }
    function schedule() {
        clearTimeout(timer);
        timer = setTimeout(() => { if (el('comment-page').classList.contains('active')) overview(); }, 180);
    }
    async function toggleRules() {
        const panel = el('alerts-rules-panel');
        if (!panel.hidden) { panel.hidden = true; return; }
        const {data} = await apiRequest('/comment/alert-rules', {}, false);
        panel.innerHTML = '<p>关注词与降噪词可用逗号或换行分隔。复核参考口径每行一条。</p><form class="co-fields">' + Object.entries(fields).map(([key, [label,min,max,step]]) =>
            `<label>${label}${min == null ? `<textarea class="form-control" name="${key}">${escapeHtml(data[key].join('\n'))}</textarea>` : `<input class="form-control" type="number" name="${key}" value="${Number(data[key])}" min="${min}" max="${max}" step="${step}" required>`}</label>`).join('') + '<button class="btn btn-primary">保存规则</button></form>';
        panel.hidden = false;
    }
    center.addEventListener('submit', async event => {
        event.preventDefault();
        const form = event.target, data = {};
        for (const key of Object.keys(fields)) {
            const value = form.elements[key].value;
            data[key] = key === 'context_hints' ? value.split('\n') : fields[key].length === 1 ? words(value) : Number(value);
        }
        const submit = form.querySelector('button'); submit.disabled = true;
        try { await write('alert-rules','PUT',data); el('alerts-rules-panel').hidden = true; showToast('预警规则已保存'); }
        catch (error) { showAppAlert(error.message); }
        finally { submit.disabled = false; }
    });
    function editValue(title, value, options) {
        return new Promise(resolve => {
            const back = document.createElement('div'); back.className = 'app-modal-backdrop';
            back.innerHTML = `<section class="app-modal" role="dialog" aria-modal="true"><h3>${title}</h3>${options || '<textarea class="form-control" maxlength="500"></textarea>'}<div class="app-modal-actions">${button('cancel','取消')}${button('ok','确定')}</div></section>`;
            const input = back.querySelector('textarea,select'); input.value = value;
            let result = null;
            const close = mountAppModal(back, () => resolve(result));
            back.querySelector('[data-co-action="cancel"]').onclick = close;
            back.querySelector('[data-co-action="ok"]').onclick = () => { result = input.value; close(); };
            input.focus();
        });
    }
    async function action(key, a) {
        if (key === 'refresh') return overview();
        if (key === 'rules') return toggleRules();
        if (key === 'clear') {
            const scope = await editValue('选择清理范围','ignored','<select class="form-control"><option value="ignored">所有已忽略预警</option><option value="older_than_days">最近触发超过 30 天的所有预警</option></select>');
            if (!scope || !await showAppConfirm('永久删除所选范围的预警记录？', {danger:true})) return;
            const {data} = await write('alerts/clear','POST',{scope,days:30}); showToast(`已删除 ${data.deleted} 条预警`);
        } else if (a) {
            const path = 'alerts/' + a.id;
            if (key === 'review') {
                if (!await showAppConfirm('将视频标题、预警指标与消息、命中词、参考口径，以及最多 5 条评论正文、时间和点赞数发送给当前配置的模型，可能产生费用。不会附带评论者 UID 或昵称字段；正文仍可能含个人信息。继续复核？')) return;
                await write(path + '/review','POST',{});
            } else if (key === 'noise' || key === 'note') {
                const value = await editValue(key === 'note' ? '编辑处理备注' : '输入降噪词并忽略本条预警',key === 'note' ? a.note : '');
                if (value === null) return;
                if (key === 'note') await write(path,'PATCH',{note:value});
                else await write(path + '/noise','POST',{keywords:words(value)});
            } else await write(path,'PATCH',{status:key});
        }
        await overview();
    }
    center.addEventListener('click', async event => {
        const target = event.target.closest('[data-co-action],[data-co-tab]');
        if (!target) return;
        if (target.dataset.coTab) { status = target.dataset.coTab; return overview(); }
        const host = target.closest('[data-co-id]'); target.disabled = true;
        try { await action(target.dataset.coAction, host && items.find(a => a.id === Number(host.dataset.coId))); }
        catch (error) { showAppAlert(error.message); }
        finally { target.disabled = false; }
    });
    ['co-video','co-level'].forEach(id => el(id).addEventListener('change', overview));
    window.loadAlerts = overview;
    window.refreshCommentAlertsDebounced = schedule;
    // 观察实际页面激活，覆盖侧栏、快捷入口及程序化导航。
    new MutationObserver(schedule).observe(el('comment-page'), {attributes:true, attributeFilter:['class']});
    if (location.hash === '#comment' || el('comment-page').classList.contains('active')) overview();
})();
