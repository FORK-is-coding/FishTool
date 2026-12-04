// ===== app.ui.js —— 拆分自 app.js（UI：悬停光晕 / 弹窗 / 常驻监控 / 页面初始化），原始行 L1926-L2140 =====

// ============ 浮层统一收口 ============
// 页面上同一时刻只保留一个 .app-modal-backdrop。所有弹窗都经 mountAppModal 挂载，
// 关闭统一走 closeAppModal：执行该弹窗自己的关闭回调（例如抽奖确认要 resolve(false)），
// 再把焦点还给打开前的元素。Esc、切换页面都复用这一入口。
let appModalClose = null;

/**
 * 挂载一个应用弹窗，并登记它的关闭回调。
 * @param {HTMLElement} backdrop 弹窗遮罩元素（含弹窗本体）。
 * @param {() => void} [onClose] 关闭时执行的业务回调。
 * @returns {() => void} 关闭该弹窗的函数。
 */
function mountAppModal(backdrop, onClose) {
    closeAppModal();
    const returnFocus = document.activeElement;
    let closed = false;
    const close = () => {
        if (closed) return;
        closed = true;
        if (appModalClose === close) appModalClose = null;
        backdrop.remove();
        if (onClose) onClose();
        if (returnFocus && typeof returnFocus.focus === 'function' && document.contains(returnFocus)) returnFocus.focus();
    };
    appModalClose = close;
    document.body.append(backdrop);
    return close;
}

/** 关闭当前弹窗；没有弹窗时什么也不做。 */
function closeAppModal() {
    if (appModalClose) appModalClose();
    // 兜底：清理未经 mountAppModal 挂载的遗留遮罩。
    document.querySelectorAll('.app-modal-backdrop').forEach(node => node.remove());
}

/** 关闭所有浮层：应用弹窗与热点页账号抽屉。切换页面、按 Esc 时调用。 */
function closeAllOverlays() {
    closeAppModal();
    if (typeof closeHotspotDrawer === 'function') closeHotspotDrawer();
}

document.addEventListener('keydown', event => {
    if (event.key === 'Escape' || event.key === 'Esc') closeAllOverlays();
});

/**
 * 为单个卡片绑定鼠标光晕坐标更新。
 * @param {HTMLElement} card 需要响应光标位置的卡片元素。
 * @returns {void}
 */
function bindGlowCard(card) {
    if (card.dataset.glowBound === 'true') return;
    card.dataset.glowBound = 'true';

    let frameId = 0;
    let pointer = null;

    card.addEventListener('mousemove', event => {
        pointer = { clientX: event.clientX, clientY: event.clientY };
        if (frameId) return;

        // 每帧最多写入一次 CSS 变量，避免 mousemove 高频触发布局计算。
        frameId = window.requestAnimationFrame(() => {
            frameId = 0;
            if (!pointer) return;
            const rect = card.getBoundingClientRect();
            card.style.setProperty('--x', `${pointer.clientX - rect.left}px`);
            card.style.setProperty('--y', `${pointer.clientY - rect.top}px`);
        });
    }, { passive: true });

    card.addEventListener('mouseleave', () => {
        pointer = null;
        card.style.removeProperty('--x');
        card.style.removeProperty('--y');
    });
}

/**
 * 扫描指定根节点内的卡片并绑定光晕，兼容接口动态插入的结果卡片。
 * @param {Document|Element} root 扫描起点。
 * @returns {void}
 */
function bindGlowCards(root = document) {
    if (root instanceof Element && root.matches(GLOW_SELECTOR)) {
        bindGlowCard(root);
    }
    root.querySelectorAll?.(GLOW_SELECTOR).forEach(bindGlowCard);
}

/**
 * 打开QQ群邀请弹窗并展示项目内置的群聊图片。
 * 这样图片会随前端静态资源一起打包，不依赖用户桌面上的原始文件。
 * @returns {void}
 */
