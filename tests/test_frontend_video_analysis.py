"""09 视频拆解前端契约：ES2019 语法、无内联事件、报告 Markdown 安全渲染、写请求带 X-Local-Token、页面接线。

前端没有 JS 测试框架，按仓库惯例：静态断言 + 有 node 时在 vm 沙箱里执行真实脚本。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_JS_DIR = _ROOT / "web" / "frontend" / "static" / "js"
_CSS = _ROOT / "web" / "frontend" / "static" / "css" / "style.video_analysis.css"
_JS = _JS_DIR / "app.video_analysis.js"
_CORE = _JS_DIR / "app.core.js"
_INDEX = _ROOT / "web" / "frontend" / "templates" / "index.html"

_ES2020_RULES = {
    "可选链 ?.": re.compile(r"\?\.(?!\d)"),
    "空值合并 ??": re.compile(r"\?\?"),
    "逻辑赋值 ||=": re.compile(r"\|\|="),
    "逻辑赋值 &&=": re.compile(r"&&="),
    "Array.at": re.compile(r"\.at\("),
    "String.replaceAll": re.compile(r"\.replaceAll\("),
}


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(^|[^:'\"`\\])//[^\n]*", r"\1", text)


def test_script_uses_es2019_only() -> None:
    text = _strip_comments(_JS.read_text(encoding="utf-8"))
    hits = [label for label, pattern in _ES2020_RULES.items() if pattern.search(text)]
    assert hits == [], hits


def test_script_has_no_inline_handlers_or_native_dialogs() -> None:
    text = _JS.read_text(encoding="utf-8")
    assert not re.search(r"\bon[a-z]+=\"", text), "动态 HTML 不写内联事件，改用 data-va-* 委托"
    assert not re.search(r"(?<![\w.])(?:window\.)?(?:confirm|alert|prompt)\s*\(", _strip_comments(text))


def test_stylesheet_avoids_flex_gap_and_unsupported_syntax() -> None:
    css = re.sub(r"/\*.*?\*/", "", _CSS.read_text(encoding="utf-8"), flags=re.S)
    assert not re.search(r"(?<![-\w])(?:row-|column-)?gap\s*:", css)
    assert not re.search(r"(?<![-\w])inset\s*:", css)
    assert ":is(" not in css and ":where(" not in css and ":focus-visible" not in css
    # 颜色只用变量：不出现十六进制色值
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css)


def test_page_wiring_in_index_and_core() -> None:
    html = _INDEX.read_text(encoding="utf-8")
    core = _CORE.read_text(encoding="utf-8")
    assert 'data-page="video-analysis"' in html and 'id="video-analysis-page"' in html
    assert '<symbol id="i-video"' in html and '<use href="#i-video"/>' in html
    # 顶栏总页数随导航项增长（09 视频拆解之后还有 10 创作工作台），这里只校验格式与不少于 09。
    total = re.search(r'<b id="tb-index">00</b> / (\d{2})</span>', html)
    assert total and int(total.group(1)) >= 9
    assert "'video-analysis': 'VIDEO_LAB'" in core and "'video-analysis': '09'" in core
    # 页面内按钮也走 data-va-action，不写 onclick
    page = html[html.index('id="video-analysis-page"'):html.index("</main>")]
    assert "onclick=" not in page


_NODE_SCRIPT = r"""
const fs = require('fs');
const vm = require('vm');
const [corePath, pagePath] = process.argv.slice(1);

