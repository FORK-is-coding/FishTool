// ===== app.config.js —— 拆分自 app.js（配置管理：LLM配置 / 日志查看），原始行 L790-L1019 =====
// ============ 配置管理 ============

let monitorLLMRefineBusy = false;

// 将模型输入切换为手填框，保证模型接口不可用时仍能保存自定义模型名。
function useManualModelInput(message = '') {
    const input = document.getElementById('llm-model');
    const select = document.getElementById('llm-model-select');
    const status = document.getElementById('llm-model-status');
    if (input) input.style.display = '';
    if (select) select.style.display = 'none';
    if (status) status.textContent = message;
}

// 将后端返回的模型名称填充到下拉框，并同步当前选择值。
function useModelSelect(models, currentModel = '') {
    const input = document.getElementById('llm-model');
    const select = document.getElementById('llm-model-select');
    const status = document.getElementById('llm-model-status');
    if (!input || !select || !Array.isArray(models) || models.length === 0) {
        useManualModelInput('未获取到模型，当前支持手动填写。');
        return;
    }
    select.innerHTML = models.map(model =>
        `<option value="${escapeHtml(model)}">${escapeHtml(model)}</option>`
    ).join('');
    // 当前配置不在服务列表中时仍保留它，避免打开页面意外改动配置。
    if (currentModel && !models.includes(currentModel)) {
        select.insertAdjacentHTML('afterbegin', `<option value="${escapeHtml(currentModel)}">${escapeHtml(currentModel)}（当前配置）</option>`);
    }
    select.value = currentModel || models[0];
    input.value = select.value;
    input.style.display = 'none';
    select.style.display = '';
    status.textContent = `已加载 ${models.length} 个模型`;
    select.onchange = () => { input.value = select.value; };
}

// 根据当前 Base URL 与 API Key 请求模型列表；失败只降级，不阻断配置页。
async function loadLLMModels() {
    const baseUrl = document.getElementById('llm-base-url')?.value.trim();
    const apiKey = document.getElementById('llm-api-key')?.value.trim();
    const status = document.getElementById('llm-model-status');
    if (status) status.textContent = '正在获取模型列表...';
    try {
        // 空白密钥表示“本次没填”，必须省略 api_key 字段而不是发空串：
        // 后端把空串当作明确未填会直接拒绝，导致页面加载时无法回退已保存的密钥（#87）。
        const payload = apiKey ? { base_url: baseUrl, api_key: apiKey } : { base_url: baseUrl };
        const data = await apiRequest('/config/llm/models', {
            method: 'POST',
            body: JSON.stringify(payload)
        });
        if (data.success && data.models?.length) {
            useModelSelect(data.models, document.getElementById('llm-model')?.value.trim());
        } else {
            useManualModelInput(data.message || '模型列表获取失败，当前支持手动填写。');
        }
    } catch (error) {
        // apiRequest 已记录错误；这里仅恢复可编辑输入框，避免页面卡死。
        useManualModelInput(`模型列表获取失败，当前支持手动填写：${error.message}`);
    }
}

// 加载已保存的 AI 大模型配置，再自动探测模型列表。
async function loadLLMConfig() {
    try {
        const data = await apiRequest('/config/llm');
        const config = data.config || {};
        document.getElementById('llm-base-url').value = config.api_base || 'https://api.openai.com/v1';
        document.getElementById('llm-model').value = config.model || 'gpt-3.5-turbo';
        const limitInput = document.getElementById('llm-daily-limit');
        if (limitInput && Number.isInteger(config.daily_token_limit)) {
            limitInput.value = String(config.daily_token_limit);
        }
        const maxTokensInput = document.getElementById('llm-max-tokens');
        if (maxTokensInput && Number.isInteger(config.max_tokens)) {
            maxTokensInput.value = String(config.max_tokens);
        }
        // 未保存过 API Key 时自动展开新手指引，已配置好时默认收起让核心配置居中聚焦。
        const guideCollapse = document.getElementById('ai-guide-collapse');
        if (guideCollapse) guideCollapse.open = !config.api_key_masked;
        if (typeof setSideCapsuleDot === 'function') {
            setSideCapsuleDot('cap-dot-llm', config.api_key_masked ? 'is-ok' : 'is-warn', config.api_key_masked ? `AI 模型：${config.model || '已配置'}` : 'AI 模型：未配置 Key');
        }
        await loadLLMModels();
    } catch (error) {
        console.error('加载 AI 大模型配置失败:', error);
        useManualModelInput('配置读取失败，当前支持手动填写。');
    }
}