function showGroupQrModal() {
    const backdrop = document.createElement('div');
    backdrop.className = 'app-modal-backdrop';
    backdrop.setAttribute('role', 'dialog');
    backdrop.setAttribute('aria-modal', 'true');
    backdrop.setAttribute('aria-label', 'QQ群邀请');

    const modal = document.createElement('div');
    modal.className = 'app-modal group-qr-modal';

    const title = document.createElement('h3');
    title.textContent = '加入QQ群';

    const closeButton = document.createElement('button');
    closeButton.className = 'btn btn-primary';
    closeButton.type = 'button';
    closeButton.textContent = '关闭';

    const image = createGroupQrImage(modal, closeButton);

    modal.append(title, image, closeButton);
    backdrop.append(modal);
    // 挂载时会先关闭已有弹窗；点击关闭按钮、遮罩空白处或按 Esc 都会退出。
    const closeModal = mountAppModal(backdrop);
    closeButton.addEventListener('click', closeModal);
    backdrop.addEventListener('click', event => {
        if (event.target === backdrop) closeModal();
    });
    closeButton.focus();
}

// 创建群二维码图片，缺失时保留弹窗主体并给出明确提示。
function createGroupQrImage(modal, closeButton) {
    const image = document.createElement('img');
    image.className = 'group-qr-image';
    // 使用当前页面解析静态目录，兼容 8000 端口根路径和桌面内嵌页面。
    image.src = new URL('static/group-qr.jpg', document.baseURI).href;
    image.alt = 'QQ群聊邀请图片';
    // 图片缺失时保留弹窗主体并给出明确提示，避免资源错误让用户误以为点击无效。
    image.addEventListener('error', () => {
        image.remove();
        const fallback = document.createElement('p');
        fallback.textContent = '群聊图片暂不可用，请检查静态资源目录。';
        modal.insertBefore(fallback, closeButton);
    }, { once: true });
    return image;
}

/**
 * 使用统一配色的大圆角应用弹窗替代浏览器原生提示框。
 * @param {unknown} message 需要展示的提示内容。
 * @returns {void}
 */
function showAppAlert(message) {
    const backdrop = document.createElement('div');
    backdrop.className = 'app-modal-backdrop';
    backdrop.setAttribute('role', 'alertdialog');
    backdrop.setAttribute('aria-modal', 'true');

    const modal = document.createElement('div');
    modal.className = 'app-modal';

    const title = document.createElement('h3');
    title.textContent = String(message).startsWith('错误') ? '操作未完成' : '提示';

    const content = document.createElement('p');
    content.textContent = String(message);

    const closeButton = document.createElement('button');
    closeButton.className = 'btn btn-primary';
    closeButton.textContent = '确定';

    modal.append(title, content, closeButton);
    backdrop.append(modal);
    const closeModal = mountAppModal(backdrop);
    closeButton.addEventListener('click', closeModal);
    backdrop.addEventListener('click', event => {
        if (event.target === backdrop) closeModal();
    });
    closeButton.focus();
}

/**
 * 使用应用弹窗替代浏览器原生 confirm()。
 * 桌面端 QtWebEngine 会把原生 confirm 渲染成 Qt 系统对话框，与面板风格不一致；改用 .app-modal 后双端一致。
 * 按 Esc、点遮罩、切换页面或挂载新弹窗都按「取消」处理，调用方不会一直等待。
 * @param {unknown} message 确认内容。
 * @param {{title?: string, confirmText?: string, cancelText?: string, danger?: boolean}} [options] 标题与按钮文案。
 * @returns {Promise<boolean>} 点「确认」为 true，其余情况为 false。
 */
