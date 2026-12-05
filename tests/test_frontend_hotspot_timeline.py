"""用 Node 执行实际热点前端脚本，验证展开时读取时间轴的行为。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


_JS = Path(__file__).resolve().parents[1] / "web/frontend/static/js/app.hotspot.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="本机无 node")

_NODE = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const [script, scenario] = process.argv.slice(1);
const bvid = 'BV1TEST00001';
const path = `/hotspot/lifecycle/timeline?bvid=${bvid}`;
const visibility = new Set();
const events = {};
const calls = [];
const charts = new WeakMap();
let chartInits = 0;
let resizeCount = 0;

// 兼容原代码直接在 box 内画图，以及修复后在 content 内画图。
function chartContainer() {
    let plot = null, title = null;
    return {
        set innerHTML(html) {
            plot = html.includes('hotspot-timeline-chart') ? {} : null;
            title = plot ? {textContent: ''} : null;
        },
        set textContent(value) { this.innerHTML = value; },
        querySelector(selector) {
            if (selector === '.hotspot-timeline-chart') return plot;
            if (selector === '.hotspot-timeline-title') return title;
            return null;
        },
    };
}
const content = chartContainer();
const status = {textContent: '', hidden: true};
const box = Object.assign(chartContainer(), {
    dataset: {bvid}, isConnected: true,
    classList: {
        contains: name => visibility.has(name),
        add: name => visibility.add(name),
        remove: name => visibility.delete(name),
        toggle: name => visibility.has(name) ? visibility.delete(name) : visibility.add(name),
    },
});
const parentQuery = box.querySelector.bind(box);
box.querySelector = selector => {
    if (selector === '.hotspot-timeline-content') return content;
    if (selector === '[role="status"]') return status;
    return parentQuery(selector);
};
const card = {querySelector: selector => selector === '.hotspot-card-title-row' ? titleRow : box};
box.closest = () => card;
const titleRow = {closest: () => card};
const browser = vm.createContext({
    document: {
        documentElement: {}, getElementById: () => ({querySelector: () => box}),
        addEventListener: (name, callback) => { events[name] = callback; },
        querySelectorAll: () => [box],
    },
    window: {addEventListener() {}},
    getComputedStyle: () => ({getPropertyValue: () => ''}), escapeHtml: String,
    echarts: {
        getInstanceByDom: node => charts.get(node),
        init(node) {
            const chart = {
                setOption(options) { this.options = options; },
                resize() { resizeCount++; },
                dispose() { charts.delete(node); },
            };
            charts.set(node, chart);
            chartInits++;
            return chart;
        },
    },
    apiRequest: async (url, options) => {
        calls.push([url, options?.cache]);
        return request();
    },
});
let request;
const points = (...views) => ({data: {points: views.map(view => ({view, time: '2026-12-02T12:00:00'}))}});
const click = () => browser.loadHotspotTimeline(bvid, titleRow);
const isOpen = () => visibility.has('hotspot-timeline-open');
const plot = () => content.querySelector('.hotspot-timeline-chart') || box.querySelector('.hotspot-timeline-chart');
const views = () => Array.from(charts.get(plot())?.options.series[0].data || []);
vm.runInContext(fs.readFileSync(script, 'utf8'), browser);

async function run() {
    if (scenario === 'reopen') {
        request = () => points(60000, 70000);
        await click();
        assert.deepEqual(views(), [60000, 70000]);
        assert.equal(isOpen(), true);
        request = () => points(60000, 70000, 82000);
        await click();
        assert.equal(isOpen(), false);
        assert.equal(calls.length, 1);
        await click();
        assert.deepEqual(views(), [60000, 70000, 82000]);
        assert.deepEqual(calls, [[path, 'no-store'], [path, 'no-store']]);
        assert.equal(chartInits, 1);
        assert.ok(resizeCount >= 1);
        events['fishtool:themechange']();
        assert.deepEqual(views(), [60000, 70000, 82000]);
        assert.equal(calls.length, 2);
    } else if (scenario === 'failure') {
        request = () => points(100);
        await click();
        await click();
        request = () => { throw new Error('测试错误'); };
        await click();
        assert.deepEqual(views(), [100]);
        assert.equal(status.hidden, false);
        assert.match(status.textContent, /刷新失败.*测试错误/);
        events['fishtool:themechange']();
        assert.match(status.textContent, /刷新失败/);
        await click();
        request = () => points(100, 200);
        await click();
        assert.equal(status.hidden, true);
        assert.deepEqual(views(), [100, 200]);
    } else if (scenario === 'empty') {
        request = () => points(100);
        await click();
        await click();
        request = () => points();
        await click();
        assert.equal(plot(), null);
        assert.equal(status.hidden, false);
        assert.match(status.textContent, /暂无历史快照/);
        await click();
        request = () => points(200);
        await click();
        assert.equal(status.hidden, true);
        assert.deepEqual(views(), [200]);
    } else if (scenario === 'pending') {
        let resolveRequest;
        request = () => new Promise(resolve => { resolveRequest = resolve; });
        const pending = click();
        assert.equal(isOpen(), true);
        await click();
        await click();
        assert.equal(calls.length, 1);
        await click();
        assert.equal(isOpen(), false);
        resolveRequest(points(100));
        await pending;
        assert.equal(isOpen(), false);
        assert.equal(plot(), null);
        request = () => points(200);
        await click();
        assert.deepEqual(views(), [200]);
        assert.equal(calls.length, 2);
    } else if (scenario === 'targeted_open') {
        request = () => points(100);
        assert.equal(await browser.openHotspotVideoCard(bvid), true);
        assert.equal(await browser.openHotspotVideoCard(bvid), true);
        assert.equal(isOpen(), true);
        assert.deepEqual(views(), [100]);
        assert.equal(calls.length, 1);
    }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
"""


@pytest.mark.parametrize("scenario", ["reopen", "failure", "empty", "pending", "targeted_open"])
def test_hotspot_timeline_in_browser_script(scenario):
    proc = subprocess.run(
        ["node", "-e", _NODE, str(_JS), scenario],
        capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
