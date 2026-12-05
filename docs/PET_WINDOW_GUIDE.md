# 桌宠模块速查（配套图解：[PET_WINDOW_GUIDE.html](./PET_WINDOW_GUIDE.html)）

> 面向「要给桌宠加功能 / 提 PR」的人。文字版给检索与 diff，图解版给整体结构；行号以当前 `main` 为准。
>
> 2026-12 起桌宠换成 dsh-pet 内核（#168）。图解版只是总览，**细节以本文为准**。
>
> 历史文档 `docs/DESKTOP_PET_ANALYSIS.md` 描述的是旧结构（单文件 `desktop/pet_window.py` + `start_desktop.py`），**不要照抄它的路径**。

## 1. 一句话定位

桌宠是**纯 Qt 悬浮窗 + WebSocket 消费端**：不读写数据库、不调 B 站 API、不含业务逻辑。它做四件事：播放 dsh-pet 动画并模拟物理、把 `/ws` 消息渲染成头顶聊天气泡、左键单击弹出「功能模块」菜单、通过鸭子类型调用主窗口的三个方法（`show_window` / `open_web_page` / `quit_application`）。

## 2. 装配位置

```python
# app.py:218-224
main_window = MainWindow(web_port=port)
main_window.show()
pet_window = PetWindow(ws_port=port)   # 同一个 port
pet_window.show()
```

`PetWindow(ws_port=...)` 有两处依赖，**不要改签名**：`app.py:223`、`tools/verify_desktop_regressions.py:129`。

```mermaid
flowchart LR
  subgraph P["同一个 Qt 进程"]
    M["主窗口 MainWindow<br/>QWebEngineView"]
    E["桌宠 PetWindow<br/>320x180 悬浮窗"]
    B2["聊天气泡 PetSpeechBubble<br/>独立无边框窗口"]
    T["托盘 / toast"]
  end
  S["uvicorn 127.0.0.1:8000<br/>FastAPI + /ws"]
  M -- "HTTP" --> S
  E -- "ws://localhost:8000/ws" --> S
  E --> B2
  E -. "① show_window() ② open_web_page(page) ③ quit_application()" .-> M
```

## 3. 文件职责

| 文件 | 行数 | 职责 |
|---|---|---|
| `__init__.py` | 39 | `__getattr__` 按需导出（PyInstaller 看不到，见 §9 第 1 条） |
| `base.py` | 439 | 窗口与尺寸、角色包加载/热切换、`.webm` 转码回调、`set_state` / `play_animation` |
| `behavior_mixin.py` | 637 | 自主随机动画链、漫游、位置移动、睡眠、点播动作、S/H 快捷键 |
| `drag_mixin.py` | 478 | 悬停缩放、长按/阈值判定、弹簧跟手、双击弹弓、甩抛测速、单击回应 |
| `inertia_mixin.py` | 318 | 飞行逐帧推进、多屏 ThrowSpace、落地 Q 弹、倾斜回正、空中接住得分 |
| `menu_mixin.py` | 259 | 左键「功能模块」菜单（排期/取消/跳转）与右键动作/形象/状态菜单、角色包导入 |
| `notify_mixin.py` | 131 | 预警/错误通知气泡（5s）与睡眠等台词气泡 |
| `speech_bubble.py` | 411 | 独立聊天气泡窗口：定位、贴顶翻转、尖角跟随、转义后的富文本 |
| `pack.py` | 726 | 角色包解析（manifest / 原生 dsh-pet JSONC）、发现与导入（ZIP 路径穿越校验） |
| `webm_cache.py` | 228 | ffmpeg 把 VP9-Alpha `.webm` 转透明 `.webp`，后台线程池 + 磁盘缓存 |
| `image_label.py` | 204 | 动图播放、朝向镜像、倾斜、脚底锚定挤压、得分绘制 |
| `geometry.py` | 334 | 窗口可见性夹紧、跨 DPI 拖动换算 |
| `inertia.py` | 94 | 旧 inertia 接口到 dsh_kernel 的薄适配（纯函数） |
| `ws_thread.py` / `ws_mixin.py` | 167 / 78 | QThread + websocket-client + 30s 心跳；按 `type` 分流 |
| `lifecycle_mixin.py` | 70 | closeEvent 清理顺序、退出代理 |
| `assets.py` / `runner.py` | 47 / 24 | 资源目录候选 + 用户角色包/缓存目录；独立进程入口 |
| `dsh_kernel/` | 1,676 | **零 Qt 依赖**：`constants` / `displays` / `physics` / `motion` / `behavior` |

另有 `desktop/web_pages.py`（47 行）：功能模块页清单，左键菜单与主窗口共用。

## 4. 混入组装（MRO 顺序即优先级）