function showAppConfirm(message, options = {}) {
    const opts = options || {};
    return new Promise(resolve => {
        const backdrop = document.createElement('div');
        backdrop.className = 'app-modal-backdrop';
        backdrop.setAttribute('role', 'alertdialog');
        backdrop.setAttribute('aria-modal', 'true');

        const modal = document.createElement('div');
        modal.className = 'app-modal app-confirm-modal';

        const title = document.createElement('h3');
        title.textContent = String(opts.title || '请确认');

        const content = document.createElement('p');
        content.textContent = String(message);

        const actions = document.createElement('div');
        actions.className = 'app-modal-actions';
        const cancelButton = document.createElement('button');
        cancelButton.type = 'button';
        cancelButton.className = 'btn btn-secondary';
        cancelButton.textContent = String(opts.cancelText || '取消');
        const confirmButton = document.createElement('button');
        confirmButton.type = 'button';
        confirmButton.className = opts.danger ? 'btn btn-danger' : 'btn btn-primary';
        confirmButton.textContent = String(opts.confirmText || '确定');
        actions.append(cancelButton, confirmButton);

        modal.append(title, content, actions);
        backdrop.append(modal);
        let result = false;
        const close = mountAppModal(backdrop, () => resolve(result));
        const finish = value => { result = value; close(); };
        cancelButton.addEventListener('click', () => finish(false));
        confirmButton.addEventListener('click', () => finish(true));
        backdrop.addEventListener('click', event => {
            if (event.target === backdrop) finish(false);
        });
        // 默认焦点放在「取消」：误按回车不会执行不可撤销的操作。
        cancelButton.focus();
    });
}

// ============ 高优先级错误 Toast ============
// 后端 core.toast 通过 /ws 推送 type=toast；这里只负责展示，不反向影响业务流程。
const APP_TOAST_TITLES = { info: '提示', warning: '注意', error: '操作失败' };
const APP_TOAST_MAX = 4;
let appToastSocket = null;
let appToastReconnectTimer = 0;

/**
 * 懒创建 toast 容器，固定右上角并限制最大宽度。
 * @returns {HTMLElement} toast 容器。
 */
function ensureToastStack() {
    let stack = document.getElementById('app-toast-stack');
    if (stack) return stack;
    stack = document.createElement('div');
    stack.id = 'app-toast-stack';
    stack.className = 'app-toast-stack';
    // aria-live 让读屏软件在错误出现时播报，但不抢占当前焦点。
    stack.setAttribute('aria-live', 'polite');
    stack.setAttribute('aria-atomic', 'false');
    document.body.append(stack);
    return stack;
}

/**
 * 展示一条自动消失的 toast；错误按高优先级停留更久。
 * @param {unknown} message 正文。
 * @param {{title?: string, level?: string, duration?: number}} options 展示选项。
 * @returns {void}
 */
function showToast(message, options = {}) {
    const toastOptions = options || {};
    const text = String(message ?? '').trim();
    if (!text) return;

    const level = Object.prototype.hasOwnProperty.call(APP_TOAST_TITLES, toastOptions.level)
        ? toastOptions.level
        : 'error';
    const title = String(toastOptions.title || APP_TOAST_TITLES[level]);
    const stack = ensureToastStack();

    // 同一正文在短时间内重复推送时只保留最新一条，避免轮询失败刷屏。
    Array.from(stack.children).forEach(item => {
        if (item.dataset.message === text) item.remove();
    });
    while (stack.children.length >= APP_TOAST_MAX) {
        stack.firstElementChild?.remove();
    }

    const toast = document.createElement('div');
    toast.className = `app-toast is-${level}`;
    toast.dataset.message = text;
    toast.setAttribute('role', level === 'error' ? 'alert' : 'status');

    const titleElement = document.createElement('strong');
    titleElement.className = 'app-toast-title';
    titleElement.textContent = title;

    const contentElement = document.createElement('span');
    contentElement.className = 'app-toast-message';
    contentElement.textContent = text;

    const closeButton = document.createElement('button');
    closeButton.type = 'button';
    closeButton.className = 'app-toast-close';
    closeButton.setAttribute('aria-label', '关闭提示');
    closeButton.textContent = '×';

    const removeToast = () => {
        if (!toast.isConnected) return;
        toast.classList.add('is-leaving');
        window.setTimeout(() => toast.remove(), 180);
    };
    closeButton.addEventListener('click', removeToast);

    toast.append(titleElement, contentElement, closeButton);
    stack.append(toast);

    // 错误停留 8 秒，警告 6 秒，普通提示 4 秒；调用方可显式覆盖。
    const fallbackDuration = level === 'error' ? 8000 : (level === 'warning' ? 6000 : 4000);
    const duration = Number.isFinite(toastOptions.duration) && toastOptions.duration > 0
        ? toastOptions.duration
        : fallbackDuration;
    window.setTimeout(removeToast, duration);
}

