// ===== app.up.js —— 拆分自 app.js（UP主拆解 & 账号自诊），原始行 L1021-L1438 =====
// ============ 头部UP主拆解 & 账号自诊模块 ============

// 最近一次成功的自诊结果；导出报告只使用这份快照，不再重新抓取账号数据。
let diagnosisState = null;

// 加载分析分区列表（头部UP拆解 + 账号自诊共用）
async function loadAnalysisZones() {
    try {
        const data = await apiRequest('/analysis/categories');
        const zones = data.data || [];
        
        // 头部UP拆解分区下拉
        const analysisSelect = document.getElementById('analysis-zone-select');
        if (analysisSelect) {
            analysisSelect.innerHTML = zones.map(z => 
                `<option value="${escapeHtml(z.name)}">${escapeHtml(z.name)}</option>`
            ).join('');
        }
        
        // 账号自诊对比分区下拉（首项为不对比）
        const diagnosisSelect = document.getElementById('diagnosis-zone-select');
        if (diagnosisSelect) {
            diagnosisSelect.innerHTML = '<option value="">不对比分区</option>' + zones.map(z => 
                `<option value="${escapeHtml(z.name)}">${escapeHtml(z.name)}</option>`
            ).join('');
        }
    } catch (error) {
        console.error('加载分析分区失败:', error);
    }
}

async function fetchTopUps() {
    const category = document.getElementById('analysis-zone-select').value;
    const limit = parseInt(document.getElementById('analysis-limit').value) || 10;
    
    if (!category) {
        showAppAlert('请选择分区');
        return;
    }
    
    showLoading('top-ups-result');
    
    try {
        const data = await apiRequest('/analysis/category-top-ups', {
            method: 'POST',
            body: JSON.stringify({ category, limit })
        });
        renderTopUpsResult(data.data);
    } catch (error) {
        document.getElementById('top-ups-result').innerHTML = `<p style="color: red;">获取失败: ${escapeHtml(error.message)}</p>`;
    }
}

// 渲染分区头部 UP 列表：UP 卡片与一键填入分析框按钮。
function renderTopUpsResult(result) {
    const ups = (result.up_list || []).map((up, i) => `
        <article class="up-rank-item">
            <div class="up-rank-head">
                <span class="up-rank-no">${String(i + 1).padStart(2, '0')}</span>
                <h4>${escapeHtml(up.name || '未知UP主')}</h4>
                <button class="btn btn-secondary btn-sm" type="button"
                        onclick="document.getElementById('analyze-uid').value='${Number(up.uid || up.mid) || ''}'; analyzeUp();">
                    分析TA
                </button>
            </div>
            <p class="up-rank-meta">
                粉丝 ${escapeHtml(String(up.follower_count ?? up.fans ?? '未知'))} ·
                充电 ${escapeHtml(String(up.charge_count ?? '未知'))} ·
                总播放 ${escapeHtml(String(up.total_play ?? up.play_count ?? up.play ?? '未知'))} ·
                UID ${escapeHtml(String(up.uid || up.mid || '未知'))}
            </p>
        </article>
    `).join('');

    document.getElementById('top-ups-result').innerHTML = `
        <p class="hotspot-result-summary">分区: ${escapeHtml(String(result.category))} | 获取到 ${escapeHtml(String(result.count))} 位UP主 · 点击「分析TA」即在右侧展开拆解</p>
        ${ups || '<p>暂无数据</p>'}
    `;
}

// 将数值格式化为适合概要卡展示的万/亿单位。
function formatUpMetric(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return '暂无数据';
    if (number >= 100000000) return `${(number / 100000000).toFixed(1).replace(/\.0$/, '')}亿`;
    if (number >= 10000) return `${(number / 10000).toFixed(1).replace(/\.0$/, '')}万`;
    return number.toLocaleString('zh-CN');
}

// 每千粉转化率：guard/charge 数 ÷ 粉丝数 × 1000（‰）。粉丝为 0 或指标缺失显示 --。
function formatUpPermille(value, follower) {
    if (value === null || value === undefined) return '--';
    const v = Number(value);
    const f = Number(follower);
    if (!isFinite(v) || !isFinite(f) || f <= 0) return '--';
    return `${(v / f * 1000).toFixed(1)}‰`;
}

// 将分析文本按换行分段，保留AI大模型输出的阅读节奏。
function renderAnalysisText(value) {
    const text = String(value ?? '').trim();
    if (!text) return '<p class="card-empty">暂无数据</p>';
    return text.split(/\n+/).filter(Boolean)
        .map(paragraph => `<p>${escapeHtml(paragraph)}</p>`).join('');
}

// 渲染单个运营策略维度卡片。
function renderStrategyCard(dimension, fields) {
    const safeFields = fields && typeof fields === 'object' ? fields : {};
    return `
        <article class="card strategy-card">
            <h4 class="card-title">${escapeHtml(dimension)}</h4>
            ${['核心观察', '具体打法', '关键要点'].map(section => `
                <section class="card-section">
                    <h5>${section}</h5>
                    <div class="card-section-content">${renderAnalysisText(safeFields[section])}</div>
                </section>
            `).join('')}
        </article>
    `;
}

// 分析单个UP主运营策略
async function analyzeUp() {
    const uidOrUrl = document.getElementById('analyze-uid').value.trim();
    if (!uidOrUrl) {
        showAppAlert('请输入UP主UID或主页链接');
        return;
    }

    showLoading('analysis-result', {
        message: '正在创建UP主拆解任务',
    });

    try {
        const started = await apiRequest('/analysis/analyze-up/tasks', {
            method: 'POST',
            body: JSON.stringify({ uid_or_url: uidOrUrl })
        });
        const result = await pollTask(
            `/analysis/analyze-up/tasks/${started.task_id}`,
            'analysis-result'
        );
        renderAnalyzeUpResult(result);
    } catch (error) {
        document.getElementById('analysis-result').innerHTML = `<p class="analysis-error">分析失败: ${escapeHtml(error.message)}</p>`;
    }
}

// 渲染 UP 主拆解结果：概要卡 + 运营策略 + 原始输出。
function renderAnalyzeUpResult(result) {
    const upEnvelope = result.up_data || {};
    const up = { ...upEnvelope, ...(upEnvelope.data || {}) };
    const analysis = result.analysis || {};
    const displayName = up.name || '暂无数据';
    const displayUid = up.uid || '暂无数据';

    let html = `
        <div class="analysis-dashboard">
            ${buildUpSummaryHtml(up, displayName, displayUid)}
    `;
    html += buildStrategySectionHtml(analysis);
    html += '</div>';
    document.getElementById('analysis-result').innerHTML = html;
}