// 读取评论监控疑难评论 AI 复核开关；接口失败时就地提示且不弹打断性模态框。
async function loadMonitorLLMRefineConfig() {
    const checkbox = document.getElementById('monitor-llm-refine-enabled');
    const button = document.getElementById('save-monitor-llm-refine-btn');
    const status = document.getElementById('monitor-llm-refine-status');
    if (!checkbox || !button || monitorLLMRefineBusy) return;
    monitorLLMRefineBusy = true;
    checkbox.disabled = button.disabled = true;
    if (status) status.textContent = '';
    try {
        const data = await apiRequest('/config/', {}, false);
        checkbox.defaultChecked = checkbox.checked = data.config?.monitor?.llm_refine_enabled === true;
        checkbox.disabled = button.disabled = false;
    } catch (error) {
        if (status) status.textContent = `开关状态读取失败：${error.message}`;
    } finally {
        monitorLLMRefineBusy = false;
    }
}

// 保存评论监控疑难评论 AI 复核开关，按后端返回实际生效值回显，失败时恢复最近一次已保存状态。
async function saveMonitorLLMRefineConfig() {
    const checkbox = document.getElementById('monitor-llm-refine-enabled');
    const button = document.getElementById('save-monitor-llm-refine-btn');
    const status = document.getElementById('monitor-llm-refine-status');
    if (!checkbox || !button || button.disabled || monitorLLMRefineBusy) return;
    const nextValue = Boolean(checkbox.checked);
    monitorLLMRefineBusy = true;
    checkbox.disabled = button.disabled = true;
    try {
        const resp = await apiRequest('/config/', {
            method: 'PUT',
            body: JSON.stringify({ key: 'monitor.llm_refine_enabled', value: nextValue })
        }, false);
        const effective = typeof resp?.value === 'boolean' ? resp.value : nextValue;
        checkbox.defaultChecked = checkbox.checked = effective;
        if (status) status.textContent = '';
        showAppAlert(effective ? '已开启疑难评论 AI 复核' : '已关闭疑难评论 AI 复核');
    } catch (error) {
        checkbox.checked = checkbox.defaultChecked;
        showAppAlert(`保存失败: ${error.message}`);
    } finally {
        checkbox.disabled = button.disabled = false;
        monitorLLMRefineBusy = false;
    }
}

// Base URL 失焦时刷新模型，减少输入过程中的无效请求。
document.getElementById('llm-base-url')?.addEventListener('change', loadLLMModels);

async function saveLLMConfig() {
    const apiKey = document.getElementById('llm-api-key').value;
    const baseUrl = document.getElementById('llm-base-url').value;
    const model = document.getElementById('llm-model').value;
    
    if (!apiKey.trim()) {
        showAppAlert('请输入API Key');
        return;
    }

    try {
        // 去掉首尾空白后为空的 base_url / model 直接省略：后端把“省略”当作保留已保存值，
        // 把空串当作非法输入（422）。api_key 上面已经保证非空。
        const payload = { api_key: apiKey.trim() };
        if (baseUrl.trim()) payload.base_url = baseUrl.trim();
        if (model.trim()) payload.model = model.trim();
        await apiRequest('/config/llm', {
            method: 'POST',
            body: JSON.stringify(payload)
        });
        
        showAppAlert('配置保存成功！');
    } catch (error) {
        showAppAlert(`保存失败: ${error.message}`);
    }
}

// 全局每日 token 上限单独保存：走通用 PUT /config/，后端会校验取值并热重载 LLM 客户端。
// 不复用 saveLLMConfig，避免用户只改上限也要重新输入 API Key。
async function saveLLMDailyLimit() {
    const input = document.getElementById('llm-daily-limit');
    const raw = input ? input.value.trim() : '';
    const value = Number(raw);
    if (raw === '' || !Number.isInteger(value) || value < 0) {
        showAppAlert('每日 token 上限必须是不小于 0 的整数（0 表示不限制）');
        return;
    }
    try {
        await apiRequest('/config/', {
            method: 'PUT',
            body: JSON.stringify({ key: 'llm.daily_token_limit', value })
        });
        showAppAlert(value === 0 ? '已设置为不限制每日 token 用量' : `每日 token 上限已设置为 ${value}`);
    } catch (error) {
        showAppAlert(`保存失败: ${error.message}`);
    }
}