/**
 * 连接后端 /ws，接收高优先级错误 toast；断线后按 1s→30s 退避重连。
 * @returns {void}
 */
function initToastSocket() {
    if (appToastSocket || typeof window.WebSocket !== 'function') return;

    let retryDelay = 1000;
    const scheduleReconnect = () => {
        if (appToastReconnectTimer) return;
        appToastReconnectTimer = window.setTimeout(() => {
            appToastReconnectTimer = 0;
            connectToastSocket();
        }, retryDelay);
        retryDelay = Math.min(retryDelay * 2, 30000);
    };

    const connectToastSocket = () => {
        if (appToastSocket || !window.location.host) return;
        const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        let socket;
        try {
            socket = new WebSocket(`${protocol}//${window.location.host}/ws`);
        } catch (error) {
            console.warn('Toast WebSocket 创建失败:', error);
            scheduleReconnect();
            return;
        }
        appToastSocket = socket;

        socket.addEventListener('open', () => {
            retryDelay = 1000;
        });
        socket.addEventListener('message', event => {
            let payload;
            try {
                payload = JSON.parse(event.data);
            } catch (error) {
                console.warn('Toast WebSocket 消息不是有效 JSON:', error);
                return;
            }
            if (!payload) return;
            const data = payload.data || {};
            if (payload.type === 'alert') {
                showToast(data.message || '检测到新的评论预警', {
                    title: data.title || '评论舆情预警', level: data.level === 'high' ? 'error' : 'warning',
                });
                if (window.refreshCommentAlertsDebounced) window.refreshCommentAlertsDebounced();
                return;
            }
            if (payload.type !== 'toast') return;
            showToast(data.message, {
                title: data.title,
                level: data.level,
                duration: data.duration,
            });
        });
        socket.addEventListener('close', () => {
            if (appToastSocket === socket) appToastSocket = null;
            scheduleReconnect();
        });
        socket.addEventListener('error', () => {
            // 关闭动作交给 close 事件统一重连，避免同一次故障排两次队。
            try {
                socket.close();
            } catch (error) {
                console.warn('Toast WebSocket 关闭失败:', error);
            }
        });
    };

    connectToastSocket();
}



// ============ 评论区常驻监控控制 ============
// 使用 textContent 更新状态，兼容 FishTool 内置 Qt WebEngine 的旧 Chromium。
function setResidentText(elementId, value) {
    const element = document.getElementById(elementId);
    if (element) element.textContent = String(value);
}

// 渲染常驻监控状态卡片：同步状态徽标、最近采集时间、累计条数、失败次数与目标 BV 列表。
// data-monitor-state 属性驱动 CSS 波形/光晕动效（running=波形跳动，paused=弱光晕，stopped=静态）。
function renderResidentMonitor(data) {
    const labels = { running: '运行中', paused: '已暂停', stopped: '已停止' };
    const card = document.querySelector('.resident-monitor-card');
    const state = data.status || 'stopped';
    card?.setAttribute('data-monitor-state', state);
    setResidentText('resident-monitor-status', labels[state] || state);
    setResidentText('resident-last-collect', data.last_collect_at ? new Date(data.last_collect_at).toLocaleString() : '暂无');
    setResidentText('resident-total-collected', data.total_collected || 0);
    setResidentText('resident-failures', data.consecutive_failures || 0);
    const input = document.getElementById('resident-bvids');
    if (input && Array.isArray(data.target_bvids) && !input.value) input.value = data.target_bvids.join(',');
    setSideCapsuleDot('cap-dot-monitor', state === 'running' ? 'is-ok' : (state === 'paused' ? 'is-warn' : ''), `常驻监控：${labels[state] || state}`);
}

function setSideCapsuleDot(id, stateClass, titleText) {
    const dot = document.getElementById(id);
    if (!dot) return;
    dot.className = 'dot' + (stateClass ? ` ${stateClass}` : '');
    if (dot.parentElement && titleText) dot.parentElement.setAttribute('title', titleText);
}

