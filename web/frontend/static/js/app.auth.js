// ===== app.auth.js —— 拆分自 app.js（B站登录态：扫码登录 / 轮询 / 登出），原始行 L1440-L1602 =====
// ============ B站登录态模块 ============
// 轮询/倒计时定时器句柄，切换页面或关闭面板时必须清理
let qrPollTimer = null;
let qrCountdownTimer = null;
let qrDeadline = 0;
let currentQrKey = '';
// 扫码状态展示位：欢迎页登录卡固定一份；新手引导对话（app.onboarding.js）可再挂一份镜像，
// 两边共用同一个 qrcode_key 与同一套轮询，只是多显示一次。
let qrMirror = null;

/**
 * 挂上 / 摘下二维码镜像展示位。
 * @param {{status?: HTMLElement, img?: HTMLImageElement, countdown?: HTMLElement,
 *          onConfirmed?: Function, onExpired?: Function, onScanned?: Function, onError?: Function}|null} view
 */
function setQrMirror(view) {
    qrMirror = view || null;
}

// 取某一类展示元素：欢迎页的 + 镜像的（存在时）。
function qrViews(part) {
    const ids = { status: 'auth-qr-status', img: 'auth-qr-img', countdown: 'auth-qr-countdown' };
    const views = [document.getElementById(ids[part])];
    if (qrMirror && qrMirror[part]) views.push(qrMirror[part]);
    return views.filter(Boolean);
}

function setQrText(part, text) {
    qrViews(part).forEach(node => { node.textContent = text; });
}

function notifyQrMirror(hook, payload) {
    if (qrMirror && typeof qrMirror[hook] === 'function') qrMirror[hook](payload);
}

// 加载登录态：进入页面时调用，展示 未登录/已登录+用户名UID
async function loadAuthStatus() {
    const badge = document.getElementById('auth-status-badge');
    const userInfo = document.getElementById('auth-user-info');
    const loginBtn = document.getElementById('auth-login-btn');
    const logoutBtn = document.getElementById('auth-logout-btn');
    if (!badge) return;

    try {
        const data = await apiRequest('/auth/status');
        if (data.logged_in) {
            const user = data.user || {};
            // 状态色由 style.base.css 的 .auth-status-badge.is-ok / is-warn / is-error 提供，不再写内联颜色。
            badge.textContent = '已登录';
            badge.className = 'auth-status-badge is-ok';
            userInfo.innerHTML = `${escapeHtml(user.username || '未知用户')}（UID: ${escapeHtml(user.uid || '未知')}） | ${escapeHtml(data.cookie_masked || '')}`;
            logoutBtn.style.display = '';
            if (typeof setSideCapsuleDot === 'function') setSideCapsuleDot('cap-dot-auth', 'is-ok', `B站登录态：${user.username || '已登录'}`);
        } else {
            badge.textContent = '未登录';
            badge.className = 'auth-status-badge is-warn';
            userInfo.innerHTML = data.invalid
                ? '<span class="auth-user-error">本地Cookie已失效，请重新扫码</span>'
                : '扫码后可解锁评论监控、视频数据采集等身份功能';
            logoutBtn.style.display = 'none';
            if (typeof setSideCapsuleDot === 'function') setSideCapsuleDot('cap-dot-auth', 'is-warn', data.invalid ? 'B站登录态：Cookie 已失效' : 'B站登录态：未登录');
        }
    } catch (error) {
        badge.textContent = '检测失败';
        badge.className = 'auth-status-badge is-error';
        userInfo.innerHTML = `<span class="auth-user-error">${escapeHtml(error.message)}</span>`;
        if (typeof setSideCapsuleDot === 'function') setSideCapsuleDot('cap-dot-auth', 'is-error', 'B站登录态：检测失败');
    }
}

function toggleQrPanel() {
    const panel = document.getElementById('auth-qr-panel');
    if (!panel) return;
    if (panel.style.display === 'none' || !panel.style.display) {
        panel.style.display = 'block';
        startQrLogin();
    } else {
        closeQrPanel();
    }
}