// 构建 UP 主概要卡片：头像、昵称、UID 与核心指标。
function buildUpSummaryHtml(up, displayName, displayUid) {
    const face = String(up.face || '').trim();
    const faceUrl = face.startsWith('//') ? `https:${face}` : face;
    const avatar = faceUrl
        ? `<img class="up-avatar" src="${escapeHtml(faceUrl)}" alt="${escapeHtml(displayName)}头像">`
        : '<div class="up-avatar up-avatar-placeholder">暂无头像</div>';

    return `
        <article class="card up-summary-card">
            ${avatar}
            <div class="up-summary-main">
                <p class="dashboard-eyebrow">UP主数据概要</p>
                <h3>${escapeHtml(displayName)}</h3>
                <span>UID ${escapeHtml(displayUid)}</span>
            </div>
            <div class="up-summary-metrics">
                <div class="metric-item"><span>粉丝数</span><strong>${formatUpMetric(up.fans)}</strong></div>
                <div class="metric-item"><span>充电人数</span><strong>${formatUpMetric(up.charge_count)}</strong></div>
                <div class="metric-item"><span>每千粉舰长率</span><strong>${formatUpPermille(up.guard_count, up.fans)}</strong></div>
                <div class="metric-item"><span>每千粉充电率</span><strong>${formatUpPermille(up.charge_count, up.fans)}</strong></div>
                <div class="metric-item"><span>总播放</span><strong>${formatUpMetric(up.total_play)}</strong></div>
            </div>
        </article>
    `;
}

// 构建运营策略区块：成功时展示策略卡与原始输出，失败时展示提示。
function buildStrategySectionHtml(analysis) {
    if (analysis.success === true && analysis.analysis) {
        const strategy = analysis.analysis;
        const dimensions = ['选题方向', '标题套路', '封面风格', '发布节奏', '互动引导'];
        let html = `
            <div class="analysis-heading">
                <p class="dashboard-eyebrow">OPERATIONS PLAYBOOK</p>
                <h3>运营策略分析</h3>
            </div>
            <div class="strategy-card-grid">
                ${dimensions.map(dimension => renderStrategyCard(dimension, strategy[dimension])).join('')}
            </div>
        `;
        if (analysis.raw_text) {
            html += `
                <details class="raw-output-details">
                    <summary>查看原始输出</summary>
                    <div>${renderAnalysisText(analysis.raw_text)}</div>
                </details>
            `;
        }
        return html;
    }
    return `<div class="analysis-notice">${escapeHtml(analysis.message || '暂无策略分析（可能需要配置AI大模型）')}</div>`;
}

// 账号自诊大屏
const diagnosisCharts = {};

// 获取或初始化账号自诊图表实例：优先复用已存在实例，未初始化时才创建。
function getDiagnosisChart(elementId) {
    const element = document.getElementById(elementId);
    if (!element || typeof window.echarts === 'undefined') return null;
    const chart = window.echarts.getInstanceByDom(element) || window.echarts.init(element, null, { renderer: 'canvas' });
    diagnosisCharts[elementId] = chart;
    return chart;
}

// 安全数值转换：空值或非法数字回退到默认值，避免图表和文案出现 NaN。
function diagnosisNumber(value, fallback = 0) {
    if (value === null || value === undefined || value === '') return fallback;
    const number = Number(value);
    return Number.isFinite(number) ? number : fallback;
}

// 业务图表专用可空数值：空值/布尔/非法保持 null（不落 0），供柱状/雷达区分“缺失”与“真实 0”。
function diagnosisNullableNumber(value) {
    if (value === null || value === undefined || value === '' || typeof value === 'boolean') return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
}

// 格式化自诊指标：数字千分位 + 可选后缀，空值统一显示“暂无数据”。
function formatDiagnosisMetric(value, suffix = '') {
    if (value === null || value === undefined || value === '') return '暂无数据';
    const number = Number(value);
    if (!Number.isFinite(number)) return '暂无数据';
    return `${number.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}${suffix}`;
}

// 汇总互动效率三项指标：统一换算成 0-100 分数供雷达图使用，超限封顶。
function engagementScores(engagement) {
    // 自诊接口的三项互动指标均为百分比；图表按 0-100% 映射，超过上限显示到顶。
    const dimensions = [
        { name: '粉丝触达', raw: diagnosisNullableNumber(engagement.play_to_fans_ratio) },
        { name: '评论效率', raw: diagnosisNullableNumber(engagement.comment_to_play_ratio) },
        { name: '收藏效率', raw: diagnosisNullableNumber(engagement.favorite_to_play_ratio) },
    ];
    // 缺失维度 score 保持 null，不画成 0 分；真实 0 仍映射为 0。
    return dimensions.map(item => ({
        ...item,
        score: item.raw === null ? null : Math.min(100, Math.max(0, item.raw)),
    }));
}

// 把百分比指标格式化为带 % 的展示字符串。
function formatEngagementPercent(value) {
    if (value === null || value === undefined || value === '') return '暂无数据';
    const number = Number(value);
    if (!Number.isFinite(number)) return '暂无数据';
    return `${number.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}%`;
}

// 渲染账号全部视频的词云：按词频加权字号，最多展示 40 个标签。
function renderAccountTagCloud(tagCloud) {
    const entries = Object.entries(tagCloud?.word_frequency || {}).slice(0, 40);
    if (!entries.length) return '<p class="card-empty">暂无可用视频标签</p>';
    const maxFrequency = Math.max(...entries.map(([, count]) => diagnosisNumber(count, 1)));
    return `<div class="account-tag-cloud" aria-label="账号全部视频标签词云">${entries.map(([tag, count], index) => {
        const weight = diagnosisNumber(count, 1) / maxFrequency;
        const size = 14 + Math.round(weight * 20);
        return `<span class="tag-cloud-word tone-${index % 5}" style="font-size:${size}px" title="${escapeHtml(tag)} · ${count}次">${escapeHtml(tag)}</span>`;
    }).join('')}</div>`;
}

// 渲染 AI 运营建议卡片：优先使用结构化文本，缺失时回退到原文。
function renderAIResearch(aiReport) {
    if (!aiReport?.success) {
        return `<section class="ai-research-grid"><article class="ai-research-card ai-unavailable"><h4>AI 调研报告与运营点评</h4><p>${escapeHtml(aiReport?.message || 'AI调研暂不可用')}</p></article></section>`;
    }
    const highlights = (aiReport.highlights || []).map(item => `<li>${escapeHtml(item)}</li>`).join('');
    return `<section class="ai-research-grid">
        <article class="ai-research-card"><p class="dashboard-eyebrow">AI RESEARCH</p><h4>账号调研报告</h4><p>${escapeHtml(aiReport.report)}</p>${highlights ? `<ul>${highlights}</ul>` : ''}</article>
        <article class="ai-research-card"><p class="dashboard-eyebrow">OPERATIONS REVIEW</p><h4>运营点评</h4><p>${escapeHtml(aiReport.commentary)}</p><small>${escapeHtml(aiReport.model || '')} · ${formatDate(aiReport.generated_at)}</small></article>
    </section>`;
}

// 读取 style.base.css 的设计令牌；导出报告的截图与 Canvas 重绘与页面配色一致。
function diagnosisToken(name, fallback) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

// 渲染自诊三张图表：播放量走势、互动效率雷达、分区基准对比。
function renderDiagnosisCharts(videoStats, engagement, benchmark) {
    const theme = getDashboardChartTheme();
    renderDiagnosisVolumeChart(getDiagnosisChart('diagnosis-volume-chart'), videoStats, theme);
    renderDiagnosisEngagementChart(getDiagnosisChart('diagnosis-engagement-chart'), engagement, theme);
    renderDiagnosisBenchmarkChart(getDiagnosisChart('diagnosis-benchmark-chart'), benchmark, theme);
}