```python
class PetWindow(
    PetWindowBase, WsMixin, NotifyMixin, MenuMixin, DragMixin, BehaviorMixin,
    LifecycleMixin, InertiaMixin, QWidget,
):
    """FishTool's transparent, interactive desktop pet."""
```

- `PetWindowBase.__init__` 末尾固定 `init_ui()` → `_init_inertia()` → `_init_drag()` → `_init_behavior()` → `setup_websocket()`；子类覆盖 `setup_websocket` 即可离线化（测试与 `tools/verify_desktop_regressions.py` 都靠它）。
- 混入之间靠 `self.*` + `getattr(..., None)` 互相调用（如 `DragMixin` 调 `schedule_module_menu` / `cancel_module_menu` / `_inertia_catch`），缺了就静默跳过。新混入要么提供这些名字，要么保持可选。
- 事件方法最后都 `super().mouseXxxEvent()` 落到 `QWidget`。

## 5. 状态与动画

`STATE_IDLE / DRAGGING / CLICKED / NOTIFY / FLYING / SLEEPING / MOVING / IMPACT / TURNING` 九个常量只用来选「没有动画包时的兜底图」。有动画包时（默认），`BehaviorMixin._refresh_pet_visual()` 按行为引擎当前的 `BehaviorCue` 直接播对应名字的动画，`set_state` 只在兜底路径生效。

- 动画来源：`assets/pet/dsh/manifest.json` 的 95 段 `.webp`，分组为待机 / 转向 / 拖拽 / 点击 5 段 / 撞击 / 移动 3 段 / 睡眠 3 段，以及「小动作 / 玩耍 / 吃什么 / 时节 / 文字」五类动作。
- 自主链：`AUTONOMOUS_INTERVAL_MS = 4500` 一次抽签，权重来自 `desktop_pet.animation_weights`（默认 `idle:70 / turn:5 / move:5`）；`fixed_enabled` 关掉转向和漫游。
- 用户角色包：`data/pet_packs/`；`.webm` 素材首次播放时后台转码，缓存在 `data/cache/pet_packs/`。

## 6. 鼠标交互

| 操作 | 结果 |
|---|---|
| 悬停 | 缩放到 1.06（160ms），离开回 1.0（180ms） |
| 左键单击（位移 < 5px） | Q 弹挤压 + 点击回应；**240ms 后弹出「功能模块」菜单** |
| 左键长按 100ms 或位移 ≥ 5px | 拖拽，弹簧跟手（`physics.drag_spring`） |
| 快速甩出松手 | 投掷飞行（重力、反弹、摩擦、可跨屏） |
| 200ms 内第二次按下并拉开 | 双击弹弓，反方向发射 |
| 飞行中任意键按下 | 接住，弹出 `+得分`；这次松手不弹菜单 |
| 睡着时左键单击 | 叫醒；不弹菜单 |
| 右键 | 右键菜单（飞行中右键只接住） |
| 焦点在桌宠上按 `S` / `H` | 睡觉/起来、回到原位 |

**功能模块菜单为什么要等 240ms**：dsh-pet 的双击弹弓判定窗口是 200ms（`SLINGSHOT_DOUBLE_MS`）。单击后马上 `popup()` 的话，弹出的 `QMenu` 会抢走第二下按下，弹弓和拖拽都会失效。所以单击只排期（`MODULE_MENU_DELAY_MS = SLINGSHOT_DOUBLE_MS + 40`）；期间再次按下（左键或右键）`cancel_module_menu()` 取消；到点时鼠标仍按着或正在飞也不弹。

菜单内容来自 `desktop/web_pages.py` 的 `WEB_PAGE_GROUPS`：00 欢迎 … 10 使用说明，分组与网页侧栏的分隔线一致。点一项调用 `MainWindow.open_web_page(page)`：先还原/显示/置前窗口，业务页加载过才 `runJavaScript("navigateTo(...)")`；page 只接受 `WEB_PAGE_IDS` 白名单。`tests/test_web_pages_nav_contract.py` 逐项比对 `index.html` 侧栏，网页增删页面时它会失败，提醒同步清单。

没有主窗口（独立运行 `runner.py`）时不排期菜单。

右键菜单：打开主面板 / 切换动作（按分组列出全部动画）/ 切换形象（内置与用户包、导入文件夹或配置/ZIP、打开角色包目录）/ 睡觉·起来 / 回到原位 / 轻轻抛一下 / 固定不动 / 锁定当前屏幕 / 关闭程序。

## 7. 消息协议

| type | data 字段 | 生产者 | 桌宠 | 浏览器 |
|---|---|---|---|---|
| `alert` | `bvid, video_id, title, type, level, message, details, created_at` | `modules/comment/_alerts.py` → `push_alert` | 收 | 收 |
| `toast` | `title, message, level, source, error_code` | `core/toast.py` → `web/main.py` 桥 | 收 | 收 |
| 其他 | — | — | 忽略 | 忽略 |

