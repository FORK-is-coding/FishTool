// ===== app.lottery.js —— 拆分自 app.js（抽奖工具：真人筛选 / 验奖 / 开奖），原始行 L1604-L1925 =====
// ============ 抽奖工具 ============

/** 返回当前可配置的真人筛选侧重点模板。 */
function getLotteryFocusTemplate() {
    return document.getElementById('lottery-focus-template')?.value.trim() || '';
}

/** 渲染真人判定卡片，直接展示后端生成的运营分析文本。 */
// 结果里任一用户因 AI 每日 token 上限用完而改用规则兜底时，在列表顶部提示一次（卡片上只留短标记）。
function renderLotteryDailyLimitNotice(items) {
    const hit = (items || []).some(item => item && item.fallback_reason === 'daily_token_limit');
    return hit
        ? '<p class="monitor-warning">今日 AI 用量已达每日上限，本次改用可解释规则判定；可在配置页调高“每日 token 上限”，或明天再试。</p>'
        : '';
}

function renderLotteryUser(item) {
    const profile = item.profile || {};
    const classification = item.classification || 'indeterminate';
    const suspicious = classification === 'suspicious';
    const indeterminate = classification === 'indeterminate';
    const stateClass = suspicious ? 'is-suspicious' : (indeterminate ? 'is-indeterminate' : 'is-real');
    const stateText = suspicious ? '疑似抽奖号' : (indeterminate ? '资料不足' : '真人候选');
    // 后端保证 analysis_text 为自然语言；兼容旧响应时只提取文本，不渲染对象/JSON。
    const rawReasons = Array.isArray(item.reasons) ? item.reasons : [item.reasons];
    const textReasons = rawReasons
        .flatMap(value => {
            if (typeof value === 'string') {
                try {
                    const parsed = JSON.parse(value);
                    return typeof parsed === 'object' ? (parsed.reasons || parsed.reason || parsed.analysis || []) : [value];
                } catch (_) {
                    return [value];
                }
            }
            return typeof value === 'object' && value !== null
                ? (value.reasons || value.reason || value.analysis || [])
                : [value];
        })
        .filter(value => typeof value === 'string' && value.trim())
        .join('；');
    const analysis = String(item.analysis_text || textReasons || '暂无运营分析').slice(0, 100);
    return `
        <article class="lottery-user-card ${stateClass}">
            <div class="lottery-user-heading">
                <strong>${escapeHtml(profile.name || `UID ${item.uid}`)}</strong>
                <span>${stateText}</span>
            </div>
            <div class="lottery-user-metadata">${renderLotteryMetadata({ ...profile, ...item })}</div>
            <p>UID ${escapeHtml(item.uid)} · 投稿 ${knownNumeric(profile.video_count)}</p>
            <p>近期活动 ${knownNumeric(profile.recent_activity_count)} · 抽奖转发占比 ${knownRatioPercent(profile.lottery_repost_ratio)}</p>
            <p class="lottery-reasons">${escapeHtml(analysis)}</p>
            <small>${item.confidence === null || item.confidence === undefined ? '置信度未评估' : `置信度 ${Math.round(Number(item.confidence) * 100)}%`} · ${item.source === 'llm' ? 'AI受限数据判定' : (item.source === 'evidence_gate' ? '证据不足' : '可解释规则兜底')}${item.fallback_reason === 'daily_token_limit' ? '（AI 每日上限）' : ''}</small>
        </article>`;
}

// 质量感知的数值展示：空/布尔/非法显示“未知”，真实 0 照常显示 0（规格 §7.1）。
function knownNumeric(value, suffix = '') {
    if (value === null || value === undefined || value === '') return '未知';
    if (typeof value === 'boolean') return '未知';
    const n = Number(value);
    return Number.isFinite(n) ? `${n}${suffix}` : '未知';
}

// 比例值先判 null 再乘 100，避免 Number(null)=0 伪装成 0%（规格 §7.1）。
function knownRatioPercent(value) {
    if (value === null || value === undefined || value === '' || typeof value === 'boolean') return '未知';
    const n = Number(value);
    return Number.isFinite(n) ? `${(n * 100).toFixed(0)}%` : '未知';
}