function makeEl(id) {
  return { id, value: '', innerHTML: '', textContent: '', hidden: true, checked: false, disabled: false,
           style: {}, addEventListener() {}, getAttribute() { return null; }, parentNode: null };
}
const elements = {};
const getEl = id => (elements[id] = elements[id] || makeEl(id));
const calls = [];
const ctx = {
  console: { error() {}, log() {}, warn() {} },
  document: { getElementById: getEl, addEventListener() {}, querySelector: () => null, querySelectorAll: () => [],
              documentElement: null, hidden: false, body: { appendChild() {} } },
  window: { setTimeout: () => 1, clearTimeout() {}, setInterval: () => 0, addEventListener() {} },
  fetch: async (url, options) => {
    calls.push({ url, method: (options && options.method) || 'GET', headers: (options && options.headers) || {},
                 body: options && options.body ? JSON.parse(options.body) : null });
    let data = { success: true, data: {} };
    if (url.indexOf('/comment/semantic/local-token') !== -1) data = { success: true, data: { token: 'tok-123' } };
    if (url.indexOf('/video-analysis/capabilities') !== -1) data = { success: true, data: { llm_configured: true, ffmpeg_available: true, pillow_available: true, vision_model: 'vl' } };
    if (url.indexOf('/video-analysis/tasks') !== -1 && options && options.method === 'POST') data = { success: true, data: { task_key: 'b'.repeat(32), status: 'completed', progress: 100 } };
    return { ok: true, status: 200, json: async () => data };
  },
  showAppAlert() {}, showToast() {}, mountAppModal: () => () => {}, showAppConfirm: async () => true,
  navigator: {}, encodeURIComponent, JSON, Number, String, Object, Array, Promise, Math, Error, RegExp, Date,
};
ctx.globalThis = ctx;
ctx.window.document = ctx.document;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(corePath, 'utf8'), ctx, { filename: 'app.core.js' });
vm.runInContext(fs.readFileSync(pagePath, 'utf8'), ctx, { filename: 'app.video_analysis.js' });

(async () => {
  const page = ctx.window.VideoAnalysisPage;
  const md = page.renderMarkdown('## 标题<img src=x onerror=alert(1)>\n- **要点** [01:05] 说明\n<script>alert(1)</script>\n`code`');
  // 先截获页面级 click 委托，再初始化（init 只注册一次监听）
  const pageEl = getEl('video-analysis-page');
  let clickHandler = null;
  pageEl.addEventListener = (type, fn) => { if (type === 'click') clickHandler = fn; };
  page.init();
  await new Promise(r => setTimeout(r, 30));
  getEl('va-input').value = 'https://www.bilibili.com/video/BV1xx411c7mD';
  getEl('va-rule').value = 'bili_viral_replication';
  getEl('va-fps').value = '2';
  getEl('va-duration').value = '300';
  getEl('va-page').value = '1';
  getEl('va-fallback').checked = true;
  // 通过 data-va-action="start" 的事件委托触发
  const start = { getAttribute: name => (name === 'data-va-action' ? 'start' : null), parentNode: pageEl };
  if (clickHandler) clickHandler({ target: start });
  await new Promise(r => setTimeout(r, 60));
  const post = calls.filter(c => c.method === 'POST' && c.url.indexOf('/video-analysis/tasks') !== -1);
  process.stdout.write(JSON.stringify({ md, post, report: getEl('va-report').innerHTML }));
})().catch(err => { process.stderr.write(String(err && err.stack || err)); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="本机无 node")
def test_markdown_render_is_safe_and_write_carries_token() -> None:
    proc = subprocess.run(
        ["node", "-e", _NODE_SCRIPT, str(_CORE), str(_JS)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    md = out["md"]
    # 原始标签全部被转义，不能出现可执行的 <img / <script
    assert "<img" not in md and "<script" not in md
    assert "&lt;img src=x onerror=alert(1)&gt;" in md
    assert "<h3>标题" in md and "<strong>要点</strong>" in md and "<code>code</code>" in md
    # 时间戳变成跳帧按钮，秒数正确
    assert 'data-va-seek="65"' in md
    # 写请求带本机 token，且 BV 号已由前端解析
    assert out["post"], "点击开始拆解应发起 POST /video-analysis/tasks"
    first = out["post"][0]
    assert first["headers"].get("x-local-token") == "tok-123"
    assert first["headers"].get("content-type") == "application/json"
    assert first["body"]["url_or_bvid"] == "BV1xx411c7mD"
    assert first["body"]["max_duration_s"] == 300
