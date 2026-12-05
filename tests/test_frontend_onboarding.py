"""新手引导（app.onboarding.js / style.onboarding.css）前端契约。

1. 静态断言：脚本在 app.ui.js / app.auth.js 之后、启动公告之前加载；样式表在开场样式与 flex gap 兜底之前；
   选择弹窗经 mountAppModal 挂载；「不再弹出」只写本设备 localStorage；启动公告「我已知晓」接续引导；
   用户输入与模型名只走 textContent；样式不写 flex gap；扫码复用 app.auth.js 的同一套轮询（镜像展示）。
2. 有 node 时，用 vm 加载真实 app.core.js + app.auth.js，验证镜像展示位与欢迎页同步更新，
   登录成功 / 过期时回调镜像，且只发起一次二维码请求。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_FRONTEND = _ROOT / "web" / "frontend"
_INDEX = _FRONTEND / "templates" / "index.html"
_JS_DIR = _FRONTEND / "static" / "js"
_JS = _JS_DIR / "app.onboarding.js"
_CSS = _FRONTEND / "static" / "css" / "style.onboarding.css"


def _html() -> str:
    return _INDEX.read_text(encoding="utf-8")


def _js() -> str:
    return _JS.read_text(encoding="utf-8")


def test_onboarding_script_order() -> None:
    """引导脚本只引用一次，在 app.ui.js、app.auth.js 之后，启动公告之前。"""
    scripts = re.findall(r'<script src="/static/js/([\w.-]+\.js)\?', _html())
    assert scripts.count("app.onboarding.js") == 1
    index = scripts.index("app.onboarding.js")
    assert index > scripts.index("app.ui.js")
    assert index > scripts.index("app.auth.js")
    assert index < scripts.index("app.notice.js")
    assert re.search(r"/static/js/app\.onboarding\.js\?v=onboarding[\w-]+", _html())


def test_onboarding_stylesheet_order() -> None:
    """引导样式表只引用一次，带 onboarding 版本号，排在开场样式与 flex gap 兜底之前。"""
    names = re.findall(r'<link rel="stylesheet" href="/static/css/([\w.]+\.css)\?', _html())
    assert names.count("style.onboarding.css") == 1
    assert names.index("style.onboarding.css") < names.index("style.intro.css") < names.index("style.flexgap.css")
    assert re.search(r"/static/css/style\.onboarding\.css\?v=onboarding[\w-]+", _html())


def test_choice_modal_and_device_preference() -> None:
    """选择弹窗经 mountAppModal 挂载；「不再弹出」写 localStorage（本设备）；两个选项文案与需求一致。"""
    js = _js()
    start = js.index("function showChoice(")
    body = js[start:js.index("\n    }\n", start)]
    assert "mountAppModal(backdrop" in body
    assert "document.body.append(backdrop)" not in body
    assert "我完全不懂AI，需要引导" in body and "我具备Agent使用经验，跳过引导" in body
    assert "不再弹出" in body
    assert "localStorage" in js and "fishtool.onboarding.v1" in js
    assert "sessionStorage" not in js


def test_notice_hands_over_to_onboarding() -> None:
    """启动公告点「我已知晓」后调用 FishOnboarding.offer；对象不存在时跳过，不报错。"""
    notice = (_JS_DIR / "app.notice.js").read_text(encoding="utf-8")
    assert "window.FishOnboarding" in notice and "FishOnboarding.offer()" in notice
    assert "window.FishOnboarding = { offer, open" in _js()


def test_flow_copy_matches_spec() -> None:
    """对话关键文案与需求一致（流式输出的原文）。"""
    js = _js()
    for phrase in (
        "接下来我们将进入快速配置教程",
        "扫码登录B站",
        "太好了！你已经超过了67%的用户，",
        "现在我们来完成AI大模型的配置吧，",
        "https://api.deepseek.com",
        "提供大模型调用地址",
        "好耶！现在我知道去哪里装上我的大脑了，现在我们需要输入API key，那是允许大脑运行的唯一密码",
        "粘贴API key",
        "我找到我的脑子了！你想要我用哪一款模型？",
        "确认",
    ):
        assert phrase in js, phrase


def test_user_text_never_goes_through_inner_html() -> None:
    """innerHTML 只用于写死的图标 / 标签串，不拼接任何变量（用户输入、模型名、接口消息走 textContent）。"""
    for match in re.finditer(r"\.innerHTML\s*=\s*([^;]+);", _js()):
        value = match.group(1).strip()
        assert re.fullmatch(r"'[^'${}]*'", value), f"innerHTML 赋值含变量：{value}"


def test_api_key_is_masked_and_saved_through_existing_endpoint() -> None:
    """Key 只经 POST /config/llm 交给后端；对话里显示脱敏串，输入框是 password。"""
    js = _js()
    assert "apiRequest('/config/llm', {" in js and "method: 'POST'" in js
    assert "apiRequest('/config/llm/models'" in js
    assert "display: maskKey" in js and "type: 'password'" in js
    # 引导自己的请求全部静默（错误写进对话），不弹全局错误窗。
    for call in re.findall(r"apiRequest\([^;]*?\}\s*,\s*(\w+)\)", js, re.S):
        assert call == "false"


def test_qr_reuses_auth_polling_via_mirror() -> None:
    """扫码复用 app.auth.js 的 startQrLogin 与同一套轮询，只额外挂一个镜像展示位。"""
    auth = (_JS_DIR / "app.auth.js").read_text(encoding="utf-8")
    assert re.search(r"\bfunction setQrMirror\s*\(", auth)
    assert "notifyQrMirror('onConfirmed'" in auth and "notifyQrMirror('onExpired')" in auth
    js = _js()
    assert "startQrLogin()" in js and "setQrMirror({" in js and "setQrMirror(null)" in js
    assert "/auth/qrcode" not in js and "/auth/poll" not in js


def test_onboarding_css_has_no_flex_gap_or_new_syntax() -> None:
    """引导样式不写 gap（grid 用 grid-gap），不用 inset 简写与 :is()/:where()/:has()/:focus-visible。"""
    css = re.sub(r"/\*.*?\*/", "", _CSS.read_text(encoding="utf-8"), flags=re.S)
    assert re.search(r"(?<![-\w])(row-|column-)?gap\s*:", css) is None
    for pattern in (r"(?<![-\w])inset\s*:", r":is\(", r":where\(", r":has\(", r":focus-visible"):
        assert re.search(pattern, css) is None, pattern
    assert "prefers-reduced-motion" in css
    assert '[data-theme="dark"]' in css


def test_stage_is_not_an_app_modal_backdrop() -> None:
    """对话层不是 .app-modal-backdrop（切页 / Esc 收起弹窗时不被误删），层级低于应用弹窗。"""
    js = _js()
    start = js.index("function openStage(")
    body = js[start:js.index("\n    }\n", start)]
    assert "el('div', 'onb-stage')" in body and "app-modal-backdrop" not in body
    css = _CSS.read_text(encoding="utf-8")
    stage = re.search(r"\.onb-stage\s*\{([^}]*)\}", css)
    assert stage and "z-index: 990" in stage.group(1)


_NODE_SCRIPT = r"""
const fs = require('fs');
const vm = require('vm');
const dir = process.argv[process.argv.length - 1];
const mk = id => ({ id, textContent: '', src: '', style: {}, className: '', innerHTML: '' });
const els = { 'auth-qr-status': mk('auth-qr-status'), 'auth-qr-img': mk('auth-qr-img'), 'auth-qr-countdown': mk('auth-qr-countdown') };
let pollStatus = 'scanned';
const calls = [];
const intervals = [];
const ctx = {
  console: { error() {}, log() {}, warn() {} },
  document: { getElementById: id => els[id] || null, querySelectorAll: () => [], querySelector: () => null,
              addEventListener() {}, createElement: () => mk('x') },
  window: { addEventListener() {}, setInterval: () => 0, clearInterval() {} },
  setInterval: fn => { intervals.push(fn); return intervals.length; }, clearInterval() {},
  setTimeout: () => 0, clearTimeout() {},
  showAppAlert() {}, showToast() {},
  fetch: async (url, opts) => {
    calls.push(url);
    if (url.endsWith('/auth/qrcode')) return { ok: true, status: 200, json: async () => ({ qrcode_key: 'k1', qrcode_base64: 'QUJD' }) };
    return { ok: true, status: 200, json: async () => ({ status: pollStatus, message: pollStatus === 'confirmed' ? 'OK' : 'scanned', user: { username: 'u1' } }) };
  },
};
ctx.window.document = ctx.document;
vm.createContext(ctx);
for (const f of ['app.core.js', 'app.auth.js']) vm.runInContext(fs.readFileSync(`${dir}/${f}`, 'utf8'), ctx, { filename: f });
const mirror = { status: mk('m-status'), img: mk('m-img'), countdown: mk('m-count'), hooks: [] };
mirror.onScanned = () => mirror.hooks.push('scanned');
mirror.onConfirmed = user => mirror.hooks.push('confirmed:' + (user && user.username));
mirror.onExpired = () => mirror.hooks.push('expired');
(async () => {
  ctx.setQrMirror(mirror);
  await ctx.startQrLogin();
  await new Promise(r => setImmediate(r));
  const out = {
    imgSynced: els['auth-qr-img'].src === mirror.img.src && mirror.img.src.indexOf('QUJD') !== -1,
    statusSynced: els['auth-qr-status'].textContent === mirror.status.textContent,
    countdownSynced: els['auth-qr-countdown'].textContent === mirror.countdown.textContent && mirror.countdown.textContent !== '',
  };
  pollStatus = 'confirmed';
  await ctx.pollQrLogin();
  out.hooks = mirror.hooks.slice();
  out.qrcodeRequests = calls.filter(u => u.endsWith('/auth/qrcode')).length;
  ctx.setQrMirror(null);
  process.stdout.write(JSON.stringify(out));
})().catch(e => process.stdout.write(JSON.stringify({ fatal: String(e && e.stack || e) })));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="本机无 node")
def test_qr_mirror_syncs_with_welcome_panel() -> None:
    """真实 app.auth.js：镜像与欢迎页同步显示同一张二维码与状态，扫码 / 成功回调镜像，只请求一次二维码。"""
    proc = subprocess.run(["node", "-e", _NODE_SCRIPT, "--", str(_JS_DIR)], capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert "fatal" not in out, out.get("fatal")
    assert out["imgSynced"] is True
    assert out["statusSynced"] is True
    assert out["countdownSynced"] is True
    assert out["hooks"] == ["scanned", "confirmed:u1"], out["hooks"]
    assert out["qrcodeRequests"] == 1