// 单次输出上限（llm.max_tokens）单独保存：同样走 PUT /config/，后端校验取值并热重载 LLM 客户端。
async function saveLLMMaxTokens() {
    const input = document.getElementById('llm-max-tokens');
    const raw = input ? input.value.trim() : '';
    const value = Number(raw);
    if (raw === '' || !Number.isInteger(value) || value < 1) {
        showAppAlert('单次输出上限必须是大于 0 的整数');
        return;
    }
    try {
        await apiRequest('/config/', {
            method: 'PUT',
            body: JSON.stringify({ key: 'llm.max_tokens', value })
        });
        showAppAlert(`单次输出上限已设置为 ${value}`);
    } catch (error) {
        showAppAlert(`保存失败: ${error.message}`);
    }
}

function formatTodayUsage(today) {
    if (!today) return '';
    const used = Number.isInteger(today.total_tokens) ? today.total_tokens : '未知';
    const limit = Number(today.limit) > 0 ? today.limit : '不限制';
    return `<p>今日已用: ${escapeHtml(String(used))} / 上限: ${escapeHtml(String(limit))}</p>`;
}

async function loadLLMUsage() {
    showLoading('llm-usage');

    try {
        const data = await apiRequest('/config/llm/usage?days=7');

        const usage = data.daily_usage.map(day => `
            <p>${day.date}: ${day.total_tokens} tokens (${day.request_count} 次请求)</p>
        `).join('');

        document.getElementById('llm-usage').innerHTML = `
            ${formatTodayUsage(data.today)}
            <h4>最近7天用量</h4>
            <p>总Token: ${data.total_tokens} | 总请求: ${data.total_requests}</p>
            ${usage}
        `;
    } catch (error) {
        document.getElementById('llm-usage').innerHTML = `<p style="color: red;">加载失败: ${escapeHtml(error.message)}</p>`;
    }
}

// ============ 日志查看 ============

let logCursor = null;
let logPollTimer = null;
let logRecords = [];
let logQueryKey = '';
let logAutoScrollEnabled = true;

/** 同步更新「跟随底部」开关按钮外观与无障碍状态。 */
function updateLogAutoScrollButton() {
    const btn = document.getElementById('log-autoscroll-btn');
    if (!btn) return;
    const text = btn.querySelector('.log-autoscroll-text');
    btn.classList.toggle('is-active', logAutoScrollEnabled);
    btn.classList.toggle('is-paused', !logAutoScrollEnabled);
    btn.setAttribute('aria-pressed', logAutoScrollEnabled ? 'true' : 'false');
    btn.title = logAutoScrollEnabled ? '点击暂停自动跟随底部，便于向上翻看历史日志' : '点击恢复自动跟随底部，并立即回到底部';
    if (text) text.textContent = logAutoScrollEnabled ? '跟随底部 · 开启' : '已暂停滚动 · 恢复';
}

/** 切换是否自动跟随到日志底部；恢复开启时立即滚到底部。 */
function toggleLogAutoScroll(nextEnabled) {
    logAutoScrollEnabled = typeof nextEnabled === 'boolean' ? nextEnabled : !logAutoScrollEnabled;
    updateLogAutoScrollButton();
    if (logAutoScrollEnabled) {
        const container = document.getElementById('logs-content');
        if (container) container.scrollTop = container.scrollHeight;
    }
}

/** 获取当前日志筛选级别，默认展示四个用户可筛选级别。 */
function getSelectedLogLevels() {
    return [...document.querySelectorAll('.log-level-filters input[type="checkbox"]:checked')]
        .filter(input => input.id !== 'log-autoscroll' && input.value && input.value !== 'on')
        .map(input => input.value).join(',');
}

/** 生成稳定的日志文本，供复制和导出使用。 */
function formatLogRecord(record) {
    return `[${record.timestamp}] [${record.level}] [${record.source}] ${record.message}`;
}

/** 按级别标签渲染结构化日志，所有字段均走转义。 */
function renderLogs() {
    const container = document.getElementById('logs-content');
    const count = document.getElementById('logs-count');
    if (!container) return;
    const prevScrollTop = container.scrollTop;
    if (!logRecords.length) {
        container.innerHTML = '<div class="logs-empty">暂无匹配日志，等待新记录...</div>';
    } else {
        container.innerHTML = logRecords.map((record, index) => `
            <article class="log-entry log-${escapeHtml(record.level.toLowerCase())}" data-log-index="${index}">
                <time class="log-timestamp">${escapeHtml(record.timestamp)}</time>
                <span class="log-level-chip level-${escapeHtml(record.level.toLowerCase())}">${escapeHtml(record.level)}</span>
                <span class="log-source">${escapeHtml(record.source)}</span>
                <pre class="log-message">${escapeHtml(record.message)}</pre>
                <button class="log-copy-button" type="button" title="复制日志" onclick="copyLogRecord(${index})">复制</button>
            </article>`).join('');
    }
    if (count) count.textContent = `${logRecords.length} 条`;
    if (logAutoScrollEnabled) {
        container.scrollTop = container.scrollHeight;
    } else {
        container.scrollTop = prevScrollTop;
    }
}