// 把 ECharts 图表截成 PNG data URI；导出 PDF 时保持页面上的白底配色。
function captureDiagnosisChartImage(elementId) {
    try {
        const element = document.getElementById(elementId);
        if (!element || typeof window.echarts === 'undefined') return null;
        const chart = diagnosisCharts[elementId] || window.echarts.getInstanceByDom(element);
        if (!chart) return null;
        return chart.getDataURL({
            type: 'png',
            pixelRatio: 1.5,
            backgroundColor: diagnosisToken('--bg-secondary', '#ffffff'),
            excludeComponents: ['toolbox'],
        });
    } catch (error) {
        console.warn('[自诊报告] 图表截图失败:', elementId, error);
        return null;
    }
}

// 用 Canvas 重绘账号 Tag 词云，颜色/字号与页面 .tag-cloud-word.tone-* 保持同一套规则。
function buildDiagnosisTagCloudImage(tagCloud) {
    const entries = Object.entries(tagCloud?.word_frequency || {}).slice(0, 40);
    if (!entries.length) return null;

    const width = 1000;
    const height = 520;
    const padding = 36;
    const gap = 18;
    // 与 style.up.css 的 tone-0～tone-4 一一对应；tone-2 的品红在令牌表里没有对应项，照抄样式表的值。
    const colors = [
        diagnosisToken('--ink', '#191919'),
        diagnosisToken('--ok', '#1f9d6a'),
        '#c2187f',
        diagnosisToken('--info', '#2d5bd8'),
        diagnosisToken('--ink-3', '#8a8a8a'),
    ];
    const scale = 1.5;
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;

    ctx.scale(scale, scale);
    ctx.fillStyle = diagnosisToken('--bg-secondary', '#ffffff');
    ctx.fillRect(0, 0, width, height);
    ctx.strokeStyle = diagnosisToken('--border-color', '#d9d9d9');
    ctx.lineWidth = 1;
    ctx.strokeRect(0.5, 0.5, width - 1, height - 1);

    const maxFrequency = Math.max(...entries.map(([, count]) => diagnosisNumber(count, 1)), 1);
    const fontFamily = '"Microsoft YaHei", "SimHei", sans-serif';
    const items = entries.map(([tag, count], index) => {
        const weight = diagnosisNumber(count, 1) / maxFrequency;
        let size = Math.max(14, Math.round(14 + weight * 20));
        let font = `${weight >= 0.55 ? 600 : 500} ${size}px ${fontFamily}`;
        ctx.font = font;
        let textWidth = ctx.measureText(tag).width;
        // 超长 Tag 降低字号，保证不越过内边距。
        while (textWidth > width - padding * 2 && size > 12) {
            size -= 1;
            font = `600 ${size}px ${fontFamily}`;
            ctx.font = font;
            textWidth = ctx.measureText(tag).width;
        }
        return { tag, size, font, textWidth, color: colors[index % colors.length] };
    });

    // 按行居中排布，稳定的确定性布局便于报告复现。
    const lines = [];
    let line = [];
    let lineWidth = 0;
    items.forEach(item => {
        const nextWidth = line.length ? lineWidth + gap + item.textWidth : item.textWidth;
        if (line.length && nextWidth > width - padding * 2) {
            lines.push(line);
            line = [];
            lineWidth = 0;
        }
        lineWidth = line.length ? lineWidth + gap + item.textWidth : item.textWidth;
        line.push(item);
    });
    if (line.length) lines.push(line);

    const lineHeights = lines.map(lineItems => Math.max(...lineItems.map(item => item.size * 1.35)));
    const totalHeight = lineHeights.reduce((sum, value) => sum + value, 0)
        + Math.max(0, lines.length - 1) * 8;
    let y = Math.max(padding, (height - totalHeight) / 2);
    lines.forEach((lineItems, lineIndex) => {
        const rowHeight = lineHeights[lineIndex];
        const rowWidth = lineItems.reduce((sum, item) => sum + item.textWidth, 0)
            + gap * Math.max(0, lineItems.length - 1);
        let x = (width - rowWidth) / 2;
        lineItems.forEach(item => {
            ctx.font = item.font;
            ctx.fillStyle = item.color;
            ctx.textBaseline = 'middle';
            ctx.fillText(item.tag, x, y + rowHeight / 2);
            x += item.textWidth + gap;
        });
        y += rowHeight + 8;
    });

    return canvas.toDataURL('image/png');
}

// 汇总柱状图、雷达图、可选基准图和词云，合并成一张报告仪表盘图片。
function loadReportImage(source) {
    return new Promise((resolve, reject) => {
        const image = new Image();
        image.onload = () => resolve(image);
        image.onerror = () => reject(new Error('图表图片加载失败'));
        image.src = source;
    });
}

// Canvas 圆角矩形路径：兼容不支持 ctx.roundRect 的旧 WebEngine。
function traceRoundedRect(ctx, x, y, width, height, radius) {
    const r = Math.min(radius, width / 2, height / 2);
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.lineTo(x + width - r, y);
    ctx.quadraticCurveTo(x + width, y, x + width, y + r);
    ctx.lineTo(x + width, y + height - r);
    ctx.quadraticCurveTo(x + width, y + height, x + width - r, y + height);
    ctx.lineTo(x + r, y + height);
    ctx.quadraticCurveTo(x, y + height, x, y + height - r);
    ctx.lineTo(x, y + r);
    ctx.quadraticCurveTo(x, y, x + r, y);
    ctx.closePath();
}

function drawReportChartPanel(ctx, image, label, x, y, width, height) {
    ctx.save();
    ctx.fillStyle = diagnosisToken('--bg-secondary', '#ffffff');
    ctx.strokeStyle = diagnosisToken('--border-color', '#d9d9d9');
    ctx.lineWidth = 1;
    traceRoundedRect(ctx, x, y, width, height, 14);
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = diagnosisToken('--text-primary', '#191919');
    ctx.font = '600 18px "Microsoft YaHei", "SimHei", sans-serif';
    ctx.textBaseline = 'top';
    ctx.fillText(label, x + 18, y + 14);

    const box = { x: x + 14, y: y + 44, width: width - 28, height: height - 58 };
    const ratio = Math.min(box.width / image.width, box.height / image.height);
    const drawWidth = image.width * ratio;
    const drawHeight = image.height * ratio;
    ctx.drawImage(
        image,
        box.x + (box.width - drawWidth) / 2,
        box.y + (box.height - drawHeight) / 2,
        drawWidth,
        drawHeight,
    );
    ctx.restore();
}

