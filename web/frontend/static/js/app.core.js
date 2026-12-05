// ===== app.core.js —— 拆分自 app.js（核心：全局变量 / 导航 / 通用工具函数），原始行 L1-L146 =====
// ============================================================================
// B站运营工具箱 - 前端主脚本
// 功能分区：导航 / 工具函数 / 热点发现 / 评论监控 / 配置管理 / 日志查看 /
//          UP主拆解&账号自诊 / B站登录态 / 统一悬停光晕 / 评论区常驻监控
// 所有接口统一走 API_BASE 前缀，由后端 FastAPI 路由承接。
// ============================================================================
const API_BASE = '/api';

// 桌面端 QtWebEngine 5.15（Chromium 83）不支持 flex 容器的 gap（Chromium 84 起），
// 实测检测后给 <html> 加 no-flex-gap，style.flexgap.css 仅在该类下用外边距补回间距；
// 支持 gap 的浏览器不加类，兜底规则完全不生效。
// 非浏览器环境（如测试用 node vm 只桩了部分 document）直接跳过，不影响脚本其余部分加载。
(function detectFlexGapSupport() {
    const root = typeof document !== 'undefined' ? document.documentElement : null;
    if (!root || typeof document.createElement !== 'function' || !root.classList) return;
    const probe = document.createElement('div');
    probe.style.cssText = 'display:flex;flex-direction:column;row-gap:1px;position:absolute;visibility:hidden';
    probe.appendChild(document.createElement('div'));
    probe.appendChild(document.createElement('div'));
    root.appendChild(probe);
    const supported = probe.scrollHeight === 1;
    root.removeChild(probe);
    if (!supported) root.classList.add('no-flex-gap');
})();

const commentCharts = {};
let commentDashboardLoaded = false;
let currentLotteryWinners = [];

// ============ 页内 Tab 控制器（通用，兼容 01/02/05 等页内分段） ============
function switchPageTab(scope, tabName, options) {
    if (typeof document === 'undefined') return;
    var opts = options || {};
    var tablist = document.querySelector('.page-tabs[data-tab-scope="' + scope + '"]');
    if (!tablist) return;
    var buttons = Array.from(tablist.querySelectorAll('[data-page-tab]'));
    var selected = buttons.find(function (btn) { return btn.getAttribute('data-page-tab') === tabName; });
    if (!selected) return;
    buttons.forEach(function (btn) {
        var on = btn === selected;
        btn.classList.toggle('is-active', on);
        btn.setAttribute('aria-selected', on ? 'true' : 'false');
        btn.tabIndex = on ? 0 : -1;
        var panelId = btn.getAttribute('aria-controls');
        var panel = panelId ? document.getElementById(panelId) : null;
        if (panel) panel.hidden = !on;
    });
    if (opts.focus) selected.focus();
    if (scope === 'comment' && tabName === 'dashboard' && typeof resizeCommentCharts === 'function') {
        window.requestAnimationFrame(resizeCommentCharts);
    }
    if (scope === 'comment' && tabName === 'alerts' && typeof window.loadAlerts === 'function') {
        window.loadAlerts();
    }
    if (scope === 'hotspot' && tabName === 'watch' && typeof window.loadHotspotWatch === 'function') {
        window.loadHotspotWatch();
    }
    if (scope === 'hotspot' && tabName === 'discovery' && typeof window.loadHotspotDiscovery === 'function') {
        window.loadHotspotDiscovery();
    }
}

(function initPageTabs() {
    if (typeof document === 'undefined' || typeof document.addEventListener !== 'function') return;
    document.addEventListener('click', function (event) {
        var target = event.target && event.target.closest ? event.target.closest('.page-tabs [data-page-tab]') : null;
        if (!target) return;
        var tablist = target.closest('.page-tabs[data-tab-scope]');
        if (!tablist) return;
        switchPageTab(tablist.getAttribute('data-tab-scope'), target.getAttribute('data-page-tab'), { focus: true });
    });
    document.addEventListener('keydown', function (event) {
        if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        var target = event.target;
        if (!target || !target.matches || !target.matches('.page-tabs [data-page-tab]')) return;
        var tablist = target.closest('.page-tabs[data-tab-scope]');
        if (!tablist) return;
        var buttons = Array.from(tablist.querySelectorAll('[data-page-tab]'));
        var idx = buttons.indexOf(target);
        if (idx === -1) return;
        var next = -1;
        if (event.key === 'ArrowLeft') next = (idx + buttons.length - 1) % buttons.length;
        else if (event.key === 'ArrowRight') next = (idx + 1) % buttons.length;
        else if (event.key === 'Home') next = 0;
        else if (event.key === 'End') next = buttons.length - 1;
        if (next === -1) return;
        event.preventDefault();
        buttons.forEach(function (b, i) { b.tabIndex = i === next ? 0 : -1; });
        buttons[next].focus();
    });
})();