/** 向上滚轮或回到底部时，仅在用户上翻查看历史时自动切为暂停，避免打断定位。 */
function bindLogScrollSync() {
    const container = document.getElementById('logs-content');
    if (!container || container.dataset.scrollSyncBound === '1') return;
    container.dataset.scrollSyncBound = '1';
    container.addEventListener('wheel', event => {
        if (event.deltaY < 0 && logAutoScrollEnabled) {
            toggleLogAutoScroll(false);
        }
    }, { passive: true });
}

/** 清空当前日志面板视图（不删除服务器日志文件）。 */
function clearLogsView() {
    logRecords = [];
    renderLogs();
    const status = document.getElementById('logs-status');
    if (status) status.textContent = '已清空当前视图 · 等待新日志';
}

/** 拉取一次日志；reset=true 时重新建立文件偏移游标。 */
async function loadLogs(reset = false) {
    const logType = document.getElementById('log-type').value;
    const keyword = document.getElementById('log-keyword')?.value.trim() || '';
    const status = document.getElementById('logs-status');
    const queryKey = `${logType}|${getSelectedLogLevels()}|${keyword}`;
    if (logQueryKey !== queryKey) {
        reset = true;
        logQueryKey = queryKey;
    }
    if (reset) {
        logCursor = null;
        logRecords = [];
    }
    const query = new URLSearchParams({
        log_type: logType,
        levels: getSelectedLogLevels() || 'DEBUG,INFO,WARNING,ERROR',
        limit: '200'
    });
    if (keyword) query.set('keyword', keyword);
    if (logCursor) query.set('cursor', logCursor);
    try {
        const data = await apiRequest(`/logs/?${query.toString()}`);
        const prevLength = logRecords.length;
        const hadTrim = logRecords.length >= 500;
        let appendedCount = 0;
        logCursor = data.cursor || logCursor;
        if (data.records?.length) {
            const existing = new Set(logRecords.map(formatLogRecord));
            const nextRecords = data.records.filter(record => !existing.has(formatLogRecord(record)));
            appendedCount = nextRecords.length;
            if (nextRecords.length) {
                logRecords.push(...nextRecords);
                logRecords = logRecords.slice(-500);
            }
        }
        // 已暂停自动滚动且只是轮询无新日志时，避免无意义重绘造成文本选区抖动或滚动跳动。
        if (reset || appendedCount > 0 || prevLength === 0 || (hadTrim && appendedCount > 0)) {
            renderLogs();
        }
        if (status) status.textContent = '实时轮询中 · 每 2 秒更新';
    } catch (error) {
        if (status) status.textContent = `连接异常 · ${error.message}`;
        renderLogs();
    }
}

/** 启动日志增量轮询，避免重复创建定时器。 */
function startLogPolling() {
    bindLogScrollSync();
    updateLogAutoScrollButton();
    if (logPollTimer) return;
    loadLogs(true);
    logPollTimer = window.setInterval(() => loadLogs(false), 2000);
}

/** 复制单条结构化日志，兼容不支持 Clipboard API 的浏览器。 */
async function copyLogRecord(index) {
    const text = formatLogRecord(logRecords[index]);
    try {
        await navigator.clipboard.writeText(text);
    } catch (error) {
        const textarea = document.createElement('textarea');
        textarea.value = text;
        document.body.appendChild(textarea);
        textarea.select();
        document.execCommand('copy');
        textarea.remove();
    }
}

/** 下载当前筛选出的 WARNING/ERROR 日志文本。 */
function exportProblemLogs() {
    const records = logRecords.filter(record => ['WARNING', 'ERROR', 'CRITICAL'].includes(record.level));
    const body = records.length ? records.map(formatLogRecord).join('\n') : '暂无 WARNING / ERROR 日志';
    const blob = new Blob([body], { type: 'text/plain;charset=utf-8' });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    // 桌面端 Chromium 83 没有 String.prototype.replaceAll，用全局正则替换。
    link.download = `bili_ops_errors_${new Date().toISOString().slice(0, 19).replace(/:/g, '-')}.txt`;
    link.click();
    URL.revokeObjectURL(link.href);
}

document.addEventListener('change', event => {
    if (event.target.closest('.log-level-filters') || event.target.id === 'log-type') loadLogs(true);
});
