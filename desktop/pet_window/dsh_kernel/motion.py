"""自主移动、位置指令、角落定位与窗口落位。"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from math import floor, isfinite, isnan
from typing import Literal

from .constants import DEFAULT_THROW_POWER, _box_height
from .displays import Point, Rect, clamp_point_to_region, index_at_point, rect_bottom, rect_right
from .physics import spring_step

Corner = Literal["top-left", "top-right", "bottom-left", "bottom-right"]
MoveMode = Literal["instant", "spring", "line"]


@dataclass(frozen=True)
class MovePlan:
    """自主移动的起点、终点和横向距离，均为视口比例。"""

    start_ratio: float
    start_y_ratio: float
    target_ratio: float
    total_ratio: float


def plan_move(
    cx: float,
    cy: float,
    view_width: float,
    view_height: float,
    direction: Literal[-1, 1],
    min_dist: float,
    max_dist: float,
    margin: float,
    width: float,
    height: float | None = None,
    *,
    side_allow: float = 0,
    areas: Sequence[Rect] = (),
    rng: random.Random | None = None,
) -> MovePlan | None:
    """规划一段横向漫游，按宠物中心线上的身体左右缘判定目标是否可达。

    cy 已是盒中心，垂直尺寸不参与 dsh-pet 的横向落点判定。
    """
    roll = rng.random() if rng is not None else random.random()
    distance = floor(min_dist + roll * (max_dist - min_dist))
    target = cx + direction * distance
    half_width = width / 2
    if areas:
        body_half = half_width - side_allow
        if index_at_point(areas, target - body_half - margin, cy) < 0:
            return None
        if index_at_point(areas, target + body_half + margin, cy) < 0:
            return None
    elif target < margin + half_width - side_allow or target > view_width - margin - half_width + side_allow:
        return None
    return MovePlan(cx / view_width, cy / view_height, target / view_width, abs(target - cx) / view_width)


def interpolate_move_x(
    plan: MovePlan,
    current_time: float,
    duration: float,
    lead_sec: float = 0,
    tail_sec: float = 0,
) -> float:
    """按视频时间返回横向比例坐标，保留动作首尾的停顿。"""
    if not isfinite(duration) or duration <= 0:
        duration = 10.09
    if isnan(current_time):
        current_time = 0
    if current_time <= lead_sec:
        return plan.start_ratio
    if current_time >= duration - tail_sec:
        return plan.target_ratio
    travel_window = max(0.1, duration - lead_sec - tail_sec)
    progress = (current_time - lead_sec) / travel_window
    return plan.start_ratio + (plan.target_ratio - plan.start_ratio) * progress


@dataclass(frozen=True)
class PositionMoveState:
    """位置指令的步进状态，坐标是宠物盒左上角。"""

    x: float
    y: float
    vx: float = 0
    vy: float = 0
    elapsed_ms: float = 0
    done: bool = False


@dataclass(frozen=True)
class PositionMovePlan:
    """位置指令原点、目标像素与应在完成时提交的中心比例。"""

    origin: Point
    target: Point
    target_ratio: Point
    mode: MoveMode
    duration_ms: float

    def initial_state(self) -> PositionMoveState:
        """创建初态，瞬移指令同步到达目标。"""
        if self.mode == "instant":
            return PositionMoveState(*self.target, done=True)
        return PositionMoveState(*self.origin)


def plan_position_move(
    origin: Point,
    rx: float,
    ry: float,
    view_width: float,
    view_height: float,
    width: float,
    height: float | None = None,
    *,
    areas: Sequence[Rect] = (),
    mode: MoveMode = "spring",
    duration_ms: float = 0,
    dragging: bool = False,
) -> PositionMovePlan | None:
    """把归一化中心位置夹进工作区并集，再换算为宠物左上角。"""
    if dragging:
        return None
    center = clamp_point_to_region(areas, rx * view_width, ry * view_height)
    target = Point(center.x - width / 2, center.y - _box_height(width, height) / 2)
    ratio = Point(center.x / view_width, center.y / view_height)
    if mode == "line" and duration_ms <= 0:
        mode = "instant"
    return PositionMovePlan(origin, target, ratio, mode, duration_ms)


def step_position_move(
    plan: PositionMovePlan,
    state: PositionMoveState,
    dt_ms: float,
    power: float = DEFAULT_THROW_POWER,
) -> PositionMoveState:
    """推进直线或弹簧位置指令，达到终点时返回精确落位。"""
    if state.done:
        return state
    if plan.mode == "instant":
        return plan.initial_state()
    elapsed = state.elapsed_ms + dt_ms
    px, py = plan.target
    if plan.mode == "line":
        p = min(elapsed / plan.duration_ms, 1)
        if p >= 1:
            return PositionMoveState(px, py, elapsed_ms=elapsed, done=True)
        x, y = plan.origin
        return PositionMoveState(x + (px - x) * p, y + (py - y) * p, elapsed_ms=elapsed)

    dt = min(dt_ms / 1000, 1 / 30)
    vx = spring_step(state.vx, state.x, px, dt, power)
    vy = spring_step(state.vy, state.y, py, dt, power)
    x = state.x + vx * dt
    y = state.y + vy * dt
    if abs(px - x) < 0.5 and abs(py - y) < 0.5 and abs(vx) < 1 and abs(vy) < 1:
        return PositionMoveState(px, py, elapsed_ms=elapsed, done=True)
    return PositionMoveState(x, y, vx, vy, elapsed)


def anchor_pixel(
    corner: Corner,
    margin_x: float,
    margin_y: float,
    width: float,
    view_width: float,
    view_height: float,
    height: float | None = None,
    *,
    area: Rect | None = None,
) -> Point:
    """按工作区角落与边距计算宠物左上角像素坐标。"""
    area = area if area is not None else Rect(0, 0, view_width, view_height)
    x = rect_right(area) - width - margin_x if corner.endswith("right") else area.x + margin_x
    y = rect_bottom(area) - _box_height(width, height) - margin_y if corner.startswith("bottom") else area.y + margin_y
    return Point(x, y)


@dataclass(frozen=True)
class ReachInset:
    """宠物本体允许探出工作区的四边距离。"""

    left: float = 0
    right: float = 0
    top: float = 0
    bottom: float = 0


@dataclass(frozen=True)
class WindowFit:
    """窗口左上角与宠物原点相对窗口的偏移。"""

    x: float
    y: float
    offset_x: float
    offset_y: float


def _clamp_axis(want: float, minimum: float, maximum: float) -> float:
    return min(max(want, minimum), max(minimum, maximum))


def fit_window_in_area(
    body_x: float,
    body_y: float,
    width: float,
    height: float,
    body_width: float,
    body_height: float,
    inset_x: float,
    inset_y: float,
    *,
    reach: ReachInset = ReachInset(),
    area: Rect | None = None,
    pin: Rect | None = None,
) -> WindowFit:
    """计算窗口落位及本体偏移，可用完整面板固定窗口以避开跨屏接缝。"""
    want_x = body_x - inset_x
    want_y = body_y - inset_y
    if pin is not None:
        x = _clamp_axis(want_x, pin.x, rect_right(pin) - width)
        y = _clamp_axis(want_y, pin.y, rect_bottom(pin) - height)
        return WindowFit(x, y, body_x - x, body_y - y)
    if area is None:
        return WindowFit(want_x, want_y, inset_x, inset_y)
    body_x = _clamp_axis(body_x, area.x - reach.left, rect_right(area) - body_width + reach.right)
    body_y = _clamp_axis(body_y, area.y - reach.top, rect_bottom(area) - body_height + reach.bottom)
    x = _clamp_axis(body_x - inset_x, area.x, rect_right(area) - width)
    y = _clamp_axis(body_y - inset_y, area.y, rect_bottom(area) - height)
    return WindowFit(x, y, body_x - x, body_y - y)


def _key_number(value: float) -> str:
    if value == 0:
        return "0"
    if not isfinite(value):
        return "NaN" if isnan(value) else ("Infinity" if value > 0 else "-Infinity")
    number = Decimal(str(value))
    if 1e-6 <= abs(value) < 1e21:
        fixed = format(number, "f")
        return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed
    mantissa, exponent = format(number, "e").split("e")
    return f"{mantissa.rstrip('0').rstrip('.') if '.' in mantissa else mantissa}e{int(exponent):+d}"


def window_fit_key(fit: WindowFit, width: float, height: float) -> str:
    """生成包含窗口位置、尺寸与本体偏移的去重键。"""
    return ",".join(map(_key_number, (fit.x, fit.y, width, height, fit.offset_x, fit.offset_y)))
