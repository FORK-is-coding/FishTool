"""桌宠自主行为、漫游、位置移动与睡眠状态机混入（基于 dsh_kernel 与 dsh-pet 动画包）。"""

from __future__ import annotations

from collections.abc import Mapping
from time import monotonic

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication

from .dsh_kernel import (
    DEFAULT_WEIGHTS,
    MAX_STEP_DT,
    PET_REF_WIDTH,
    BehaviorCue,
    PetBehaviorEngine,
    Point,
    Rect,
    SleepSet,
    bounding_rect,
    interpolate_move_x,
    parse_weights,
    plan_move,
    plan_position_move,
    screen_of_box,
    step_position_move,
    throw_space,
    throw_velocity,
)
from .geometry import screens_snapshot
from .pack import MoveActionSpec

#: 静态兜底模式下的自主行为轮询间隔（毫秒）。
AUTONOMOUS_INTERVAL_MS = 4500

#: 静态素材扮演一次性动作时的默认持续时间（毫秒）。
STATIC_CUE_DURATION_MS = 1800

#: 静态兜底漫游参数（有 dsh-pet 动画包时优先读取每个动作自身的 MoveActionSpec）。
ROAM_DURATION_SEC = 3.2
ROAM_LEAD_SEC = 0.25
ROAM_TAIL_SEC = 0.25
ROAM_MIN_DIST = 60.0
ROAM_MAX_DIST = 240.0
ROAM_MARGIN = 20.0
FRAME_MS = 16


