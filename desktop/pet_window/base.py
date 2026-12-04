"""FishTool pet window construction, assets and screen geometry."""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite

from pathlib import Path

from PySide6.QtCore import QPoint, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from core.config import config
from desktop.icon_utils import load_app_icon
from desktop.ui_theme import TOKENS, pet_notify_style

from .assets import PET_ASSET_DIRS, logger, pet_pack_cache_dir, user_pet_packs_dir
from .behavior_mixin import BehaviorMixin
from .drag_mixin import DragMixin
from .dsh_kernel import PhysicsParams, Rect, anchor_pixel
from .geometry import clamp_to_desktop
from .image_label import PetImageLabel
from .inertia_mixin import InertiaMixin
from .lifecycle_mixin import LifecycleMixin
from .menu_mixin import MenuMixin
from .notify_mixin import NotifyMixin
from .pack import DshPetPack, discover_pet_packs, import_dsh_pet_pack, load_dsh_pet_pack
from .speech_bubble import PetSpeechBubble
from .webm_cache import WebmTranscodeCache
from .ws_mixin import WsMixin

_CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")


def screen_rect(geometry) -> Rect:
    return Rect(geometry.x(), geometry.y(), geometry.width(), geometry.height())


def default_pet_position(
    screen, width: int, height: int, *, corner="bottom-right", margin_x=50, margin_y=100,
) -> QPoint:
    if screen is None:
        return QPoint(100, 100)
    area = screen_rect(screen.availableGeometry())
    x, y = anchor_pixel(corner, margin_x, margin_y, width, area.width, area.height, height, area=area)
    return QPoint(
        round(min(max(x, area.x), area.x + max(0, area.width - width))),
        round(min(max(y, area.y), area.y + max(0, area.height - height))),
    )


def _number(value, default):
    if isinstance(value, (float, int)) and not isinstance(value, bool) and isfinite(value):
        return round(value)
    return default