// ============ 导航功能 ============
function navigateTo(pageName) {
    // 离开当前页前收起弹窗与抽屉，避免它们残留在新页面，或回到原页面时自动弹出。
    if (typeof closeAllOverlays === 'function') closeAllOverlays();
    switchPage(pageName);

    refreshPageOnEnter(pageName);

    updateNavState(pageName);
}

// 隐藏所有页面并显示目标页面
function switchPage(pageName) {
    document.querySelectorAll('.page').forEach(page => {
        page.classList.remove('active');
    });

    const targetPage = document.getElementById(`${pageName}-page`);
    if (targetPage) {
        targetPage.classList.add('active');
    }
}

// 页面进入时的懒加载：评论页初始化图表、配置页刷新模型、日志页启动轮询
function refreshPageOnEnter(pageName) {
    // 评论页激活后再初始化图表，避免隐藏容器宽高为 0。
    if (pageName === 'comment') {
        window.requestAnimationFrame(() => {
            if (!commentDashboardLoaded) {
                loadCommentDashboard();
            } else {
                resizeCommentCharts();
            }
        });
    }

    // 每次进入配置页都刷新模型列表，确保 Base URL 变更后内容及时更新。
    if (pageName === 'config') {
        loadLLMConfig();
        if (typeof loadLLMUsage === 'function') loadLLMUsage();
    }

    // 日志页进入后启动一次增量轮询，后续请求使用文件游标。
    if (pageName === 'logs') {
        startLogPolling();
    }
}

// 更新导航状态
function updateNavState(pageName) {
    document.querySelectorAll('.nav-item').forEach(item => {
        item.classList.remove('active');
        if (item.dataset.page === pageName) {
            item.classList.add('active');
        }
    });
    // 侧栏激活块跟随激活项平移，顶部细条同步面包屑与页码。
    moveNavIndicator();
    updateTopbarCrumb(pageName);
}

// ============ 侧栏激活块 / 顶部细条 ============
// 面包屑英文名与页码：与 index.html 各页 .page-head 的编号一致。
const PAGE_EN = {
    welcome: 'OVERVIEW', hotspot: 'SIGNALS', comment: 'MONITOR', config: 'CONFIG', analysis: 'ANALYSIS',
    'self-diagnosis': 'DIAGNOSIS', lottery: 'LOTTERY', logs: 'LOGS', usage: 'NOTICE',
    'video-analysis': 'VIDEO_LAB', 'creator-lab': 'CREATOR_LAB'
};
const PAGE_NO = {
    welcome: '00', hotspot: '01', comment: '02', config: '03', analysis: '04',
    'self-diagnosis': '05', lottery: '06', 'video-analysis': '07', 'creator-lab': '08', logs: '09', usage: '10'
};

// 激活块与导航项同处 .nav-menu（定位上下文），CSS 中激活块为 top:0，只需平移到激活项的 offsetTop。
// 测试用 node vm 只桩了部分 document，缺 querySelector 时直接跳过。
function moveNavIndicator() {
    if (typeof document === 'undefined' || typeof document.querySelector !== 'function') return;
    const active = document.querySelector('.nav-item.active');
    const bar = document.querySelector('.nav-indicator');
    if (!active || !bar) return;
    bar.style.height = `${active.offsetHeight}px`;
    bar.style.transform = `translateY(${active.offsetTop}px)`;
}

// 顶部细条：面包屑写当前页英文名，页码写 00–09；未知页回退为空 / 00。
function updateTopbarCrumb(pageName) {
    if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
    const crumb = document.getElementById('crumb-current');
    if (crumb) crumb.textContent = PAGE_EN[pageName] || '';
    const index = document.getElementById('tb-index');
    if (index) index.textContent = PAGE_NO[pageName] || '00';
}

// 顶部细条时钟：本地时间 HH:MM:SS，每秒刷新一次。
function tickTopbarClock() {
    if (typeof document === 'undefined' || typeof document.getElementById !== 'function') return;
    const clock = document.getElementById('topbar-clock');
    if (clock) clock.textContent = new Date().toTimeString().slice(0, 8);
}