async function buildDiagnosisChartsImage() {
    const volume = captureDiagnosisChartImage('diagnosis-volume-chart');
    const engagement = captureDiagnosisChartImage('diagnosis-engagement-chart');
    const benchmark = captureDiagnosisChartImage('diagnosis-benchmark-chart');
    const tagCloud = buildDiagnosisTagCloudImage(diagnosisState?.result?.self_data?.tag_cloud);
    const sources = [];
    if (volume) sources.push({ key: 'volume', source: volume, label: '内容互动总量' });
    if (engagement) sources.push({ key: 'engagement', source: engagement, label: '互动效率 · 三角维度' });
    if (benchmark) sources.push({ key: 'benchmark', source: benchmark, label: '分区播放基准' });
    if (tagCloud) sources.push({ key: 'tag_cloud', source: tagCloud, label: '总体视频 Tag 词云' });
    if (!sources.length) return null;

    let loaded;
    try {
        loaded = await Promise.all(sources.map(item => loadReportImage(item.source)));
    } catch (error) {
        console.warn('[自诊报告] 图表组合失败:', error);
        return null;
    }
    const images = {};
    sources.forEach((item, index) => { images[item.key] = loaded[index]; });

    const width = 1000;
    const padding = 20;
    const gap = 16;
    const halfWidth = (width - padding * 2 - gap) / 2;
    const topItems = [];
    if (images.volume) topItems.push({ image: images.volume, label: '内容互动总量' });
    if (images.engagement) topItems.push({ image: images.engagement, label: '互动效率 · 三角维度' });
    const benchmarkCategory = diagnosisState?.result?.benchmark?.category;
    const benchmarkLabel = benchmarkCategory ? `${benchmarkCategory}分区播放基准` : '分区播放基准';

    let height = padding * 2;
    if (topItems.length) height += 320 + gap;
    if (images.benchmark) height += 300 + gap;
    if (images.tag_cloud) height += 400 + gap;
    height -= gap;

    const scale = 1.5;
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;
    ctx.scale(scale, scale);
    ctx.fillStyle = diagnosisToken('--bg-primary', '#fafafa');
    ctx.fillRect(0, 0, width, height);

    let y = padding;
    if (topItems.length === 2) {
        drawReportChartPanel(ctx, topItems[0].image, topItems[0].label, padding, y, halfWidth, 320);
        drawReportChartPanel(ctx, topItems[1].image, topItems[1].label, padding + halfWidth + gap, y, halfWidth, 320);
        y += 320 + gap;
    } else if (topItems.length === 1) {
        drawReportChartPanel(ctx, topItems[0].image, topItems[0].label, padding, y, width - padding * 2, 320);
        y += 320 + gap;
    }
    if (images.benchmark) {
        drawReportChartPanel(ctx, images.benchmark, benchmarkLabel, padding, y, width - padding * 2, 300);
        y += 300 + gap;
    }
    if (images.tag_cloud) {
        drawReportChartPanel(ctx, images.tag_cloud, '总体视频 Tag 词云', padding, y, width - padding * 2, 400);
    }

    return canvas.toDataURL('image/png');
}

// 渲染内容互动总量柱状图。
function renderDiagnosisVolumeChart(volumeChart, videoStats, theme) {
    if (!volumeChart) return;
    volumeChart.setOption({
        tooltip: getDashboardTooltipTheme('axis'),
        grid: { left: 56, right: 24, top: 28, bottom: 34 },
        xAxis: { type: 'category', data: ['累计播放', '累计评论', '累计收藏'], axisLabel: { color: theme.text }, axisLine: { lineStyle: { color: theme.border } } },
        yAxis: { type: 'value', axisLabel: { color: theme.text }, splitLine: { lineStyle: { color: theme.border, type: 'dashed' } } },
        series: [{ type: 'bar', barMaxWidth: 44, data: [videoStats.total_play, videoStats.total_comment, videoStats.total_favorite].map(value => diagnosisNullableNumber(value)), itemStyle: { color: theme.primary, borderRadius: [6, 6, 0, 0] } }],
    }, true);
}

// 渲染互动效率雷达图。
function renderDiagnosisEngagementChart(engagementChart, engagement, theme) {
    if (!engagementChart) return;
    const scores = engagementScores(engagement);
    const indicators = scores.map(item => ({
        name: `${item.name}\n${formatEngagementPercent(item.raw)}`,
        max: 100,
    }));
    engagementChart.setOption({
        tooltip: {
            ...getDashboardTooltipTheme('item'),
            formatter: () => scores.map(item => {
                const capped = item.raw !== null && item.raw > 100 ? '（图表按 100% 封顶）' : '';
                return `${escapeHtml(item.name)}：${formatEngagementPercent(item.raw)}${capped}`;
            }).join('<br>'),
        },
        radar: {
            indicator: indicators,
            shape: 'polygon',
            center: ['50%', '55%'],
            radius: '72%',
            startAngle: 90,
            splitNumber: 4,
            axisName: { color: theme.text, fontSize: 13, fontWeight: 600, lineHeight: 19 },
            axisLine: { lineStyle: { color: theme.border, width: 1.5 } },
            splitLine: { lineStyle: { color: theme.border, width: 1 } },
            splitArea: { areaStyle: { color: ['rgba(242,242,242,.32)', 'rgba(242,242,242,.12)'] } },
        },
        series: [{
            type: 'radar',
            symbol: 'circle',
            symbolSize: 10,
            lineStyle: { color: theme.secondary, width: 3 },
            itemStyle: { color: theme.secondary, borderColor: theme.background, borderWidth: 2 },
            areaStyle: { color: theme.secondary, opacity: 0.28 },
            data: [{ value: scores.map(item => item.score), name: '互动效率' }],
        }],
    }, true);
    engagementChart.resize();
}

// 渲染分区播放基准对比图，最后一根柱子高亮为本人均播。
function renderDiagnosisBenchmarkChart(benchmarkChart, benchmark, theme) {
    const categoryMetrics = benchmark?.category_metrics;
    if (!benchmarkChart || !categoryMetrics) return;
    benchmarkChart.setOption({
        tooltip: getDashboardTooltipTheme('axis'),
        grid: { left: 56, right: 24, top: 28, bottom: 34 },
        xAxis: { type: 'category', data: ['P25', 'P50', 'P75', '我的均播'], axisLabel: { color: theme.text }, axisLine: { lineStyle: { color: theme.border } } },
        yAxis: { type: 'value', axisLabel: { color: theme.text }, splitLine: { lineStyle: { color: theme.border, type: 'dashed' } } },
        series: [{ type: 'bar', data: [...[categoryMetrics.p25, categoryMetrics.p50, categoryMetrics.p75].map(value => diagnosisNumber(value)), diagnosisNumber(benchmark.self_metrics?.avg_play, null)], itemStyle: { color: params => params.dataIndex === 3 ? theme.secondary : theme.accent, borderRadius: [6, 6, 0, 0] } }],
    }, true);
}

// 运行账号自诊：校验 UID 后请求后端聚合数据，依次渲染指标、图表与 AI 建议。
async function runSelfDiagnosis() {
    const uid = parseInt(document.getElementById('diagnosis-uid').value, 10);
    const category = document.getElementById('diagnosis-zone-select').value || null;
    if (!uid) {
        showAppAlert('请输入有效的B站UID');
        return;
    }

    // 每次重新自诊都清掉旧快照；失败时不允许导出上一次的数据。
    diagnosisState = null;
    showLoading('diagnosis-result');
    try {
        const payload = { uid, category };
        // 已绑定冻结排名 run 时携带 run_id（不重新触发同行采集，读同一冻结结果）
        const boundRunId = rankingRunIdFor(uid);
        if (boundRunId) payload.benchmark_run_id = boundRunId;
        const response = await apiRequest('/analysis/self-diagnosis', { method: 'POST', body: JSON.stringify(payload) });
        const result = response.data || {};
        renderSelfDiagnosisResult(uid, result);
        attachRankingToDiagnosis(uid, result);
        diagnosisState = {
            uid,
            category,
            benchmarkRunId: payload.benchmark_run_id || null,
            result,
        };
    } catch (error) {
        document.getElementById('diagnosis-result').innerHTML = `<p class="analysis-error">自诊失败: ${escapeHtml(error.message)}</p>`;
    }
}

