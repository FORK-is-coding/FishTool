// ===== app.onboarding.js —— 新手引导：引导选择弹窗 + 全屏伪 IM 快速配置 =====
// 启动公告点「我已知晓」后，app.notice.js 调 FishOnboarding.offer()：
// 1. 选择弹窗经 mountAppModal 挂载：「需要引导」/「跳过引导」，可勾选「不再弹出」（localStorage，仅本设备）。
// 2. 选「需要引导」：两个选项向下滑落，弹窗铺满屏幕，衔接成没有底部输入框的对话页：
//    左侧 FishTool 头像流式输出，右侧弹出可点 / 可输入的气泡，依次完成扫码登录、模型地址、API Key、选模型。
// 3. 选完模型写入后端（POST /config/llm），对话页向下滑出，回到欢迎页并刷新登录态与模型状态。
// 对话层 .onb-stage 不是 .app-modal-backdrop：切页 / Esc 收起浮层时不会被误删；z-index 990 低于应用弹窗，
// 出错时 showAppAlert 仍盖在对话层上面。引导自己的接口都传 showError=false，错误写进对话里。
// 用户输入一律走 textContent；API Key 只发给本机后端，对话里只显示脱敏串。
// 桌面端兼容 Chromium 83：不用 84 以后的语法，flex 容器不写 gap。
(function () {
    const PREF_KEY = 'fishtool.onboarding.v1';
    const STEPS = ['B站登录', '模型接入', '选择模型'];
    const LLM_GUIDE = '首先我需要知道我该去哪里调用模型，以deepseek为例，你可以登录deepseek官网→开放平台→接口文档，输入文档中标明的“base_url”，也就是https://api.deepseek.com，其他模型同理~';
    let state = null;
    let seq = 0;

    const wait = ms => new Promise(resolve => window.setTimeout(resolve, ms));

    function reducedMotion() {
        try { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e) { return false; }
    }

    // 本设备偏好：'off' = 勾过「不再弹出」。没勾过时，只要登录态或模型还缺一样，公告之后就会再问一次。
    function optedOut() {
        try { return window.localStorage.getItem(PREF_KEY) === 'off'; } catch (e) { return false; }
    }

    function savePref(value) {
        try {
            if (value) window.localStorage.setItem(PREF_KEY, value);
            else window.localStorage.removeItem(PREF_KEY);
        } catch (e) { /* 不可写时只影响下次是否再弹 */ }
    }

    // 扫码卡片右侧的三条说明：为什么要登录、能解锁什么、数据怎么存。
    const QR_FACTS = [
        ['WHY', '为什么要登录', 'B站的评论、UP 主空间等接口，不带登录态时返回的数据不完整，也更容易被风控拦截。'],
        ['UNLOCK', '登录后能解锁', '评论采集与常驻监控、抽奖（本人视频的楼中楼名单需登录发布者账号）、AI 伪人巡检与举报、单视频跟踪与同行排名都会用到登录态；不登录时这些功能数据不完整，部分无法使用。'],
        ['STORAGE', '数据怎么存', '只在手机上确认登录，FishTool 拿不到你的账号密码。登录凭证（Cookie）用 Fernet（AES-128）加密后只存在这台电脑的 config 目录和本地数据库里，密钥文件 config/.key 也只在本机；界面只显示打码片段，日志不记录 Cookie，除了请求 B站本身，不会发往任何服务器。'],
    ];

    /** 建一个元素；text 走 textContent，不解析 HTML。 */
    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    // 对话层打开时让主界面不可聚焦（Tab 不会落到被盖住的侧栏上）；不支持 inert 的内核忽略该属性。
    function setPageInert(on) {
        const page = document.querySelector('.container');
        if (!page) return;
        if (on) page.setAttribute('inert', '');
        else page.removeAttribute('inert');
    }

    // 头像用项目内置图标；按页面基址解析，兼容 8000 端口和桌面内嵌页。
    function avatarUrl() {
        return new URL('static/图标.png', document.baseURI).href;
    }

    // 登录态与模型状态直接读欢迎页 / 侧栏已渲染的结果，不为引导多发一次 B站 nav 请求。
    function currentLogin() {
        const ok = !!document.querySelector('#auth-status-badge.is-ok');
        const info = document.getElementById('auth-user-info');
        const name = ok && info ? String(info.textContent || '').split('（')[0].trim() : '';
        return { ok, name };
    }

    function llmReady() {
        return !!document.querySelector('#cap-dot-llm.is-ok');
    }

    // 登录卡还在「检测中」、模型指示灯还没亮时最多等一会儿，避免已配好的用户也被问一遍。
    async function waitStatusReady(ms) {
        const settled = id => {
            const node = document.getElementById(id);
            return !node || /\bis-(ok|warn|error)\b/.test(node.className);
        };
        const end = Date.now() + ms;
        while (Date.now() < end) {
            if (settled('auth-status-badge') && settled('cap-dot-llm')) return;
            await wait(150);
        }
    }

    /** 启动公告点「我已知晓」后调用：没勾过「不再弹出」，且登录态与模型没有都配好时弹出。 */
    async function offer() {
        if (state || optedOut()) return false;
        await waitStatusReady(2500);
        if (state || document.querySelector('.app-modal-backdrop')) return false;
        if (currentLogin().ok && llmReady()) return false;
        showChoice();
        return true;
    }

    function makeOption(variant, no, label, desc) {
        const button = el('button', `onb-option ${variant}`);
        button.type = 'button';
        const arrow = el('span', 'onb-option-arrow');
        arrow.innerHTML = '<svg aria-hidden="true"><use href="#i-arrow"/></svg>';
        button.append(el('span', 'onb-option-no', no), arrow, el('strong', '', label), el('small', '', desc));
        return button;
    }

    /** 引导选择弹窗：经 mountAppModal 挂载；Esc / 切页收起时按「跳过」处理，只记录「不再弹出」勾选。 */
    function showChoice() {
        const backdrop = el('div', 'app-modal-backdrop onb-choice-backdrop');
        backdrop.setAttribute('role', 'dialog');
        backdrop.setAttribute('aria-modal', 'true');
        backdrop.setAttribute('aria-labelledby', 'onb-choice-title');
        const modal = el('div', 'app-modal onb-choice');
        const hollow = el('span', 'onb-choice-hollow', 'SETUP');
        hollow.setAttribute('aria-hidden', 'true');
        const kicker = el('span', 'onb-kicker');
        kicker.innerHTML = 'ONBOARDING.// <b>FISHTOOL</b> · QUICK SETUP';
        const title = el('h3', '', '需要我带你完成快速配置吗？');
        title.id = 'onb-choice-title';
        const lead = el('p', 'onb-choice-lead', '两步就能用起来：扫码登录 B站，再接上一个 AI 大模型。全程约 2 分钟，中途随时可以退出。');
        const options = el('div', 'onb-options');
        const guide = makeOption('is-primary', 'GUIDE', '我完全不懂AI，需要引导', '一步一步带你扫码登录、接入模型');
        const skip = makeOption('is-secondary', 'SKIP', '我具备Agent使用经验，跳过引导', '直接进入工作台，之后可在 03 配置页设置');
        options.append(guide, skip);
        const foot = el('div', 'onb-choice-foot');
        const check = el('label', 'onb-check');
        const box = el('input');
        box.type = 'checkbox';
        box.id = 'onb-never';
        check.append(box, el('span', '', '不再弹出'), el('small', '', '仅对这台设备生效'));
        foot.append(check, el('span', 'onb-choice-hint', 'Ctrl+K 可随时重新打开引导'));
        modal.append(hollow, kicker, title, lead, options, foot);
        backdrop.append(modal);

        let leaving = false;
        const close = mountAppModal(backdrop, () => { if (box.checked) savePref('off'); });
        skip.addEventListener('click', close);
        guide.addEventListener('click', () => {
            if (leaving) return;
            leaving = true;
            dropAndExpand(modal, close);
        });
        guide.focus();
    }

    /** 两个选项向下滑落、文字淡出；随后由同尺寸的对话外壳接替弹窗并铺满屏幕。 */
    async function dropAndExpand(modal, close) {
        modal.classList.add('is-dropping');
        await wait(reducedMotion() ? 0 : 440);
        // 滑落期间按了 Esc / 切了页：弹窗已收起，不再进入对话。
        if (!document.contains(modal)) return;
        const rect = modal.getBoundingClientRect();
        openStage(rect);
        close();
    }

    /** 对话外壳：页头（助手名 / 三步进度 / 退出）+ 无底部输入框的消息流。 */
    function buildShell() {
        const shell = el('div', 'onb-shell');
        const head = el('header', 'onb-head');
        const brand = el('div', 'onb-brand');
        const mark = el('img', 'onb-brand-avatar');
        mark.src = avatarUrl();
        mark.alt = '';
        const brandCopy = el('div', 'onb-brand-copy');
        brandCopy.append(el('strong', '', 'FishTool 配置助手'), el('small', '', 'QUICK SETUP.// 3 STEPS'));
        brand.append(mark, brandCopy);
        const steps = el('ol', 'onb-steps');
        steps.setAttribute('aria-label', '配置进度');
        STEPS.forEach((name, index) => {
            const item = el('li', 'onb-step');
            item.append(el('b', '', `0${index + 1}`), el('span', '', name));
            steps.append(item);
        });
        const exit = el('button', 'btn btn-secondary btn-sm onb-exit', '退出引导');
        exit.type = 'button';
        head.append(brand, steps, exit);
        const thread = el('div', 'onb-thread');
        thread.setAttribute('role', 'log');
        thread.setAttribute('aria-live', 'polite');
        const column = el('div', 'onb-column');
        thread.append(column);
        shell.append(head, thread);
        return { shell, steps, exit, thread, column };
    }

    /**
     * 打开全屏对话层。传入选择弹窗的位置时，从该位置铺满屏幕；否则直接淡入。
     * @param {DOMRect|null} fromRect 选择弹窗在视口里的位置。
     */
    function openStage(fromRect) {
        if (state) return;
        const stage = el('div', 'onb-stage');
        stage.setAttribute('role', 'dialog');
        stage.setAttribute('aria-modal', 'true');
        stage.setAttribute('aria-label', '新手快速配置');
        const parts = buildShell();
        stage.append(parts.shell);
        seq += 1;
        state = Object.assign({ token: seq, stage, step: -1, fast: false, form: {} }, parts);
        parts.exit.addEventListener('click', () => exitStage(false));
        parts.thread.addEventListener('click', () => { if (state) state.fast = true; });
        document.body.append(stage);
        document.documentElement.classList.add('onb-open');
        setPageInert(true);

        const shell = parts.shell;
        if (fromRect && !reducedMotion()) {
            shell.classList.add('is-morphing');
            shell.style.top = `${fromRect.top}px`;
            shell.style.left = `${fromRect.left}px`;
            shell.style.width = `${fromRect.width}px`;
            shell.style.height = `${fromRect.height}px`;
            shell.getBoundingClientRect();
            window.requestAnimationFrame(() => {
                shell.classList.add('is-expanding');
                shell.style.top = '0px';
                shell.style.left = '0px';
                shell.style.width = '100%';
                shell.style.height = '100%';
            });
            window.setTimeout(() => settleStage(shell), 560);
        } else {
            stage.classList.add('is-fading');
            settleStage(shell);
        }
    }

    // 铺满后清掉过渡用的内联尺寸，内容淡入，开始对话。
    function settleStage(shell) {
        if (!state || state.shell !== shell) return;
        shell.classList.remove('is-morphing', 'is-expanding');
        shell.removeAttribute('style');
        state.stage.classList.add('is-ready');
        state.exit.focus();
        runFlow(state.token);
    }

    // ---------------- 消息流 ----------------
    function alive(token) {
        return !!state && state.token === token && !state.leaving;
    }

    function scrollToEnd(instant) {
        if (!state) return;
        const thread = state.thread;
        if (instant || reducedMotion() || typeof thread.scrollTo !== 'function') thread.scrollTop = thread.scrollHeight;
        else thread.scrollTo({ top: thread.scrollHeight, behavior: 'smooth' });
    }

    /** 页头三步进度：当前步高亮，之前的步打勾；index 等于步数时全部完成。 */
    function setStep(index) {
        if (!state) return;
        state.step = index;
        Array.from(state.steps.children).forEach((item, i) => {
            item.classList.toggle('is-done', i < index);
            item.classList.toggle('is-current', i === index);
        });
        state.shell.style.setProperty('--onb-progress', `${Math.min(100, Math.round(((index + 0.5) / STEPS.length) * 100))}%`);
        if (index >= STEPS.length) state.shell.style.setProperty('--onb-progress', '100%');
    }

    function clock() {
        return new Date().toTimeString().slice(0, 5);
    }

    /** 左侧一行：FishTool 头像 + 消息区；连续的助手消息只在第一条显示头像。 */
    function botRow() {
        const last = state.column.lastElementChild;
        const row = el('div', 'onb-row is-bot');
        if (last && last.classList.contains('is-bot')) row.classList.add('is-cont');
        const avatar = el('img', 'onb-avatar');
        avatar.src = avatarUrl();
        avatar.alt = '';
        const body = el('div', 'onb-body');
        const meta = el('span', 'onb-meta');
        meta.append(el('b', '', 'FISHTOOL'), el('span', '', clock()));
        body.append(meta);
        row.append(avatar, body);
        state.column.append(row);
        scrollToEnd();
        return body;
    }

    function typingDots() {
        const dots = el('span', 'onb-typing');
        dots.setAttribute('aria-hidden', 'true');
        dots.append(el('i'), el('i'), el('i'));
        return dots;
    }

    /** 逐字输出；点一下对话区（state.fast）或系统要求减少动效时直接整段写出。 */
    async function stream(token, node, text) {
        const chars = Array.from(text);
        let shown = 0;
        while (shown < chars.length) {
            if (!alive(token)) return;
            if (state.fast || reducedMotion()) break;
            shown = Math.min(chars.length, shown + (chars.length > 60 ? 2 : 1));
            node.textContent = chars.slice(0, shown).join('');
            if (shown % 8 === 0) scrollToEnd(true);
            await wait(/[，。！？~、：]/.test(chars[shown - 1]) ? 110 : 26);
        }
        node.textContent = text;
        scrollToEnd(true);
    }

    // 输出完后把网址包成等宽代码样式；用 DOM 拼接，不拼 HTML 字符串。
    function highlight(node, words) {
        const text = node.textContent;
        const hits = (words || []).filter(word => text.indexOf(word) !== -1);
        if (!hits.length) return;
        node.textContent = '';
        let rest = text;
        hits.forEach(word => {
            const at = rest.indexOf(word);
            if (at === -1) return;
            node.append(document.createTextNode(rest.slice(0, at)), el('code', 'onb-code', word));
            rest = rest.slice(at + word.length);
        });
        node.append(document.createTextNode(rest));
    }

    /** 左侧助手消息：先显示「正在输入」，再流式输出。返回消息区，供追加卡片 / 链接。 */
    async function say(token, text, words) {
        if (!alive(token)) return null;
        state.fast = false;
        const body = botRow();
        const bubble = el('div', 'onb-bubble');
        const dots = typingDots();
        bubble.append(dots);
        body.append(bubble);
        await wait(reducedMotion() ? 60 : 480);
        if (!alive(token)) return null;
        dots.remove();
        const node = el('span', 'onb-text');
        bubble.append(node);
        bubble.classList.add('is-streaming');
        await stream(token, node, String(text));
        bubble.classList.remove('is-streaming');
        highlight(node, words);
        return alive(token) ? body : null;
    }

    /** 在助手消息下追加一条外链（官方文档 / 开放平台）；桌面端由壳交给系统浏览器打开。 */
    function addLink(body, label, href) {
        if (!body) return;
        const link = el('a', 'onb-link', label);
        link.href = href;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        body.append(link);
        scrollToEnd();
    }

    // ---------------- 用户侧气泡 ----------------
    /** 右侧一行（用户侧不显示头像）。 */
    function userRow() {
        const row = el('div', 'onb-row is-user');
        const body = el('div', 'onb-body');
        row.append(body);
        state.column.append(row);
        scrollToEnd();
        return { row, body };
    }

    /** 交互完成：气泡定格为一条已发送消息（API Key 只显示脱敏串）。 */
    function sent(row, text) {
        row.textContent = '';
        row.classList.add('is-sent');
        const body = el('div', 'onb-body');
        body.append(el('div', 'onb-bubble is-user-bubble', text));
        row.append(body);
        scrollToEnd();
    }

    /**
     * 右侧弹出一组可点的气泡按钮，返回被点中的那一项的 id。
     * @param {number} token 本轮对话序号。
     * @param {{id: string, label: string, primary?: boolean}[]} options 选项。
     * @returns {Promise<string|null>} 对话已退出时为 null。
     */
    function ask(token, options) {
        if (!alive(token)) return Promise.resolve(null);
        const { row, body } = userRow();
        const group = el('div', 'onb-actions');
        body.append(group);
        return new Promise(resolve => {
            state.pending = () => resolve(null);
            options.forEach(option => {
                const button = el('button', `onb-pill${option.primary === false ? ' is-ghost' : ''}`);
                button.type = 'button';
                button.append(el('span', '', option.label));
                if (option.primary !== false) {
                    const arrow = el('i', 'onb-pill-arrow');
                    arrow.innerHTML = '<svg aria-hidden="true"><use href="#i-arrow"/></svg>';
                    button.append(arrow);
                }
                button.addEventListener('click', event => {
                    event.stopPropagation();
                    if (!alive(token)) return;
                    state.pending = null;
                    sent(row, option.label);
                    resolve(option.id);
                });
                group.append(button);
            });
            const first = group.querySelector('button');
            if (first) first.focus();
        });
    }

    let inputSeq = 0;

    /**
     * 右侧弹出一个可输入的气泡：先是按钮，点开变成输入框；回车或点发送提交。
     * @param {number} token 本轮对话序号。
     * @param {{label: string, placeholder?: string, type?: string, validate?: Function,
     *          display?: Function, fill?: {label: string, value: string}, hint?: string}} opts 输入设置。
     * @returns {Promise<string|null>} 去掉首尾空白后的输入；对话已退出时为 null。
     */
    function askInput(token, opts) {
        if (!alive(token)) return Promise.resolve(null);
        const { row, body } = userRow();
        const pill = el('button', 'onb-pill is-input');
        pill.type = 'button';
        // 可输入的气泡用「笔」图标，与只需点击的箭头气泡区分开。
        const pen = el('i', 'onb-pill-arrow is-pen');
        pen.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="m13 7 4 4"/></svg>';
        pill.append(el('span', '', opts.label), pen);
        body.append(pill);
        return new Promise(resolve => {
            state.pending = () => resolve(null);
            const open = () => {
                pill.remove();
                inputSeq += 1;
                const form = el('form', 'onb-compose');
                form.noValidate = true;
                const label = el('label', 'onb-compose-label', opts.label);
                const input = el('input', 'onb-input');
                input.id = `onb-input-${inputSeq}`;
                label.htmlFor = input.id;
                input.type = opts.type || 'text';
                input.placeholder = opts.placeholder || '';
                input.autocomplete = 'off';
                input.spellcheck = false;
                const send = el('button', 'onb-send');
                send.type = 'submit';
                send.setAttribute('aria-label', '发送');
                send.innerHTML = '<svg aria-hidden="true"><use href="#i-arrow"/></svg>';
                const field = el('div', 'onb-field');
                field.append(input, send);
                const error = el('small', 'onb-compose-error');
                error.setAttribute('role', 'alert');
                form.append(label, field);
                if (opts.fill) {
                    const fill = el('button', 'onb-fill', opts.fill.label);
                    fill.type = 'button';
                    fill.addEventListener('click', () => { input.value = opts.fill.value; input.focus(); });
                    form.append(fill);
                }
                if (opts.hint) form.append(el('small', 'onb-compose-hint', opts.hint));
                form.append(error);
                form.addEventListener('click', event => event.stopPropagation());
                // 回车提交不依赖浏览器的隐式提交；输入法组字时的回车（选词）不算提交。
                input.addEventListener('keydown', event => {
                    if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
                    event.preventDefault();
                    form.dispatchEvent(new Event('submit', { cancelable: true }));
                });
                form.addEventListener('submit', event => {
                    event.preventDefault();
                    if (!alive(token)) return;
                    const value = input.value.trim();
                    const problem = opts.validate ? opts.validate(value) : (value ? '' : '先填一下内容哦');
                    if (problem) {
                        error.textContent = problem;
                        field.classList.remove('is-shake');
                        void field.offsetWidth;
                        field.classList.add('is-shake');
                        input.focus();
                        return;
                    }
                    state.pending = null;
                    sent(row, opts.display ? opts.display(value) : value);
                    resolve(value);
                });
                body.append(form);
                input.focus();
                scrollToEnd();
            };
            pill.addEventListener('click', event => { event.stopPropagation(); open(); });
            pill.focus();
        });
    }

    /**
     * 模型选择：右侧列出接口返回的全部模型，点选一个后点旁边的「确认」。
     * @param {number} token 本轮对话序号。
     * @param {string[]} models 模型名列表。
     * @returns {Promise<string|null>} 选中的模型名；对话已退出时为 null。
     */
    function chooseModel(token, models) {
        if (!alive(token)) return Promise.resolve(null);
        const { row, body } = userRow();
        const panel = el('div', 'onb-models');
        panel.addEventListener('click', event => event.stopPropagation());
        let filter = null;
        if (models.length > 12) {
            filter = el('input', 'onb-input onb-model-filter');
            filter.type = 'search';
            filter.placeholder = `在 ${models.length} 个模型里搜索`;
            filter.setAttribute('aria-label', '搜索模型');
            panel.append(filter);
        }
        const list = el('div', 'onb-model-list');
        list.setAttribute('role', 'listbox');
        list.setAttribute('aria-label', '可选模型');
        panel.append(list, el('p', 'onb-model-foot', `共 ${models.length} 个模型 · 点选一个，再点它旁边的「确认」`));
        body.append(panel);
        let chosen = '';
        return new Promise(resolve => {
            state.pending = () => resolve(null);
            const submit = event => {
                event.stopPropagation();
                if (!chosen || !alive(token)) return;
                state.pending = null;
                sent(row, chosen);
                resolve(chosen);
            };
            // 只有一枚「确认」：点选哪个模型就接到哪个后面，与它拼成一枚胶囊；不重建列表，滚动位置不跳。
            const confirmBtn = el('button', 'onb-chip-confirm');
            confirmBtn.type = 'button';
            const arrow = el('i', 'onb-pill-arrow');
            arrow.innerHTML = '<svg aria-hidden="true"><use href="#i-arrow"/></svg>';
            confirmBtn.append(el('span', '', '确认'), arrow);
            confirmBtn.addEventListener('click', submit);
            const mark = (wrap, chip, on) => {
                wrap.classList.toggle('is-picked', on);
                chip.setAttribute('aria-selected', String(on));
                if (on) wrap.append(confirmBtn);
            };
            const render = () => {
                const q = filter ? filter.value.trim().toLowerCase() : '';
                list.textContent = '';
                models.filter(name => !q || name.toLowerCase().indexOf(q) !== -1).forEach(name => {
                    const wrap = el('span', 'onb-chip-wrap');
                    const chip = el('button', 'onb-chip');
                    chip.type = 'button';
                    chip.setAttribute('role', 'option');
                    chip.append(el('span', '', name));
                    if (name === 'deepseek-chat') chip.append(el('em', '', '推荐'));
                    chip.addEventListener('click', () => {
                        list.querySelectorAll('.onb-chip-wrap.is-picked').forEach(node => {
                            mark(node, node.querySelector('.onb-chip'), false);
                        });
                        chosen = name;
                        mark(wrap, chip, true);
                        confirmBtn.focus({ preventScroll: true });
                    });
                    wrap.append(chip);
                    mark(wrap, chip, name === chosen);
                    list.append(wrap);
                });
                if (!list.children.length) list.append(el('p', 'onb-model-empty', '没有匹配的模型'));
            };
            render();
            if (filter) filter.addEventListener('input', render);
            scrollToEnd();
            const first = filter || list.querySelector('button');
            if (first) first.focus({ preventScroll: true });
        });
    }

    // ---------------- 第 1 步：扫码登录 ----------------
    /**
     * 在助手消息下挂二维码卡片，复用欢迎页同一套扫码逻辑（app.auth.js 的 startQrLogin + 镜像展示）。
     * @returns {Promise<object|false|null>} 登录成功为用户信息，「稍后再登录」为 false，对话退出为 null。
     */
    function scanQr(token, body) {
        const card = el('div', 'onb-qr');
        const main = el('div', 'onb-qr-main');
        const frame = el('div', 'onb-qr-frame');
        const img = el('img', 'onb-qr-img');
        img.alt = 'B站登录二维码';
        frame.append(img, el('span', 'onb-qr-ok', '✓'));
        const status = el('p', 'onb-qr-status', '正在获取二维码...');
        status.setAttribute('aria-live', 'polite');
        const countdown = el('p', 'onb-qr-countdown');
        const actions = el('div', 'onb-qr-actions');
        const refresh = el('button', 'btn btn-secondary btn-sm', '重新生成');
        refresh.type = 'button';
        const later = el('button', 'onb-text-btn', '稍后再登录');
        later.type = 'button';
        actions.append(refresh, later);
        main.append(frame, status, countdown, actions);
        const facts = el('ul', 'onb-qr-facts');
        QR_FACTS.forEach(item => {
            const li = el('li');
            li.append(el('b', 'onb-fact-tag', item[0]), el('strong', '', item[1]), el('p', '', item[2]));
            facts.append(li);
        });
        card.append(main, facts);
        card.addEventListener('click', event => event.stopPropagation());
        body.append(card);
        scrollToEnd();

        return new Promise(resolve => {
            let done = false;
            const finish = value => {
                if (done) return;
                done = true;
                setQrMirror(null);
                if (state) state.pending = null;
                resolve(value);
            };
            state.pending = () => { stopQrPoll(); finish(null); };
            setQrMirror({
                status, img, countdown,
                onScanned: () => card.classList.add('is-scanned'),
                onExpired: () => card.classList.add('is-expired'),
                onError: () => card.classList.add('is-error'),
                onConfirmed: user => {
                    card.classList.remove('is-scanned', 'is-expired', 'is-error');
                    card.classList.add('is-confirmed');
                    refresh.disabled = true;
                    later.disabled = true;
                    window.setTimeout(() => finish(user || {}), 700);
                },
            });
            refresh.addEventListener('click', () => {
                card.classList.remove('is-scanned', 'is-expired', 'is-error');
                startQrLogin();
            });
            later.addEventListener('click', () => { stopQrPoll(); finish(false); });
            startQrLogin();
        });
    }

    /**
     * @returns {Promise<{status: string, name: string}|null>} status：'scanned' 扫码成功、'already' 本来就已登录、
     *          'later' 稍后再登录；对话退出为 null。
     */
    async function loginStep(token) {
        setStep(0);
        const login = currentLogin();
        let choice;
        if (login.ok) {
            const known = await say(token, `你已经登录过B站啦${login.name ? `（${login.name}）` : ''}，这一步可以直接跳过~`);
            if (!known) return null;
            choice = await ask(token, [
                { id: 'next', label: '继续配置AI大模型' },
                { id: 'scan', label: '换个账号重新扫码', primary: false },
            ]);
            if (choice === 'next') return { status: 'already', name: login.name };
        } else {
            choice = await ask(token, [{ id: 'scan', label: '扫码登录B站' }]);
        }
        if (choice !== 'scan') return null;
        const body = await say(token, '打开手机上的 B站 App，用「扫一扫」扫描下面的二维码，再在手机上点「确认登录」就好。');
        if (!body) return null;
        const user = await scanQr(token, body);
        if (user === null) return null;
        if (user === false) return { status: 'later', name: '' };
        return { status: 'scanned', name: String(user.username || user.uname || '') };
    }

    // ---------------- 第 2、3 步：模型地址 / API Key / 选模型 ----------------
    /** 补全常见写法：漏写 https://、粘贴了完整的 /chat/completions 端点、末尾多斜杠。 */
    function normalizeBase(value) {
        let url = String(value || '').trim();
        if (url && !/^[a-z][a-z0-9+.-]*:\/\//i.test(url) && /^[\w-]+(\.[\w-]+)+(:\d+)?(\/\S*)?$/.test(url)) url = `https://${url}`;
        return url.replace(/\/chat\/completions\/?$/i, '').replace(/\/+$/, '');
    }

    function validateBase(value) {
        if (!value) return '先填一下模型的调用地址哦';
        const url = normalizeBase(value);
        if (/\s/.test(url)) return '地址里不能有空格';
        if (!/^https?:\/\/[^/?#]+/i.test(url)) return '地址要以 http:// 或 https:// 开头，比如 https://api.deepseek.com';
        return '';
    }

    function validateKey(value) {
        if (!value) return '先把 API key 粘贴进来';
        if (/^https?:\/\//i.test(value)) return '这里要粘贴的是 API key，不是网址哦';
        if (/\s/.test(value)) return 'API key 里不应该有空格或换行，检查一下是不是多复制了内容';
        if (value.length < 8) return '这个 key 有点短，确认复制完整了吗？';
        return '';
    }

    function maskKey(key) {
        return key.length <= 10 ? '••••••••' : `${key.slice(0, 3)}••••••${key.slice(-4)}`;
    }

    /** 居中的等宽状态行（连接中 / 已连接 / 失败），模仿控制台日志。 */
    function statusLine(text) {
        const line = el('div', 'onb-status is-busy');
        line.append(el('i', 'onb-status-dot'), el('span', '', text));
        state.column.append(line);
        scrollToEnd();
        return {
            done(label, ok) {
                line.classList.remove('is-busy');
                line.classList.add(ok ? 'is-ok' : 'is-fail');
                line.lastChild.textContent = label;
            },
        };
    }

    /** 用本次填写的地址和 Key 拉模型列表；失败不弹窗，原因写进对话。 */
    async function fetchModels(token, base, key) {
        let host = base;
        try { host = new URL(base).host; } catch (e) { /* 校验过的地址解析失败时直接显示原文 */ }
        const line = statusLine(`CONNECTING.// ${host}`);
        const started = Date.now();
        let data;
        try {
            data = await apiRequest('/config/llm/models', {
                method: 'POST',
                body: JSON.stringify({ base_url: base, api_key: key }),
            }, false);
        } catch (error) {
            data = { success: false, message: error.message };
        }
        await wait(Math.max(0, 700 - (Date.now() - started)));
        if (!alive(token)) return null;
        const models = data && data.success && Array.isArray(data.models) ? data.models : [];
        if (models.length) {
            line.done(`CONNECTED.// ${models.length} MODELS`, true);
            return { ok: true, models };
        }
        line.done('FAILED.// 没有拿到模型列表', false);
        return { ok: false, message: (data && data.message) || '模型服务没有返回可用模型' };
    }

    function askBase(token) {
        return askInput(token, {
            label: '提供大模型调用地址',
            placeholder: 'https://api.deepseek.com',
            validate: validateBase,
            display: normalizeBase,
            fill: { label: '填入 DeepSeek 地址', value: 'https://api.deepseek.com' },
            hint: '支持 OpenAI 兼容格式的服务，本地 Ollama / LM Studio 也可以。',
        }).then(value => (value === null ? null : normalizeBase(value)));
    }

    function askKey(token) {
        return askInput(token, {
            label: '粘贴API key',
            type: 'password',
            placeholder: 'sk-...',
            validate: validateKey,
            display: maskKey,
            hint: 'Key 只发给本机的 FishTool，加密保存在这台电脑上；对话里只显示前后几位。',
        });
    }

    // 已配置过模型时先问一句：保持现状就不必重填 Key。
    async function savedLlm() {
        try {
            const data = await apiRequest('/config/llm', {}, false);
            const config = (data && data.config) || {};
            return config.api_key_masked ? { model: config.model || '', base: config.api_base || '' } : null;
        } catch (e) {
            return null;
        }
    }

    /** @returns {Promise<{base: string, key: string, model: string, keep?: boolean}|null>} 对话退出为 null。 */
    async function llmStep(token, login) {
        const opener = login.status === 'later'
            ? '没关系，B站登录随时可以在欢迎页右侧的登录卡补上。'
            : '太好了！你已经超过了67%的用户，';
        const words = ['base_url', 'https://api.deepseek.com'];
        const saved = await savedLlm();
        if (!alive(token)) return null;
        setStep(1);
        let intro;
        if (saved) {
            const known = await say(token, `${opener}我发现你之前已经接好了模型「${saved.model || '未命名'}」，要换一个吗？`);
            if (!known) return null;
            const keep = await ask(token, [
                { id: 'keep', label: '保持现在的配置' },
                { id: 'redo', label: '重新配置模型', primary: false },
            ]);
            if (keep === null) return null;
            if (keep === 'keep') return { keep: true, model: saved.model, base: saved.base, key: '' };
            intro = await say(token, `好的，那我们重新配置。${LLM_GUIDE}`, words);
        } else {
            intro = await say(token, `${opener}现在我们来完成AI大模型的配置吧，${LLM_GUIDE}`, words);
        }
        if (!intro) return null;
        addLink(intro, 'DeepSeek 接口文档', 'https://api-docs.deepseek.com/zh-cn/');
        let base = await askBase(token);
        if (base === null) return null;
        const keyIntro = await say(token, '好耶！现在我知道去哪里装上我的大脑了，现在我们需要输入API key，那是允许大脑运行的唯一密码');
        if (!keyIntro) return null;
        if (/deepseek\.com/i.test(base)) addLink(keyIntro, 'DeepSeek 开放平台 · 创建 API key', 'https://platform.deepseek.com/api_keys');
        let key = await askKey(token);
        if (key === null) return null;
        let models = null;
        for (;;) {
            const result = await fetchModels(token, base, key);
            if (!result) return null;
            if (result.ok) { models = result.models; break; }
            const fail = await say(token, `呜…我没能连上大脑：${result.message}。检查一下是地址还是 key 填错了？`);
            if (!fail) return null;
            const next = await ask(token, [
                { id: 'key', label: '重新粘贴API key' },
                { id: 'base', label: '修改调用地址' },
                { id: 'manual', label: '我知道模型名，手动填写', primary: false },
            ]);
            if (next === null) return null;
            if (next === 'manual') break;
            if (next === 'base') base = await askBase(token);
            else key = await askKey(token);
            if (base === null || key === null) return null;
        }
        setStep(2);
        let model;
        if (models) {
            if (!await say(token, '我找到我的脑子了！你想要我用哪一款模型？')) return null;
            model = await chooseModel(token, models);
        } else {
            if (!await say(token, '好，那直接告诉我模型名吧，比如 deepseek-chat。')) return null;
            model = await askInput(token, { label: '填写模型名', placeholder: 'deepseek-chat', validate: v => (v ? '' : '先填一下模型名') });
        }
        return model === null ? null : { base, key, model };
    }

    // ---------------- 保存与收尾 ----------------
    /** 写入后端：密钥必填、地址与模型一起提交，后端加密保存并热重载 LLM 客户端。 */
    async function saveLlm(token, llm) {
        const line = statusLine('SAVING.// 写入本地加密配置');
        try {
            await apiRequest('/config/llm', {
                method: 'POST',
                body: JSON.stringify({ api_key: llm.key, base_url: llm.base, model: llm.model }),
            }, false);
            if (!alive(token)) return null;
            line.done('SAVED.// 配置已加密保存到本机', true);
            return { ok: true };
        } catch (error) {
            if (!alive(token)) return null;
            line.done('FAILED.// 保存没有成功', false);
            return { ok: false, message: error.message };
        }
    }

    /** 完成卡：三项配置结果，落在助手消息下面。 */
    function summaryCard(body, login, llm) {
        const card = el('dl', 'onb-summary');
        const loginText = login.status === 'later' ? '稍后在欢迎页登录' : `已登录${login.name ? ` · ${login.name}` : ''}`;
        let host = llm.base || '已保存的地址';
        try { if (llm.base) host = new URL(llm.base).host; } catch (e) { /* 显示原文 */ }
        [
            ['01', 'B站登录态', loginText, login.status !== 'later'],
            ['02', '模型地址', host, true],
            ['03', '使用模型', llm.model || '已保存的模型', true],
        ].forEach(item => {
            const row = el('div', `onb-summary-row${item[3] ? ' is-ok' : ' is-warn'}`);
            row.append(el('dt', '', `${item[0]} ${item[1]}`), el('dd', '', item[2]));
            card.append(row);
        });
        body.append(card);
        scrollToEnd();
    }

    /** 主流程：登录 → 地址 → Key → 选模型 → 保存 → 下滑退出。 */
    async function runFlow(token) {
        if (!await say(token, '接下来我们将进入快速配置教程')) return;
        const login = await loginStep(token);
        if (!login) return;
        let llm = await llmStep(token, login);
        if (!llm) return;
        if (!llm.keep) {
            let saved = await saveLlm(token, llm);
            while (saved && !saved.ok) {
                if (!await say(token, `保存的时候出了点问题：${saved.message}`)) return;
                const retry = await ask(token, [
                    { id: 'retry', label: '再试一次' },
                    { id: 'later', label: '稍后去 03 配置页填写', primary: false },
                ]);
                if (retry === null) return;
                if (retry === 'later') { llm = null; break; }
                saved = await saveLlm(token, llm);
            }
            if (!saved) return;
        }
        setStep(STEPS.length);
        if (!llm) {
            if (!await say(token, '好的，模型配置留到之后再弄，你可以先逛逛各个功能~')) return;
        } else {
            const body = await say(token, '全部搞定！这些信息已经配置好了，我们回到工作台吧~');
            if (!body) return;
            summaryCard(body, login, llm);
        }
        // 这部分完成：稍作停留让用户看清结果，然后对话页向下滑出，回到欢迎页。
        statusLine('RETURNING.// 正在回到工作台');
        await wait(reducedMotion() ? 600 : 1800);
        const parts = [];
        if (login.status !== 'later') parts.push('B站登录态');
        if (llm) parts.push(`AI 模型（${llm.model}）`);
        if (alive(token)) exitStage(true, parts.length ? `${parts.join('与')}已就绪，相关功能可以直接使用。` : '');
    }

    /**
     * 退出对话：中途退出先确认；收尾时先切回欢迎页并刷新登录态 / 模型状态，再让对话页向下滑出。
     * @param {boolean} completed 是否走完了全部步骤。
     * @param {string} [notice] 完成提示文案；为空时不弹提示。
     */
    async function exitStage(completed, notice) {
        if (!state || state.leaving) return;
        if (!completed && state.step >= 0 && state.step < STEPS.length) {
            const ok = await showAppConfirm('已完成的 B站登录会保留，还没保存的模型信息不会写入。之后可以按 Ctrl+K 搜索「新手引导」重新打开。', {
                title: '退出新手引导？',
                confirmText: '退出引导',
                cancelText: '继续配置',
            });
            if (!ok || !state || state.leaving) return;
        }
        const current = state;
        current.leaving = true;
        if (typeof current.pending === 'function') {
            const pending = current.pending;
            current.pending = null;
            pending();
        }
        setQrMirror(null);
        setPageInert(false);
        if (typeof navigateTo === 'function') navigateTo('welcome');
        if (typeof loadAuthStatus === 'function') loadAuthStatus();
        if (typeof loadWelcomeOverviewStats === 'function') loadWelcomeOverviewStats();
        current.stage.classList.add('is-leaving');
        await wait(reducedMotion() ? 0 : 680);
        current.stage.remove();
        if (state === current) state = null;
        document.documentElement.classList.remove('onb-open');
        if (completed && notice && typeof showToast === 'function') {
            showToast(notice, { level: 'info', title: '快速配置完成', duration: 6000 });
        }
    }

    /** 从 Ctrl+K 等入口直接打开对话（不经过选择弹窗）。 */
    function open() {
        if (state) return;
        if (typeof closeAppModal === 'function') closeAppModal();
        openStage(null);
    }

    // 对话层打开期间：Esc 等同点「退出引导」；上面盖着确认弹窗时交给 app.ui.js 去关弹窗。
    // Ctrl+K 命令面板暂不响应，避免在对话层下面切页。捕获阶段处理，先于 app.ui.js 的全局快捷键。
    document.addEventListener('keydown', event => {
        if (!state || state.leaving) return;
        if ((event.ctrlKey || event.metaKey) && String(event.key).toLowerCase() === 'k') {
            event.preventDefault();
            event.stopPropagation();
            return;
        }
        if (event.key === 'Escape' || event.key === 'Esc') {
            if (document.querySelector('.app-modal-backdrop')) return;
            event.stopPropagation();
            exitStage(false);
        }
    }, true);

    window.FishOnboarding = { offer, open, reset: () => savePref('') };

})();