// 页面就绪后定位一次激活块并启动时钟；窗口尺寸变化时重新定位。
// 非浏览器环境（测试用 node vm 的 window 桩没有 addEventListener）直接跳过。
(function initNavChrome() {
    if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    window.addEventListener('DOMContentLoaded', () => {
        const navMenu = document.querySelector('.nav-menu');
        if (navMenu) {
            const navFrame = navMenu.parentElement;
            const navItems = Array.from(navMenu.querySelectorAll('.nav-item'));
            const syncNavScroll = () => {
                const { scrollTop, scrollHeight, clientHeight } = navMenu;
                const canScrollUp = scrollTop > 1;
                const canScrollDown = scrollHeight - clientHeight - scrollTop > 1;
                const fadeSize = parseFloat(getComputedStyle(navFrame).getPropertyValue('--nav-fade-size')) || 0;
                const visibleTop = scrollTop + (canScrollUp ? fadeSize : 0);
                const visibleBottom = scrollTop + clientHeight - (canScrollDown ? fadeSize : 0);
                const iconCenters = navItems.map(item => item.offsetTop + item.offsetHeight / 2);

                navMenu.style.setProperty('--nav-label-offset', `${-scrollTop}px`);
                navFrame.classList.toggle('can-scroll-up', canScrollUp);
                navFrame.classList.toggle('can-scroll-down', canScrollDown);
                navItems.forEach((item, index) => {
                    const center = iconCenters[index];
                    item.classList.toggle('is-clipped', center < visibleTop || center > visibleBottom);
                });
            };
            syncNavScroll();
            navMenu.addEventListener('scroll', syncNavScroll, { passive: true });
            window.addEventListener('resize', syncNavScroll);
        }
        moveNavIndicator();
        tickTopbarClock();
    });
    window.addEventListener('load', moveNavIndicator);
    window.addEventListener('resize', moveNavIndicator);
    if (typeof window.setInterval === 'function') window.setInterval(tickTopbarClock, 1000);
})();

// 导航点击事件
document.querySelectorAll('.nav-item').forEach(item => {
    item.addEventListener('click', (e) => {
        e.preventDefault();
        navigateTo(item.dataset.page);
    });
});

// ============ 工具函数 ============

// 统一封装 fetch 请求：自动拼接 API_BASE、带 JSON 头；失败时可选提示。
// showError=false 用于轮询类静默请求，避免高频失败打断用户操作。
async function apiRequest(url, options = {}, showError = true) {
    let responseStatus = 0;
    try {
        // 默认带 JSON 头，调用方显式传入的头优先覆盖。
        // 顺序很关键：合并后的 headers 必须放在 {...options} 之后，否则调用方一传
        // headers 就会把默认头整体覆盖掉；字符串 body 没有 Content-Type 时浏览器
        // 会补 text/plain，FastAPI 的 pydantic body 直接 422——「01 正确排名」的
        // 候选发现 / 发起任务两个写接口就是这么坏的。
        // 键统一小写后再合并：调用方写 content-type 也能覆盖默认值，不会拼成两个值；
        // 同时兼容 HeadersInit 的三种形态（Headers 实例 / 二维数组 / 普通对象），
        // 且不依赖全局 Headers，老环境与测试沙箱里也能跑。
        // FormData 的 Content-Type（含 boundary）必须由浏览器自己生成，不能预设。
        const isFormData = typeof FormData !== 'undefined' && options.body instanceof FormData;
        const mergedHeaders = {};
        const setHeader = (key, value) => { mergedHeaders[String(key).toLowerCase()] = value; };
        if (!isFormData) setHeader('Content-Type', 'application/json');
        const extraHeaders = options.headers;
        if (extraHeaders) {
            if (Array.isArray(extraHeaders)) {
                extraHeaders.forEach(pair => setHeader(pair[0], pair[1]));
            } else if (typeof extraHeaders.forEach === 'function') {
                extraHeaders.forEach((value, key) => setHeader(key, value));
            } else {
                Object.keys(extraHeaders).forEach(key => setHeader(key, extraHeaders[key]));
            }
        }
        const response = await fetch(`${API_BASE}${url}`, Object.assign({}, options, { headers: mergedHeaders }));
        responseStatus = response.status;
        
        if (!response.ok) {
            // FastAPI 的 detail 可能是字符串，也可能是 {error_code, message} 结构。
            const payload = await response.json().catch(() => ({}));
            const detail = payload && payload.detail !== undefined ? payload.detail : payload;
            let message;
            if (typeof detail === 'string' && detail) {
                message = detail;
            } else if (Array.isArray(detail)) {
                // pydantic 校验错误是 [{loc, msg, type}, ...]：拼接各项 msg，取不到再回退状态码文案。
                const messages = detail
                    .map(item => (item && typeof item === 'object' ? item.msg : item))
                    .filter(msg => typeof msg === 'string' && msg);
                message = messages.length ? messages.join('；') : `请求失败（HTTP ${response.status}）`;
            } else if (detail && typeof detail === 'object') {
                message = detail.message || detail.error_code || `请求失败（HTTP ${response.status}）`;
            } else {
                message = `请求失败（HTTP ${response.status}）`;
            }
            const error = new Error(message);
            error.status = response.status;
            // 保留后端原始 detail，供调用方按 error_code 分支（如 app.events.js 的 eventApiErrorCode）。
            error.detail = payload ? payload.detail : undefined;
            throw error;
        }
        
        return await response.json();
    } catch (error) {
        console.error('API请求失败:', error);
        if (showError) {
            // 5xx 属于高优先级错误：优先用 toast；后端也会通过 /ws 推同文案，前端按文案去重。
            // 弹窗仅作为旧浏览器 / toast 脚本缺失时的兜底。
            if (responseStatus >= 500 && typeof showToast === 'function') {
                showToast(error.message, { level: 'error', title: '操作失败' });
            } else {
                showAppAlert(`错误: ${error.message}`);
            }
        }
        throw error;
    }
}

