"""桌宠弹簧、甩抛、碰撞与飞行姿态的纯计算。"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from math import atan2, ceil, cos, exp, floor, hypot, isfinite, pi, sin
from typing import Literal, NamedTuple, Protocol, TypeVar

from .constants import (
    ACCEL_GAIN_MAX,
    ACCEL_REF,
    DEAD_ZONE_SPEED,
    DEFAULT_THROW_POWER,
    GRAVITY,
    GROUND_FRICTION,
    IMPACT_ANIM_MIN_SPEED,
    MAX_STEP_DT,
    MAX_THROW_SPEED,
    MIN_SPAN_MS,
    PEAK_WEIGHT,
    PET_REF_WIDTH,
    RELEASE_STALE_MS,
    RELEASE_WINDOW_MS,
    REST_NORMAL,
    REST_NORMAL_EPS,
    REST_TANGENT,
    RESTITUTION,
    SCORE_SPEED_PER_POINT,
    SEG_MIN_DT_MS,
    SLINGSHOT_DOUBLE_MS,
    SLINGSHOT_REF_RATIO,
    SPRING_C,
    SPRING_K,
    SQ_HARD_SPEED,
    SQ_MAX_SQUASH,
    SQ_SOFT_SPEED,
    SQ_SQUASH,
    SUBSTEP_MAX,
    SUBSTEP_PX,
    THROW_SPEED_ANCHOR,
    TILT_RECOVER_HZ,
    TRAIL_KEEP_MS,
    _box_height,
)
from .displays import Rect, index_at_point, nearest_index, rect_bottom, rect_right

ContactEdge = Literal["left", "right", "ceiling", "floor"]
_CONTACT_NORMALS: dict[ContactEdge, tuple[int, int]] = {
    "left": (1, 0),
    "right": (-1, 0),
    "ceiling": (0, 1),
    "floor": (0, -1),
}


@dataclass(frozen=True)
class PhysicsParams:
    """物理参数，默认取 dsh-pet 内置配置。"""

    gravity: float = GRAVITY
    restitution: float = RESTITUTION
    ground_friction: float = GROUND_FRICTION
    ceiling_bounce: bool = True
    throw_power: float = DEFAULT_THROW_POWER
    pet_collision: bool = True
    haptic_enabled: bool = True
    impact_anim_enabled: bool = True
    tilt_gravity: bool = True
    shake_throw: bool = True
    drag_spring: bool = True
    flight_tilt: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, object] | None) -> PhysicsParams:
        """读取 physics 段，支持配置键与 Python 字段名，缺失或非法的值逐项回退。"""
        if not isinstance(data, Mapping):
            return cls()

        def read(key: str, config_key: str) -> object:
            return data.get(key, data.get(config_key))

        def number(key: str, config_key: str, default: float) -> float:
            raw = read(key, config_key)
            if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
                return default
            try:
                value = float(raw)
            except (ValueError, OverflowError):
                return default
            if not isfinite(value) or value < 0:
                return default
            if (key == "restitution" and value > 1) or (key == "throw_power" and value == 0):
                return default
            return value

        def flag(key: str, config_key: str) -> bool:
            value = read(key, config_key)
            return value if isinstance(value, bool) else True

        return cls(
            gravity=number("gravity", "gravity", GRAVITY),
            restitution=number("restitution", "restitution", RESTITUTION),
            ground_friction=number("ground_friction", "groundFriction", GROUND_FRICTION),
            ceiling_bounce=flag("ceiling_bounce", "ceilingBounce"),
            throw_power=number("throw_power", "throwPower", DEFAULT_THROW_POWER),
            pet_collision=flag("pet_collision", "petCollision"),
            haptic_enabled=flag("haptic_enabled", "hapticEnabled"),
            impact_anim_enabled=flag("impact_anim_enabled", "impactAnimEnabled"),
            tilt_gravity=flag("tilt_gravity", "tiltGravity"),
            shake_throw=flag("shake_throw", "shakeThrow"),
            drag_spring=flag("drag_spring", "dragSpring"),
            flight_tilt=flag("flight_tilt", "flightTilt"),
        )


DEFAULT_PHYSICS = PhysicsParams()


@dataclass(frozen=True)
class DragSample:
    """指针采样，时间单位为毫秒，位置单位为像素。"""

    t: float
    x: float
    y: float


class Velocity(NamedTuple):
    """屏幕坐标中的二维速度，单位为像素每秒。"""

    vx: float
    vy: float


class _HasVelocity(Protocol):
    @property
    def vx(self) -> float: ...

    @property
    def vy(self) -> float: ...


@dataclass(frozen=True)
class ThrowBounds:
    """抛体左上角的允许活动范围。"""

    min_x: float
    min_y: float
    max_x: float
    max_y: float


@dataclass(frozen=True)
class ThrowSpace:
    """同序的逐屏边界、工作区、完整面板与宠物尺寸。"""

    bounds: tuple[ThrowBounds, ...]
    areas: tuple[Rect, ...]
    panels: tuple[Rect, ...]
    width: float
    height: float
    side_allow: float


@dataclass(frozen=True)
class ThrowState:
    """抛体的左上角坐标与速度。"""

    x: float
    y: float
    vx: float
    vy: float


@dataclass(frozen=True)
class ThrowHit:
    """碰撞边与反弹前的法向速度绝对值。"""

    edge: ContactEdge
    speed: float


@dataclass(frozen=True)
class GravityVector:
    """屏幕坐标中的重力向量，单位为像素每秒平方。"""

    gx: float
    gy: float


@dataclass(frozen=True)
class ContactResult:
    """接触后的速度、出射法向速度与带符号的切向速度。"""

    vx: float
    vy: float
    normal_speed: float
    tangent_speed: float


@dataclass(frozen=True)
class ThrowStepResult(ThrowState):
    """积分终态与碰撞摘要，接触面按发生顺序记录。"""

    bounced: bool
    at_rest: bool
    hit: ThrowHit | None
    contacts: tuple[ContactEdge, ...]


@dataclass(frozen=True)
class ThrowRegionStepResult(ThrowStepResult):
    """包含归属屏的积分结果，工作区为空时屏索引为 −1。"""

    screen: int


def spring_step(
    v: float, x: float, target: float, dt: float, power: float = DEFAULT_THROW_POWER
) -> float:
    """更新跟手弹簧的单轴速度，调用方再用新速度更新位置。"""
    return v + ((target - x) * SPRING_K - v * SPRING_C) * power * dt


def soft_clamp_speed(speed: float) -> float:
    """将正速度单调压缩到软上限，非正速度归零。"""
    if speed <= 0:
        return 0
    return MAX_THROW_SPEED * (1 - exp(-speed / MAX_THROW_SPEED))


def trim_trail(trail: Sequence[DragSample], now: float) -> Sequence[DragSample]:
    """裁掉有序轨迹中早于保留窗口的前缀。"""
    cutoff = now - TRAIL_KEEP_MS
    index = 0
    while index < len(trail) and trail[index].t < cutoff:
        index += 1
    return trail[index:] if index else trail


def estimate_release_velocity(
    trail: Sequence[DragSample], now: float, physics: PhysicsParams = DEFAULT_PHYSICS
) -> Velocity | None:
    """以窗口首末位移定方向，结合分段峰值与末段加速估算松手初速。"""
    if not trail or now - trail[-1].t > RELEASE_STALE_MS:
        return None
    window = [sample for sample in trail if now - sample.t <= RELEASE_WINDOW_MS]
    if len(window) < 2:
        return None
    first, last = window[0], window[-1]
    span_ms = last.t - first.t
    if span_ms < MIN_SPAN_MS:
        return None
    base_vx = (last.x - first.x) / span_ms * 1000
    base_vy = (last.y - first.y) / span_ms * 1000
    base_speed = hypot(base_vx, base_vy)
    if base_speed < 1e-6:
        return None

    segments: list[tuple[float, float]] = []
    previous = first
    for sample in window[1:]:
        dt = sample.t - previous.t
        if dt >= SEG_MIN_DT_MS:
            segment_speed = hypot(sample.x - previous.x, sample.y - previous.y) / dt * 1000
            segments.append((segment_speed, sample.t))
            previous = sample
    peak_speed = max((speed for speed, _ in segments), default=base_speed)
    accel = 0.0
    if len(segments) >= 2:
        (first_speed, first_t), (last_speed, last_t) = segments[0], segments[-1]
        accel = (last_speed - first_speed) / max((last_t - first_t) / 1000, MIN_SPAN_MS / 1000)
    gain = 1 + min(max(accel, 0) / ACCEL_REF, 1) * ACCEL_GAIN_MAX
    before_clamp = ((1 - PEAK_WEIGHT) * base_speed + PEAK_WEIGHT * peak_speed) * gain
    speed = soft_clamp_speed(before_clamp) * physics.throw_power
    if speed < DEAD_ZONE_SPEED:
        return None
    return Velocity(base_vx / base_speed * speed, base_vy / base_speed * speed)


def _angle_velocity(angle_deg: float, speed: float) -> Velocity:
    rad = angle_deg * pi / 180
    return Velocity(cos(rad) * speed, -sin(rad) * speed)


def throw_velocity(angle_deg: float, power: float) -> Velocity:
    """将指令角度与力度换成带软上限的抛掷初速，逆时针为正。"""
    return _angle_velocity(angle_deg, soft_clamp_speed(power * THROW_SPEED_ANCHOR))


def slingshot_ref_dist(width: float) -> float:
    """返回弹弓一倍力度对应的参考拉距。"""
    return width * SLINGSHOT_REF_RATIO if width > 0 else 0


def slingshot_press(now: float, previous_press: float | None) -> tuple[bool, float | None]:
    """用左键按下的间隔判定弹弓，命中后清除配对时间戳。"""
    if previous_press is not None and now - previous_press < SLINGSHOT_DOUBLE_MS:
        return True, None
    return False, now


def slingshot_power(dist: float, width: float) -> float:
    """按参考拉距线性换算弹弓力度。"""
    ref = slingshot_ref_dist(width)
    if ref <= 0 or dist <= 0 or not isfinite(dist):
        return 0
    return dist / ref


def pull_angle(pull_x: float, pull_y: float) -> float:
    """返回与屏幕拉向量相反的弹射角度。"""
    return atan2(pull_y, -pull_x) * 180 / pi


def slingshot_velocity(
    angle_deg: float, power: float, throw_power: float = DEFAULT_THROW_POWER
) -> Velocity:
    """将拉弓力度换成无软上限的弹射初速。"""
    speed = THROW_SPEED_ANCHOR * max(power, 0) * max(throw_power, 0)
    return Velocity(0, 0) if speed == 0 else _angle_velocity(angle_deg, speed)


def resolve_contact(
    speed: _HasVelocity, edge: ContactEdge, physics: PhysicsParams, dt: float
) -> ContactResult:
    """沿接触面法向反弹，切向仅受摩擦衰减。"""
    nx, ny = _CONTACT_NORMALS[edge]
    tx, ty = -ny, nx
    vn = speed.vx * nx + speed.vy * ny
    vt = speed.vx * tx + speed.vy * ty
    normal = 0 if abs(vn) < REST_NORMAL else abs(vn) * physics.restitution
    tangent = vt * max(0, 1 - physics.ground_friction * dt)
    return ContactResult(normal * nx + tangent * tx, normal * ny + tangent * ty, normal, tangent)


def is_resting_on_contacts(edges: Sequence[ContactEdge], speed: _HasVelocity) -> bool:
    """至少接触一面，且每面的法向与切向速度均低于静止阈值。"""
    if not edges:
        return False
    for edge in edges:
        nx, ny = _CONTACT_NORMALS[edge]
        normal = abs(speed.vx * nx + speed.vy * ny)
        tangent = abs(speed.vx * -ny + speed.vy * nx)
        if not (normal < REST_NORMAL_EPS and tangent < REST_TANGENT):
            return False
    return True


def throw_bounds(
    view_width: float,
    view_height: float,
    width: float,
    side_allow: float = 0,
    height: float | None = None,
) -> ThrowBounds:
    """计算零原点视口的碰撞边界，左右允许透明边探出。"""
    return ThrowBounds(-side_allow, 0, view_width - width + side_allow, view_height - _box_height(width, height))


def throw_bounds_in(
    area: Rect, width: float, side_allow: float = 0, height: float | None = None
) -> ThrowBounds:
    """计算指定工作区的碰撞边界，保留工作区原点。"""
    return ThrowBounds(
        area.x - side_allow,
        area.y,
        rect_right(area) - width + side_allow,
        rect_bottom(area) - _box_height(width, height),
    )


def throw_space(
    areas: Sequence[Rect],
    width: float,
    side_allow: float = 0,
    height: float | None = None,
    *,
    panels: Sequence[Rect] | None = None,
) -> ThrowSpace:
    """构造多屏抛掷空间，完整面板缺失或数量不符时使用工作区。"""
    height = _box_height(width, height)
    areas = tuple(areas)
    return ThrowSpace(
        tuple(throw_bounds_in(area, width, side_allow, height) for area in areas),
        areas,
        tuple(panels) if panels is not None and len(panels) == len(areas) else areas,
        width,
        height,
        side_allow,
    )


def screen_of_box(space: ThrowSpace, x: float, y: float, height: float | None = None) -> int:
    """返回盒中心所在屏，中心落在空洞里时取最近屏。"""
    cx = x + space.width / 2
    cy = y + (space.height if height is None else height) / 2
    hit = index_at_point(space.areas, cx, cy)
    return hit if hit >= 0 else nearest_index(space.areas, cx, cy)


def _step_dt(dt: float) -> float:
    return min(max(dt, 0), MAX_STEP_DT)


def _integrate(
    state: ThrowState, dt: float, physics: PhysicsParams, gravity: GravityVector | None
) -> tuple[float, float, float, float]:
    g = gravity if gravity is not None else GravityVector(0, physics.gravity)
    vx = state.vx + g.gx * dt
    vy = state.vy + g.gy * dt
    return state.x + vx * dt, state.y + vy * dt, vx, vy


def _horizontal_edge(x: float, bounds: ThrowBounds) -> tuple[ContactEdge, float] | None:
    if x < bounds.min_x:
        return "left", bounds.min_x
    if x > bounds.max_x:
        return "right", bounds.max_x
    return None


def _vertical_edge(y: float, bounds: ThrowBounds, ceiling_bounce: bool) -> tuple[ContactEdge, float] | None:
    if y < bounds.min_y:
        return ("ceiling", bounds.min_y) if ceiling_bounce else None
    if y >= bounds.max_y:
        return "floor", bounds.max_y
    return None


def throw_step(
    state: ThrowState,
    dt: float,
    bounds: ThrowBounds,
    physics: PhysicsParams = DEFAULT_PHYSICS,
    gravity: GravityVector | None = None,
) -> ThrowStepResult:
    """积一小步，先处理横向接触，再处理纵向接触。"""
    dt = _step_dt(dt)
    x, y, vx, vy = _integrate(state, dt, physics, gravity)
    hits: list[ThrowHit] = []
    horizontal = _horizontal_edge(x, bounds)
    if horizontal is not None:
        edge, x = horizontal
        hits.append(ThrowHit(edge, abs(vx)))
        out = resolve_contact(Velocity(vx, vy), edge, physics, dt)
        vx, vy = out.vx, out.vy
    vertical = _vertical_edge(y, bounds, physics.ceiling_bounce)
    if vertical is not None:
        edge, y = vertical
        hits.append(ThrowHit(edge, abs(vy)))
        out = resolve_contact(Velocity(vx, vy), edge, physics, dt)
        vx, vy = out.vx, out.vy
    contacts = tuple(hit.edge for hit in hits)
    strongest = max(hits, key=lambda hit: hit.speed, default=None)
    return ThrowStepResult(x, y, vx, vy, bool(hits), is_resting_on_contacts(contacts, Velocity(vx, vy)), strongest, contacts)


def throw_step_region(
    state: ThrowState,
    dt: float,
    space: ThrowSpace,
    physics: PhysicsParams = DEFAULT_PHYSICS,
    lock_screen: int | float = -1,
    gravity: GravityVector | None = None,
) -> ThrowRegionStepResult:
    """逐屏积分，以完整面板探测接缝，锁屏时将接缝视为墙。"""
    dt = _step_dt(dt)
    x, y, vx, vy = _integrate(state, dt, physics, gravity)
    if not space.areas:
        return ThrowRegionStepResult(x, y, vx, vy, False, False, None, (), -1)

    locked = (
        not isinstance(lock_screen, bool)
        and 0 <= lock_screen < len(space.areas)
        and lock_screen == int(lock_screen)
    )

    def screen_at(px: float, py: float) -> int:
        return int(lock_screen) if locked else screen_of_box(space, px, py)

    hits: list[ThrowHit] = []
    screen = screen_at(x, y)
    horizontal = _horizontal_edge(x, space.bounds[screen])
    if horizontal is not None:
        edge, wall = horizontal
        panel = space.panels[screen]
        probe_x = panel.x - 1 if edge == "left" else rect_right(panel)
        if locked or index_at_point(space.panels, probe_x, y + space.height / 2) < 0:
            x = wall
            hits.append(ThrowHit(edge, abs(vx)))
            out = resolve_contact(Velocity(vx, vy), edge, physics, dt)
            vx, vy = out.vx, out.vy

    # 横向夹取可能改变身体中心的归属屏，纵向按更新后的坐标重新定位。
    screen = screen_at(x, y)
    vertical = _vertical_edge(y, space.bounds[screen], physics.ceiling_bounce)
    if vertical is not None:
        edge, wall = vertical
        panel = space.panels[screen]
        probe_y = panel.y - 1 if edge == "ceiling" else rect_bottom(panel)
        if locked or index_at_point(space.panels, x + space.width / 2, probe_y) < 0:
            y = wall
            hits.append(ThrowHit(edge, abs(vy)))
            out = resolve_contact(Velocity(vx, vy), edge, physics, dt)
            vx, vy = out.vx, out.vy

    contacts = tuple(hit.edge for hit in hits)
    strongest = max(hits, key=lambda hit: hit.speed, default=None)
    at_rest = is_resting_on_contacts(contacts, Velocity(vx, vy))
    return ThrowRegionStepResult(x, y, vx, vy, bool(hits), at_rest, strongest, contacts, screen_at(x, y))


def throw_substeps(vx: float, vy: float, dt: float) -> int:
    """根据帧内行程计算子步数，并限制极端速度下的步数。"""
    travel = hypot(vx, vy) * _step_dt(dt)
    if not travel > SUBSTEP_PX:
        return 1
    return ceil(min(SUBSTEP_MAX, travel / SUBSTEP_PX))


_StepResult = TypeVar("_StepResult", bound=ThrowStepResult)


def _run_substeps(
    state: ThrowState, dt: float, step: Callable[[ThrowState, float], _StepResult]
) -> _StepResult:
    count = throw_substeps(state.vx, state.vy, dt)
    if count == 1:
        return step(state, dt)
    sub_dt = _step_dt(dt) / count
    result = step(state, sub_dt)
    bounced, hit = result.bounced, result.hit
    contacts = dict.fromkeys(result.contacts)
    for _ in range(1, count):
        if result.at_rest:
            break
        result = step(result, sub_dt)
        bounced = bounced or result.bounced
        if result.hit is not None and (hit is None or result.hit.speed > hit.speed):
            hit = result.hit
        contacts.update(dict.fromkeys(result.contacts))
    return replace(result, bounced=bounced, hit=hit, contacts=tuple(contacts))


def throw_frame(
    state: ThrowState,
    dt: float,
    bounds: ThrowBounds,
    physics: PhysicsParams = DEFAULT_PHYSICS,
    gravity: GravityVector | None = None,
) -> ThrowStepResult:
    """积一帧单屏抛掷，保留各子步中最重撞击与去重接触面。"""
    return _run_substeps(state, dt, lambda current, sub_dt: throw_step(current, sub_dt, bounds, physics, gravity))


def throw_frame_region(
    state: ThrowState,
    dt: float,
    space: ThrowSpace,
    physics: PhysicsParams = DEFAULT_PHYSICS,
    lock_screen: int | float = -1,
    gravity: GravityVector | None = None,
) -> ThrowRegionStepResult:
    """积一帧多屏抛掷，合并各子步的碰撞信息。"""
    return _run_substeps(
        state, dt, lambda current, sub_dt: throw_step_region(current, sub_dt, space, physics, lock_screen, gravity)
    )


def landing_squash(impact_speed: float) -> float:
    """按撞击速度换算落地挤压的最低高度比例。"""
    progress = min(max((abs(impact_speed) - SQ_SOFT_SPEED) / (SQ_HARD_SPEED - SQ_SOFT_SPEED), 0), 1)
    return min(0.8, 1 - progress * (1 - SQ_MAX_SQUASH))


def squash_scale(u: float, squash: float = SQ_SQUASH) -> float:
    """计算挤压动画的纵向缩放，前段加速下压，后段回弹并略有过冲。"""
    if u < 0.45:
        p = u / 0.45
        return 1 - (1 - squash) * p * p
    p = (u - 0.45) / 0.55
    c1 = 1.70158
    f = 1 + (c1 + 1) * (p - 1) ** 3 + c1 * (p - 1) ** 2
    return min(1.12, squash + (1 - squash) * max(f, 0))


def _heading_to_tilt(vx: float, vy: float) -> float:
    angle = atan2(vy, vx) * 180 / pi + 90
    while angle > 180:
        angle -= 360
    while angle <= -180:
        angle += 360
    return angle


def flight_tilt_deg(vx: float, vy: float) -> float:
    """按飞行速度向量计算头部朝向，静止时直立。"""
    return 0 if vx == 0 and vy == 0 else _heading_to_tilt(vx, vy)


def upright_tilt_deg(gx: float, gy: float) -> float:
    """按重力反方向计算直立角，近似零重力时返回零。"""
    return 0 if hypot(gx, gy) < 1 else _heading_to_tilt(-gx, -gy)


def ease_tilt_deg(current: float, target: float, dt: float) -> float:
    """以指数缓动回正，进入角度容差后精确落到目标。"""
    alpha = 1 - exp(-TILT_RECOVER_HZ * max(0, dt))
    value = current + (target - current) * alpha
    return target if abs(value - target) < 0.05 else value


def impact_anim_ready(pool: Sequence[str] | None, enabled: bool, current: str | None, speed: float) -> bool:
    """检查撞击动画的开关、速度门槛与重复播放。"""
    return bool(enabled and pool and speed >= IMPACT_ANIM_MIN_SPEED and current not in pool)


def click_score(speed: float, width: float) -> int:
    """按飞行速度与宠物宽度计算捕捉分数，调用方负责速度达标判定。"""
    if speed <= 0 or width <= 0:
        return 0
    points = speed / SCORE_SPEED_PER_POINT * (PET_REF_WIDTH / width)
    rounded = floor(points)
    return max(1, rounded + int(points - rounded >= 0.5))