// ============ 后台任务找回（页面等待超时后任务可能仍在运行） ============
// 每类任务对应的会话存储键、触发按钮与“继续查看”文案。
const LOTTERY_ACTIVE_TASKS = {
    filter: { storageKey: 'fishtool.lottery.activeTask.filter', buttonId: 'lottery-filter-button', resumeLabel: '继续查看筛选进度', cancelId: 'lottery-filter-cancel', resultId: 'lottery-filter-result' },
    draw: { storageKey: 'fishtool.lottery.activeTask.draw', buttonId: 'lottery-preview-button', resumeLabel: '继续查看抽奖进度', cancelId: 'lottery-draw-cancel', resultId: 'lottery-draw-result' },
};
// 取消后的统一提示：说明已采集数据会保留复用，避免用户误以为白跑。
const LOTTERY_CANCELLED_NOTICE = '<p class="analysis-notice" role="status">任务已取消。已采集的评论与用户资料会保留，下次发起时可直接复用。</p>';
// sessionStorage 在隐私模式 / 被禁用时会抛错，保留内存兜底，保证本页内仍可继续查看。
const lotteryActiveTaskMemory = {};

// 读取某类仍在后台运行的任务 ID：内存兜底 -> 会话存储，没有则返回空串。
function lotteryReadActiveTask(kind) {
    if (lotteryActiveTaskMemory[kind]) return lotteryActiveTaskMemory[kind];
    try {
        return window.sessionStorage ? (window.sessionStorage.getItem(LOTTERY_ACTIVE_TASKS[kind].storageKey) || '') : '';
    } catch (error) {
        return '';  // 存储不可用：静默降级，仅内存生效
    }
}

// 记录或清除某类活动任务 ID（传空值即清除），并同步按钮文案。
function lotteryWriteActiveTask(kind, taskId) {
    lotteryActiveTaskMemory[kind] = taskId || '';
    try {
        if (window.sessionStorage) {
            if (taskId) window.sessionStorage.setItem(LOTTERY_ACTIVE_TASKS[kind].storageKey, taskId);
            else window.sessionStorage.removeItem(LOTTERY_ACTIVE_TASKS[kind].storageKey);
        }
    } catch (error) {
        // 忽略：持久化失败不影响本页继续查看
    }
    lotterySyncTaskButton(kind);
}

// 有活动任务时按钮变为“继续查看”，否则恢复原文案。
function lotterySyncTaskButton(kind) {
    const button = document.getElementById(LOTTERY_ACTIVE_TASKS[kind].buttonId);
    if (!button) return;
    if (!button.dataset.idleLabel) button.dataset.idleLabel = button.textContent;
    button.textContent = lotteryReadActiveTask(kind) ? LOTTERY_ACTIVE_TASKS[kind].resumeLabel : button.dataset.idleLabel;
}

// 轮询达到页面等待上限时，提示任务仍在后台运行，并给出继续查看与取消入口。
function renderLotteryTaskStillRunning(kind, elementId) {
    const resumeHandler = kind === 'filter' ? 'startRealUserFilter()' : 'previewLotteryDraw()';
    // 处理函数按 kind 取固定字面量，不把变量插进内联事件的 JS 字符串（与 PR-04 的内联事件规则一致）。
    const cancelHandler = kind === 'filter' ? "cancelLotteryTask('filter')" : "cancelLotteryTask('draw')";
    document.getElementById(elementId).innerHTML = `
        <div class="analysis-notice" role="status">
            <p>任务仍在后台运行，页面已暂停等待。后台完成后可继续查看进度和结果，无需重新发起。</p>
            <button class="btn btn-secondary" type="button" onclick="${resumeHandler}">${LOTTERY_ACTIVE_TASKS[kind].resumeLabel}</button>
            <button class="btn btn-secondary" type="button" onclick="${cancelHandler}">取消任务</button>
        </div>`;
}

// 轮询期间在触发按钮旁显示「取消任务」；不改公共 showLoading，结果区每次轮询重绘也不会冲掉它。
function lotteryShowCancelButton(kind, visible) {
    const config = LOTTERY_ACTIVE_TASKS[kind];
    const existing = document.getElementById(config.cancelId);
    if (!visible) {
        if (existing) existing.remove();
        return;
    }
    if (existing) return;
    const trigger = document.getElementById(config.buttonId);
    if (!trigger) return;
    const cancelButton = document.createElement('button');
    cancelButton.id = config.cancelId;
    cancelButton.type = 'button';
    cancelButton.className = 'btn btn-secondary';
    cancelButton.textContent = '取消任务';
    cancelButton.addEventListener('click', () => cancelLotteryTask(kind));
    trigger.insertAdjacentElement('afterend', cancelButton);
}