// 欢迎页真实状态概览与侧栏状态指示灯（静默加载，接口不可用时保留占位不打断）。
async function loadWelcomeOverviewStats() {
    const setStat = (id, text) => {
        const el = document.getElementById(id);
        if (el) el.textContent = text;
    };
    const [lifecycleRes, watchRes, alertsRes, llmCfgRes, llmUsageRes] = await Promise.all([
        apiRequest('/hotspot/lifecycle', {}, false).catch(() => null),
        apiRequest('/hotspot/watch?limit=1', {}, false).catch(() => null),
        apiRequest('/comment/alerts/overview?status=unhandled&limit=1', {}, false).catch(() => null),
        apiRequest('/config/llm', {}, false).catch(() => null),
        apiRequest('/config/llm/usage?days=1', {}, false).catch(() => null),
    ]);
    if (lifecycleRes && lifecycleRes.data) {
        const items = Array.isArray(lifecycleRes.data.items) ? lifecycleRes.data.items : [];
        setStat('home-stat-signals', String(items.length));
    }
    if (watchRes && watchRes.data) {
        const total = watchRes.data.total;
        setStat('home-stat-watching', total == null ? String((watchRes.data.items || []).length) : String(total));
    }
    if (alertsRes && alertsRes.data && alertsRes.data.counts) {
        const unhandled = Number(alertsRes.data.counts.unhandled) || 0;
        setStat('home-stat-alerts', String(unhandled));
        syncCommentAlertsTabBadge(unhandled);
    }
    if (llmCfgRes && llmCfgRes.config) {
        const hasKey = Boolean(llmCfgRes.config.api_key_masked);
        setSideCapsuleDot('cap-dot-llm', hasKey ? 'is-ok' : 'is-warn', hasKey ? `AI 模型：${llmCfgRes.config.model || '已配置'}` : 'AI 模型：未配置 Key');
    }
    if (llmUsageRes && llmUsageRes.today) {
        const used = Number(llmUsageRes.today.total_tokens);
        if (Number.isFinite(used)) {
            setStat('home-stat-tokens', used >= 1000 ? `${(used / 1000).toFixed(1)}K` : `${used}`);
        }
    }
}

function syncCommentAlertsTabBadge(count) {
    const badge = document.getElementById('comment-alerts-tab-badge');
    if (!badge) return;
    const n = Number(count) || 0;
    badge.textContent = n > 99 ? '99+' : String(n);
    badge.hidden = n <= 0;
}

// 全局 Ctrl+K / Cmd+K 命令面板：页面跳转 + 页内 Tab 直达。
const COMMAND_PALETTE_ITEMS = [
    { no: '00', title: '欢迎与系统概览', sub: 'B站登录态 / 今日指标 / 启动台', page: 'welcome' },
    { no: '01', title: '热点发现 · 信号与跟踪', sub: '生命周期看板 / 单视频跟踪池', page: 'hotspot', tab: 'signals' },
    { no: '01', title: '热点发现 · 聚合发现与情报', sub: '热搜词 / 词云 / 活动情报', page: 'hotspot', tab: 'discovery' },
    { no: '01', title: '热点发现 · 事件与AI选题', sub: '事件工作台 / AI选题助手', page: 'hotspot', tab: 'events' },
    { no: '02', title: '评论监控 · 采集与大屏', sub: '单BV / UP账号 / 可视化大屏', page: 'comment', tab: 'dashboard' },
    { no: '02', title: '评论监控 · 关键词检索', sub: '本地评论筛选 / CSV导出 / AI归纳', page: 'comment', tab: 'search' },
    { no: '02', title: '评论监控 · 语义折叠（实验）', sub: '等价评论聚拢与复核', page: 'comment', tab: 'semantic' },
    { no: '02', title: '评论监控 · 预警中心', sub: '待处理预警 / 降噪规则 / AI复核', page: 'comment', tab: 'alerts' },
    { no: '03', title: '配置管理', sub: 'AI大模型 Key / Base URL / 用量限额', page: 'config' },
    { no: '04', title: '头部UP主拆解', sub: '分区头部UP榜单与运营策略', page: 'analysis' },
    { no: '05', title: '账号自诊 · 单账号体检', sub: '互动效率雷达 / 报告导出', page: 'self-diagnosis', tab: 'self' },
    { no: '05', title: '账号自诊 · 同行横向排名', sub: '有限参评集合对比', page: 'self-diagnosis', tab: 'ranking' },
    { no: '06', title: '抽奖工具 · 随机抽奖与真人筛选', sub: '评论区抽奖 / 验奖', page: 'lottery', action: () => document.getElementById('lottery-view-draw')?.click() },
    { no: '06', title: '抽奖工具 · AI 伪人巡检', sub: '扫描 / AI甄别 / 举报台账', page: 'lottery', action: () => document.getElementById('lottery-view-patrol')?.click() },
    { no: '07', title: '视频拆解', sub: '2fps故事板 / 视觉分镜 / 复刻逻辑', page: 'video-analysis' },
    { no: '08', title: '创作工作台 · 站外热点雷达', sub: '多平台热榜与蹭热度思路', page: 'creator-lab', action: () => window.CreatorLabPage?.switchTab?.('radar') },
    { no: '08', title: '创作工作台 · 多视频横向对比', sub: '同题材拆解指标矩阵', page: 'creator-lab', action: () => window.CreatorLabPage?.switchTab?.('compare') },
    { no: '08', title: '创作工作台 · 创作方案', sub: '选题切入 / 开头钩子 / 大纲', page: 'creator-lab', action: () => window.CreatorLabPage?.switchTab?.('brief') },
    { no: '09', title: '平台日志', sub: '实时日志流与问题导出', page: 'logs' },
    { no: '10', title: '使用说明与免责声明', sub: '开源协议与口径说明', page: 'usage' },
    { no: '··', title: '新手引导 · 快速配置', sub: '对话式完成扫码登录与 AI 大模型接入', page: 'welcome', action: () => window.FishOnboarding?.open?.() },
];