// 把后端返回的预计剩余秒数格式化为人类可读文案；无估算时提示正在计算。
function formatEstimatedTime(seconds) {
    if (seconds === null || seconds === undefined) return '正在根据实际处理速度计算';
    if (seconds < 60) return `预计还需约 ${Math.max(1, seconds)} 秒`;
    return `预计还需约 ${Math.ceil(seconds / 60)} 分钟`;
}

// 在指定容器渲染加载状态：有真实进度时显示百分比/进度条，未知进度时只显示转圈。
// options: { progress: >0 的 0-100 数值或 null/undefined, message: 提示文案, eta: 预计剩余秒数 }
function showLoading(elementId, options = {}) {
    const element = document.getElementById(elementId);
    if (!element) return;
    const message = options.message || '正在加载数据';
    const eta = options.eta ?? null;
    const rawProgress = options.progress;
    const numericProgress = Number(rawProgress);
    // 0 / null / undefined 都视为「还没有可展示的真实进度」：
    // 不再画一根停在 0% 的假进度条，直接显示转圈 loading。
    const hasProgress = rawProgress !== null
        && rawProgress !== undefined
        && Number.isFinite(numericProgress)
        && numericProgress > 0;

    if (!hasProgress) {
        element.innerHTML = `
            <div class="loading-state loading-state--indeterminate" role="status" aria-live="polite">
                <div class="loading-spinner" aria-hidden="true"></div>
                <div class="loading-copy">
                    <strong>${escapeHtml(message)}</strong>
                    <span class="loading-status">处理中</span>
                </div>
                <p>${eta !== null ? formatEstimatedTime(eta) : '正在处理，请稍候…'}</p>
            </div>`;
        return;
    }

    const progress = Math.round(Math.max(0, Math.min(100, numericProgress)));
    element.innerHTML = `
        <div class="loading-state" role="status" aria-live="polite">
            <div class="loading-spinner" aria-hidden="true"></div>
            <div class="loading-copy">
                <strong>${escapeHtml(message)}</strong>
                <span class="loading-percentage">${progress}%</span>
            </div>
            <div class="loading-track" aria-label="加载进度 ${progress}%">
                <span style="width:${progress}%"></span>
            </div>
            <p>${formatEstimatedTime(eta)}</p>
        </div>`;
}

// 简易 Promise 版延时，供轮询循环在两次请求之间使用。
function sleep(milliseconds) {
    return new Promise(resolve => window.setTimeout(resolve, milliseconds));
}