// 二次确认后取消后台任务：成功或任务已结束都清掉活动任务，避免按钮一直停在「继续查看」。
async function cancelLotteryTask(kind) {
    const taskId = lotteryReadActiveTask(kind);
    if (!taskId) return;
    const confirmed = await showAppConfirm('确定要取消这个任务吗？已采集的评论与用户资料会保留，下次发起时可直接复用。', {
        title: '取消任务',
        confirmText: '取消任务',
        cancelText: '继续运行',
        danger: true,
    });
    if (!confirmed) return;
    try {
        await apiRequest(`/lottery/tasks/${encodeURIComponent(taskId)}/cancel`, { method: 'POST' }, false);
        lotteryWriteActiveTask(kind, '');
        lotteryShowCancelButton(kind, false);
        document.getElementById(LOTTERY_ACTIVE_TASKS[kind].resultId).innerHTML = LOTTERY_CANCELLED_NOTICE;
    } catch (error) {
        // 取消失败时重新查询任务：已不存在或已结束（404 / 409 的情形）就不再保留活动任务，
        // 仍在运行（如网络抖动）则保留，用户可再次取消或继续查看。
        if (!await lotteryTaskStillRunning(taskId)) {
            lotteryWriteActiveTask(kind, '');
            lotteryShowCancelButton(kind, false);
        }
        showAppAlert(`取消失败：${error.message}`);
    }
}

// 查询任务是否仍在运行；查询失败（任务不存在或服务已重启）视为不在运行。
async function lotteryTaskStillRunning(taskId) {
    try {
        const response = await apiRequest(`/lottery/tasks/${encodeURIComponent(taskId)}`, {}, false);
        return (response.data || {}).status === 'running';
    } catch (error) {
        return false;
    }
}

// 统一处理筛选/抽奖任务错误：仍在运行则保留任务 ID，其余情况视为结束并清除。
function handleLotteryTaskError(kind, error, elementId, failurePrefix) {
    lotteryShowCancelButton(kind, false);
    if (error.code === 'TASK_STILL_RUNNING') {
        renderLotteryTaskStillRunning(kind, elementId);
        return;
    }
    if (error.code === 'TASK_CANCELLED') {
        lotteryWriteActiveTask(kind, '');
        document.getElementById(elementId).innerHTML = LOTTERY_CANCELLED_NOTICE;
        return;
    }
    if (error.code === 'TASK_INTERRUPTED') {
        // 保留活动任务，用户确认后才续跑（会消耗请求配额与 token），已完成部分由后端缓存跳过。
        renderLotteryTaskInterrupted(kind, elementId, error.message);
        return;
    }
    lotteryWriteActiveTask(kind, '');
    document.getElementById(elementId).innerHTML = `<p class="analysis-error">${failurePrefix}：${escapeHtml(error.message)}</p>`;
}

// 服务重启打断的任务：提供「继续执行」与「取消任务」两个入口。
function renderLotteryTaskInterrupted(kind, elementId, message) {
    // 处理函数按 kind 取固定字面量，不把变量插进内联事件的 JS 字符串（与 PR-04 的内联事件规则一致）。
    const resumeHandler = kind === 'filter' ? "resumeLotteryTask('filter')" : "resumeLotteryTask('draw')";
    const cancelHandler = kind === 'filter' ? "cancelLotteryTask('filter')" : "cancelLotteryTask('draw')";
    document.getElementById(elementId).innerHTML = `
        <div class="analysis-notice" role="status">
            <p>${escapeHtml(message || '服务重启，任务已中断')}</p>
            <button class="btn btn-primary" type="button" onclick="${resumeHandler}">继续执行</button>
            <button class="btn btn-secondary" type="button" onclick="${cancelHandler}">取消任务</button>
        </div>`;
}

// 继续执行已中断任务：后端沿用原句柄与原参数，前端接着轮询同一个任务。
async function resumeLotteryTask(kind) {
    const taskId = lotteryReadActiveTask(kind);
    if (!taskId) return;
    try {
        const started = await apiRequest(`/lottery/tasks/${encodeURIComponent(taskId)}/resume`, { method: 'POST' }, false);
        // 后端若发现同参任务已在运行，会返回那个任务的 ID。
        if (started.task_id && started.task_id !== taskId) lotteryWriteActiveTask(kind, started.task_id);
    } catch (error) {
        // 任务已结束或已过期：不再保留活动任务，提示用户重新发起。
        lotteryWriteActiveTask(kind, '');
        document.getElementById(LOTTERY_ACTIVE_TASKS[kind].resultId).innerHTML = `<p class="analysis-error">继续执行失败：${escapeHtml(error.message)}</p>`;
        return;
    }
    // 复用既有入口：有活动任务时它们只轮询、不新建任务。
    if (kind === 'filter') return startRealUserFilter();
    return resumeLotteryDraw();
}

// 页面就绪后按会话中记录的活动任务恢复按钮文案。
window.addEventListener('DOMContentLoaded', () => {
    Object.keys(LOTTERY_ACTIVE_TASKS).forEach(lotterySyncTaskButton);
});

