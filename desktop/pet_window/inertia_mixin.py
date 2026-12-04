"""基于 dsh_kernel 的桌宠投掷飞行、Q 弹挤压与飞行倾斜恢复混入。"""

from __future__ import annotations

from dataclasses import replace
from time import monotonic

from PySide6.QtCore import QPoint, QTimer, Qt

from .assets import logger
from .dsh_kernel import (
    DEFAULT_PHYSICS,
    MAX_STEP_DT,
    SCORE_MIN_SPEED,
    SQ_DURATION_MS,
    SQ_SQUASH,
    Rect,
    ThrowBounds,
    ThrowSpace,
    click_score,
    ease_tilt_deg,
    flight_tilt_deg,
    landing_squash,
    screen_of_box,
    squash_scale,
    throw_space,
)
from .geometry import screens_snapshot
from .inertia import FlightState, normalize_bounds, settle_into_bounds, step_flight

FRAME_MS = 16


class InertiaMixin:
    """将 dsh-pet 的重力弹跳、跨屏穿越、Q 弹挤压与身体倾斜接到 Qt 帧计时器。"""

    def _init_inertia(self) -> None:
        self._flight: FlightState | None = None
        self._flight_space: ThrowSpace | None = None
        self._flight_bounds_override: tuple[float, float, float, float] | None = None
        self._flight_screens = None
        self._flight_lock_panel: Rect | None = None
        self._flight_grounded = False
        self._flight_last_ms = 0.0
        self._pose_last_ms = 0.0
        self._inertia_timer = self._frame_timer(self._inertia_tick)
        self._pose_timer = self._frame_timer(self._pose_tick)
        self._squash: tuple[float, float] | None = None

    def _ensure_inertia_init(self) -> None:
        if not hasattr(self, "_inertia_timer"):
            self._init_inertia()

    def _frame_timer(self, callback) -> QTimer:
        timer = QTimer(self)
        timer.setInterval(FRAME_MS)
        timer.setTimerType(Qt.PreciseTimer)
        timer.timeout.connect(callback)
        return timer

    @staticmethod
    def _inertia_now_ms() -> float:
        return monotonic() * 1000.0

    def _get_physics(self):
        return getattr(self, "physics", DEFAULT_PHYSICS)

    @property
    def flight_active(self) -> bool:
        return getattr(self, "_flight", None) is not None

    def _pet_pos(self) -> tuple[float, float]:
        pos = self.pos()
        return float(pos.x()), float(pos.y())

    def _move_window_step(self, x: float, y: float) -> None:
        mover = getattr(self, "_move_pet", None)
        if mover is not None:
            mover(x, y)
            return
        self.move(QPoint(round(x), round(y)))
        keeper = getattr(self, "_keep_pet_size_after_move", None) or getattr(self, "_keep_pet_size", None)
        if keeper is not None:
            keeper()
        syncer = getattr(self, "_sync_menu_position", None)
        if syncer is not None:
            syncer()
        bubble_syncer = getattr(self, "_sync_bubble_position", None)
        if bubble_syncer is not None:
            bubble_syncer()

    def _inertia_bounds(self) -> tuple[float, float, float, float] | None:
        """可选单屏边界钩子：默认返回 None（走多屏 ThrowSpace）；单测可覆写固定 4 元组。"""
        return None

    def _throw_space(self) -> ThrowSpace:
        screens = screens_snapshot()
        if screens != getattr(self, "_flight_screens", None) or getattr(self, "_flight_space", None) is None:
            frame = self.frameGeometry()
            width = self.width() if hasattr(self, "width") else frame.width()
            height = self.height() if hasattr(self, "height") else frame.height()
            side_allow = self._side_allow() if hasattr(self, "_side_allow") else 0.0
            space = throw_space(
                [Rect(*item[4:]) for item in screens],
                width,
                height=height,
                side_allow=side_allow,
                panels=[Rect(*item[:4]) for item in screens],
            )
            bounds = tuple(
                ThrowBounds(*normalize_bounds((b.min_x, b.min_y, b.max_x, b.max_y)))
                for b in space.bounds
            )
            self._flight_space = replace(space, bounds=bounds)
            self._flight_screens = screens
        return self._flight_space

    def _inertia_start(self, vx: float, vy: float) -> bool:
        self._ensure_inertia_init()
        if getattr(self, "_closing", False) or (vx == 0 and vy == 0):
            return False

        px, py = self._pet_pos()
        override_bounds = self._inertia_bounds()
        if override_bounds is not None:
            norm = normalize_bounds(override_bounds)
            self._flight_bounds_override = norm
            self._flight_lock_panel = None
            x, y = settle_into_bounds(px, py, norm)
        else:
            self._flight_bounds_override = None
            self._flight_screens = None
            space = self._throw_space()
            screen = screen_of_box(space, px, py)
            if screen < 0:
                return False
            b = space.bounds[screen]
            x, y = settle_into_bounds(px, py, (b.min_x, b.min_y, b.max_x, b.max_y))
            self._flight_lock_panel = space.panels[screen] if getattr(self, "confine_to_screen", False) else None

        hider = getattr(self, "hide_menu", None)
        if hider is not None:
            hider()
        interrupter = getattr(self, "_interrupt_behavior", None)
        if interrupter is not None:
            interrupter()

        self._flight_grounded = False
        self._flight = FlightState(x, y, vx, vy)
        self._flight_last_ms = self._inertia_now_ms()
        if (round(x), round(y)) != (round(px), round(py)):
            self._move_window_step(x, y)

        physics = self._get_physics()
        if physics.flight_tilt and hasattr(self, "image_label"):
            setter = getattr(self.image_label, "set_transform", None)
            if setter is not None:
                setter(tilt_deg=flight_tilt_deg(vx, vy))

        refresher = getattr(self, "_refresh_pet_visual", None)
        if refresher is not None:
            refresher()
        elif hasattr(self, "set_state") and hasattr(self, "STATE_FLYING"):
            self.set_state(self.STATE_FLYING)

        self._inertia_timer.start()
        return True

    def _inertia_stop(self, *, save_position: bool = False, restore_state: bool = True) -> None:
        timer = getattr(self, "_inertia_timer", None)
        if timer is not None:
            timer.stop()
        was_active = self.flight_active
        self._flight = None
        self._flight_bounds_override = None
        self._flight_lock_panel = None
        if not was_active or getattr(self, "_closing", False):
            return

        if hasattr(self, "image_label") and getattr(self.image_label, "tilt_deg", 0.0):
            self._start_pose_timer()

        if save_position:
            saver = getattr(self, "_save_position_within_desktop", None)
            if saver is not None:
                saver()
            syncer = getattr(self, "_sync_menu_position", None)
            if syncer is not None:
                syncer()
            bubble_syncer = getattr(self, "_sync_bubble_position", None)
            if bubble_syncer is not None:
                bubble_syncer()

        if restore_state:
            refresher = getattr(self, "_refresh_pet_visual", None)
            if refresher is not None:
                refresher()
            elif getattr(self, "current_state", None) == getattr(self, "STATE_FLYING", object()):
                self.set_state(getattr(self, "STATE_IDLE", 0))

        scheduler = getattr(self, "_schedule_behavior", None)
        if scheduler is not None:
            scheduler()

    def _inertia_catch(self, cursor=None) -> bool:
        if not self.flight_active:
            return False
        speed = self._flight.speed
        self._inertia_stop(save_position=True)
        if speed >= SCORE_MIN_SPEED and hasattr(self, "image_label"):
            show_score = getattr(self.image_label, "show_catch_score", None)
            if show_score is not None:
                origin = (
                    self.image_label.mapFromGlobal(cursor)
                    if cursor is not None and hasattr(self.image_label, "mapFromGlobal")
                    else None
                )
                show_score(click_score(speed, self.width()), origin)
        logger.info("[桌宠] 飞行中接住: speed=%.0fpx/s", speed)
        return True

    def _inertia_tick(self, dt: float | None = None) -> None:
        state = getattr(self, "_flight", None)
        if state is None:
            return
        try:
            if getattr(self, "_left_button_pressed", False):
                self._inertia_stop(save_position=True)
                return
            visible = getattr(self, "isVisible", None)
            if visible is not None and not visible():
                self._inertia_stop(save_position=False)
                return

            physics = self._get_physics()
            now = self._inertia_now_ms()
            step_dt = (now - self._flight_last_ms) / 1000.0 if dt is None else dt
            self._flight_last_ms = now

            override_bounds = getattr(self, "_flight_bounds_override", None)
            if override_bounds is not None:
                frame, at_rest = step_flight(state, step_dt, override_bounds, physics)
                max_y = override_bounds[3]
            else:
                space = self._throw_space()
                if not space.areas:
                    self._inertia_stop(save_position=True)
                    return
                lock_screen = -1
                if self._flight_lock_panel is not None:
                    if self._flight_lock_panel in space.panels:
                        lock_screen = space.panels.index(self._flight_lock_panel)
                    else:
                        lock_screen = screen_of_box(space, state.x, state.y)
                        self._flight_lock_panel = space.panels[lock_screen]
                frame, at_rest = step_flight(state, step_dt, space, physics, lock_screen=lock_screen)
                screen = lock_screen if lock_screen >= 0 else screen_of_box(space, frame.x, frame.y)
                max_y = space.bounds[screen].max_y

            self._flight = frame
            self._move_window_step(frame.x, frame.y)

            if physics.flight_tilt and not at_rest and hasattr(self, "image_label"):
                setter = getattr(self.image_label, "set_transform", None)
                if setter is not None:
                    setter(tilt_deg=flight_tilt_deg(frame.vx, frame.vy))

            if frame.hit is not None:
                behavior = getattr(self, "behavior", None)
                applier = getattr(self, "_apply_behavior", None)
                if behavior is not None and applier is not None:
                    cue = behavior.impact(frame.hit.speed)
                    if cue is not None:
                        applier(cue)

            hit_floor = "floor" in frame.contacts
            if hit_floor and not self._flight_grounded:
                self._play_squash(landing_squash(state.vy))
            self._flight_grounded = (hit_floor or self._flight_grounded) and frame.y >= max_y - 1.0

            if at_rest:
                self._inertia_stop(save_position=True)
        except Exception:
            logger.exception("[桌宠] 飞行推进失败")
            self._inertia_stop(save_position=True)

    def _start_pose_timer(self) -> None:
        self._ensure_inertia_init()
        if not self._pose_timer.isActive():
            self._pose_last_ms = self._inertia_now_ms()
            self._pose_timer.start()

    def _play_squash(self, minimum: float = SQ_SQUASH) -> None:
        self._ensure_inertia_init()
        self._squash = (minimum, 0.0)
        if hasattr(self, "image_label"):
            setter = getattr(self.image_label, "set_transform", None)
            if setter is not None:
                setter(squash_y=1.0)
        self._start_pose_timer()

    def _pose_tick(self, dt: float | None = None) -> None:
        now = self._inertia_now_ms()
        step_dt = min(MAX_STEP_DT, (now - self._pose_last_ms) / 1000.0) if dt is None else min(MAX_STEP_DT, max(0.0, dt))
        self._pose_last_ms = now
        setter = getattr(getattr(self, "image_label", None), "set_transform", None)

        if self._squash is not None:
            minimum, elapsed = self._squash
            elapsed += step_dt * 1000.0
            progress = min(elapsed / SQ_DURATION_MS, 1.0)
            if setter is not None:
                setter(squash_y=squash_scale(progress, minimum))
            self._squash = (minimum, elapsed) if progress < 1.0 else None

        tilt_deg = getattr(getattr(self, "image_label", None), "tilt_deg", 0.0)
        if not self.flight_active and tilt_deg:
            next_tilt = ease_tilt_deg(tilt_deg, 0.0, step_dt)
            if setter is not None:
                setter(tilt_deg=next_tilt)
            tilt_deg = next_tilt

        if self._squash is None and (self.flight_active or not tilt_deg):
            self._pose_timer.stop()