// 解析自诊响应并渲染整个诊断仪表盘，随后初始化三个图表。
function renderSelfDiagnosisResult(uid, result) {
    const self = result.self_data || {};
    const basic = self.basic_info || {};
    const fans = self.fan_stats || {};
    const videos = self.video_stats || {};
    const engagement = self.engagement_metrics || {};
    const rhythm = self.post_rhythm || {};
    const availability = self.data_availability || {};
    const benchmark = result.benchmark?.has_benchmark ? result.benchmark : null;
    const aiReport = result.ai_report || {};
    const tagCloud = self.tag_cloud || {};
    const availableCount = Object.values(availability).filter(Boolean).length;
    const availabilityItems = [
        ['基础资料', availability.basic_info], ['粉丝关系', availability.fan_stats], ['投稿统计', availability.video_stats],
        ['投稿节奏', availability.post_rhythm], ['互动表现', availability.engagement_metrics], ['视频标签', availability.tag_cloud], ['粉丝增长曲线', availability.fans_growth_curve],
        ['完播率', availability.completion_rate], ['观众画像', availability.audience_profile], ['流量来源', availability.traffic_source],
    ];

    document.getElementById('diagnosis-result').innerHTML = `
        <div class="diagnosis-dashboard">
            <header class="diagnosis-header">
                <div><p class="dashboard-eyebrow">ACCOUNT HEALTH DASHBOARD</p><h3>${escapeHtml(basic.name || `UID ${uid}`)}</h3><p>UID ${uid} · ${basic.level ? `Lv.${basic.level}` : '公开资料'} · ${formatDate(self.fetched_at)}</p></div>
                <div class="diagnosis-score"><strong>${availableCount}</strong><span>项数据可用</span></div>
            </header>
            <div class="diagnosis-metrics">
                <article class="metric-item"><span>粉丝数</span><strong>${formatDiagnosisMetric(fans.follower)}</strong><small>关注 ${formatDiagnosisMetric(fans.following)}</small></article>
                <article class="metric-item"><span>充电人数</span><strong>${formatDiagnosisMetric(fans.charge_count)}</strong><small>${escapeHtml(fans.charge_source || '来源未知')}</small></article>
                <article class="metric-item"><span>每千粉舰长率</span><strong>${formatUpPermille(fans.guard_count, fans.follower)}</strong><small>${escapeHtml(fans.guard_source || '来源未知')}</small></article>
                <article class="metric-item"><span>每千粉充电率</span><strong>${formatUpPermille(fans.charge_count, fans.follower)}</strong></article>
                <article class="metric-item"><span>视频总数</span><strong>${formatDiagnosisMetric(videos.total_count)}</strong><small>累计播放 ${formatDiagnosisMetric(videos.total_play)}</small></article>
                <article class="metric-item"><span>平均播放</span><strong>${formatDiagnosisMetric(videos.avg_play)}</strong><small>全历史口径 · 最高播放 ${formatDiagnosisMetric(videos.max_play_video?.play)}</small></article>
                <article class="metric-item"><span>累计收藏</span><strong>${formatDiagnosisMetric(videos.total_favorite)}</strong><small>平均每稿 ${formatDiagnosisMetric(videos.avg_favorite)}</small></article>
                <article class="metric-item"><span>近30天投稿</span><strong>${formatDiagnosisMetric(rhythm.recent_30d_count)}</strong><small>周均 ${formatDiagnosisMetric(rhythm.videos_per_week)} 条</small></article>
            </div>
            <div class="diagnosis-chart-grid">
                <article class="chart-panel diagnosis-chart-panel"><h4 class="panel-title">内容互动总量</h4><div id="diagnosis-volume-chart" class="dashboard-chart diagnosis-chart-canvas"></div></article>
                <article class="chart-panel diagnosis-chart-panel diagnosis-triangle-panel"><h4 class="panel-title">互动效率 · 三角维度</h4><div id="diagnosis-engagement-chart" class="dashboard-chart diagnosis-chart-canvas"></div></article>
                ${benchmark ? `<article class="chart-panel chart-panel-wide diagnosis-chart-panel"><h4 class="panel-title">${escapeHtml(benchmark.category)}分区播放基准</h4><div id="diagnosis-benchmark-chart" class="dashboard-chart diagnosis-chart-canvas"></div></article>` : ''}
            </div>
            <div class="diagnosis-detail-grid">
                <article class="diagnosis-detail-card"><h4>互动指标</h4><dl><div><dt>粉丝触达率</dt><dd>${formatDiagnosisMetric(engagement.play_to_fans_ratio, '%')}</dd></div><div><dt>评论率</dt><dd>${formatDiagnosisMetric(engagement.comment_to_play_ratio, '%')}</dd></div><div><dt>收藏率</dt><dd>${formatDiagnosisMetric(engagement.favorite_to_play_ratio, '%')}</dd></div><div><dt>最长断更</dt><dd>${formatDiagnosisMetric(rhythm.longest_gap_days, ' 天')}</dd></div></dl></article>
                <article class="diagnosis-detail-card"><h4>数据可用性</h4><div class="availability-list">${availabilityItems.map(([label, ready]) => `<span class="availability-item ${ready ? 'ready' : 'unavailable'}">${ready ? '已获取' : '暂不可得'} ${label}</span>`).join('')}</div></article>
                <article class="diagnosis-detail-card"><h4>对比结论</h4>${benchmark ? `<p>${escapeHtml(benchmark.comparison?.position || '暂无结论')}，当前均播为分区基准的 ${formatDiagnosisMetric(benchmark.comparison?.vs_avg, '%')}。</p><p>参照样本 ${formatDiagnosisMetric(benchmark.sample_size)} 条。</p>` : `<p>${escapeHtml(result.benchmark?.message || '未选择或暂无分区参照数据，当前展示真实公开账号数据。')}</p>`}</article>
            </div>
            ${renderAIResearch(aiReport)}
            <article class="account-tag-cloud-card">
                <div class="tag-cloud-heading"><div><p class="dashboard-eyebrow">CONTENT DNA</p><h4>总体视频 Tag 词云</h4></div><span>${formatDiagnosisMetric(tagCloud.tagged_video_count)}/${formatDiagnosisMetric(tagCloud.video_count)} 个视频 · ${formatDiagnosisMetric(tagCloud.tag_count)} 个标签</span></div>
                ${renderAccountTagCloud(tagCloud)}
            </article>
        </div>`;
    renderDiagnosisCharts(videos, engagement, benchmark);
}

// 暗色主题联动：CSS 变量随 data-theme 切换后，用最近一次自诊结果（diagnosisState）重渲染诊断仪表盘。
// 图表与词云色板都来自设计令牌，重渲染即换色；不重新请求接口，也不影响冻结排名容器（#ranking-result 独立）。
// 监听器注册做容错：node vm 测试桩的 document 可能没有 addEventListener。
if (typeof document.addEventListener === 'function') {
    document.addEventListener('fishtool:themechange', () => {
        if (!diagnosisState?.result) return;
        renderSelfDiagnosisResult(diagnosisState.uid, diagnosisState.result);
    });
}

// 判断当前页面是否由桌面壳加载（由 QWebEngineScript 在文档创建阶段注入）。
function isDesktopShell() {
    return window.__FISHTOOL_DESKTOP__ === true;
}