// 轮询后台任务状态直到完成/失败：每次轮询都刷新加载 UI，默认最多 1800 次、间隔 1 秒（约 30 分钟）。
// options: { maxAttempts: 最大轮询次数, intervalMs: 轮询间隔毫秒 }，不传时保持原默认值。
// 达到上限时任务可能仍在后台运行：抛出的错误带 code='TASK_STILL_RUNNING'，调用方可据此保留任务继续查看。
// 任务被取消时抛出 code='TASK_CANCELLED' 的错误；服务重启打断时抛出 code='TASK_INTERRUPTED' 的错误。
async function pollTask(statusUrl, elementId, options = {}) {
    const maxAttempts = options.maxAttempts ?? 1800;
    const intervalMs = options.intervalMs ?? 1000;
    for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
        const response = await apiRequest(statusUrl, {}, false);
        const task = response.data || {};
        showLoading(elementId, {
            progress: task.progress,
            message: task.message,
            eta: task.estimated_seconds,
        });
        if (task.status === 'completed') return task.result || {};
        if (task.status === 'failed') throw new Error(task.message || '任务执行失败');
        if (task.status === 'interrupted') {
            // 服务重启打断的任务：带 code 供调用方提供「继续执行」，其他任务类型不会出现该状态。
            const interruptedError = new Error(task.message || '任务已中断');
            interruptedError.code = 'TASK_INTERRUPTED';
            throw interruptedError;
        }
        if (task.status === 'cancelled') {
            // 用户已取消：带 code 供调用方区分「取消」与「失败」，其他任务类型不会出现该状态。
            const cancelledError = new Error(task.message || '任务已取消');
            cancelledError.code = 'TASK_CANCELLED';
            throw cancelledError;
        }
        await sleep(intervalMs);
    }
    // 文案保持不变，其他调用方行为不受影响；code 供需要区分“仍在运行”的调用方使用。
    const timeoutError = new Error('任务等待超时，请稍后重试');
    timeoutError.code = 'TASK_STILL_RUNNING';
    throw timeoutError;
}

// 统一把 ISO 时间串格式化为 zh-CN 本地时间文本，空值显示未知。
function formatDate(dateString) {
    if (!dateString) return '未知';
    const date = new Date(dateString);
    return date.toLocaleString('zh-CN');
}

// 转义接口文本，避免昵称或AI大模型内容被当作HTML执行。
function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>'"]/g, char => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'
    })[char]);
}

// 内联事件处理器参数：先 JSON 编码成 JS 字符串字面量，再做 HTML 属性转义。
// 浏览器先解实体再解析 JS，单靠 escapeHtml 无法阻止跳出 JS 字符串。
function jsArg(value) { return escapeHtml(JSON.stringify(String(value ?? ''))); }

// 视频输入识别：口径与 bilibili/link.py 一致，改规则时两边同步。
// 第 1 组 = b23.tv 短链（第 2 组为路径），第 3 组 = 文本中独立出现的 BV 号。
// 左边界用「行首或非指定字符」的分组代替后行断言 (?<!…)：Safari 16.4 以前不支持后行断言，
// 正则字面量解析失败会让整份 app.core.js 加载不了。边界字符只被消费、不进入捕获组。
// 短链前不能紧挨字母数字、域名/路径符号和 query 的 = ? & %，
// 否则 ?share_from=b23.tv/xxx 这类分享来源参数会被当成短链。
const VIDEO_INPUT_PATTERN = /(?:^|[^0-9A-Za-z.\-_/=?&%])((?:https?:\/\/)?(?:b23\.tv|bili2233\.cn)\/([0-9A-Za-z]+))|(?:^|[^0-9A-Za-z])(BV[0-9A-Za-z]{10})(?![0-9A-Za-z])/i;

/**
 * 从用户输入里取出 BV 号：纯 BV 号、浏览器地址栏的视频链接、带 BV 号的分享文字都能认。
 * b23.tv 短链要联网才知道指向哪个视频，暂不支持（``b23.tv/BV…`` 这种直接带 BV 号的除外）。
 * @param {string} value 用户输入。
 * @returns {{bvid: string, error: string}} 认出时 error 为空；输入为空时两者都为空，由调用方提示必填。
 */
function parseVideoInput(value) {
    const text = String(value ?? '').trim();
    if (!text) return { bvid: '', error: '' };
    const match = VIDEO_INPUT_PATTERN.exec(text);
    if (!match) return { bvid: '', error: '没有识别到 BV 号，请填写 BV 号或视频链接' };
    if (match[3]) return { bvid: match[3], error: '' };
    if (/^BV[0-9A-Za-z]{10}$/i.test(match[2])) return { bvid: match[2], error: '' };
    return { bvid: '', error: '暂不支持 b23.tv 短链，请在浏览器打开后复制地址栏里的链接，或直接填 BV 号' };
}

// 接口列表字段归一：数组原样返回，null/undefined/对象/字符串等一律视为空列表，避免渲染时抛错。
function asArray(value) {
    return Array.isArray(value) ? value : [];
}

// 过滤外部链接：仅放行 http/https，其余（含 javascript: 伪协议）一律置空。
// 返回值已完成 HTML 转义，可直接插入 href 属性。
function safeUrl(value) {
    const url = String(value ?? '').trim();
    return /^https?:\/\//i.test(url) ? escapeHtml(url) : '';
}

if (typeof window !== 'undefined') {
    window.switchPageTab = switchPageTab;
}