class BehaviorMixin:
    """将 dsh_kernel 的行为状态机、自主漫游、位置指令与睡眠周期接入 PetWindow。"""

    def _build_behavior_engine(self, *, facing: str = "left") -> PetBehaviorEngine:
        options = getattr(self, "_pet_options", {})
        if not isinstance(options, Mapping):
            options = {}
        pack = getattr(self, "pet_pack", None)
        default_weights = pack.weights if pack is not None else DEFAULT_WEIGHTS
        weights = parse_weights(options.get("animation_weights")) or default_weights

        if pack is not None:
            return PetBehaviorEngine(
                idle=pack.idle,
                turn=pack.turn,
                move=pack.move_names(),
                categories=pack.categories,
                clicks=pack.clicks,
                drag=pack.drag,
                impacts=pack.impacts,
                notifications=pack.clicks or pack.idle,
                sleep_sets=pack.sleep_sets,
                sleep_start_texts=pack.sleep_start_texts,
                sleep_end_texts=pack.sleep_end_texts,
                sleep_refuse_texts=pack.sleep_refuse_texts,
                weights=weights,
                physics=self.physics,
                facing=facing,
                fixed_enabled=self.fixed_enabled,
                move_allowed=self._can_roam_in_direction,
            )
        return PetBehaviorEngine(
            idle=("待机",),
            turn=("转身",),
            move=("移动",),
            clicks=("点击",),
            drag=("拖拽",),
            impacts=("撞击",),
            notifications=("通知",),
            sleep_sets=(SleepSet(start="睡觉-开始", loop="睡觉-循环", end="睡觉-起来"),),
            weights=weights,
            physics=self.physics,
            facing=facing,
            fixed_enabled=self.fixed_enabled,
            move_allowed=self._can_roam_in_direction,
        )

    def _rebuild_behavior_for_pack(self) -> None:
        """切换角色包后重建行为状态机并立即切入新角色待机链。"""
        self._interrupt_behavior()
        prev = getattr(self, "behavior", None)
        facing = prev.facing if prev is not None else "left"
        self.behavior = self._build_behavior_engine(facing=facing)
        pack = getattr(self, "pet_pack", None)
        if pack is not None and getattr(self, "autonomous_enabled", True):
            initial = self.behavior._play_pool("idle")
            self._apply_behavior(initial)
        else:
            self._refresh_pet_visual()
            self._schedule_behavior()

    def _init_behavior(self) -> None:
        options = getattr(self, "_pet_options", {})
        if not isinstance(options, Mapping):
            options = {}
        pack = getattr(self, "pet_pack", None)
        self.fixed_enabled = options.get("fixed_enabled") is True
        self.autonomous_enabled = options.get("autonomous_enabled") is not False
        self.behavior = self._build_behavior_engine(facing="left")

        self._roam_plan = None
        self._roam_view = None
        self._roam_started_ms = 0.0
        self._roam_duration_sec = ROAM_DURATION_SEC
        self._roam_lead_sec = ROAM_LEAD_SEC
        self._roam_tail_sec = ROAM_TAIL_SEC
        self._roam_sequence = None

        self._pos_move_plan = None
        self._pos_move_state = None
        self._pos_move_last_ms = 0.0

        self._autonomous_timer = QTimer(self)
        self._autonomous_timer.setSingleShot(True)
        self._autonomous_timer.setInterval(AUTONOMOUS_INTERVAL_MS)
        self._autonomous_timer.timeout.connect(self._on_autonomous_timeout)

        self._cue_timer = QTimer(self)
        self._cue_timer.setSingleShot(True)
        self._cue_timer.timeout.connect(self._on_static_cue_timeout)
        self._cue_timer_sequence = None

        self._roam_timer = QTimer(self)
        self._roam_timer.setInterval(FRAME_MS)
        self._roam_timer.setTimerType(Qt.PreciseTimer)
        self._roam_timer.timeout.connect(self._roam_tick)

        self._pos_move_timer = QTimer(self)
        self._pos_move_timer.setInterval(FRAME_MS)
        self._pos_move_timer.setTimerType(Qt.PreciseTimer)
        self._pos_move_timer.timeout.connect(self._pos_move_tick)

        if hasattr(self, "image_label") and hasattr(self.image_label, "playback_finished"):
            self.image_label.playback_finished.connect(self._on_playback_finished)

        if pack is not None and self.autonomous_enabled:
            # dsh-pet 动画包模式：首段播放待机呼吸（once=True），播完后自动衔接 95 段权重随机链。
            initial = self.behavior._play_pool("idle")
            self._apply_behavior(initial)
        else:
            self._refresh_pet_visual()
            self._schedule_behavior()

    @staticmethod
    def _behavior_now_ms() -> float:
        return monotonic() * 1000.0

    def _desktop_areas(self) -> tuple[list[Rect], Rect]:
        """采集当前可用屏幕工作区列表及其外接矩形；支持锁定当前屏。"""
        screens = screens_snapshot()
        if not screens:
            fallback = Rect(0, 0, max(1, self.width()), max(1, self.height()))
            return [fallback], fallback
        areas = [Rect(*item[4:]) for item in screens]
        if getattr(self, "confine_to_screen", False):
            panels = [Rect(*item[:4]) for item in screens]
            side_allow = self._side_allow() if hasattr(self, "_side_allow") else 0.0
            space = throw_space(
                areas, self.width(), height=self.height(), side_allow=side_allow, panels=panels
            )
            idx = screen_of_box(space, self.x(), self.y())
            if 0 <= idx < len(areas):
                areas = [areas[idx]]
        return areas, bounding_rect(areas)

    def _move_spec_for(self, anim_name: str | None) -> MoveActionSpec:
        pack = getattr(self, "pet_pack", None)
        if pack is not None and anim_name:
            return pack.move_spec(anim_name)
        return MoveActionSpec(
            name=anim_name or "移动",
            min_dist=ROAM_MIN_DIST,
            max_dist=ROAM_MAX_DIST,
            margin=ROAM_MARGIN,
            lead_sec=ROAM_LEAD_SEC,
            tail_sec=ROAM_TAIL_SEC,
        )

    def _plan_roam_for_facing(self, facing: str, anim_name: str | None = None):
        areas, view = self._desktop_areas()
        if view.width <= 0 or view.height <= 0:
            return None, None, None
        local_areas = [Rect(r.x - view.x, r.y - view.y, r.width, r.height) for r in areas]
        cx = self.x() + self.width() / 2.0 - view.x
        cy = self.y() + self.height() / 2.0 - view.y
        spec = self._move_spec_for(anim_name)
        scale = max(0.25, self.width() / PET_REF_WIDTH)
        direction = 1 if facing == "right" else -1
        side_allow = self._side_allow() if hasattr(self, "_side_allow") else 0.0
        plan = plan_move(
            cx,
            cy,
            view.width,
            view.height,
            direction,
            spec.min_dist * scale,
            spec.max_dist * scale,
            spec.margin,
            self.width(),
            self.height(),
            side_allow=side_allow,
            areas=local_areas,
            rng=self.behavior._rng,
        )
        return plan, view, spec

    def _can_roam_in_direction(self, anim_name: str, facing: str) -> bool:
        plan, _view, _spec = self._plan_roam_for_facing(facing, anim_name)
        return plan is not None

    def _schedule_behavior(self) -> None:
        timer = getattr(self, "_autonomous_timer", None)
        if timer is None or getattr(self, "_closing", False):
            return
        if not getattr(self, "autonomous_enabled", True):
            timer.stop()
            return
        behavior = getattr(self, "behavior", None)
        if behavior is None or behavior.sleeping or behavior.frozen or behavior.dragging:
            timer.stop()
            return
        if getattr(self, "flight_active", False) or getattr(self, "_roam_plan", None) is not None:
            return
        if getattr(self, "_pos_move_plan", None) is not None:
            return
        # 有动图正在播放（once=True）时由 playback_finished 衔接下一段，不提前打断。
        if getattr(self, "pet_pack", None) is not None and getattr(self.image_label, "_movie", None) is not None:
            if getattr(self.image_label, "_movie_once", False):
                return
        timer.start(AUTONOMOUS_INTERVAL_MS)

    def _stop_roam(self, *, save_position: bool = False) -> None:
        timer = getattr(self, "_roam_timer", None)
        if timer is not None:
            timer.stop()
        was_roaming = getattr(self, "_roam_plan", None) is not None
        self._roam_plan = None
        self._roam_view = None
        self._roam_sequence = None
        if was_roaming and save_position and not getattr(self, "_closing", False):
            saver = getattr(self, "_save_position_within_desktop", None)
            if saver is not None:
                saver()

    def _stop_position_move(self, *, save_position: bool = False) -> None:
        timer = getattr(self, "_pos_move_timer", None)
        if timer is not None:
            timer.stop()
        was_moving = getattr(self, "_pos_move_plan", None) is not None
        self._pos_move_plan = None
        self._pos_move_state = None
        if was_moving and save_position and not getattr(self, "_closing", False):
            saver = getattr(self, "_save_position_within_desktop", None)
            if saver is not None:
                saver()

    def _interrupt_behavior(self) -> None:
        timer = getattr(self, "_autonomous_timer", None)
        if timer is not None:
            timer.stop()
        cue_timer = getattr(self, "_cue_timer", None)
        if cue_timer is not None:
            cue_timer.stop()
        self._cue_timer_sequence = None
        self._stop_roam(save_position=False)
        self._stop_position_move(save_position=False)

    def _stop_behavior(self) -> None:
        self._interrupt_behavior()

    def _on_autonomous_timeout(self) -> None:
        if getattr(self, "_closing", False) or getattr(self, "flight_active", False):
            return
        if getattr(self, "_left_button_pressed", False) or getattr(self, "_alert_visible", False):
            self._schedule_behavior()
            return
        behavior = getattr(self, "behavior", None)
        if behavior is None or behavior.sleeping or behavior.frozen or behavior.dragging:
            return
        cue = behavior.pick_next()
        self._apply_behavior(cue)

    def _on_static_cue_timeout(self) -> None:
        sequence = self._cue_timer_sequence
        self._cue_timer_sequence = None
        behavior = getattr(self, "behavior", None)
        if behavior is None or getattr(self, "_closing", False):
            return
        next_cue = behavior.animation_ended(sequence)
        self._apply_behavior(next_cue)

    def _on_playback_finished(self) -> None:
        behavior = getattr(self, "behavior", None)
        if behavior is None or getattr(self, "_closing", False):
            return
        cue_timer = getattr(self, "_cue_timer", None)
        if cue_timer is not None:
            cue_timer.stop()
        self._cue_timer_sequence = None
        if getattr(self, "_roam_plan", None) is not None:
            self._stop_roam(save_position=True)
        current = behavior.current
        sequence = current.sequence if current is not None else None
        next_cue = behavior.animation_ended(sequence)
        if next_cue is None and not behavior.sleeping and not behavior.dragging and not getattr(self, "flight_active", False):
            # 未开启自主随机链时回到循环待机呼吸，避免停在末帧。
            if getattr(self, "pet_pack", None) is not None and self.pet_pack.idle:
                self.play_animation(self.pet_pack.idle[0], once=False)
                return
        self._apply_behavior(next_cue)

    def _state_for_behavior(self) -> int:
        if getattr(self, "_is_dragging", False):
            return self.STATE_DRAGGING
        if getattr(self, "flight_active", False):
            return self.STATE_FLYING
        if getattr(self, "_alert_visible", False):
            return self.STATE_NOTIFY
        behavior = getattr(self, "behavior", None)
        if behavior is None:
            return self.STATE_IDLE
        if behavior.sleeping:
            return self.STATE_SLEEPING
        cue = behavior.current
        if cue is not None:
            if cue.kind == "move":
                return self.STATE_MOVING
            if cue.kind == "turn":
                return self.STATE_TURNING
            if cue.kind == "click":
                return self.STATE_CLICKED
            if cue.kind == "impact":
                return self.STATE_IMPACT
            if cue.kind == "notify":
                return self.STATE_NOTIFY
            if cue.kind == "drag":
                return self.STATE_DRAGGING
        return self.STATE_IDLE

    def _refresh_pet_visual(self, *, once: bool = False) -> bool:
        behavior = getattr(self, "behavior", None)
        if behavior is not None and hasattr(self, "image_label"):
            setter = getattr(self.image_label, "set_transform", None)
            if setter is not None:
                setter(facing=behavior.facing)

        state = self._state_for_behavior()
        self.current_state = state

        # dsh-pet 动画包模式：按当前行为提示精确播放对应名称的动图（支持 95 段动作无缝切换）。
        pack = getattr(self, "pet_pack", None)
        player = getattr(self, "play_animation", None)
        if pack is not None and player is not None:
            if state == self.STATE_DRAGGING and pack.drag:
                return bool(player(pack.drag[0], once=False))
            if state == self.STATE_FLYING and pack.drag:
                return bool(player(pack.drag[0], once=False))
            cue = behavior.current if behavior is not None else None
            if cue is not None and cue.animation:
                play_once = bool(once or cue.once) if getattr(self, "autonomous_enabled", True) or behavior.sleeping else False
                if cue.kind == "sleep" and behavior is not None and behavior.sleep.phase == "loop":
                    play_once = False
                if player(cue.animation, once=play_once):
                    return True
            if pack.idle:
                return bool(player(pack.idle[0], once=getattr(self, "autonomous_enabled", True)))

        result = self.set_state(state, once=once) if hasattr(self, "set_state") else False
        return bool(result)

    def _apply_behavior(self, cue: BehaviorCue | None) -> None:
        if cue is None or getattr(self, "_closing", False):
            self._refresh_pet_visual()
            self._schedule_behavior()
            return

        if cue.text:
            bubble = getattr(self, "show_speech_bubble", None)
            if bubble is not None:
                bubble(cue.text)

        if cue.kind == "move":
            plan, view, spec = self._plan_roam_for_facing(self.behavior.facing, cue.animation)
            if plan is None or view is None or spec is None:
                self._refresh_pet_visual()
                self._schedule_behavior()
                return
            self._stop_position_move(save_position=False)
            self._roam_plan = plan
            self._roam_view = view
            self._roam_started_ms = self._behavior_now_ms()
            self._roam_sequence = cue.sequence
            started_movie = self._refresh_pet_visual(once=True)
            if started_movie and hasattr(self.image_label, "current_movie_duration_sec"):
                self._roam_duration_sec = self.image_label.current_movie_duration_sec()
                self._roam_lead_sec = spec.lead_sec
                self._roam_tail_sec = spec.tail_sec
            else:
                self._roam_duration_sec = ROAM_DURATION_SEC
                self._roam_lead_sec = ROAM_LEAD_SEC
                self._roam_tail_sec = ROAM_TAIL_SEC
            self._roam_timer.start()
            return

        started_movie = self._refresh_pet_visual(once=cue.once)
        cue_timer = getattr(self, "_cue_timer", None)
        if cue_timer is not None:
            cue_timer.stop()
        self._cue_timer_sequence = None

        if cue.once and cue.animation is not None and not started_movie:
            if cue.kind in ("turn", "click", "impact", "sleep"):
                delay_ms = 600 if cue.kind == "sleep" else STATIC_CUE_DURATION_MS
                self._cue_timer_sequence = cue.sequence
                if cue_timer is not None:
                    cue_timer.start(delay_ms)
                return

        self._schedule_behavior()

    def _roam_tick(self, elapsed_sec: float | None = None) -> None:
        plan = getattr(self, "_roam_plan", None)
        view = getattr(self, "_roam_view", None)
        if plan is None or view is None:
            self._stop_roam(save_position=False)
            return
        if getattr(self, "_left_button_pressed", False) or getattr(self, "flight_active", False):
            self._stop_roam(save_position=False)
            return
        elapsed = (
            (self._behavior_now_ms() - self._roam_started_ms) / 1000.0
            if elapsed_sec is None
            else max(0.0, float(elapsed_sec))
        )
        lead = getattr(self, "_roam_lead_sec", ROAM_LEAD_SEC)
        tail = getattr(self, "_roam_tail_sec", ROAM_TAIL_SEC)
        ratio_x = interpolate_move_x(plan, elapsed, self._roam_duration_sec, lead, tail)
        x = view.x + ratio_x * view.width - self.width() / 2.0
        y = view.y + plan.start_y_ratio * view.height - self.height() / 2.0
        self._move_pet(x, y)
        if elapsed >= self._roam_duration_sec - tail:
            sequence = self._roam_sequence
            self._stop_roam(save_position=True)
            # 若动图仍在播收尾段，交给 playback_finished 收尾；无动图则立即推进状态机。
            if getattr(self.image_label, "_movie", None) is None:
                next_cue = self.behavior.animation_ended(sequence)
                self._apply_behavior(next_cue)

    def _pos_move_tick(self, dt_ms: float | None = None) -> None:
        plan = getattr(self, "_pos_move_plan", None)
        state = getattr(self, "_pos_move_state", None)
        if plan is None or state is None:
            self._stop_position_move(save_position=False)
            return
        if getattr(self, "_left_button_pressed", False) or getattr(self, "flight_active", False):
            self._stop_position_move(save_position=False)
            return
        now = self._behavior_now_ms()
        step_ms = (now - self._pos_move_last_ms) if dt_ms is None else max(0.0, float(dt_ms))
        step_ms = min(step_ms, MAX_STEP_DT * 1000.0)
        self._pos_move_last_ms = now
        next_state = step_position_move(plan, state, step_ms, self.physics.throw_power)
        self._pos_move_state = next_state
        self._move_pet(next_state.x, next_state.y)
        if next_state.done:
            self._stop_position_move(save_position=True)
            self._schedule_behavior()

    # ------------------------------------------------------------------
    # 对外交互指令（右键菜单 / 快捷键 / 外部控制）
    # ------------------------------------------------------------------
    def play_manual_animation(self, name: str, *, kind: str = "action", no_mirror: bool = False) -> bool:
        """手动点播一段 dsh-pet 动画（播完后自动接回随机链）。"""
        behavior = getattr(self, "behavior", None)
        if behavior is None or getattr(self, "_closing", False):
            return False
        if behavior.sleeping:
            cue = behavior.refuse_while_sleeping()
            self._apply_behavior(cue)
            return False
        self._interrupt_behavior()
        if getattr(self, "flight_active", False):
            self._inertia_stop(save_position=False)
        if no_mirror:
            behavior.facing = "left"
        cue = behavior._emit(BehaviorCue(kind, name, once=True))
        if cue is None:
            return False
        # 点播同款动画也强制从头播放
        self._active_anim_key = None
        self._apply_behavior(cue)
        return True

    def enter_sleep(self) -> bool:
        """进入睡眠状态，停掉当前飞行/漫游并播入睡台词。"""
        behavior = getattr(self, "behavior", None)
        if behavior is None or behavior.sleeping:
            return False
        self._interrupt_behavior()
        if getattr(self, "flight_active", False):
            self._inertia_stop(save_position=True)
        cue = behavior.enter_sleep()
        if cue is None:
            return False
        self._apply_behavior(cue)
        return True

    def wake_up(self) -> bool:
        """从睡眠中醒来。"""
        behavior = getattr(self, "behavior", None)
        if behavior is None or not behavior.sleeping:
            return False
        cue = behavior.wake()
        self._apply_behavior(cue)
        return cue is not None

    def toggle_sleep(self) -> bool:
        """切换睡觉 / 起来。"""
        behavior = getattr(self, "behavior", None)
        if behavior is None:
            return False
        return self.wake_up() if behavior.sleeping else self.enter_sleep()

    def set_fixed_enabled(self, enabled: bool) -> None:
        """开关「固定不动」（禁用自主转向与漫游）。"""
        self.fixed_enabled = bool(enabled)
        behavior = getattr(self, "behavior", None)
        if behavior is not None:
            behavior.fixed_enabled = self.fixed_enabled
        if self.fixed_enabled:
            self._stop_roam(save_position=True)
        self._schedule_behavior()

    def set_confine_to_screen(self, enabled: bool) -> None:
        """开关「锁定当前屏幕」（抛掷与漫游只在当前屏内活动）。"""
        self.confine_to_screen = bool(enabled)

    def move_to_center(
        self, rx: float, ry: float, *, mode: str = "spring", duration_ms: float = 400.0
    ) -> bool:
        """按工作区外接矩形归一化坐标移动桌宠中心（instant / line / spring）。"""
        if getattr(self, "_left_button_pressed", False) or getattr(self, "_closing", False):
            return False
        self._interrupt_behavior()
        if getattr(self, "flight_active", False):
            self._inertia_stop(save_position=False)
        areas, view = self._desktop_areas()
        if view.width <= 0 or view.height <= 0:
            return False
        local_areas = [Rect(r.x - view.x, r.y - view.y, r.width, r.height) for r in areas]
        origin = Point(self.x() - view.x, self.y() - view.y)
        plan = plan_position_move(
            origin,
            rx,
            ry,
            view.width,
            view.height,
            self.width(),
            self.height(),
            areas=local_areas,
            mode=mode,
            duration_ms=duration_ms,
            dragging=False,
        )
        if plan is None:
            return False
        world_plan = type(plan)(
            origin=Point(plan.origin.x + view.x, plan.origin.y + view.y),
            target=Point(plan.target.x + view.x, plan.target.y + view.y),
            target_ratio=plan.target_ratio,
            mode=plan.mode,
            duration_ms=plan.duration_ms,
        )
        state = world_plan.initial_state()
        if state.done:
            self._move_pet(state.x, state.y)
            saver = getattr(self, "_save_position_within_desktop", None)
            if saver is not None:
                saver()
            self._schedule_behavior()
            return True
        self._pos_move_plan = world_plan
        self._pos_move_state = state
        self._pos_move_last_ms = self._behavior_now_ms()
        self._pos_move_timer.start()
        return True

    def return_home(self, *, mode: str = "spring") -> bool:
        """用弹簧或瞬移回到默认角落位置。"""
        if getattr(self, "_left_button_pressed", False) or getattr(self, "_closing", False):
            return False
        home = self._home_position(QApplication.primaryScreen())
        areas, view = self._desktop_areas()
        if view.width <= 0 or view.height <= 0:
            self._move_pet(home.x(), home.y())
            return True
        rx = (home.x() + self.width() / 2.0 - view.x) / view.width
        ry = (home.y() + self.height() / 2.0 - view.y) / view.height
        return self.move_to_center(rx, ry, mode=mode)

    def throw_with(self, angle_deg: float, power: float) -> bool:
        """按 dsh-pet 约定（0°正右、逆时针为正）发起一次抛掷。"""
        if getattr(self, "_left_button_pressed", False) or getattr(self, "_closing", False):
            return False
        vel = throw_velocity(angle_deg, power)
        return bool(self._inertia_start(vel.vx, vel.vy))

    def keyPressEvent(self, event) -> None:
        """焦点落在桌宠上时的快捷操作：S 切换睡觉，H 回到原位。"""
        key = event.key()
        if key == Qt.Key_S:
            self.toggle_sleep()
            event.accept()
            return
        if key == Qt.Key_H:
            self.return_home()
            event.accept()
            return
        super().keyPressEvent(event)
