"""桌宠投掷物理适配器（基于 dsh-pet 内核）单元测试。

覆盖目标：
1. ``InertiaConfig`` 默认值对齐 dsh-pet 物理参数契约；
2. 纯 Python 约束：``inertia.py`` 与 ``dsh_kernel`` 均不 import Qt；
3. 释放测速（``estimate_release_velocity``）：采样不足、跨度过短、停顿过期、死区、
   窗口裁剪、反向甩动与渐近软限速；
4. 单帧与多帧推进：重力加速、四边法向恢复与切向摩擦、顶边开关、多屏面板穿越与
   ``lock_screen`` 锁屏、高速子步防穿墙、极小/退化边界兜底、静止与时长上限收敛。
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest

import desktop.pet_window.inertia as inertia
from desktop.pet_window.dsh_kernel import (
    DEAD_ZONE_SPEED,
    GRAVITY,
    GROUND_FRICTION,
    MAX_STEP_DT,
    MAX_THROW_SPEED,
    RESTITUTION,
    Rect,
    ThrowBounds,
    throw_space,
)
from desktop.pet_window.inertia import (
    DEFAULT_CONFIG,
    FlightState,
    InertiaConfig,
    clamp_speed,
    normalize_bounds,
    sample_velocity,
    settle_into_bounds,
    should_throw,
    step_flight,
)

#: 1536x864 的可用区里，150x150 的桌宠左上角允许范围。
BOUNDS = (0.0, 0.0, 1386.0, 714.0)


# ===========================================================================
# 1. 参数契约与纯 Python 约束
# ===========================================================================
def test_default_config_matches_dsh_pet_physics():
    """默认物理参数必须与 dsh-pet 内核默认值一致。"""
    config = DEFAULT_CONFIG

    assert config.gravity == GRAVITY == 1400.0
    assert config.restitution == RESTITUTION == 0.78
    assert config.ground_friction == GROUND_FRICTION == 2.5
    assert config.ceiling_bounce is True
    assert config.throw_power == 1.0
    assert config.drag_spring is True
    assert config.flight_tilt is True
    assert config.impact_anim_enabled is True
    assert config.max_flight_s == 15.0
    assert InertiaConfig() == DEFAULT_CONFIG
    assert config.to_physics_params().gravity == GRAVITY


def test_inertia_module_does_not_import_qt():
    """纯函数适配模块不允许 import Qt，保证脱离事件循环单测。"""
    source = Path(inertia.__file__).read_text(encoding="utf-8")

    assert "from PySide6" not in source
    assert "import PySide6" not in source


# ===========================================================================
# 2. 释放测速（dsh-pet estimate_release_velocity 语义）
# ===========================================================================
def test_sample_velocity_needs_two_samples():
    """只有一个采样点时测不出速度。"""
    assert sample_velocity([(0, 100, 100)], 10) is None


def test_sample_velocity_rejects_zero_and_short_span():
    """跨度为 0 或小于 MIN_SPAN_MS（20ms）时不判速。"""
    assert sample_velocity([(0, 100, 100), (0, 200, 100)], 0) is None
    assert sample_velocity([(0, 0, 0), (15, 300, 0)], 15) is None


def test_sample_velocity_rejects_stale_release():
    """末次采样距松手超过 RELEASE_STALE_MS（150ms）时按温柔放下处理。"""
    samples = [(100, 0, 0), (150, 120, 0)]

    assert sample_velocity(samples, 150 + 151) is None
    assert sample_velocity(samples, 150 + 100) is not None


def test_sample_velocity_uses_recent_window_and_soft_clamps():
    """仅使用最近 150ms 窗口内采样，且速度经 dsh-pet 渐近软钳速。"""
    # 0~300ms 极慢，300~400ms 快速向右（300px / 100ms = 3000px/s）
    samples = [(0, 0, 0), (300, 100, 0), (400, 400, 0)]
    vel = sample_velocity(samples, 400)
    assert vel is not None
    vx, vy = vel
    expected = MAX_THROW_SPEED * (1.0 - math.exp(-3000.0 / MAX_THROW_SPEED))
    assert vx == pytest.approx(expected, rel=1e-6)
    assert vy == 0.0


def test_sample_velocity_preserves_direction_and_handles_reverse():
    """正向与反向快拖均保持正确方向角。"""
    vel_pos = sample_velocity([(0, 100, 100), (40, 200, 100), (80, 320, 120)], 90)
    assert vel_pos is not None
    assert vel_pos[0] > 0 and vel_pos[1] > 0
    assert vel_pos[1] / vel_pos[0] == pytest.approx(20.0 / 220.0, rel=1e-6)

    vel_neg = sample_velocity([(0, 500, 300), (100, 400, 200)], 100)
    assert vel_neg is not None
    assert vel_neg[0] < 0 and vel_neg[1] < 0
    assert vel_neg[0] == pytest.approx(vel_neg[1], rel=1e-6)


def test_sample_velocity_rejects_slow_drag_below_dead_zone():
    """低于 DEAD_ZONE_SPEED（500px/s）的慢拖返回 None。"""
    assert sample_velocity([(0, 0, 0), (100, 30, 0)], 100) is None


# ===========================================================================
# 3. 阈值与渐近软限速
# ===========================================================================
@pytest.mark.parametrize(
    ("vx", "vy", "expected"),
    [
        (0.0, 0.0, False),
        (DEAD_ZONE_SPEED - 0.1, 0.0, False),
        (DEAD_ZONE_SPEED, 0.0, True),
        (300.0, 400.0, True),
        (-DEAD_ZONE_SPEED, 0.0, True),
    ],
)
def test_should_throw_threshold(vx, vy, expected):
    """投掷阈值按合速度与 DEAD_ZONE_SPEED 判定。"""
    assert should_throw(vx, vy) is expected


def test_clamp_speed_is_monotonic_soft_cap_preserving_direction():
    """软钳速保持方向角不变、严格单调递增且渐近不超过上限。"""
    vx1, vy1 = clamp_speed(600.0, 800.0, 2200.0)
    vx2, vy2 = clamp_speed(3000.0, 4000.0, 2200.0)

    s1, s2 = math.hypot(vx1, vy1), math.hypot(vx2, vy2)
    assert 0.0 < s1 < s2 < 2200.0
    assert vx1 / vy1 == pytest.approx(0.75, rel=1e-9)
    assert vx2 / vy2 == pytest.approx(0.75, rel=1e-9)
    assert clamp_speed(0.0, 0.0, 2200.0) == (0.0, 0.0)
    assert clamp_speed(100.0, 100.0, 0.0) == (0.0, 0.0)


# ===========================================================================
# 4. 边界与起点
# ===========================================================================
def test_normalize_bounds_and_settle_into_bounds():
    """反向矩形规整为零尺寸，越界起点被夹入可用区。"""
    assert normalize_bounds((100.0, 50.0, 40.0, 10.0)) == (100.0, 50.0, 100.0, 50.0)
    assert normalize_bounds(BOUNDS) == BOUNDS
    assert settle_into_bounds(200.0, 300.0, BOUNDS) == (200.0, 300.0)
    assert settle_into_bounds(-50.0, -80.0, BOUNDS) == (0.0, 0.0)
    assert settle_into_bounds(9999.0, 9999.0, BOUNDS) == (1386.0, 714.0)


# ===========================================================================
# 5. 单帧推进：重力、反弹、切向摩擦与多屏穿越
# ===========================================================================
def test_step_applies_gravity_and_advances():
    """空中飞行受重力加速向下，水平匀速前进。"""
    state = FlightState(500.0, 300.0, 1000.0, 0.0)
    next_state, finished = step_flight(state, 0.05, BOUNDS)

    assert finished is False
    assert next_state.x > state.x
    assert next_state.y > state.y
    assert next_state.vy > 0.0
    assert next_state.elapsed == pytest.approx(0.05)


def test_step_reflects_on_right_wall_and_records_hit():
    """撞右墙：x 夹回边界内、水平速度按 restitution 反向，并记录撞击信息。"""
    state = FlightState(1380.0, 300.0, 1000.0, 0.0)
    next_state, finished = step_flight(state, 0.05, BOUNDS)

    assert finished is False
    assert next_state.x <= BOUNDS[2]
    assert next_state.vx < 0.0
    assert abs(next_state.vx) == pytest.approx(1000.0 * RESTITUTION, rel=1e-6)
    assert next_state.hit is not None
    assert next_state.hit.edge == "right"
    assert "right" in next_state.contacts


def test_step_reflects_on_top_wall_and_respects_ceiling_bounce_flag():
    """ceiling_bounce=True 撞顶反弹；False 允许越过顶边靠重力回落。"""
    state = FlightState(500.0, 1.0, 500.0, -800.0)
    bounced, _ = step_flight(state, 0.05, BOUNDS)
    assert bounced.y >= BOUNDS[1]
    assert bounced.vy > 0.0
    assert "ceiling" in bounced.contacts

    open_top, _ = step_flight(state, 0.05, BOUNDS, InertiaConfig(ceiling_bounce=False))
    assert open_top.y < BOUNDS[1]
    assert open_top.vy < 0.0


def test_step_with_zero_restitution_stops_normal_component():
    """弹性为 0 时撞墙法向速度归零，不反弹。"""
    config = InertiaConfig(restitution=0.0)
    state = FlightState(1380.0, 300.0, 2000.0, 0.0)
    next_state, _ = step_flight(state, 0.05, BOUNDS, config)

    assert next_state.vx == 0.0
    assert next_state.x <= BOUNDS[2]


def test_step_substeps_high_speed_in_tiny_bounds():
    """极小边界叠加极快速度：子步积分不穿墙，位置留在边界内。"""
    tiny = (0.0, 0.0, 10.0, 10.0)
    state = FlightState(5.0, 5.0, 60000.0, 60000.0)
    next_state, _ = step_flight(state, 0.05, tiny)

    assert tiny[0] <= next_state.x <= tiny[2]
    assert tiny[1] <= next_state.y <= tiny[3]


def test_step_pins_when_window_larger_than_screen():
    """退化边界（窗口不小于可用区）：钉在原点并快速停稳。"""
    degenerate = (50.0, 60.0, 50.0, 60.0)
    state = FlightState(50.0, 60.0, 1000.0, -1000.0)
    next_state, _ = step_flight(state, 0.05, degenerate)

    assert (next_state.x, next_state.y) == (50.0, 60.0)


@pytest.mark.parametrize("dt", [0.0, -1.0, float("nan")])
def test_step_sanitizes_bad_dt(dt):
    """零、负或 NaN 帧间隔不会产生 NaN 坐标。"""
    state = FlightState(500.0, 300.0, 100.0, 0.0)
    next_state, finished = step_flight(state, dt, BOUNDS)

    assert finished is False
    assert (next_state.x, next_state.y) == (500.0, 300.0)


def test_step_clamps_huge_dt_to_max_step():
    """卡顿给出 10s 的 dt 时，按 MAX_STEP_DT 推进，避免穿墙。"""
    state = FlightState(0.0, 0.0, 2200.0, 0.0)
    huge, _ = step_flight(state, 10.0, BOUNDS)
    capped, _ = step_flight(state, MAX_STEP_DT, BOUNDS)

    assert huge.elapsed == pytest.approx(MAX_STEP_DT)
    assert huge.x == pytest.approx(capped.x)
    assert huge.y == pytest.approx(capped.y)


def test_step_multi_screen_crosses_seam_unless_locked():
    """多屏 ThrowSpace：未锁定时可跨接缝飞入邻屏，lock_screen 锁定时在接缝处反弹。"""
    left = Rect(0, 0, 1000, 800)
    right = Rect(1000, 0, 1000, 800)
    space = throw_space([left, right], 150, height=150, panels=[left, right])
    state = FlightState(840.0, 200.0, 1500.0, 0.0)

    crossed, _ = step_flight(state, 0.03, space, DEFAULT_CONFIG, lock_screen=-1)
    assert crossed.x > space.bounds[0].max_x
    assert crossed.vx > 0.0

    locked, _ = step_flight(state, 0.03, space, DEFAULT_CONFIG, lock_screen=0)
    assert locked.x <= space.bounds[0].max_x
    assert locked.vx < 0.0


# ===========================================================================
# 6. 结束条件与完整轨迹
# ===========================================================================
def test_step_finishes_when_resting_on_floor():
    """贴地低速接触：进入静止状态，速度归零。"""
    state = FlightState(500.0, BOUNDS[3], 5.0, 5.0)
    next_state, finished = step_flight(state, 0.016, BOUNDS)

    assert finished is True
    assert (next_state.vx, next_state.vy) == (0.0, 0.0)


def test_step_finishes_on_max_flight_time():
    """无重力或超长飞行达到 max_flight_s 时强制结束。"""
    config = InertiaConfig(gravity=0.0, ground_friction=0.0, max_flight_s=0.03)
    state = FlightState(500.0, 300.0, 2200.0, 0.0)
    next_state, finished = step_flight(state, 0.05, BOUNDS, config)

    assert finished is True
    assert (next_state.vx, next_state.vy) == (0.0, 0.0)


def test_full_flight_terminates_on_floor_inside_bounds():
    """标准甩动在重力与切向摩擦下有限帧内落定地面，全程不越界。"""
    state = FlightState(300.0, 200.0, 2000.0, -600.0)
    frames = 0
    while True:
        state, finished = step_flight(state, 0.016, BOUNDS)
        frames += 1
        assert BOUNDS[0] <= state.x <= BOUNDS[2]
        assert BOUNDS[1] <= state.y <= BOUNDS[3]
        if finished:
            break
        assert frames < 1200, "飞行必须在 max_flight_s 内结束"

    assert state.y == pytest.approx(BOUNDS[3])
    assert state.speed == 0.0


def test_flight_bounces_visible_number_of_times():
    """贴着右墙甩出应发生水平反弹。"""
    state = FlightState(1300.0, 200.0, 2200.0, 0.0)
    flipped = 0
    previous_vx = state.vx
    for _ in range(400):
        state, finished = step_flight(state, 0.016, BOUNDS)
        if state.vx * previous_vx < 0:
            flipped += 1
        previous_vx = state.vx
        if finished:
            break

    assert flipped >= 1