// 通过 console 桥把打印 HTML 分片交给桌面壳：桌面壳弹 Windows 保存框并渲染 PDF。
function requestDesktopSavePdf(html, filename) {
    return new Promise((resolve, reject) => {
        const token = `report-${Date.now()}-${Math.random().toString(16).slice(2)}`;
        const chunkSize = 4000;
        // 按 Unicode 码点切分，避免把 emoji 的 UTF-16 代理对截断在两个分片里。
        const chars = Array.from(html);
        const total = Math.max(1, Math.ceil(chars.length / chunkSize));
        let settled = false;
        const timer = window.setTimeout(() => {
            if (settled) return;
            settled = true;
            delete window.__fishToolSavePdfResult;
            reject(new Error('保存超时，请重试'));
        }, 600000);

        const finish = (ok, detail) => {
            if (settled) return;
            settled = true;
            window.clearTimeout(timer);
            delete window.__fishToolSavePdfResult;
            if (ok) {
                resolve(detail);
            } else if (detail === 'cancelled') {
                reject({ cancelled: true });
            } else {
                reject(new Error(detail || '保存失败'));
            }
        };

        window.__fishToolSavePdfResult = (id, ok, detail) => {
            if (id !== token) return;
            finish(ok, detail);
        };

        try {
            for (let index = 0; index < total; index += 1) {
                console.log('FISHTOOL_SAVE_PDF_CHUNK:' + JSON.stringify({
                    token,
                    filename,
                    index,
                    total,
                    chunk: chars.slice(index * chunkSize, (index + 1) * chunkSize).join(''),
                }));
            }
        } catch (error) {
            finish(false, String(error));
        }
    });
}

// 浏览器兜底：打开打印预览，由用户选择“另存为 PDF”。
function printReportHtml(html) {
    const frame = document.createElement('iframe');
    frame.setAttribute('aria-hidden', 'true');
    // 打印兜底只允许同源读取和弹窗，脚本保持禁用，避免报告内容反向操作主页面。
    frame.setAttribute('sandbox', 'allow-same-origin allow-modals');
    frame.style.position = 'fixed';
    frame.style.right = '0';
    frame.style.bottom = '0';
    frame.style.width = '0';
    frame.style.height = '0';
    frame.style.border = '0';
    frame.srcdoc = html;
    frame.onload = () => {
        try {
            frame.contentWindow.focus();
            frame.contentWindow.print();
        } catch (error) {
            showToast(`打开打印预览失败: ${error.message}`, { level: 'error', title: '导出失败' });
        }
        window.setTimeout(() => frame.remove(), 60000);
    };
    document.body.appendChild(frame);
}

async function exportDiagnosisReport() {
    const uid = parseInt(document.getElementById('diagnosis-uid').value, 10);
    if (!diagnosisState || diagnosisState.uid !== uid || !diagnosisState.result?.self_data) {
        showToast('请先进行自诊', { level: 'warning', title: '提示' });
        return;
    }

    const button = document.getElementById('diagnosis-export-button');
    if (button) button.disabled = true;
    try {
        // 图表组合失败不应阻断文字报告导出。
        let dashboardImage = null;
        try {
            dashboardImage = await buildDiagnosisChartsImage();
        } catch (error) {
            console.warn('[自诊报告] 图表导出失败，改为仅导出文字报告:', error);
        }
        const payload = {
            uid,
            category: diagnosisState.category,
            benchmark_run_id: diagnosisState.benchmarkRunId,
            // 直接复用本次自诊的同一份数据，保证报告与屏幕结果一致。
            self_data: diagnosisState.result.self_data,
            benchmark_data: diagnosisState.result.benchmark,
            creator_ranking: diagnosisState.result.creator_ranking,
            benchmark_status: diagnosisState.result.benchmark_status,
            // 页面上已生成的 AI 调研报告与运营点评随报告导出，不再重复调用 LLM（#14）
            ai_report: diagnosisState.result.ai_report,
            // 图形在浏览器里合成同一主题的仪表盘图片，PDF 中不再丢失柱状图/雷达图/词云。
            charts: dashboardImage ? { dashboard: dashboardImage } : {},
        };
        const response = await apiRequest('/analysis/report-html', {
            method: 'POST',
            body: JSON.stringify(payload),
        }, false);
        const data = response.data || {};
        if (!data.html) throw new Error('报告内容为空');

        if (isDesktopShell()) {
            await requestDesktopSavePdf(data.html, data.filename || `diagnosis_report_${uid}.pdf`);
            showToast('报告已保存', { level: 'info', title: '导出完成' });
        } else {
            // 普通浏览器无法直接调 Windows 保存框，提供打印预览兜底。
            printReportHtml(data.html);
            showToast('已打开打印预览，请选择“另存为 PDF”', { level: 'info', title: '导出报告' });
        }
    } catch (error) {
        if (error && error.cancelled) {
            showToast('已取消保存', { level: 'info', title: '提示' });
        } else {
            showToast(`导出失败: ${error.message}`, { level: 'error', title: '导出失败' });
        }
    } finally {
        if (button) button.disabled = false;
    }
}

// ============================================================================
// 01 正确排名：同行 UID / 候选发现 / 发起-取消-重试 / 渲染（有限参评集合）
// 说明：本段沿用现有渲染与样式体系，不引入新框架；写请求带同源取得的本机 token。
// ============================================================================
const creatorRankingState = {
    runId: null,
    uid: null,
    peers: [],
    candidateUids: [],
    discoveryToken: null,
    candidates: [],
    polling: false,
};

let _rankingLocalToken = null;

// 同源取得本机 session token（写请求必须带；token 不进 URL / 日志）。
async function getRankingLocalToken(force) {
    if (_rankingLocalToken && !force) return _rankingLocalToken;
    try {
        const response = await apiRequest('/analysis/benchmark/local-token', {}, false);
        _rankingLocalToken = (response.data || {}).token || null;
    } catch (error) {
        _rankingLocalToken = null;
    }
    return _rankingLocalToken;
}

// 组装写请求头（缺 token 时为空对象，后端会以 403 明确拒绝）。
async function rankingWriteHeaders() {
    const token = await getRankingLocalToken(false);
    return token ? { 'X-Local-Token': token } : {};
}

// 解析同行 UID 输入：换行 / 逗号 / 空格分隔，去重、剔除非法值与目标自己。
function parseRankingUids(text, targetUid) {
    const parts = String(text || '').split(/[\s,，;；]+/);
    const seen = new Set();
    const uids = [];
    parts.forEach(item => {
        if (!item) return;
        if (!/^\d+$/.test(item)) return;   // 只接受纯整数字符串，拒绝 1.5 / true
        const value = parseInt(item, 10);
        if (!Number.isFinite(value) || value <= 0) return;
        if (targetUid && value === targetUid) return;
        if (seen.has(value)) return;
        seen.add(value);
        uids.push(value);
    });
    return uids;
}

// run_id 与 uid / 名单绑定：任一条件改变即返回 null（清空绑定）。
function rankingRunIdFor(uid) {
    if (!creatorRankingState.runId) return null;
    if (creatorRankingState.uid !== uid) return null;
    return creatorRankingState.runId;
}

// 解除与上一轮冻结结果的绑定（输入变更时调用，避免旧 run 冒充新一轮）。
function resetCreatorRankingRun(reason) {
    if (!creatorRankingState.runId) return;
    creatorRankingState.runId = null;
    creatorRankingState.uid = null;
    creatorRankingState.peers = [];
    const container = document.getElementById('ranking-result');
    if (container) {
        container.innerHTML = `<p class="analysis-hint">${escapeHtml(reason || '输入已变更，已解除与上一轮冻结结果的绑定。')}</p>`;
    }
}