- 气泡标题与正文先 `html.escape` 再拼富文本；`level == "error"` 用错误配色。
- 桌宠 → 服务端只有心跳 `{"type":"ping"}`（30s）。`/ws` 握手校验 `Origin`，`websocket-client` 不带 Origin 所以放行。

## 8. 关键数字

`320×180` 窗口（`desktop_pet.size`）· `16ms` 帧 · `100ms` 长按 · `5px` 拖拽阈值 · `200ms` 双击弹弓 · `240ms` 功能模块菜单延迟 · `1.06` 悬停放大 · `4500ms` 自主抽签 · `5000ms` 通知气泡 · `30s` 心跳 · `5000ms` 关窗等 WS 退出 · `8000` 默认端口。

物理默认值（`desktop_pet.physics` 可覆盖）：重力 `1400`、弹性 `0.78`、地面摩擦 `2.5`、最大投掷速度 `3600px/s`。

## 9. 坑清单（真实存在）

1. **按需导入与打包**：`desktop/__init__.py`、`desktop/pet_window/__init__.py` 用 `__getattr__` + `import_module` 导出，PyInstaller 看不到。`build.spec` 的 `collect_submodules('desktop')` 一删，exe 启动即报 `No module named 'desktop.pet_window.base'`（`tests/test_build_spec_lazy_imports.py` 守护）。新增子模块时 `_EXPORTS` 指向的文件必须存在。
2. **单击菜单与双击弹弓抢事件**：别把功能模块菜单改成松手立即 `popup()`，见 §6。
3. **没有重连**：WebSocket 断线只记日志。
4. **飞行计时器是重复型 `QTimer`**：`closeEvent` 必须 `_inertia_stop()`；按下、落定也要停。漫游、位置移动、拖拽跟手同样是 16ms 重复计时器，`_interrupt_behavior()` 统一停。
5. **位置持久化与飞行抢跑**：飞行中不写 `QSettings`，只在松手、落定、漫游结束时写；别在 tick 里调 `_save_position_within_desktop()`。
6. **`.webm` 依赖 ffmpeg**：内置包是 `.webp`，不需要 ffmpeg；导入原生 dsh-pet 包才需要。找不到 ffmpeg 时气泡提示一次，动画回退到静态兜底图。
7. **`tools/verify_desktop_regressions.py` 仍有 2 项历史遗留红**（`draggingState`/`draggingAsset`）：它按旧语义断言「按下即 `STATE_DRAGGING`」。不是新功能引入的回归。

## 10. PR 纪律

**必须**：新混入放 `desktop/pet_window/xxx_mixin.py` 并加进 `PetWindow` 的基类列表与 `__init__.py` 的 `_EXPORTS`；同步 `tests/test_desktop_pet_ui.py` 的 `_PetHost` / `_DshPetHost`；物理与行为规则写进 `dsh_kernel/`（不 import Qt，`tests/test_dsh_pet_kernel.py` 在 `-I -S` 隔离环境里验证）；新 type 只在 `ws_mixin.on_ws_message` 加 `elif`；日志走 `.assets.logger`；网页侧栏增删页面时同步 `desktop/web_pages.py`。

**不要**：改 `PetWindow(ws_port=...)` 签名、把 `setup_websocket` 搬进 `__init__` 前面、在 `QThread.run` 里碰 QWidget、在事件回调里抛异常、往 `requirements.txt` 加依赖、把任意字符串拼进主窗口的 `runJavaScript`（只用 `WEB_PAGE_IDS`）。

```bat
cd /d D:\\FishTool
set "QT_QPA_PLATFORM=offscreen"
.venv\\Scripts\\python.exe -X faulthandler -m pytest tests/test_dsh_pet_kernel.py tests/test_desktop_pet_inertia.py tests/test_desktop_pet_ui.py tests/test_desktop_pet_window_geometry.py tests/test_desktop_websocket.py tests/test_desktop_main_window_load.py tests/test_web_pages_nav_contract.py tests/test_build_spec_lazy_imports.py -q
```

`set` 的引号不能省：`set QT_QPA_PLATFORM=offscreen && ...` 会把 `&` 前的空格并进变量值，Qt 解析平台插件名失败直接 `0xC0000409` 崩进程（详见 `docs/TEST_BASELINE_AND_DESKTOP_RUNBOOK.md` §3）。

桌面端测试不在 CI 里跑（`astrbot-release.yml` 忽略 `tests/test_desktop_*`），exe 打包 workflow 也不在 PR 上触发。改桌宠或主窗口的 PR，提交前要本地跑上面的命令，并实际打一次 exe 启动确认。