// ============ 视频评论采集方式（常规 / 楼中楼） ============
// 两种方式只对视频生效；动态链接一律走动态评论接口，选择栏置灰并提示。
const LOTTERY_COMMENT_MODE_HINTS = {
    standard: '读取公开评论区，近 10 分钟内有完整快照时直接复用；楼中楼回复可能不全。',
    up_fulllist: '读取创作中心评论管理列表，包含全部楼中楼；需在 FishTool 登录该视频的发布者账号，每次实时采集，评论多时耗时较长。',
    dynamic: '动态链接只走动态评论接口，此选项仅对视频生效。',
};

/** 输入是否像动态链接（t.bilibili.com / opus / dynamic）；BV 号与视频链接返回 false。 */
function isLotteryDynamicInput(value) {
    const text = String(value || '').trim();
    if (!text || /BV[0-9A-Za-z]{10}/i.test(text)) return false;
    return /t\.bilibili\.com|\/opus\/|\/dynamic\/|^\d{6,}$/i.test(text);
}

/** 读取某张卡片当前的视频评论采集方式，缺省为常规。 */
function getLotteryCommentMode(prefix) {
    const value = document.getElementById(`${prefix}-comment-mode`)?.value;
    return value === 'up_fulllist' ? 'up_fulllist' : 'standard';
}

/** 根据目标类型与所选方式刷新选择栏状态和提示文案。 */
function syncLotteryCommentMode(prefix) {
    const select = document.getElementById(`${prefix}-comment-mode`);
    const hint = document.getElementById(`${prefix}-comment-mode-hint`);
    if (!select) return;
    const dynamic = isLotteryDynamicInput(document.getElementById(`${prefix}-target`)?.value);
    select.disabled = dynamic;
    if (hint) hint.textContent = LOTTERY_COMMENT_MODE_HINTS[dynamic ? 'dynamic' : getLotteryCommentMode(prefix)];
}

/** 当前目标与方式对应的采集说明，用于确认弹窗与加载提示。 */
function describeLotteryCollection(prefix, target) {
    if (isLotteryDynamicInput(target)) {
        return '确认后将优先复用近期完整的动态评论快照；没有时启动低频采集。';
    }
    if (getLotteryCommentMode(prefix) === 'up_fulllist') {
        return '确认后将通过评论管理接口实时读取全部评论（含楼中楼），需当前登录账号是视频发布者。';
    }
    return '确认后将优先复用近期完整的本地评论；没有时启动低频采集。';
}

/** 结果条里的数据来源标签。 */
function lotteryDataSourceLabel(result) {
    if (result.data_source === 'local') return '本地数据复用';
    return result.comment_mode === 'up_fulllist' ? '评论管理接口实时采集' : '现有爬虫采集';
}

['lottery-filter', 'lottery-draw'].forEach(prefix => {
    document.getElementById(`${prefix}-target`)?.addEventListener('input', () => syncLotteryCommentMode(prefix));
    syncLotteryCommentMode(prefix);
});

/** 将「真人筛选」的目标 BV 与采集方式同步到下方「评论区随机抽奖」，避免重复输入。 */
function syncLotteryTargetToDraw() {
    const srcTarget = document.getElementById('lottery-filter-target');
    const dstTarget = document.getElementById('lottery-draw-target');
    const srcMode = document.getElementById('lottery-filter-comment-mode');
    const dstMode = document.getElementById('lottery-draw-comment-mode');
    const realOnly = document.getElementById('lottery-real-only');
    const indet = document.getElementById('lottery-include-indeterminate');
    const val = srcTarget ? srcTarget.value.trim() : '';
    if (!val) {
        showAppAlert('请先在上方填写视频 BV 号或动态链接');
        return;
    }
    if (dstTarget) dstTarget.value = val;
    if (srcMode && dstMode) dstMode.value = srcMode.value;
    if (realOnly) realOnly.checked = true;
    if (indet) indet.disabled = false;
    syncLotteryCommentMode('lottery-draw');
    document.querySelector('.lottery-draw-card')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    if (typeof showToast === 'function') showToast('已同步目标并勾选“仅保留真人判定候选”', { level: 'info', title: '抽奖工具' });
}