class PetWindowBase:
    STATE_IDLE = 0
    STATE_DRAGGING = 1
    STATE_CLICKED = 2
    STATE_NOTIFY = 3
    STATE_FLYING = 4
    STATE_SLEEPING = 5
    STATE_MOVING = 6
    STATE_IMPACT = 7
    STATE_TURNING = 8

    def __init__(self, ws_port: int = 8000):
        super().__init__()
        options = config.get("desktop_pet", {})
        self._pet_options = options if isinstance(options, Mapping) else {}
        self.physics = PhysicsParams.from_mapping(self._pet_options.get("physics"))
        self.confine_to_screen = self._pet_options.get("confine_to_screen") is True
        self._closing = False
        self.ws_url = f"ws://localhost:{ws_port}/ws"
        self.current_state = self.STATE_IDLE
        self.settings = QSettings("BiliOpsToolbox", "DesktopPet")
        self._pending_webm_request: tuple[str, str, bool] | None = None
        self._webm_ffmpeg_warned = False
        self._webm_cache = WebmTranscodeCache(
            pet_pack_cache_dir(),
            ffmpeg_path=config.get("video_analysis.ffmpeg_path"),
            parent=self,
        )
        self._webm_cache.ready.connect(self._on_webm_ready)
        self._webm_cache.failed.connect(self._on_webm_failed)
        self.pet_pack: DshPetPack | None = self._load_initial_pet_pack()
        self._menu_animation = None
        self._menu_hide_timer = QTimer(self)
        self._menu_hide_timer.setSingleShot(True)
        self._menu_hide_timer.timeout.connect(self.hide_menu)
        self._alert_visible = False
        self._display_key = None
        self._active_anim_key = None
        self.images = {}
        self._animated_assets = {}

        self.setWindowIcon(load_app_icon())
        self.init_ui()
        self._init_inertia()
        self._init_drag()
        self._init_behavior()
        QApplication.instance().installEventFilter(self)
        self.setup_websocket()

    def init_ui(self):
        flags = Qt.FramelessWindowHint | Qt.Tool
        if self._pet_options.get("stay_on_top") is not False:
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground)

        if self.pet_pack is not None:
            raw_size = _number(self._pet_options.get("size"), self.pet_pack.default_size)
            width, height = self.pet_pack.window_size_for(max(120, min(1600, raw_size)))
        else:
            size = max(1, min(16777215, _number(self._pet_options.get("size"), 150)))
            width, height = size, size
        self.resize(width, height)
        self._pet_size = QSize(width, height)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.image_label = PetImageLabel(self)
        self.image_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.image_label, 1)

        stay_on_top = self._pet_options.get("stay_on_top") is not False
        self.speech_bubble = PetSpeechBubble(stay_on_top=stay_on_top)
        self.speech_bubble.dismissed.connect(self._on_bubble_dismissed)
        self.notify_label = self.speech_bubble.content_label
        self.notify_label.setStyleSheet(pet_notify_style())
        self.notify_label.setWordWrap(True)

        self.load_placeholder_images()
        self.set_state(self.STATE_IDLE)
        saved = self.settings.value("position")
        position = self._clamp_saved_position(saved) if isinstance(saved, QPoint) else self._home_position()
        self.move(position)
        self._keep_pet_size()
        if self.pet_pack is not None:
            if self.pet_pack.has_webm_assets:
                self._webm_cache.warm_pack(self.pet_pack)
            logger.info(
                "[桌宠] 已加载角色包 %s (%s, %s 段纯桌宠动画, 尺寸=%sx%s)",
                self.pet_pack.display_name,
                self.pet_pack.root,
                len(self.pet_pack.all_animation_names),
                width,
                height,
            )

    def _pet_packs_extra_dirs(self) -> tuple[Path, ...]:
        return (user_pet_packs_dir(),)

    def list_pet_packs(self) -> list[DshPetPack]:
        """实时扫描内置与用户目录中的全部可用角色包。"""
        return discover_pet_packs(PET_ASSET_DIRS, extra_pack_dirs=self._pet_packs_extra_dirs())

    def _load_initial_pet_pack(self) -> DshPetPack | None:
        packs = self.list_pet_packs()
        if not packs:
            return load_dsh_pet_pack(PET_ASSET_DIRS)
        preferred = self.settings.value("active_pack") or self._pet_options.get("pack")
        if isinstance(preferred, str) and preferred.strip():
            wanted = preferred.strip()
            for item in packs:
                if item.pack_id == wanted:
                    return item
        return packs[0]

    def switch_pet_pack(self, pack_or_id: DshPetPack | str, *, save: bool = True) -> bool:
        """热切换桌宠角色包（支持内置包与原生 dsh-pet 角色包）。"""
        if getattr(self, "_closing", False):
            return False
        target: DshPetPack | None = None
        if isinstance(pack_or_id, DshPetPack):
            target = pack_or_id
        else:
            for item in self.list_pet_packs():
                if item.pack_id == str(pack_or_id):
                    target = item
                    break
        if target is None:
            return False

        if getattr(self, "flight_active", False):
            self._inertia_stop(save_position=False)

        old_center = self.frameGeometry().center()
        self.pet_pack = target
        self._active_anim_key = None
        self._display_key = None
        self._pending_webm_request = None
        self._webm_ffmpeg_warned = False

        raw_size = _number(self._pet_options.get("size"), target.default_size)
        width, height = target.window_size_for(max(120, min(1600, raw_size)))
        self._pet_size = QSize(width, height)
        self.resize(width, height)
        self._move_pet(old_center.x() - width / 2.0, old_center.y() - height / 2.0)

        self.load_placeholder_images()
        if target.has_webm_assets:
            self._webm_cache.warm_pack(target)
            first_idle = target.asset_path(target.idle[0]) if target.idle else None
            if first_idle is not None and first_idle.suffix.lower() == ".webm":
                if self._webm_cache.resolve_cached(first_idle) is None and self._webm_cache.ffmpeg_available():
                    bubble = getattr(self, "show_speech_bubble", None)
                    if bubble is not None:
                        bubble(f"正在准备「{target.display_name}」的动画…", duration_ms=2600)

        rebuilder = getattr(self, "_rebuild_behavior_for_pack", None)
        if rebuilder is not None:
            rebuilder()
        else:
            self.set_state(self.STATE_IDLE)

        if save and hasattr(self, "settings"):
            self.settings.setValue("active_pack", target.pack_id)
        logger.info("[桌宠] 已切换角色包: %s (%s)", target.display_name, target.pack_id)
        return True

    def import_pet_pack_from_path(self, source: str | Path) -> DshPetPack:
        """原样导入 dsh-pet 角色包（文件夹 / *-config.json(c) / .zip）并立即切换生效。"""
        imported = import_dsh_pet_pack(Path(source), user_pet_packs_dir())
        self.switch_pet_pack(imported, save=True)
        bubble = getattr(self, "show_speech_bubble", None)
        if bubble is not None:
            if imported.has_webm_assets and not self._webm_cache.ffmpeg_available():
                bubble("角色包已导入，但未找到 ffmpeg，无法解码 .webm 透明动画。", duration_ms=5000)
            else:
                bubble(f"已导入并切换形象：{imported.display_name}", duration_ms=3400)
        return imported

    def _resolve_playable_movie_path(self, path: Path, name: str, *, once: bool) -> Path | None:
        if path.suffix.lower() != ".webm":
            return path
        cache = getattr(self, "_webm_cache", None)
        if cache is None:
            return None
        cached = cache.request(path)
        if cached is not None:
            return cached
        self._pending_webm_request = (str(path), name, bool(once))
        return None

    def _on_webm_ready(self, source_webm: str, cached_webp: str) -> None:
        if getattr(self, "_closing", False):
            return
        pending = getattr(self, "_pending_webm_request", None)
        if pending is None or pending[0] != source_webm:
            return
        _src, name, once = pending
        self._pending_webm_request = None
        if hasattr(self.image_label, "set_pet_movie"):
            self._active_anim_key = (cached_webp, once)
            self._display_key = None
            self.image_label.set_pet_movie(cached_webp, None, once=once)

    def _on_webm_failed(self, source_webm: str, reason: str) -> None:
        if getattr(self, "_closing", False):
            return
        pending = getattr(self, "_pending_webm_request", None)
        if pending is not None and pending[0] == source_webm:
            self._pending_webm_request = None
        if "ffmpeg" in reason.lower() and not getattr(self, "_webm_ffmpeg_warned", False):
            self._webm_ffmpeg_warned = True
            bubble = getattr(self, "show_speech_bubble", None)
            if bubble is not None:
                bubble("未检测到 ffmpeg，无法自动播放 .webm 角色包。", duration_ms=5000)

    def _side_allow(self) -> float:
        pack = getattr(self, "pet_pack", None)
        if pack is not None:
            return pack.side_allow_for(self.width())
        return 0.0

    def _home_position(self, screen=None):
        screen = screen or QApplication.primaryScreen()
        if screen is None:
            fallback = self._pet_options.get("default_position")
            fallback = fallback if isinstance(fallback, Mapping) else {}
            return QPoint(_number(fallback.get("x"), 100), _number(fallback.get("y"), 100))
        corner = self._pet_options.get("corner")
        return default_pet_position(
            screen,
            self.width(),
            self.height(),
            corner=corner if corner in _CORNERS else "bottom-right",
            margin_x=_number(self._pet_options.get("margin_x"), 24),
            margin_y=_number(self._pet_options.get("margin_y"), 60),
        )

    def _current_screen(self):
        return QApplication.screenAt(self.frameGeometry().center()) or self.screen() or QApplication.primaryScreen()

    def _clamp_saved_position(self, position: QPoint) -> QPoint:
        rect = (position.x(), position.y(), self.width(), self.height())
        try:
            fitted = clamp_to_desktop(rect)
        except Exception:
            logger.exception("[桌宠] 保存位置校正失败")
            return position
        return QPoint(fitted[0], fitted[1])

    def _keep_pet_size(self) -> None:
        # Moving across mixed-DPI screens can change the logical QWidget size.
        expected = getattr(self, "_pet_size", None)
        if expected is not None and self.size() != expected:
            self.resize(expected)

    def _move_pet(self, x, y):
        self.move(QPoint(round(x), round(y)))
        self._keep_pet_size()
        self._sync_menu_position()
        self._sync_bubble_position()

    def load_placeholder_images(self):
        placeholder = QPixmap(150, 150)
        placeholder.fill(Qt.transparent)
        painter = QPainter(placeholder)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor(TOKENS["paper-3"]))
        painter.setPen(QColor(TOKENS["ink-3"]))
        painter.drawEllipse(10, 10, 130, 130)
        painter.end()

        if self.pet_pack is not None:
            idle_path = self.pet_pack.asset_path(self.pet_pack.idle[0])
            drag_path = self.pet_pack.asset_path(self.pet_pack.drag[0]) if self.pet_pack.drag else idle_path
            impact_path = self.pet_pack.asset_path(self.pet_pack.impacts[0]) if self.pet_pack.impacts else idle_path
            sleep_path = (
                self.pet_pack.asset_path(self.pet_pack.sleep_sets[0].loop)
                if self.pet_pack.sleep_sets
                else idle_path
            )
            turn_path = self.pet_pack.asset_path(self.pet_pack.turn[0]) if self.pet_pack.turn else idle_path
            move_path = self.pet_pack.asset_path(self.pet_pack.moves[0].name) if self.pet_pack.moves else idle_path
            click_path = self.pet_pack.asset_path(self.pet_pack.clicks[0]) if self.pet_pack.clicks else idle_path
            pack_map = {
                self.STATE_IDLE: idle_path,
                self.STATE_DRAGGING: drag_path,
                self.STATE_FLYING: drag_path,
                self.STATE_SLEEPING: sleep_path,
                self.STATE_MOVING: move_path,
                self.STATE_IMPACT: impact_path,
                self.STATE_TURNING: turn_path,
                self.STATE_CLICKED: click_path,
                self.STATE_NOTIFY: click_path or idle_path,
            }
            for state, path in pack_map.items():
                self.images[state] = placeholder
                if path is not None:
                    if path.suffix.lower() == ".webm":
                        cached = self._webm_cache.resolve_cached(path) if hasattr(self, "_webm_cache") else None
                        if cached is not None:
                            self._animated_assets[state] = str(cached)
                        else:
                            self._animated_assets.pop(state, None)
                    else:
                        self._animated_assets[state] = str(path)
            return

        assets = {
            self.STATE_IDLE: "待机",
            self.STATE_DRAGGING: "拖拽",
            self.STATE_FLYING: "飞行",
            self.STATE_SLEEPING: "睡觉",
            self.STATE_MOVING: "移动",
            self.STATE_IMPACT: "撞击",
            self.STATE_TURNING: "转身",
            self.STATE_CLICKED: "点击",
            self.STATE_NOTIFY: "通知",
        }
        for state, name in assets.items():
            self.images[state] = self.images.get(self.STATE_IDLE, placeholder)
            for root in PET_ASSET_DIRS:
                found = False
                for base_dir in (root / "pet", root):
                    for suffix in (".gif", ".webp", ".png"):
                        path = base_dir / (name + suffix)
                        if not path.is_file():
                            continue
                        pixmap = QPixmap(str(path))
                        if pixmap.isNull():
                            continue
                        if suffix in (".gif", ".webp"):
                            self._animated_assets[state] = str(path)
                        self.images[state] = pixmap
                        found = True
                        break
                    if found:
                        break
                if found:
                    break

    def play_animation(self, name: str | None, *, once: bool = False, force: bool = False) -> bool:
        """按动画名直接播放角色包中的透明动图（.webm 自动走后台透明转码缓存）。"""
        pack = getattr(self, "pet_pack", None)
        if pack is None or not name:
            return False
        path = pack.asset_path(name)
        if path is None:
            return False
        playable = self._resolve_playable_movie_path(path, name, once=once)
        if playable is None:
            return False
        self._pending_webm_request = None
        key = (str(playable), bool(once))
        if not force and key == getattr(self, "_active_anim_key", None):
            return True
        self._active_anim_key = key
        self._display_key = None
        if hasattr(self.image_label, "set_pet_movie"):
            return self.image_label.set_pet_movie(str(playable), None, once=once)
        return False

    def set_state(self, state: int, *, once=False) -> bool:
        """Select the artwork. Return whether a movie started."""
        if state not in self.images:
            return False
        self.current_state = state
        pixmap = self.images[state]
        if pixmap is None:
            return False
        key = state, once
        if key == getattr(self, "_display_key", None):
            return False
        self._display_key = key
        self._active_anim_key = None
        asset = getattr(self, "_animated_assets", {}).get(state)
        if asset and hasattr(self.image_label, "set_pet_movie"):
            return self.image_label.set_pet_movie(asset, pixmap, once=once)
        self.image_label.set_pet_pixmap(pixmap)
        return False


class PetWindow(
    PetWindowBase, WsMixin, NotifyMixin, MenuMixin, DragMixin, BehaviorMixin,
    LifecycleMixin, InertiaMixin, QWidget,
):
    """FishTool's transparent, interactive desktop pet."""