// 输入变更监听：UID / 名单变化即清空绑定。
function bindRankingInputListeners() {
    const uidInput = document.getElementById('diagnosis-uid');
    const peerInput = document.getElementById('ranking-peer-uids');
    const scopeSelect = document.getElementById('ranking-content-scope');
    const rawTidGroup = document.getElementById('ranking-raw-tid-group');
    const syncScope = () => {
        if (!scopeSelect || !rawTidGroup) return;
        rawTidGroup.hidden = scopeSelect.value !== 'exact_raw_tid';
    };
    if (scopeSelect) {
        scopeSelect.addEventListener('change', syncScope);
        syncScope();
    }
    if (uidInput) {
        uidInput.addEventListener('change', () => resetCreatorRankingRun('目标 UID 已变更，请重新发起排名。'));
    }
    if (peerInput) {
        peerInput.addEventListener('change', () => resetCreatorRankingRun('同行名单已变更，请重新发起排名。'));
    }
}

// null 一律显示「无法计算」，不显示 0。
function formatRankingValue(value) {
    if (value === null || value === undefined || typeof value === 'boolean') return '无法计算';
    const number = Number(value);
    if (!Number.isFinite(number)) return '无法计算';
    return number.toLocaleString('zh-CN');
}

// 名次展示：rank=null -> 无法计算；并列时展示 1—6 形式。
function formatRankingRank(row) {
    if (!row || row.rank === null || row.rank === undefined) return '无法计算';
    if (row.rank_end !== null && row.rank_end !== undefined && row.rank_end !== row.rank) {
        return `第 ${row.rank}–${row.rank_end} 名`;
    }
    return `第 ${row.rank} 名`;
}

// 分区候选发现（仅发现候选，不等于排名）。
async function discoverRankingCandidates() {
    const container = document.getElementById('ranking-candidates');
    const ridInput = document.getElementById('ranking-rid');
    const ridText = (ridInput ? ridInput.value : '').trim();
    if (!/^\d+$/.test(ridText)) {
        showAppAlert('请输入分区 rid（整数）');
        return;
    }
    if (container) container.innerHTML = '<p class="analysis-hint">正在发现候选作者…</p>';
    try {
        const headers = await rankingWriteHeaders();
        const response = await apiRequest('/analysis/benchmark/candidates', {
            method: 'POST',
            headers,
            body: JSON.stringify({ taxonomy: 'pid_v2', rid: parseInt(ridText, 10), limit: 20 }),
        });
        const data = response.data || {};
        creatorRankingState.candidates = data.candidates || [];
        creatorRankingState.candidateUids = creatorRankingState.candidates.map(item => item.uid);
        creatorRankingState.discoveryToken = data.discovery_token || null;
        if (!container) return;
        if (!creatorRankingState.candidates.length) {
            container.innerHTML = '<p class="analysis-hint">未发现候选作者（可能榜单不可用或已降级）。</p>';
            return;
        }
        container.innerHTML = `
            <p class="analysis-hint">热门作品作者参评集合候选（仅发现，不代表排名）。点击「加入」写入同行名单。</p>
            <div class="candidate-list">
                ${creatorRankingState.candidates.map(item => `
                    <button class="btn btn-secondary candidate-item" onclick="selectRankingCandidate(${Number(item.uid) || 0})">
                        ${escapeHtml(item.name || ('UID ' + item.uid))} (${escapeHtml(String(item.uid))}) 加入
                    </button>`).join('')}
            </div>`;
    } catch (error) {
        if (container) container.innerHTML = `<p class="analysis-error">候选发现失败: ${escapeHtml(error.message)}</p>`;
    }
}

// 把候选 UID 加入同行名单。
function selectRankingCandidate(uid) {
    const peerInput = document.getElementById('ranking-peer-uids');
    if (!peerInput) return;
    const uidInput = document.getElementById('diagnosis-uid');
    const targetUid = uidInput ? parseInt(uidInput.value, 10) : null;
    const uids = parseRankingUids(peerInput.value, targetUid);
    if (!uids.includes(uid)) uids.push(uid);
    peerInput.value = uids.join('\n');
    resetCreatorRankingRun('同行名单已变更，请重新发起排名。');
}

// 发起排名（创建任务 + 专用轮询）。
async function startCreatorRanking() {
    const uidInput = document.getElementById('diagnosis-uid');
    const uid = uidInput ? parseInt(uidInput.value, 10) : NaN;
    if (!uid) { showAppAlert('请输入有效的B站UID'); return null; }

    const peerInput = document.getElementById('ranking-peer-uids');
    const peers = parseRankingUids(peerInput ? peerInput.value : '', uid);
    if (peers.length === 0) { showAppAlert('请至少输入 1 个同行 UID'); return null; }
    if (peers.length > 50) { showAppAlert('同行最多 50 个'); return null; }

    const scopeSelect = document.getElementById('ranking-content-scope');
    const contentScope = scopeSelect ? scopeSelect.value : 'all_public_uploads';
    const rawTidInput = document.getElementById('ranking-raw-tid');
    const sizeToggle = document.getElementById('ranking-size-match');

    const payload = {
        target_uid: uid,
        peer_uids: peers,
        content_scope: contentScope,
        size_match: sizeToggle && sizeToggle.checked ? 'same_follower_band' : 'none',
    };
    if (contentScope === 'exact_raw_tid') {
        const rawTidText = rawTidInput ? rawTidInput.value.trim() : '';
        if (!/^\d+$/.test(rawTidText)) { showAppAlert('exact_raw_tid 需要填写正整数原始 tid'); return null; }
        payload.raw_tid = parseInt(rawTidText, 10);
    }
    // 仅当本次名单完全来自候选发现时才附带签名 token（来源证明）
    const discovered = creatorRankingState.discoveryToken
        && creatorRankingState.candidateUids.length
        && peers.every(item => creatorRankingState.candidateUids.includes(item));
    if (discovered) payload.discovery_token = creatorRankingState.discoveryToken;

    showLoading('ranking-result', { message: '正在创建排名任务' });
    try {
        const headers = await rankingWriteHeaders();
        const response = await apiRequest('/analysis/benchmark/tasks', {
            method: 'POST', headers, body: JSON.stringify(payload),
        });
        const data = response.data || {};
        creatorRankingState.runId = data.run_id;
        creatorRankingState.uid = uid;
        creatorRankingState.peers = peers;
        return pollCreatorRanking(data.run_id);
    } catch (error) {
        const container = document.getElementById('ranking-result');
        if (container) container.innerHTML = `<p class="analysis-error">发起排名失败: ${escapeHtml(error.message)}</p>`;
        return null;
    }
}