/** 启动评论区全用户筛选并持续展示采集与 AI 阶段进度；已有后台任务时继续查看该任务。 */
async function startRealUserFilter() {
    const target = document.getElementById('lottery-filter-target')?.value.trim();
    const button = document.getElementById('lottery-filter-button');
    let taskId = lotteryReadActiveTask('filter');
    if (!taskId && !target) return showAppAlert('请先输入视频 BV 号或动态完整链接');
    button.disabled = true;
    showLoading('lottery-filter-result', {
        message: taskId ? '正在继续查看后台筛选任务' : `正在建立筛选任务。${describeLotteryCollection('lottery-filter', target)}`,
    });
    try {
        if (!taskId) {
            const started = await apiRequest('/lottery/filter/tasks', {
                method: 'POST',
                body: JSON.stringify({
                    target,
                    focus_template: getLotteryFocusTemplate(),
                    comment_mode: getLotteryCommentMode('lottery-filter'),
                }),
            });
            taskId = started.task_id;
            lotteryWriteActiveTask('filter', taskId);
        }
        lotteryShowCancelButton('filter', true);
        const result = await pollTask(`/lottery/tasks/${encodeURIComponent(taskId)}`, 'lottery-filter-result');
        lotteryShowCancelButton('filter', false);
        lotteryWriteActiveTask('filter', '');
        const realUsers = Array.isArray(result.real_users) ? result.real_users : [];
        const suspiciousUsers = Array.isArray(result.suspicious_users) ? result.suspicious_users : [];
        const indeterminateUsers = Array.isArray(result.indeterminate_users) ? result.indeterminate_users : [];
        document.getElementById('lottery-filter-result').innerHTML = `
            ${renderLotteryDailyLimitNotice([...realUsers, ...suspiciousUsers, ...indeterminateUsers])}
            <div class="lottery-summary-strip">
                <span>评论 ${Number(result.comment_count) || 0}</span>
                <span>用户 ${Number(result.user_count) || 0}</span>
                <span>真人 ${realUsers.length}</span>
                <span>疑似 ${suspiciousUsers.length}</span>
                <span>未知 ${indeterminateUsers.length}</span>
                <span>${lotteryDataSourceLabel(result)}</span>
            </div>
            <div class="lottery-result-columns">
                <section><h3>真人候选</h3>${realUsers.map(renderLotteryUser).join('') || '<p class="card-empty">暂无真人候选</p>'}</section>
                <section><h3>疑似抽奖号</h3>${suspiciousUsers.map(renderLotteryUser).join('') || '<p class="card-empty">暂无疑似账号</p>'}</section>
                <section><h3>资料不足</h3>${indeterminateUsers.map(renderLotteryUser).join('') || '<p class="card-empty">暂无未知账号</p>'}</section>
            </div>`;
    } catch (error) {
        handleLotteryTaskError('filter', error, 'lottery-filter-result', '筛选失败');
    } finally {
        button.disabled = false;
    }
}

/** 针对单 UID 执行画像采集和强制模板注入分析。 */
async function quickFilterUser() {
    const uid = Number(document.getElementById('lottery-quick-uid')?.value);
    const button = document.getElementById('lottery-quick-button');
    if (!Number.isInteger(uid) || uid <= 0) return showAppAlert('请输入有效的用户 UID');
    button.disabled = true;
    showLoading('lottery-quick-result', {
        message: '正在核验该 UID 的等级、公开活动和抽奖转发特征，随后交给 AI 受限判定',
    });
    try {
        const response = await apiRequest('/lottery/quick-filter', {
            method: 'POST',
            body: JSON.stringify({ uid, focus_template: getLotteryFocusTemplate() }),
        });
        const data = response.data || {};
        document.getElementById('lottery-quick-result').innerHTML = renderLotteryUser({
            ...(data.assessment || {}), profile: data.profile || {},
        });
    } catch (error) {
        document.getElementById('lottery-quick-result').innerHTML = `<p class="analysis-error">快速筛选失败：${escapeHtml(error.message)}</p>`;
    } finally {
        button.disabled = false;
    }
}

/** 一键校验当前中奖名单，并路由到随机抽奖中奖名单区域。 */
async function verifyLotteryWinners() {
    // 先校验是否有中奖名单，再切换页面：
    // 桌面端启动探针会点击该按钮，若先 navigateTo('lottery') 会把默认页带到抽奖工具。
    if (!currentLotteryWinners.length) return showAppAlert('请先进行抽奖！');
    navigateTo('lottery');
    const resultHost = document.getElementById('lottery-winner-verification-result');
    const drawCard = document.querySelector('.lottery-draw-card');
    const button = document.getElementById('lottery-verify-winners-button');
    drawCard?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    button.disabled = true;
    showLoading('lottery-winner-verification-result', {
        message: '正在优先检索本地画像，缺失用户将通过低频 B 站请求补齐后交给 AI 校验',
    });
    try {
        const response = await apiRequest('/lottery/verify-winners', {
            method: 'POST',
            body: JSON.stringify({ winners: currentLotteryWinners, focus_template: getLotteryFocusTemplate() }),
        });
        renderVerifyWinnersResult(response.data || {}, resultHost);
    } catch (error) {
        resultHost.innerHTML = `<p class="analysis-error">中奖名单校验失败：${escapeHtml(error.message)}</p>`;
    } finally {
        button.disabled = false;
    }
}