function openCommandPalette() {
    const backdrop = document.createElement('div');
    backdrop.className = 'app-modal-backdrop';
    backdrop.setAttribute('role', 'dialog');
    backdrop.setAttribute('aria-modal', 'true');
    backdrop.setAttribute('aria-label', '快速跳转命令面板');

    const modal = document.createElement('div');
    modal.className = 'app-modal cmd-palette-modal';
    modal.innerHTML = `
        <div class="cmd-palette-head">
            <input type="search" id="cmd-palette-input" class="form-control" placeholder="输入模块名、关键词或编号（如 02、预警、视频拆解）…" autocomplete="off">
        </div>
        <div id="cmd-palette-list" class="cmd-palette-list" role="listbox"></div>
        <p class="cmd-palette-foot">↑↓ 选择 · Enter 跳转 · Esc 关闭</p>
    `;
    backdrop.append(modal);

    let activeIndex = 0;
    let filtered = COMMAND_PALETTE_ITEMS.slice();
    const closeModal = mountAppModal(backdrop);
    const input = modal.querySelector('#cmd-palette-input');
    const listEl = modal.querySelector('#cmd-palette-list');

    const executeItem = (item) => {
        if (!item) return;
        closeModal();
        if (typeof navigateTo === 'function') navigateTo(item.page);
        if (item.tab && typeof window.switchPageTab === 'function') window.switchPageTab(item.page, item.tab);
        if (typeof item.action === 'function') item.action();
    };

    const renderList = () => {
        if (!filtered.length) {
            listEl.innerHTML = '<p class="text-muted cmd-palette-empty">未找到匹配的功能入口</p>';
            return;
        }
        if (activeIndex >= filtered.length) activeIndex = 0;
        listEl.innerHTML = filtered.map((item, i) => `
            <button type="button" class="cmd-palette-item${i === activeIndex ? ' is-active' : ''}" data-cmd-idx="${i}" role="option" aria-selected="${i === activeIndex}">
                <span class="cmd-no">${escapeHtml(item.no)}</span>
                <span class="cmd-main"><strong>${escapeHtml(item.title)}</strong><small>${escapeHtml(item.sub)}</small></span>
            </button>
        `).join('');
    };

    input.addEventListener('input', () => {
        const q = input.value.trim().toLowerCase();
        filtered = q
            ? COMMAND_PALETTE_ITEMS.filter(item => `${item.no} ${item.title} ${item.sub} ${item.page}`.toLowerCase().includes(q))
            : COMMAND_PALETTE_ITEMS.slice();
        activeIndex = 0;
        renderList();
    });

    input.addEventListener('keydown', event => {
        if (!filtered.length) return;
        if (event.key === 'ArrowDown') {
            event.preventDefault();
            activeIndex = (activeIndex + 1) % filtered.length;
            renderList();
        } else if (event.key === 'ArrowUp') {
            event.preventDefault();
            activeIndex = (activeIndex - 1 + filtered.length) % filtered.length;
            renderList();
        } else if (event.key === 'Enter') {
            event.preventDefault();
            executeItem(filtered[activeIndex]);
        }
    });

    listEl.addEventListener('click', event => {
        const btn = event.target.closest('[data-cmd-idx]');
        if (!btn) return;
        executeItem(filtered[Number(btn.getAttribute('data-cmd-idx'))]);
    });

    backdrop.addEventListener('click', event => {
        if (event.target === backdrop) closeModal();
    });

    renderList();
    input.focus();
}

