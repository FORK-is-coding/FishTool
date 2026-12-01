"""10 创作工作台前端契约：ES2019、无内联事件 / 原生弹窗、CSS 约束、页面接线、node vm 渲染安全与写请求 token。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_JS_DIR = _ROOT / "web" / "frontend" / "static" / "js"
_JS = _JS_DIR / "app.creator_lab.js"
_CORE = _JS_DIR / "app.core.js"
_CSS = _ROOT / "web" / "frontend" / "static" / "css" / "style.creator_lab.css"
_INDEX = _ROOT / "web" / "frontend" / "templates" / "index.html"

_ES2020 = {
    "?.": re.compile(r"\?\.(?!\d)"), "??": re.compile(r"\?\?"), "||=": re.compile(r"\|\|="),
    "&&=": re.compile(r"&&="), ".at(": re.compile(r"\.at\("), "replaceAll": re.compile(r"\.replaceAll\("),
}


def _strip(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|[^:'\"`\\])//[^\n]*", r"\1", text)


def test_script_syntax_and_dialogs() -> None:
    text = _strip(_JS.read_text(encoding="utf-8"))
    assert [k for k, p in _ES2020.items() if p.search(text)] == []
    assert not re.search(r"\bon[a-z]+=\"", _JS.read_text(encoding="utf-8"))
    assert not re.search(r"(?<![\w.])(?:window\.)?(?:confirm|alert|prompt)\s*\(", text)
    # 外链必须走 safeUrl + noopener
    assert 'rel="noopener noreferrer"' in text and "safeUrl(url)" in text


def test_stylesheet_constraints() -> None:
    css = re.sub(r"/\*.*?\*/", "", _CSS.read_text(encoding="utf-8"), flags=re.S)
    assert not re.search(r"(?<![-\w])(?:row-|column-)?gap\s*:", css)
    assert not re.search(r"(?<![-\w])inset\s*:", css)
    assert ":is(" not in css and ":where(" not in css and ":focus-visible" not in css
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css)


def test_page_wiring() -> None:
    html = _INDEX.read_text(encoding="utf-8")
    assert 'data-page="creator-lab"' in html and 'id="creator-lab-page"' in html
    assert '<symbol id="i-spark"' in html and '<use href="#i-spark"/>' in html
    assert '<b id="tb-index">00</b> / 10</span>' in html
    page = html[html.index('id="creator-lab-page"'):html.index("</main>")]
    assert "onclick=" not in page
    for tab in ("radar", "compare", "brief"):
        assert f'data-cl-tab="{tab}"' in page and f'id="cl-panel-{tab}"' in page
    # 页码由新脚本注册，app.core.js 不出现 creator-lab（不改既有资源版本链）
    assert "creator-lab" not in _CORE.read_text(encoding="utf-8")


_NODE = r"""
const fs = require('fs');
const vm = require('vm');
const [corePath, pagePath] = process.argv.slice(1);
function makeEl(id) {
  return { id, value: '', innerHTML: '', textContent: '', hidden: false, checked: false, disabled: false,
           style: {}, classList: { add() {}, remove() {} }, addEventListener() {}, getAttribute() { return null; },
           parentNode: null };
}
const els = {};
const getEl = id => (els[id] = els[id] || makeEl(id));
const calls = [];
const ctx = {
  console: { error() {}, log() {}, warn() {} },
  document: { getElementById: getEl, addEventListener() {}, querySelector: () => null, querySelectorAll: () => [],
              documentElement: null, body: { appendChild() {} } },
  window: { setTimeout: (fn) => { return 1; }, clearTimeout() {}, setInterval: () => 0, addEventListener() {} },
  fetch: async (url, options) => {
    calls.push({ url, method: (options && options.method) || 'GET', headers: (options && options.headers) || {},
                 body: options && options.body ? JSON.parse(options.body) : null });
    let data = { success: true, data: {} };
    if (url.indexOf('local-token') !== -1) data = { success: true, data: { token: 'tok-9' } };
    if (url.indexOf('/creator-lab/radar/refresh') !== -1) data = { success: true, data: {
      labels: {}, never_fetched: [], hits: [{ keyword: '<b>kw</b>', group: 'mine', hits: [
        { source_label: '微博', rank: 1, title: '<img src=x onerror=alert(1)>', url: 'javascript:alert(1)' }] }],
      sources: [{ snapshot_id: 'a'.repeat(32), source: 'weibo', source_label: '微博热搜', status: 'ok', fresh: true,
                  item_count: 1, captured_at: '2026-12-01T10:00:00', message: '',
                  items: [{ rank: 1, title: '<script>x</script>', hot_value: 10, url: 'https://s.weibo.com/x' }] },
                { snapshot_id: 'b'.repeat(32), source: 'baidu', source_label: '百度热搜', status: 'failed',
                  fresh: true, item_count: 0, captured_at: '2026-12-01T10:00:00', message: 'HTTP 403', items: [] }] } };
    return { ok: true, status: 200, json: async () => data };
  },
  showAppAlert() {}, showToast() {}, mountAppModal: () => () => {}, showAppConfirm: async () => true,
  navigator: {}, encodeURIComponent, JSON, Number, String, Object, Array, Promise, Math, Error, RegExp, Date,
};
ctx.globalThis = ctx;
ctx.window.document = ctx.document;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(corePath, 'utf8') + '\n;globalThis.__pages = { en: PAGE_EN, no: PAGE_NO };', ctx, { filename: 'app.core.js' });
vm.runInContext(fs.readFileSync(pagePath, 'utf8'), ctx, { filename: 'app.creator_lab.js' });
vm.runInContext("updateTopbarCrumb('creator-lab');", ctx);
const crumb = { en: getEl('crumb-current').textContent, no: getEl('tb-index').textContent };
(async () => {
  const page = ctx.window.CreatorLabPage;
  const md = page.renderMarkdown('## T<img src=x>\n> 来源：<b>x</b>\n- **a** `c`');
  const pageEl = getEl('creator-lab-page');
  let click = null;
  pageEl.addEventListener = (type, fn) => { if (type === 'click') click = fn; };
  page.init();
  await new Promise(r => setTimeout(r, 20));
  click({ target: { getAttribute: n => (n === 'data-cl-action' ? 'refresh' : null), parentNode: pageEl } });
  await new Promise(r => setTimeout(r, 40));
  process.stdout.write(JSON.stringify({
    md, crumb, pages: ctx.__pages, board: getEl('cl-radar-board').innerHTML, hits: getEl('cl-radar-hits').innerHTML,
    status: getEl('cl-radar-status').innerHTML,
    refresh: calls.filter(c => c.url.indexOf('/creator-lab/radar/refresh') !== -1),
  }));
})().catch(e => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="本机无 node")
def test_render_escapes_third_party_text_and_write_carries_token() -> None:
    proc = subprocess.run(["node", "-e", _NODE, str(_CORE), str(_JS)],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert "<img" not in out["md"] and "&lt;img src=x&gt;" in out["md"]
    assert "<blockquote>" in out["md"] and "<strong>a</strong>" in out["md"] and "<code>c</code>" in out["md"]
    assert out["pages"]["en"]["creator-lab"] == "CREATOR_LAB" and out["pages"]["no"]["creator-lab"] == "10"
    # 不改 app.core.js，顶栏也能显示 10 页的面包屑与页码
    assert out["crumb"] == {"en": "CREATOR_LAB", "no": "10"}
    # 热榜标题与命中标题全部转义；javascript: 链接不生成 a 标签
    assert "<script>" not in out["board"] and "&lt;script&gt;" in out["board"]
    assert 'href="https://s.weibo.com/x"' in out["board"] and 'rel="noopener noreferrer"' in out["board"]
    assert "javascript:" not in out["hits"] and "<img" not in out["hits"] and "&lt;b&gt;kw&lt;/b&gt;" in out["hits"]
    # 失败来源如实显示
    assert "百度热搜：失败" in out["status"] and "HTTP 403" in out["status"]
    assert out["refresh"] and out["refresh"][0]["headers"].get("x-local-token") == "tok-9"
    assert out["refresh"][0]["method"] == "POST"