// 渲染中奖名单 AI 真人校验结果：汇总条 + 真人/疑似两栏。
function renderVerifyWinnersResult(data, resultHost) {
    const results = Array.isArray(data.results) ? data.results : [];
    resultHost.innerHTML = `
        ${renderLotteryDailyLimitNotice(results)}
        <div class="lottery-summary-strip">
            <span>中奖 ${Number(data.winner_count) || 0}</span>
            <span>真人 ${Number(data.real_count) || 0}</span>
            <span>疑似 ${Number(data.suspicious_count) || 0}</span>
            <span>未知 ${Number(data.indeterminate_count) || 0}</span>
            <span>本地画像 ${Number(data.local_count) || 0}</span>
            <span>在线补取 ${Number(data.fetched_count) || 0}</span>
        </div>
        <section class="lottery-winner-section">
            <h3>中奖名单 AI 真人校验</h3>
            <div class="lottery-result-columns">
                <section><h3>真人候选</h3>${results.filter(item => item.classification === 'real').map(renderLotteryUser).join('') || '<p class="card-empty">暂无真人候选</p>'}</section>
                <section><h3>疑似抽奖号</h3>${results.filter(item => item.classification === 'suspicious').map(renderLotteryUser).join('') || '<p class="card-empty">暂无疑似账号</p>'}</section>
                <section><h3>资料不足</h3>${results.filter(item => item.classification === 'indeterminate').map(renderLotteryUser).join('') || '<p class="card-empty">暂无未知账号</p>'}</section>
            </div>
        </section>`;
}

/** 使用项目统一暖色弹窗询问是否确认开始抽奖。 */
function confirmLotteryTarget(metadata, collectionNote) {
    return new Promise(resolve => {
        const { backdrop, confirm } = buildLotteryConfirmModal(metadata, resolve, collectionNote);
        confirm.focus();
    });
}

// 构建抽奖确认弹窗，点击确认/取消/遮罩都会结束 Promise。
function buildLotteryConfirmModal(metadata, resolve, collectionNote) {
    const backdrop = document.createElement('div');
    backdrop.className = 'app-modal-backdrop';
    backdrop.setAttribute('role', 'dialog');
    backdrop.setAttribute('aria-modal', 'true');
    const modal = document.createElement('div');
    modal.className = 'app-modal lottery-confirm-modal';
    const title = document.createElement('h3');
    title.textContent = '确认抽奖内容';
    const copy = document.createElement('p');
    copy.textContent = `标题：${metadata.title}\n发布者：${metadata.author}\n\n${collectionNote || '确认后将优先复用本地评论；仅在无缓存时启动低频采集。'}`;
    const actions = document.createElement('div');
    actions.className = 'lottery-modal-actions';
    const cancel = document.createElement('button');
    cancel.className = 'btn btn-secondary';
    cancel.textContent = '返回检查';
    const confirm = document.createElement('button');
    confirm.className = 'btn btn-primary';
    confirm.textContent = '确认开始';
    actions.append(cancel, confirm);
    modal.append(title, copy, actions);
    backdrop.append(modal);
    // 经统一入口挂载：按 Esc、切换页面或挂载新弹窗时，按“取消”结束 Promise，调用方不会一直等待。
    let result = false;
    const close = mountAppModal(backdrop, () => resolve(result));
    const finish = value => { result = value; close(); };
    cancel.addEventListener('click', () => finish(false));
    confirm.addEventListener('click', () => finish(true));
    backdrop.addEventListener('click', event => { if (event.target === backdrop) finish(false); });
    return { backdrop, confirm };
}

/** 将评论时间格式化为候选卡片中的紧凑日期时间。 */
function formatLotteryCommentTime(value) {
    if (!value) return '时间未知';
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? '时间未知' : parsed.toLocaleString('zh-CN', { hour12: false });
}

/** 渲染等级、会员和评论时间的圆角矩形字段徽标。 */
function renderLotteryMetadata(user) {
    const numericLevel = Number(user.level);
    const hasKnownLevel = user.level !== null && user.level !== undefined && Number.isInteger(numericLevel) && numericLevel >= 0 && numericLevel <= 6;
    const level = hasKnownLevel ? numericLevel : null;
    const vipType = Number(user.vip_type || 0);
    const vipText = user.vip_label || (vipType === 2 ? '年度大会员' : (user.is_vip === true ? '大会员' : (user.is_vip === false ? '非会员' : '会员未知')));
    const vipClass = vipType === 2 ? 'annual' : (user.is_vip === true ? 'active' : 'none');
    const vipSymbol = vipType === 2 ? '◆' : (user.is_vip === true ? '♦' : '◇');
    const commentTime = formatLotteryCommentTime(user.ctime);
    return `<span class="lottery-user-icons">
        <span class="lottery-meta-icon level level-${level ?? 0}" title="用户等级">Lv${level ?? '?'}</span>
        <span class="lottery-meta-icon vip ${vipClass}" title="${escapeHtml(vipText)}"><span aria-hidden="true">${vipSymbol}</span>${escapeHtml(vipText)}</span>
        <time class="lottery-meta-icon time" title="评论发布时间"><span aria-hidden="true">◷</span>${escapeHtml(commentTime)}</time>
    </span>`;
}