// 关闭二维码面板并停止轮询
function closeQrPanel() {
    stopQrPoll();
    const panel = document.getElementById('auth-qr-panel');
    if (panel) panel.style.display = 'none';
}

// 开始扫码登录：拿二维码 -> 启动 180s 倒计时 -> 每 2s 轮询
async function startQrLogin() {
    stopQrPoll();
    if (!qrViews('status').length) return;

    setQrText('status', '正在获取二维码...');
    setQrText('countdown', '');

    try {
        const data = await apiRequest('/auth/qrcode');
        currentQrKey = data.qrcode_key;
        qrViews('img').forEach(img => { img.src = `data:image/png;base64,${data.qrcode_base64}`; });
        setQrText('status', '请使用B站APP扫描二维码登录');

        // 180 秒本地倒计时（二维码默认有效期约 3 分钟）
        qrDeadline = Date.now() + 180000;
        qrCountdownTimer = setInterval(updateQrCountdown, 1000);
        updateQrCountdown();

        // 每 2 秒轮询一次登录状态（后端单次查询，不循环等待）
        qrPollTimer = setInterval(pollQrLogin, 2000);
        pollQrLogin();
    } catch (error) {
        setQrText('status', `获取二维码失败: ${error.message}`);
        notifyQrMirror('onError', error);
    }
}

function updateQrCountdown() {
    if (!qrViews('countdown').length) return;
    const remain = Math.max(0, Math.ceil((qrDeadline - Date.now()) / 1000));
    if (remain <= 0) {
        setQrText('countdown', '二维码已过期，请点击"重新生成"');
        setQrText('status', '❌ 二维码已过期');
        stopQrPoll();
        notifyQrMirror('onExpired');
        return;
    }
    setQrText('countdown', `二维码剩余有效时间：${remain} 秒`);
}

// 单次轮询登录状态（POST /api/auth/poll）
async function pollQrLogin() {
    if (!currentQrKey) return;
    if (!qrViews('status').length) return;

    try {
        const data = await apiRequest('/auth/poll', {
            method: 'POST',
            body: JSON.stringify({ qrcode_key: currentQrKey })
        });
        applyQrPollStatus(data);
    } catch (error) {
        setQrText('status', `查询失败: ${error.message}`);
    }
}

// 根据轮询状态更新扫码文案，并处理成功/过期等终态（欢迎页与引导镜像同步显示）。
function applyQrPollStatus(data) {
    if (data.status === 'confirmed') {
        // 三重校验通过：显示成功，关面板刷新登录态
        setQrText('status', data.message);
        stopQrPoll();
        notifyQrMirror('onConfirmed', data.user || null);
        setTimeout(() => {
            closeQrPanel();
            loadAuthStatus();
        }, 1000);
    } else if (data.status === 'expired') {
        setQrText('status', data.message);
        stopQrPoll();
        notifyQrMirror('onExpired');
    } else if (data.status === 'scanned') {
        setQrText('status', data.message);
        notifyQrMirror('onScanned');
    } else if (data.status === 'not_scanned') {
        // 未扫码：保持等待文案，不打断倒计时
        setQrText('status', '请使用B站APP扫描二维码登录');
    } else {
        // error：显示提示但继续轮询（网络抖动等）
        setQrText('status', data.message || '状态未知，继续等待...');
    }
}

function stopQrPoll() {
    if (qrPollTimer) {
        clearInterval(qrPollTimer);
        qrPollTimer = null;
    }
    if (qrCountdownTimer) {
        clearInterval(qrCountdownTimer);
        qrCountdownTimer = null;
    }
}

async function logoutBili() {
    const confirmed = await showAppConfirm('确定要清除B站登录态吗？清除后需要重新扫码才能使用身份功能。', {
        title: '清除登录态',
        confirmText: '清除',
        danger: true,
    });
    if (!confirmed) return;
    try {
        const result = await apiRequest('/auth/logout', { method: 'POST' });
        loadAuthStatus();
        showAppAlert(result && result.warning ? `已清除登录态（${result.warning}）` : '已清除登录态');
    } catch (error) {
        showAppAlert(`清除失败: ${error.message}`);
    }
}