// 专用轮询：识别 queued/running/completed/failed/cancelled/interrupted，不改动通用 pollTask 语义。
async function pollCreatorRanking(runId) {
    const container = document.getElementById('ranking-result');
    creatorRankingState.polling = true;
    try {
        for (let attempt = 0; attempt < 1800; attempt += 1) {
            const response = await apiRequest(`/analysis/benchmark/tasks/${runId}`, {}, false);
            const task = response.data || {};
            if (task.status === 'queued' || task.status === 'running') {
                showLoading('ranking-result', { progress: task.progress, message: task.message || '正在采集同行数据' });
                await sleep(1200);
                continue;
            }
            if (task.status === 'completed') {
                renderCreatorRanking(task.result || {});
                return task.result || {};
            }
            const message = task.status === 'cancelled' ? '排名任务已取消。'
                : task.status === 'interrupted' ? '排名任务被中断（服务重启），请重试。'
                : `排名失败: ${escapeHtml((task.error_codes || []).join(','))}`;
            if (container) container.innerHTML = `<p class="analysis-error">${message}</p>`;
            return null;
        }
        if (container) container.innerHTML = '<p class="analysis-error">排名等待超时，请稍后重试。</p>';
        return null;
    } finally {
        creatorRankingState.polling = false;
    }
}

// 渲染冻结排名：null 显示「无法计算」，不显示 0。
function renderCreatorRanking(result) {
    const container = document.getElementById('ranking-result');
    if (!container) return;
    if (!result || result.schema_version !== 3 || result.unit !== 'creator') {
        container.innerHTML = '<p class="analysis-error">返回结果不是有效的 creator 排名契约。</p>';
        return;
    }
    const policy = result.policy || {};
    const target = result.target || {};
    const leaderboard = result.leaderboard || [];
    const excluded = result.excluded_peers || [];
    const warnings = result.warnings || [];
    const stateLabels = {
        complete: '完整比较（请求的同行均参与）',
        partial: `已成功取得的 ${formatRankingValue(result.valid_peer_count)} 个参评账号`,
        insufficient_peers: '目标有效，但有效同行不足',
        target_unavailable: '目标账号本轮无有效指标，仅展示同行事实',
    };
    const sourceLabel = policy.peer_source === 'ranking_discovered_peer_set'
        ? '热门作品作者参评集合' : '手动指定同行名单';
    const percentileText = (target.rank === null || target.rank === undefined)
        ? '无法计算'
        : ((target.percentile === null || target.percentile === undefined)
            ? '有效同行不足 5 个，不展示百分位'
            : `${target.percentile}%（参照样本百分位，越高越靠前）`);

    container.innerHTML = `
        <div class="diagnosis-dashboard">
            <header class="diagnosis-header">
                <div>
                    <p class="dashboard-eyebrow">CREATOR RANKING · SELECTED SET</p>
                    <h3>${escapeHtml(stateLabels[result.comparison_state] || '状态未知')}</h3>
                    <p>peer 来源：${escapeHtml(sourceLabel)} · 有效参评 ${formatRankingValue(result.valid_peer_count)} / 请求 ${formatRankingValue(result.requested_peer_count)}</p>
                </div>
                <div class="diagnosis-score"><strong>${formatRankingValue(target.metric_value)}</strong><span>中位累计播放</span></div>
            </header>
            <p class="analysis-hint">指标：过去 ${formatRankingValue(policy.window_days)} 天内、稿龄 ${formatRankingValue(policy.minimum_age_days)}—${formatRankingValue(policy.window_days)} 天的最近最多 ${formatRankingValue(policy.max_videos)} 条公开稿件的中位累计播放（一个账号一票）。本排名只针对本次明确参评账号，<strong>不代表全站排名</strong>。</p>
            <div class="diagnosis-metrics">
                <article class="metric-item"><span>你的名次</span><strong>${formatRankingRank(target)}</strong><small>共 ${formatRankingValue(target.total)} 个参评账号</small></article>
                <article class="metric-item"><span>中位累计播放</span><strong>${formatRankingValue(target.metric_value)}</strong><small>选中稿件 ${formatRankingValue(target.selected_count)} 条</small></article>
                <article class="metric-item"><span>参照样本百分位</span><strong>${escapeHtml(percentileText)}</strong><small>越高越靠前</small></article>
                <article class="metric-item"><span>排除账号</span><strong>${excluded.length}</strong><small>失败或指标无效，不排末尾</small></article>
            </div>
            <table class="ranking-table">
                <thead><tr><th>UID</th><th>选中稿件</th><th>中位累计播放</th><th>名次</th><th>并列范围</th><th>质量</th></tr></thead>
                <tbody>
                    ${leaderboard.map(row => `
                        <tr class="${row.is_target ? 'ranking-row-target' : ''}">
                            <td>${escapeHtml(String(row.uid))}${row.is_target ? '（你）' : ''}</td>
                            <td>${formatRankingValue(row.selected_count)}</td>
                            <td>${formatRankingValue(row.metric_value)}</td>
                            <td>${formatRankingRank(row)}</td>
                            <td>${row.rank_end === null || row.rank_end === undefined ? '—' : row.rank_end}</td>
                            <td>${escapeHtml(row.is_target ? (row.status || '—') : '有效')}</td>
                        </tr>`).join('')}
                </tbody>
            </table>
            ${excluded.length ? `<div class="diagnosis-detail-card"><h4>被排除的请求账号</h4><ul>${excluded.map(item => `<li>UID ${escapeHtml(String(item.uid))}: ${escapeHtml(item.reason || '未知原因')}</li>`).join('')}</ul></div>` : ''}
            ${warnings.map(item => `<p class="analysis-hint">⚠️ ${escapeHtml(item.message || item.code || '')}</p>`).join('')}
            <p class="analysis-hint">快照 hash：${escapeHtml(result.snapshot_hash || '—')} · 刷新读取同一 run，名次不会重算。</p>
        </div>`;
}

// 把自诊返回的冻结排名附加到诊断结果。
function attachRankingToDiagnosis(uid, result) {
    const ranking = result ? result.creator_ranking : null;
    if (!ranking || ranking.schema_version !== 3 || ranking.unit !== 'creator') {
        const container = document.getElementById('ranking-result');
        if (container && (result || {}).benchmark_status === 'not_requested' && !creatorRankingState.runId) {
            container.innerHTML = '<p class="analysis-hint">尚未绑定同行排名。选择同行后点「发起排名」，再把结果附加到自诊报告。</p>';
        }
        return null;
    }
    creatorRankingState.runId = ranking.benchmark_run_id || creatorRankingState.runId;
    creatorRankingState.uid = uid;
    renderCreatorRanking(ranking);
    return ranking;
}

// 取消当前 run（后端拒绝取消已 completed 的 run）。
async function cancelCreatorRanking() {
    if (!creatorRankingState.runId) { showAppAlert('当前没有正在进行的排名任务'); return; }
    try {
        const headers = await rankingWriteHeaders();
        await apiRequest(`/analysis/benchmark/tasks/${creatorRankingState.runId}/cancel`, { method: 'POST', headers });
        const container = document.getElementById('ranking-result');
        if (container) container.innerHTML = '<p class="analysis-hint">已请求取消排名任务。</p>';
    } catch (error) {
        showAppAlert(`取消失败: ${error.message}`);
    }
}

// 以新 as_of 重试（生成新 run，不把新观测拼回旧 run）。
async function retryCreatorRanking() {
    if (!creatorRankingState.runId) { showAppAlert('当前没有可重试的排名 run'); return null; }
    try {
        const headers = await rankingWriteHeaders();
        const response = await apiRequest(`/analysis/benchmark/runs/${creatorRankingState.runId}/retry`, { method: 'POST', headers });
        const data = response.data || {};
        creatorRankingState.runId = data.run_id;
        return pollCreatorRanking(data.run_id);
    } catch (error) {
        showAppAlert(`重试失败: ${error.message}`);
        return null;
    }
}

bindRankingInputListeners();