/** 渲染随机抽奖候选用户，昵称后展示等级、会员与评论时间图标。 */
function renderLotteryCandidate(candidate) {
    return `<article class="lottery-candidate-row">
        <div class="lottery-candidate-name"><strong>${escapeHtml(candidate.uname || `UID ${candidate.uid}`)}</strong>${renderLotteryMetadata(candidate)}</div>
        <span>UID ${escapeHtml(candidate.uid)}</span>
        <p>${escapeHtml(candidate.content || '无评论内容')}</p>
    </article>`;
}

/** 读取并校验抽奖筛选条件。 */
function getLotteryDrawFilters() {
    const dateStart = document.getElementById('lottery-date-start')?.value || null;
    const dateEnd = document.getElementById('lottery-date-end')?.value || null;
    if (dateStart && dateEnd && dateStart > dateEnd) throw new Error('评论开始日期不能晚于结束日期');
    const levelValue = document.getElementById('lottery-min-level')?.value ?? '';
    return {
        real_only: Boolean(document.getElementById('lottery-real-only')?.checked),
        include_indeterminate: Boolean(document.getElementById('lottery-include-indeterminate')?.checked),
        focus_template: getLotteryFocusTemplate(),
        vip_only: Boolean(document.getElementById('lottery-vip-only')?.checked),
        min_level: levelValue === '' ? null : Number(levelValue),
        date_start: dateStart,
        date_end: dateEnd,
    };
}

/** 读取标题与发布者，得到明确确认后才创建抽奖任务；已有后台抽奖任务时继续查看该任务。 */
async function previewLotteryDraw() {
    if (lotteryReadActiveTask('draw')) return resumeLotteryDraw();
    const target = document.getElementById('lottery-draw-target')?.value.trim();
    const winnerCount = Number(document.getElementById('lottery-winner-count')?.value);
    const uniqueUsers = Boolean(document.getElementById('lottery-unique-users')?.checked);
    let filters;
    try {
        filters = getLotteryDrawFilters();
        filters.comment_mode = getLotteryCommentMode('lottery-draw');
    } catch (error) {
        return showAppAlert(error.message);
    }
    const button = document.getElementById('lottery-preview-button');
    if (!target) return showAppAlert('请先输入视频 BV 号或动态完整链接');
    if (!Number.isInteger(winnerCount) || winnerCount < 1 || winnerCount > 100) return showAppAlert('中奖人数须为 1 至 100');
    button.disabled = true;
    document.getElementById('lottery-preview-result').innerHTML = '<span class="mini-spinner"></span><span>正在读取标题与发布者，帮你排除输错内容的风险...</span>';
    try {
        const response = await apiRequest('/lottery/preview', { method: 'POST', body: JSON.stringify({ target }) });
        const metadata = response.data || {};
        document.getElementById('lottery-preview-result').innerHTML = `
            <strong>${escapeHtml(metadata.title || '未获取到标题')}</strong>
            <span>发布者：${escapeHtml(metadata.author || '未知')}</span>`;
        if (!await confirmLotteryTarget(metadata, describeLotteryCollection('lottery-draw', target))) return;
        await runLotteryDraw(target, winnerCount, uniqueUsers, filters);
    } catch (error) {
        handleLotteryTaskError('draw', error, 'lottery-draw-result', '抽奖准备失败');
    } finally {
        button.disabled = false;
    }
}

/** 继续查看仍在后台运行的抽奖任务，不重新确认、也不重新创建任务。 */
async function resumeLotteryDraw() {
    const button = document.getElementById('lottery-preview-button');
    button.disabled = true;
    showLoading('lottery-draw-result', { message: '正在继续查看后台抽奖任务' });
    try {
        await pollLotteryDraw(lotteryReadActiveTask('draw'));
    } catch (error) {
        handleLotteryTaskError('draw', error, 'lottery-draw-result', '抽奖失败');
    } finally {
        button.disabled = false;
    }
}

