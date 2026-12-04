"""基于 dsh_kernel 的桌宠拖拽、弹簧跟手、双击弹弓、点击 Q 弹与右键菜单混入。"""

from __future__ import annotations

from math import hypot

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QTimer, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from .assets import logger
from .dsh_kernel import (
    DEFAULT_PHYSICS,
    DRAG_THRESHOLD,
    MAX_STEP_DT,
    SQ_SQUASH,
    DragSample,
    estimate_release_velocity,
    pull_angle,
    slingshot_power,
    slingshot_press,
    slingshot_velocity,
    spring_step,
    trim_trail,
)
from .geometry import clamp_to_desktop, drag_target, drag_target_across_screens

FRAME_MS = 16


class DragMixin:
    """拖拽与点击混入：过阻尼弹簧跟手、甩抛测速、双击弹弓、悬停缩放与右键菜单。"""

    #: 长按超过该毫秒数即进入拖拽态（提供视觉确认）。
    DRAG_LONG_PRESS_MS = 100

    #: 拖拽判定距离下限（对齐 dsh-pet DRAG_THRESHOLD=5）。
    DRAG_START_DISTANCE = DRAG_THRESHOLD

    def _init_drag(self) -> None:
        self.drag_position = QPoint()
        self._drag_start_position = QPoint()
        self._drag_offset_physical: tuple[float, float] | None = None
        self._is_dragging = False
        self._left_button_pressed = False
        self._suppress_click_menu = False
        self._hover_animation = None
        self._drag_trail: list[DragSample] = []
        self._drag_target: tuple[float, float] | None = None
        self._drag_pos: tuple[float, float] | None = None
        self._drag_vel = [0.0, 0.0]
        self._drag_follow_last_ms = 0.0
        self._last_press_ms: float | None = None
        self._slingshot_armed = False
        self._slingshot_anchor = (0.0, 0.0)
        self._drag_follow_timer = QTimer(self)
        self._drag_follow_timer.setInterval(FRAME_MS)
        self._drag_follow_timer.setTimerType(Qt.PreciseTimer)
        self._drag_follow_timer.timeout.connect(self._drag_follow_tick)

    def _ensure_drag_init(self) -> None:
        if not hasattr(self, "_drag_follow_timer"):
            self._init_drag()

    def _drag_now_ms(self) -> float:
        clock = getattr(self, "_inertia_now_ms", None)
        if clock is not None:
            return float(clock())
        from time import monotonic

        return monotonic() * 1000.0

    def _drag_threshold(self) -> int:
        return max(self.DRAG_START_DISTANCE, QApplication.startDragDistance())

    def _drag_distance(self, global_pos: QPoint) -> int:
        return (global_pos - self._drag_start_position).manhattanLength()

    def _ensure_drag_press_timer(self) -> QTimer:
        timer = getattr(self, "_drag_press_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._begin_drag_after_long_press)
            self._drag_press_timer = timer
        return timer

    def _enter_dragging_state(self) -> None:
        if getattr(self, "_is_dragging", False):
            return
        self._is_dragging = True
        behavior = getattr(self, "behavior", None)
        if behavior is not None:
            cue = behavior.begin_drag()
            if cue is not None:
                applier = getattr(self, "_apply_behavior", None)
                if applier is not None:
                    applier(cue)
                    return
        refresher = getattr(self, "_refresh_pet_visual", None)
        if refresher is not None:
            refresher()
        elif hasattr(self, "set_state"):
            self.set_state(self.STATE_DRAGGING)

    def _begin_drag_after_long_press(self) -> None:
        if not getattr(self, "_left_button_pressed", False):
            return
        if getattr(self, "_is_dragging", False):
            return
        self._enter_dragging_state()

    def _stop_drag_follow(self) -> None:
        timer = getattr(self, "_drag_follow_timer", None)
        if timer is not None:
            timer.stop()
        self._drag_target = None
        self._drag_pos = None
        self._drag_vel = [0.0, 0.0]

    def _drag_follow_tick(self, dt: float | None = None) -> None:
        target = getattr(self, "_drag_target", None)
        if target is None or not getattr(self, "_left_button_pressed", False):
            self._stop_drag_follow()
            return
        physics = getattr(self, "physics", DEFAULT_PHYSICS)
        now = self._drag_now_ms()
        step_dt = min((now - self._drag_follow_last_ms) / 1000.0, 1.0 / 30.0) if dt is None else min(MAX_STEP_DT, max(0.0, dt))
        self._drag_follow_last_ms = now
        if self._drag_pos is None:
            pos = self.pos()
            self._drag_pos = (float(pos.x()), float(pos.y()))
        x, y = self._drag_pos
        if physics.drag_spring:
            vx = spring_step(self._drag_vel[0], x, target[0], step_dt, physics.throw_power)
            vy = spring_step(self._drag_vel[1], y, target[1], step_dt, physics.throw_power)
            self._drag_vel[0] = vx
            self._drag_vel[1] = vy
            x += vx * step_dt
            y += vy * step_dt
        else:
            x, y = target
            self._drag_vel = [0.0, 0.0]
        self._drag_pos = (x, y)
        self._apply_drag_position(QPoint(round(x), round(y)))

    def _apply_drag_position(self, point: QPoint) -> None:
        self.move(point)
        self._keep_pet_size_after_move()
        bubble_syncer = getattr(self, "_sync_bubble_position", None)
        if bubble_syncer is not None:
            bubble_syncer()

    def enterEvent(self, event):
        """鼠标进入桌宠区域时播放轻微放大动画。"""
        self._hover_animation = QPropertyAnimation(self.image_label, b"scale_factor", self)
        self._hover_animation.setDuration(160)
        self._hover_animation.setStartValue(self.image_label.scale_factor)
        self._hover_animation.setEndValue(1.06)
        self._hover_animation.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_animation.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        """鼠标离开桌宠区域时平滑恢复原始大小。"""
        self._hover_animation = QPropertyAnimation(self.image_label, b"scale_factor", self)
        self._hover_animation.setDuration(180)
        self._hover_animation.setStartValue(self.image_label.scale_factor)
        self._hover_animation.setEndValue(1.0)
        self._hover_animation.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_animation.start()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        """左键按下记录起点、检测双击弹弓并接住飞行；右键接住飞行或准备弹出内核菜单。"""
        self._ensure_drag_init()
        try:
            cursor = event.globalPosition().toPoint()
            if event.button() == Qt.LeftButton:
                now = self._drag_now_ms()
                catcher = getattr(self, "_inertia_catch", None)
                caught = bool(catcher(cursor)) if catcher is not None else False
                self._suppress_click_menu = caught
                interrupter = getattr(self, "_interrupt_behavior", None)
                if interrupter is not None:
                    interrupter()
                self._stop_drag_follow()

                frame = self.frameGeometry()
                frame_top_left = frame.topLeft()
                self.drag_position = cursor - frame_top_left
                dpr = self._screen_dpr_at(cursor)
                self._drag_offset_physical = (self.drag_position.x() * dpr, self.drag_position.y() * dpr)
                self._drag_start_position = cursor
                self._is_dragging = False
                self._left_button_pressed = True
                # 上一次单击排期的功能模块菜单还没弹出：这一下是双击弹弓 / 拖拽 / 再点一次，取消它。
                cancel_menu = getattr(self, "cancel_module_menu", None)
                if cancel_menu is not None:
                    cancel_menu()

                # dsh-pet 双击弹弓判定（两次左键按下间隔 < 200ms）
                armed, next_last = slingshot_press(now, self._last_press_ms)
                self._slingshot_armed = armed and not caught
                self._last_press_ms = next_last
                self._slingshot_anchor = (
                    frame_top_left.x() + frame.width() / 2.0,
                    frame_top_left.y() + frame.height() / 2.0,
                )

                self._drag_trail = [DragSample(now, float(cursor.x()), float(cursor.y()))]
                self._drag_pos = (float(frame_top_left.x()), float(frame_top_left.y()))
                self._drag_follow_last_ms = now
                self._ensure_drag_press_timer().start(self.DRAG_LONG_PRESS_MS)
                event.accept()
            elif event.button() == Qt.RightButton:
                cancel_menu = getattr(self, "cancel_module_menu", None)
                if cancel_menu is not None:
                    cancel_menu()
                catcher = getattr(self, "_inertia_catch", None)
                caught = bool(catcher(cursor)) if catcher is not None else False
                self._right_caught_flight = caught
                event.accept()
            else:
                catcher = getattr(self, "_inertia_catch", None)
                if catcher is not None:
                    catcher(cursor)
                super().mousePressEvent(event)
        except Exception as exc:
            self._left_button_pressed = False
            self._slingshot_armed = False
            timer = getattr(self, "_drag_press_timer", None)
            if timer is not None:
                timer.stop()
            logger.error(f"[桌宠] 鼠标按下处理失败: {exc}", exc_info=True)
            event.ignore()

    def mouseMoveEvent(self, event):
        """鼠标拖动：按 dsh-pet 弹簧或刚性模式跟随目标，并记录指针轨迹供甩抛估算。"""
        self._ensure_drag_init()
        if event.buttons() & Qt.LeftButton:
            cursor = event.globalPosition().toPoint()
            if not getattr(self, "_is_dragging", False):
                if self._drag_distance(cursor) < self._drag_threshold():
                    event.accept()
                    return
                timer = getattr(self, "_drag_press_timer", None)
                if timer is not None:
                    timer.stop()
                self._enter_dragging_state()

            offset_phys = getattr(self, "_drag_offset_physical", None)
            if offset_phys is None:
                target = cursor - self.drag_position
            else:
                target, exact = self._drag_target_at(cursor, offset_phys)
                if not exact:
                    target = self._fit_target_to_cursor_screen(target, cursor)

            now = self._drag_now_ms()
            self._drag_trail.append(DragSample(now, float(cursor.x()), float(cursor.y())))
            self._drag_trail = trim_trail(self._drag_trail, now)

            physics = getattr(self, "physics", DEFAULT_PHYSICS)
            self._drag_target = (float(target.x()), float(target.y()))
            if physics.drag_spring:
                dt = max(0.008, min((now - self._drag_follow_last_ms) / 1000.0, 1.0 / 30.0))
                self._drag_follow_last_ms = now
                self._drag_follow_tick(dt)
                if not self._drag_follow_timer.isActive():
                    self._drag_follow_timer.start()
            else:
                self._drag_pos = self._drag_target
                self._apply_drag_position(target)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        """左键释放处理弹弓/甩抛/唤醒/点击菜单；右键释放弹出 dsh-pet 内核上下文菜单。"""
        self._ensure_drag_init()
        if event.button() == Qt.RightButton:
            caught = bool(getattr(self, "_right_caught_flight", False))
            self._right_caught_flight = False
            if not caught:
                menu_fn = getattr(self, "show_context_menu", None)
                if menu_fn is not None:
                    menu_fn(event.globalPosition().toPoint())
            event.accept()
            return

        if event.button() != Qt.LeftButton:
            super().mouseReleaseEvent(event)
            return

        try:
            timer = getattr(self, "_drag_press_timer", None)
            if timer is not None:
                timer.stop()
            self._left_button_pressed = False
            cursor = event.globalPosition().toPoint()
            moved_enough = self._drag_distance(cursor) >= self._drag_threshold()
            was_dragging = getattr(self, "_is_dragging", False) or moved_enough
            sling_armed = bool(getattr(self, "_slingshot_armed", False))
            self._slingshot_armed = False
            self._is_dragging = False

            trail = list(self._drag_trail)
            self._drag_trail = []
            self._stop_drag_follow()

            behavior = getattr(self, "behavior", None)
            if was_dragging and behavior is not None:
                behavior.end_drag()

            if not was_dragging:
                self._handle_click_release(cursor)
                event.accept()
                return

            self._save_position_within_desktop()
            bubble_syncer = getattr(self, "_sync_bubble_position", None)
            if bubble_syncer is not None:
                bubble_syncer()

            launched = False
            physics = getattr(self, "physics", DEFAULT_PHYSICS)
            starter = getattr(self, "_inertia_start", None)
            if starter is not None:
                if sling_armed:
                    frame = self.frameGeometry()
                    pos = self.pos()
                    pull_x = pos.x() + frame.width() / 2.0 - self._slingshot_anchor[0]
                    pull_y = pos.y() + frame.height() / 2.0 - self._slingshot_anchor[1]
                    dist = hypot(pull_x, pull_y)
                    power = slingshot_power(dist, frame.width())
                    if power > 0:
                        vel = slingshot_velocity(pull_angle(pull_x, pull_y), power, physics.throw_power)
                        launched = bool(starter(vel.vx, vel.vy))
                else:
                    vel = estimate_release_velocity(trail, self._drag_now_ms(), physics)
                    if vel is not None:
                        launched = bool(starter(vel.vx, vel.vy))

            if not launched:
                refresher = getattr(self, "_refresh_pet_visual", None)
                if refresher is not None:
                    refresher()
                elif hasattr(self, "set_state"):
                    self.set_state(self.STATE_IDLE)
                scheduler = getattr(self, "_schedule_behavior", None)
                if scheduler is not None:
                    scheduler()
            event.accept()
        except Exception as exc:
            self._is_dragging = False
            self._left_button_pressed = False
            self._suppress_click_menu = False
            self._slingshot_armed = False
            self._stop_drag_follow()
            if hasattr(self, "set_state"):
                self.set_state(self.STATE_IDLE)
            logger.exception("[桌宠] 鼠标释放处理失败: %s", exc)
            event.accept()

    def _handle_click_release(self, cursor: QPoint | None = None) -> None:
        """单击松手：Q 弹 + 点击回应；醒着时随后弹出功能模块菜单。

        接住飞行的那一下、睡着时把它叫醒的那一下都不弹菜单。
        """
        suppressed = bool(getattr(self, "_suppress_click_menu", False))
        self._suppress_click_menu = False

        if suppressed:
            refresher = getattr(self, "_refresh_pet_visual", None)
            if refresher is not None:
                refresher()
            elif hasattr(self, "set_state"):
                self.set_state(self.STATE_IDLE)
            return

        squash = getattr(self, "_play_squash", None)
        if squash is not None:
            squash(SQ_SQUASH)

        behavior = getattr(self, "behavior", None)
        if behavior is not None and behavior.sleeping:
            cue = behavior.click()
            applier = getattr(self, "_apply_behavior", None)
            if applier is not None:
                applier(cue)
            return

        if behavior is not None:
            cue = behavior.click()
            applier = getattr(self, "_apply_behavior", None)
            if applier is not None and cue is not None:
                applier(cue)
        elif hasattr(self, "set_state"):
            self.set_state(self.STATE_IDLE)

        self._save_position_within_desktop()
        scheduler = getattr(self, "schedule_module_menu", None)
        if scheduler is not None:
            scheduler(cursor)

    def _drag_target_at(self, cursor: QPoint, offset_phys: tuple[float, float]):
        screens = QGuiApplication.screens()
        primary = QGuiApplication.primaryScreen()
        snapshot = [
            (s.geometry().x(), s.geometry().y(), s.geometry().width(), s.geometry().height(), float(s.devicePixelRatio()) or 1.0)
            for s in screens
        ]
        primary_dpr = float(primary.devicePixelRatio()) if primary is not None else 1.0
        exact = drag_target_across_screens(
            cursor.x(), cursor.y(), offset_phys[0], offset_phys[1], snapshot, primary_dpr or 1.0
        )
        if exact is not None:
            return QPoint(*exact), True
        dpr = self._screen_dpr_at(cursor)
        approx = drag_target(cursor.x(), cursor.y(), offset_phys[0], offset_phys[1], dpr)
        return QPoint(*approx), False

    def _fit_target_to_cursor_screen(self, target: QPoint, cursor: QPoint) -> QPoint:
        if len({float(s.devicePixelRatio()) for s in QGuiApplication.screens()}) <= 1:
            return target
        width, height = self.width(), self.height()
        center = QPoint(target.x() + width // 2, target.y() + height // 2)
        if QGuiApplication.screenAt(center) is not None:
            return target
        screen = QGuiApplication.screenAt(cursor) or QGuiApplication.primaryScreen()
        if screen is None:
            return target
        area = screen.availableGeometry()
        if width > area.width():
            next_x = area.x()
        else:
            next_x = min(max(target.x(), area.x()), area.x() + area.width() - width)
        if height > area.height():
            next_y = area.y()
        else:
            next_y = min(max(target.y(), area.y()), area.y() + area.height() - height)
        return QPoint(next_x, next_y)

    def _screen_dpr_at(self, point: QPoint) -> float:
        screen = QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()
        if screen is None:
            return 1.0
        return float(screen.devicePixelRatio()) or 1.0

    def _keep_pet_size_after_move(self) -> None:
        keeper = getattr(self, "_keep_pet_size", None)
        if keeper is not None:
            keeper()

    def _save_position_within_desktop(self) -> None:
        keeper = getattr(self, "_keep_pet_size", None)
        if keeper is not None:
            keeper()
        frame = self.frameGeometry()
        rect = (self.pos().x(), self.pos().y(), frame.width(), frame.height())
        fitted = rect
        try:
            fitted = clamp_to_desktop(rect)
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[桌宠] 可见性校正失败，保留原位置: {exc}", exc_info=True)
        if (fitted[0], fitted[1]) != (rect[0], rect[1]):
            logger.info(f"[桌宠] 位置不在可见区，已拉回: {rect} -> {fitted}")
            self.move(QPoint(fitted[0], fitted[1]))
        if hasattr(self, "settings"):
            self.settings.setValue("position", QPoint(fitted[0], fitted[1]))

    def mouseDoubleClickEvent(self, event):
        """双击不拦截：由 mousePressEvent 的 200ms 弹弓窗口接管，避免吞掉第二下按住拖动。"""
        if event.button() == Qt.LeftButton:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)