document.addEventListener('keydown', event => {
    if ((event.ctrlKey || event.metaKey) && String(event.key).toLowerCase() === 'k') {
        event.preventDefault();
        openCommandPalette();
    }
});

// 拉取后端常驻监控状态并刷新卡片；供页面加载与 15 秒定时器复用。
async function loadResidentMonitorStatus() {
    try { const result = await apiRequest('/comment/resident/status', {}, false); renderResidentMonitor(result.data || {}); }
    catch (error) { console.error('读取常驻监控状态失败:', error); }
}

// 从输入框读取目标 BV 列表：按逗号拆分、去空白、过滤空串；视频链接换成 BV 号，认不出的原样交给后端报错。
function residentTargets() {
    return (document.getElementById('resident-bvids')?.value || '').split(',').map(item => item.trim()).filter(Boolean)
        .map(item => parseVideoInput(item).bvid || item);
}

// 开启常驻监控：把当前输入框的 BV 列表作为采集目标提交后端。
async function enableResidentMonitor() {
    const result = await apiRequest('/comment/resident/enable', { method: 'POST', body: JSON.stringify({ bvids: residentTargets() }) });
    renderResidentMonitor(result.data || {});
}
// 暂停常驻监控：保留目标与累计统计，任务协程仍存活但跳过采集。
async function pauseResidentMonitor() {
    const result = await apiRequest('/comment/resident/pause', { method: 'POST', body: '{}' });
    renderResidentMonitor(result.data || {});
}
// 停止常驻监控：enabled 置 False，采集主循环退出，卡片回到静态态。
async function stopResidentMonitor() {
    const result = await apiRequest('/comment/resident/stop', { method: 'POST', body: '{}' });
    renderResidentMonitor(result.data || {});
}
// 每 15 秒静默刷新一次常驻监控状态卡片，让统计与状态在无人操作时保持最新。
window.setInterval(loadResidentMonitorStatus, 15000);

// ============ 页面加载 ============
window.addEventListener('DOMContentLoaded', () => {
    bindGlowCards();
    const glowObserver = new MutationObserver(records => {
        records.forEach(record => record.addedNodes.forEach(node => {
            if (node instanceof Element) bindGlowCards(node);
        }));
    });
    glowObserver.observe(document.body, { childList: true, subtree: true });

    loadZones();
    loadHotspotLifecycle();
    // 采集进度轮询由 app.hotspot.js 内部递归驱动：采集中 2s 一次，平时 5s 一次。
    pollHotspotCollectProgress(true);
    loadAnalysisZones();
    // 加载评论区常驻监控状态卡片。
    loadResidentMonitorStatus();
    loadAuthStatus();
    loadWelcomeOverviewStats();
    // 订阅后端高优先级错误 toast（断线自动重连，不阻塞页面其它初始化）。
    initToastSocket();
});

// 显式导出弹窗入口，兼容模板 onclick、内嵌浏览器和普通浏览器三种调用方式。
Object.assign(window, {
    showGroupQrModal,
    showAppAlert,
    closeAppModal,
    closeAllOverlays,
    showToast,
    verifyLotteryWinners,
    openCommandPalette,
    setSideCapsuleDot,
    syncCommentAlertsTabBadge,
});