/** 创建随机抽奖任务并渲染中奖名单。 */
async function runLotteryDraw(target, winnerCount, uniqueUsers, filters) {
    showLoading('lottery-draw-result', {
        message: filters.comment_mode === 'up_fulllist' && !isLotteryDynamicInput(target)
            ? '正在通过评论管理接口读取全部评论（含楼中楼），评论较多时需要几分钟'
            : '正在检索工具箱本地目录与数据库，找不到可复用评论后才会启动爬虫',
    });
    const started = await apiRequest('/lottery/draw/tasks', {
        method: 'POST',
        body: JSON.stringify({ target, winner_count: winnerCount, unique_users: uniqueUsers, ...filters }),
    });
    lotteryWriteActiveTask('draw', started.task_id);
    await pollLotteryDraw(started.task_id);
}

/** 轮询抽奖任务直至结束，成功后清除活动任务并渲染中奖名单。 */
async function pollLotteryDraw(taskId) {
    lotteryShowCancelButton('draw', true);
    const result = await pollTask(`/lottery/tasks/${encodeURIComponent(taskId)}`, 'lottery-draw-result');
    lotteryShowCancelButton('draw', false);
    lotteryWriteActiveTask('draw', '');
    const winners = Array.isArray(result.winners) ? result.winners : [];
    currentLotteryWinners = winners.map(winner => ({ ...winner }));
    document.getElementById('lottery-winner-verification-result').innerHTML = '';
    renderLotteryDrawResult(result);
}

// 渲染抽奖结果：候选/排除汇总条 + 候选列表 + 中奖名单。
function renderLotteryDrawResult(result) {
    const winners = Array.isArray(result.winners) ? result.winners : [];
    const candidates = Array.isArray(result.candidates) ? result.candidates : [];
    const excluded = result.excluded || {};
    const realFilter = result.real_filter || {};
    const realStats = realFilter.stats || {};
    // 关闭 UID 去重时候选按评论计，单列去重后人数；两者相同（已去重或每人一条）时不重复显示。
    const candidateCount = Number(result.candidate_count) || 0;
    const uniqueCandidateCount = Number(result.unique_candidate_count ?? result.candidate_count) || 0;
    const realFilterSummary = realFilter.enabled
        ? `<span>真人 ${Number(realStats.real) || 0}</span><span>非真人 ${Number(realStats.non_real) || 0}</span><span>未知 ${Number(realStats.indeterminate) || 0}（${realFilter.indeterminate_policy === 'include' ? '已保留' : '已排除'}）</span>`
        : '<span>真人筛选未启用</span>';
    document.getElementById('lottery-draw-result').innerHTML = `
        <div class="lottery-summary-strip">
            <span>候选 ${candidateCount} 条评论</span>
            ${uniqueCandidateCount !== candidateCount ? `<span>去重后 ${uniqueCandidateCount} 人</span>` : ''}
            <span>等级排除 ${Number(excluded.level) || 0}</span>
            <span>会员排除 ${Number(excluded.vip) || 0}</span>
            <span>日期排除 ${Number(excluded.date) || 0}</span>
            ${realFilterSummary}
            <span>${lotteryDataSourceLabel(result)}</span>
        </div>
        <section class="lottery-candidate-section">
            <h3>候选用户</h3>
            <div class="lottery-candidate-list">${candidates.map(renderLotteryCandidate).join('') || '<p class="card-empty">暂无符合条件的候选用户</p>'}</div>
        </section>
        <section class="lottery-winner-section">
            <h3>中奖名单</h3>
            <div class="lottery-winner-grid">${winners.map((winner, index) => `
                <article class="lottery-winner-card">
                    <span class="winner-rank">${index + 1}</span>
                    <div><div class="lottery-candidate-name"><strong>${escapeHtml(winner.uname || `UID ${winner.uid}`)}</strong>${renderLotteryMetadata(winner)}</div>
                    <p>UID ${escapeHtml(winner.uid)}</p>
                    <blockquote>${escapeHtml(winner.content || '无评论内容')}</blockquote></div>
                </article>`).join('')}</div>
        </section>`;
}

// ============ 统一悬停光晕与弹窗 ============
const GLOW_SELECTOR = [
    '.card',
    '.section',
    '.comment-dashboard',
    '.metric-item',
    '.chart-panel',
    '.voice-module',
    '.voice-item',
    '.result-area',
    '.logs-area',
    '.raw-output-details',
    '.analysis-notice',
    '.analysis-error',
    '.diagnosis-dashboard',
    '.diagnosis-score',
    '.diagnosis-detail-card',
    '.ai-research-card',
    '.account-tag-cloud-card',
    '.resident-monitor-card',
    '.lottery-user-card',
    '.lottery-candidate-row',
    '.lottery-winner-card'
].join(', ');