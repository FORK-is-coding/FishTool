"""桌宠纯 Python 内核的几何、物理、运动和行为契约。"""

from __future__ import annotations

import ast
import importlib
import random
import subprocess
import sys
from dataclasses import replace
from math import exp, hypot, inf, nan
from pathlib import Path

import pytest

_KERNEL = Path(__file__).resolve().parents[1] / "desktop" / "pet_window" / "dsh_kernel"

# 父包包含 GUI 初始化，纯内核测试直接加载内核包。
sys.path.insert(0, str(_KERNEL.parent))
try:
    k = importlib.import_module("dsh_kernel")
finally:
    sys.path.pop(0)


class _Rolls(random.Random):
    """依次提供固定骰值，多掷或漏掷都会让相关断言失败。"""

    def __init__(self, *values: float) -> None:
        super().__init__(0)
        self.values = iter(values)

    def random(self) -> float:
        return next(self.values)


def test_kernel_imports_with_only_standard_library() -> None:
    """静态检查 GUI 绑定，并在禁用 site 的解释器中验证整个公开入口。"""
    for path in _KERNEL.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                roots = [(node.module or "").split(".")[0]]
            else:
                continue
            assert set(roots) <= sys.stdlib_module_names, (path.name, roots)
    script = (
        "import sys; "
        "sys.path.insert(0, sys.argv[1]); "
        "import dsh_kernel as k; "
        "assert all(hasattr(k, name) for name in k.__all__); "
        "assert k.throw_frame(k.ThrowState(0, 0, 0, 0), .01, k.throw_bounds(800, 600, 150)).y > 0; "
        "assert not any(n.startswith(('PySide', 'PyQt', 'qtpy')) for n in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", script, str(_KERNEL.parent)],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_physics_config_defaults_and_partial_input() -> None:
    expected = k.PhysicsParams(1400, 0.78, 2.5, True, 1.0, True, True, True, True, True, True, True)
    assert k.DEFAULT_PHYSICS == expected
    assert k.PhysicsParams.from_mapping(None) == expected
    assert k.PhysicsParams.from_mapping([]) == expected
    assert k.PhysicsParams.from_mapping({
        "gravity": 0,
        "restitution": 1,
        "groundFriction": "0",
        "ceilingBounce": False,
        "throwPower": 2.5,
        "petCollision": False,
        "hapticEnabled": False,
        "impactAnimEnabled": False,
        "tiltGravity": False,
        "shakeThrow": False,
        "dragSpring": False,
        "flightTilt": False,
    }) == k.PhysicsParams(0, 1, 0, False, 2.5, False, False, False, False, False, False, False)
    assert k.PhysicsParams.from_mapping({"gravity": 20, "ground_friction": 3, "flight_tilt": False}) == replace(
        expected, gravity=20, ground_friction=3, flight_tilt=False
    )
    assert k.PhysicsParams.from_mapping({
        "gravity": -1,
        "restitution": 1.001,
        "groundFriction": nan,
        "throwPower": 0,
        "dragSpring": "false",
        "petCollision": 0,
        "flightTilt": None,
    }) == expected
    for invalid in (True, inf, "oops", "", 10**500, object()):
        assert k.PhysicsParams.from_mapping({"gravity": invalid}).gravity == 1400


def test_display_geometry_half_open_overlap_and_nearest() -> None:
    left = k.Rect(-200, -50, 200, 100)
    right = k.Rect(0, -25, 100, 50)
    overlap = k.Rect(-25, -50, 50, 100)
    areas = (left, right, overlap)
    assert k.rect_right(left) == 0
    assert k.rect_bottom(left) == 50
    assert k.point_in_rect(left, -200, -50)
    assert not k.point_in_rect(left, -200, 50)
    assert not k.point_in_rect(left, 0, 0)
    assert k.rect_at_point(areas, 0, 0) is right
    assert k.index_at_point(areas, -1, 0) == 0
    assert k.index_at_point(areas, 99, 49) == -1
    assert k.dist_to_rect_sq(right, 103, 29) == 25
    assert k.nearest_index((left, right), 0, 0) == 0
    assert k.resolve_rect((left, right), 0, 0) is right
    assert k.resolve_rect(areas, 99, 49) is right
    assert k.clamp_point_in_rect(right, 105, -50) == (99, -25)
    assert k.clamp_point_to_region(areas, 99, 49) == (99, 24)
    assert k.clamp_point_to_region(areas, 0, 0) == (0, 0)


def test_display_hole_ratio_and_rebase() -> None:
    areas = (k.Rect(-100, 0, 100, 200), k.Rect(0, 50, 200, 100))
    assert k.bounding_rect(areas) == k.Rect(-100, 0, 300, 200)
    assert k.region_area(areas) == 40000
    assert k.region_hole_ratio(areas) == pytest.approx(1 / 3)
    assert k.region_hole_ratio([areas[0], areas[0]]) == 0
    assert k.translate_rects(areas, 100, -50) == [k.Rect(0, -50, 100, 200), k.Rect(100, 0, 200, 100)]
    point = k.Point(30, 60)
    assert k.rebase_center(point, k.Point(-100, 0), k.Point(-200, 0), [k.Rect(100, 0, 100, 200)]) == (130, 60)
    assert k.rebase_center(point, k.Point(0, 0), k.Point(-10, 0), areas) == (40, 60)
    assert k.rebase_center(k.Point(110, 0), k.Point(0, 0), k.Point(0, 0), areas) == (110, 50)
    assert k.bounding_rect([]) == k.Rect(0, 0, 0, 0)
    assert k.region_hole_ratio([]) == k.region_area([]) == 0
    assert k.nearest_index([], 5, 7) == -1
    assert k.resolve_rect([], 5, 7) is None
    assert k.clamp_point_to_region([], 5, 7) == (5, 7)


def test_spring_and_soft_clamp() -> None:
    assert k.spring_step(10, 20, 50, 0) == 10
    assert k.spring_step(10, 20, 50, 0.02) == 124
    assert k.spring_step(10, 20, 50, 0.02, 2) == 238
    assert k.soft_clamp_speed(-1) == k.soft_clamp_speed(0) == 0
    assert k.soft_clamp_speed(1200) == 3600 * (1 - exp(-1200 / 3600))
    assert k.soft_clamp_speed(1200) < k.soft_clamp_speed(3600) < k.soft_clamp_speed(10800) < 3600


def test_release_uses_inclusive_windows_and_minimum_span() -> None:
    trail = [k.DragSample(0, -10000, 2), k.DragSample(50, 0, 0), k.DragSample(70, 20, 0)]
    assert k.trim_trail(trail, 200) is trail
    assert k.trim_trail(trail, 250) == trail[1:]
    assert k.trim_trail(trail, 271) == []
    assert k.estimate_release_velocity(trail, 200) == (k.soft_clamp_speed(1000), 0)
    assert k.estimate_release_velocity(trail, 201) is None
    assert k.estimate_release_velocity(trail, 221) is None
    assert k.estimate_release_velocity([k.DragSample(0, 0, 0), k.DragSample(19, 100, 0)], 19) is None
    assert k.estimate_release_velocity([], 0) is None
    assert k.estimate_release_velocity(
        [k.DragSample(0, 0, 0), k.DragSample(10, 50, 50), k.DragSample(20, 0, 0)], 20
    ) is None


def test_release_merges_dense_segments_and_uses_peak_and_acceleration() -> None:
    # 4ms 的远点不会形成瞬时峰值，最后 4ms 只参与首末端点计算。
    trail = [
        k.DragSample(0, 0, 0), k.DragSample(4, 5000, 0), k.DragSample(8, 4, 0),
        k.DragSample(16, 16, 0), k.DragSample(24, 36, 0), k.DragSample(28, 39, 0),
    ]
    pre_clamp = (39 / 28 * 1000 * 0.5 + 2500 * 0.5) * 1.6
    assert k.estimate_release_velocity(trail, 28) == pytest.approx((k.soft_clamp_speed(pre_clamp), 0))

    # 两段只差 100px/s，增益分母仍用 20ms，方向从全窗口首末估计。
    trail = [k.DragSample(0, 0, 0), k.DragSample(10, 6, 8), k.DragSample(20, 12.6, 16.8)]
    pre_clamp = (1050 * 0.5 + 1100 * 0.5) * (1 + (100 / 0.02 / 8000) * 0.6)
    speed = k.soft_clamp_speed(pre_clamp)
    assert k.estimate_release_velocity(trail, 20) == pytest.approx((0.6 * speed, 0.8 * speed))

    trail = [k.DragSample(0, 0, 0), k.DragSample(10, 20, 0), k.DragSample(20, 30, 0)]
    assert k.estimate_release_velocity(trail, 20) == (k.soft_clamp_speed(1750), 0)


def test_release_scales_after_clamp_and_before_deadzone() -> None:
    trail = [k.DragSample(0, 0, 0), k.DragSample(20, 10, 0)]
    assert k.estimate_release_velocity(trail, 20) is None
    doubled = replace(k.DEFAULT_PHYSICS, throw_power=2)
    assert k.estimate_release_velocity(trail, 20, doubled) == (k.soft_clamp_speed(500) * 2, 0)
    threshold = replace(k.DEFAULT_PHYSICS, throw_power=500 / k.soft_clamp_speed(500))
    assert k.estimate_release_velocity(trail, 20, threshold) == pytest.approx((500, 0))
    fast = [k.DragSample(0, 0, 0), k.DragSample(20, 5000, 0)]
    assert k.estimate_release_velocity(fast, 20, doubled) == pytest.approx((7200, 0))


def test_throw_and_slingshot_share_angle_convention() -> None:
    assert k.throw_velocity(90, 1) == pytest.approx((0, -k.soft_clamp_speed(1200)))
    assert k.throw_velocity(270, 2) == pytest.approx((0, k.soft_clamp_speed(2400)))
    assert k.throw_velocity(20, -2) == (0, 0)
    assert k.slingshot_ref_dist(150) == 90
    assert k.slingshot_power(180, 150) == 2
    assert k.slingshot_ref_dist(-1) == k.slingshot_power(100, 0) == 0
    assert k.slingshot_power(inf, 150) == k.slingshot_power(-1, 150) == k.slingshot_power(nan, 150) == 0
    assert k.slingshot_velocity(k.pull_angle(-90, 0), 1) == (1200, 0)
    assert k.slingshot_velocity(k.pull_angle(0, 90), 4, 2) == pytest.approx((0, -9600))
    assert k.slingshot_velocity(k.pull_angle(100, 0), 4, 2) == pytest.approx((-9600, 0), abs=2e-12)
    assert k.slingshot_velocity(90, -1) == k.slingshot_velocity(90, 1, -1) == (0, 0)


def test_double_press_requires_two_presses_and_consumes_pair() -> None:
    sling, t = k.slingshot_press(0, None)
    assert (sling, t) == (False, 0)
    sling, t = k.slingshot_press(199, t)
    assert (sling, t) == (True, None)
    sling, t = k.slingshot_press(201, t)
    assert (sling, t) == (False, 201)
    assert k.slingshot_press(401, t) == (False, 401)


@pytest.mark.parametrize(("edge", "incoming", "expected"), [
    ("floor", (100, 120), (87.5, -93.6, 93.6, 87.5)),
    ("ceiling", (-100, -120), (-87.5, 93.6, 93.6, 87.5)),
    ("left", (-120, -100), (93.6, -87.5, 93.6, -87.5)),
    ("right", (120, 100), (-93.6, 87.5, 93.6, -87.5)),
])
def test_contact_decomposes_normal_and_tangent(
    edge: k.ContactEdge, incoming: tuple[int, int], expected: tuple[float, ...]
) -> None:
    result = k.resolve_contact(k.Velocity(*incoming), edge, k.DEFAULT_PHYSICS, 0.05)
    assert (result.vx, result.vy, result.normal_speed, result.tangent_speed) == pytest.approx(expected)


def test_contact_friction_floor_and_rest_thresholds() -> None:
    assert k.resolve_contact(k.Velocity(10, 39), "floor", k.DEFAULT_PHYSICS, 0.5) == k.ContactResult(0, 0, 0, 0)
    frictionless = k.resolve_contact(
        k.Velocity(-100, 40), "floor", replace(k.DEFAULT_PHYSICS, ground_friction=0), 0.05
    )
    normal = 40 * k.RESTITUTION
    assert frictionless == k.ContactResult(-100, -normal, normal, -100)
    assert not k.is_resting_on_contacts([], k.Velocity(0, 0))
    assert k.is_resting_on_contacts(["floor"], k.Velocity(14.99, 0.99))
    assert not k.is_resting_on_contacts(["floor"], k.Velocity(15, 0))
    assert not k.is_resting_on_contacts(["floor"], k.Velocity(0, 1))
    assert not k.is_resting_on_contacts(["floor", "right"], k.Velocity(2, 0))
    assert k.is_resting_on_contacts(["floor", "right"], k.Velocity(0.9, 0.9))


def test_bounds_and_screen_membership_support_rectangular_boxes() -> None:
    area = k.Rect(0, 0, 800, 600)
    size = 150.3
    expected = k.ThrowBounds(-12, 0, 800 - size + 12, 600 - size * 9 / 16)
    assert k.throw_bounds(800, 600, size, 12) == expected
    assert k.throw_bounds_in(area, size, 12) == expected
    assert k.throw_space([area], size, 12).bounds == (expected,)
    assert k.throw_bounds(800, 600, 150, 12, height=150) == k.ThrowBounds(-12, 0, 662, 450)
    assert k.throw_bounds_in(k.Rect(-200, -150, 800, 600), 150, 12, height=150) == k.ThrowBounds(-212, -150, 462, 300)
    areas = (k.Rect(0, 0, 800, 600), k.Rect(0, 600, 800, 600))
    regular = k.throw_space(areas, 150)
    square = k.throw_space(areas, 150, height=150)
    assert k.screen_of_box(regular, 200, 530) == 0
    assert k.screen_of_box(square, 200, 530) == 1
    assert k.screen_of_box(regular, 200, 530, height=150) == 1
    assert k.screen_of_box(k.throw_space([], 10), 100, 100) == -1


def test_throw_step_clamps_time_and_supports_directional_gravity() -> None:
    bounds = k.ThrowBounds(0, 0, 100, 100)
    state = k.ThrowState(10, 20, 100, 0)
    gravity = k.GravityVector(100, -200)
    assert k.throw_step(state, -5, bounds, gravity=gravity) == k.ThrowStepResult(10, 20, 100, 0, False, False, None, ())
    assert k.throw_step(state, 10, bounds, gravity=gravity) == k.throw_step(state, 0.05, bounds, gravity=gravity)
    assert k.throw_step(state, 0.05, bounds, gravity=gravity) == k.ThrowStepResult(15.25, 19.5, 105, -10, False, False, None, ())
    ceiling = k.throw_step(k.ThrowState(50, 0, 0, 0), 0.01, bounds, gravity=k.GravityVector(0, -1400))
    assert ceiling.hit == k.ThrowHit("ceiling", 14)
    assert ceiling.at_rest and ceiling.y == ceiling.vy == 0
    open_top = replace(k.DEFAULT_PHYSICS, ceiling_bounce=False)
    above = k.throw_step(k.ThrowState(50, 0, 0, -1000), 0.01, bounds, open_top)
    assert above.y < 0 and not above.bounced and above.hit is None
    exact_floor = k.throw_step(k.ThrowState(100, 100, 0, 0), 0, bounds)
    assert exact_floor.contacts == ("floor",) and exact_floor.at_rest


def test_corner_resolves_wall_before_floor_and_preserves_both_contacts() -> None:
    bounds = k.ThrowBounds(0, 0, 100, 100)
    state = k.ThrowState(1, 99, -400, 500)
    result = k.throw_step(state, 0.02, bounds)
    assert (result.x, result.y) == (0, 100)
    assert (result.vx, result.vy) == pytest.approx((400 * 0.78 * 0.95, -528 * 0.95 * 0.78))
    assert result.hit is not None
    assert result.hit.edge == "floor"
    assert result.hit.speed == pytest.approx(528 * 0.95)
    assert result.contacts == ("left", "floor")
    no_gravity = replace(k.DEFAULT_PHYSICS, gravity=0, ground_friction=0)
    assert k.throw_step(k.ThrowState(1, 99, -400, 400), 0.02, bounds, no_gravity).hit == k.ThrowHit("left", 400)


def test_side_seam_and_lock_or_recognition_of_layout_holes() -> None:
    areas = (k.Rect(0, 0, 800, 600), k.Rect(800, 200, 800, 400))
    space = k.throw_space(areas, 150, 20, 150)
    across = k.ThrowState(650, 300, 2000, 0)
    r = k.throw_step_region(across, 0.02, space)
    assert r.screen == 0 and r.x == 690 and not r.bounced
    crossed = k.throw_step_region(r, 0.03, space)
    assert crossed.screen == 1 and crossed.x == 750 and not crossed.bounced
    assert k.throw_step_region(across, 0.02, space, lock_screen=100) == r
    assert k.throw_step_region(across, 0.02, space, lock_screen=0.5) == r
    locked = k.throw_step_region(across, 0.02, space, lock_screen=0)
    assert locked.screen == 0 and locked.x == 670 and locked.hit.edge == "right"
    assert k.throw_step_region(across, 0.02, space, lock_screen=0.0) == locked
    gap = k.throw_step_region(replace(across, y=5), 0.02, space)
    assert gap.screen == 0 and gap.hit.edge == "right"


def test_full_panels_probe_across_taskbar_gaps_in_both_directions() -> None:
    areas = (k.Rect(0, 0, 800, 560), k.Rect(0, 600, 800, 600))
    panels = (k.Rect(0, 0, 800, 600), areas[1])
    full = k.throw_space(areas, 150, height=150, panels=panels)
    work = k.throw_space(areas, 150, height=150)
    assert k.throw_space(areas, 150, height=150, panels=panels[:1]) == work
    down = k.ThrowState(100, 400, 0, 1500)
    assert k.throw_step_region(down, 0.02, full).contacts == ()
    assert k.throw_step_region(down, 0.02, work).contacts == ("floor",)
    assert k.throw_step_region(down, 0.02, full, lock_screen=0).contacts == ("floor",)
    up = k.ThrowState(100, 610, 0, -1500)
    assert k.throw_step_region(up, 0.02, full).contacts == ()
    assert k.throw_step_region(up, 0.02, work).contacts == ("ceiling",)
    one = k.throw_space(areas[:1], 150, height=150, panels=panels[:1])
    assert k.throw_step_region(down, 0.02, one).contacts == ("floor",)


def test_one_screen_region_matches_single_and_empty_region_keeps_integrating() -> None:
    state = k.ThrowState(1, 98, -200, 1000)
    area = k.Rect(0, 0, 200, 120)
    space = k.throw_space([area], 30, height=20)
    bounds = k.throw_bounds(200, 120, 30, height=20)
    single = k.throw_frame(state, 0.03, bounds)
    region = k.throw_frame_region(state, 0.03, space)
    assert region == k.ThrowRegionStepResult(**vars(single), screen=0)
    assert k.throw_step_region(state, 0, k.throw_space([], 150)) == k.ThrowRegionStepResult(
        1, 98, -200, 1000, False, False, None, (), -1
    )


def test_frame_retains_early_collisions_deduplicates_and_stops_at_rest() -> None:
    assert k.throw_substeps(160, 0, 2) == 1
    assert k.throw_substeps(161, 0, 2) == 2
    assert k.throw_substeps(1e8, 0, 0.05) == 64
    assert k.throw_substeps(1000, 0, -0.05) == 1
    bounds = k.ThrowBounds(0, 0, 200, 200)
    slow = k.ThrowState(10, 20, 3, 4)
    assert k.throw_frame(slow, 0.05, bounds) == k.throw_step(slow, 0.05, bounds)
    fast = k.ThrowState(2, 195, -1500, 2000)
    frame = k.throw_frame(fast, 0.05, bounds)
    assert frame.bounced and frame.contacts == ("left", "floor")
    assert frame.hit.edge == "floor"
    assert frame.x > 0 and frame.y < 200
    stopped = k.throw_frame(
        k.ThrowState(1, 199, -500, 500), 0.05, bounds, replace(k.DEFAULT_PHYSICS, restitution=0)
    )
    assert stopped.at_rest and stopped.contacts == ("left", "floor")
    assert (stopped.x, stopped.y) == (0, 200)


def test_region_frame_preserves_outer_floor_and_does_not_bounce_at_seam() -> None:
    areas = (k.Rect(0, 0, 800, 500), k.Rect(0, 500, 800, 500))
    space = k.throw_space(areas, 150, height=150)
    seam = k.throw_frame_region(k.ThrowState(100, 349, 0, 5000), 0.05, space)
    assert seam.y > 500 and seam.screen == 1 and not seam.bounced
    outer = k.throw_frame_region(k.ThrowState(100, 849, 0, 5000), 0.05, space)
    assert outer.y < 850 and outer.screen == 1 and outer.contacts == ("floor",)
    assert outer.hit is not None and outer.hit.speed > 5000


def test_squash_curve_impact_gate_and_score() -> None:
    assert k.landing_squash(0) == k.landing_squash(300) == 0.8
    assert k.landing_squash(-1500) == k.landing_squash(2000) == 0.55
    assert 0.55 < k.landing_squash(1000) < 0.8
    assert k.squash_scale(0) == k.squash_scale(1) == 1
    assert k.squash_scale(0.45) == pytest.approx(0.55)
    assert k.squash_scale(0.225, 0.8) == pytest.approx(0.95)
    assert 1.03 < k.squash_scale(0.77) < 1.12
    assert k.impact_anim_ready(["hit"], True, "idle", 1200)
    for pool, enabled, current, speed in [
        ([], True, "", 1200), (None, True, "", 1200), (["hit"], False, "", 1200),
        (["hit"], True, "hit", 2000), (["hit"], True, "", 1199.99), (["hit"], True, "", nan),
    ]:
        assert not k.impact_anim_ready(pool, enabled, current, speed)
    assert k.SCORE_MIN_SPEED == 400
    assert k.click_score(0, 462) == k.click_score(1000, -1) == 0
    assert k.click_score(1, 462) == 1
    assert k.click_score(450, 462) == 5
    assert k.click_score(450, 231) == 9


@pytest.mark.parametrize(("vx", "vy", "expected"), [
    (0, 0, 0), (1e-8, 0, 90), (-30, 0, -90), (50, -50, 45), (0, 3, 180), (0, -3, 0),
])
def test_flight_tilt_follows_speed_direction(vx: float, vy: float, expected: float) -> None:
    assert k.flight_tilt_deg(vx, vy) == expected


def test_upright_tilt_and_easing() -> None:
    assert k.upright_tilt_deg(0, 0.99) == 0
    assert k.upright_tilt_deg(0, 1400) == 0
    assert k.upright_tilt_deg(1400, 0) == -90
    assert k.upright_tilt_deg(0, -1400) == 180
    assert k.ease_tilt_deg(90, -90, -0.1) == 90
    assert k.ease_tilt_deg(90, 0, 0.1) == pytest.approx(90 * exp(-18 * 0.1))
    assert k.ease_tilt_deg(90, 0, 1) == 0
    assert k.ease_tilt_deg(179, -179, 0.1) < 0


def test_wander_signed_distance_time_windows_and_duration_fallback() -> None:
    plan = k.plan_move(500, 275, 1000, 550, 1, -100, -100, 20, 150, height=150, rng=_Rolls(0.1))
    assert plan == k.MovePlan(0.5, 0.5, 0.4, 0.1)
    assert k.interpolate_move_x(plan, 2, 8, 2, 2) == 0.5
    assert k.interpolate_move_x(plan, 4, 8, 2, 2) == 0.45
    assert k.interpolate_move_x(plan, 6, 8, 2, 2) == 0.4
    assert k.interpolate_move_x(plan, 5.045, nan) == 0.45
    assert k.interpolate_move_x(plan, nan, 8) == 0.5
    assert k.interpolate_move_x(plan, 2.025, 4.05, 2, 2) == pytest.approx(0.475)
    assert k.interpolate_move_x(plan, 1, 2, 1, 1) == 0.5


def test_wander_accepts_body_across_seam_and_rejects_holes_or_screen_lock() -> None:
    left, right = k.Rect(0, 0, 500, 500), k.Rect(500, 100, 500, 300)
    plan = k.plan_move(420, 250, 1000, 500, 1, 80, 100, 5, 150, areas=[left, right], rng=_Rolls(0))
    assert plan.target_ratio == 0.5
    assert k.plan_move(420, 250, 1000, 500, 1, 80, 100, 5, 150, areas=[left], rng=_Rolls(0)) is None
    assert k.plan_move(420, 80, 1000, 500, 1, 80, 100, 5, 150, areas=[left, right], rng=_Rolls(0)) is None
    assert k.plan_move(90, 100, 1000, 500, -1, 30, 30, 5, 150, rng=_Rolls(0)) is None
    assert k.plan_move(90, 100, 1000, 500, -1, 30, 30, 5, 150, side_allow=20, rng=_Rolls(0)).target_ratio == 0.06


@pytest.mark.parametrize(("corner", "expected"), [
    ("top-left", (-270, -90)), ("top-right", (20, -90)),
    ("bottom-left", (-270, 90)), ("bottom-right", (20, 90)),
])
def test_anchor_uses_selected_work_area_and_box_dimensions(corner: str, expected: tuple[int, int]) -> None:
    area = k.Rect(-300, -100, 500, 350)
    assert k.anchor_pixel(corner, 30, 10, 150, 1000, 800, height=150, area=area) == expected
    assert k.anchor_pixel("bottom-right", 30, 10, 150, 1000, 800) == (820, 800 - 150 * 9 / 16 - 10)


def test_position_command_clamps_center_and_moves_in_pixel_space() -> None:
    areas = [k.Rect(0, 0, 500, 500), k.Rect(500, 100, 500, 400)]
    origin = k.Point(25, 10)
    assert k.plan_position_move(origin, 0.7, 0, 1000, 500, 150, dragging=True) is None
    for mode in ("instant", "line"):
        plan = k.plan_position_move(origin, 0.7, 0, 1000, 500, 150, 150, areas=areas, mode=mode)
        assert plan.target == (625, 25)
        assert plan.target_ratio == (0.7, 0.2)
        assert plan.initial_state() == k.PositionMoveState(625, 25, done=True)
    plan = k.plan_position_move(origin, 0.8, 0.8, 1000, 500, 150, 150, mode="line", duration_ms=1000)
    middle = k.step_position_move(plan, plan.initial_state(), 250)
    assert middle == k.PositionMoveState(200, 88.75, elapsed_ms=250)
    end = k.step_position_move(plan, middle, 1000)
    assert (end.x, end.y) == plan.target
    assert end.done and k.step_position_move(plan, end, 20) is end


def test_spring_position_command_uses_step_cap_and_snaps_at_convergence() -> None:
    plan = k.plan_position_move(k.Point(0, 0), 0.7, 0.8, 800, 500, 150, 150)
    initial = plan.initial_state()
    capped = k.step_position_move(plan, initial, 1000)
    extra_power = k.step_position_move(plan, initial, 1000, power=2)
    assert capped.vx == k.spring_step(0, 0, plan.target.x, 1 / 30)
    assert extra_power.vx == 2 * capped.vx
    assert hypot(capped.x, capped.y) < hypot(*plan.target)
    state = initial
    for _ in range(300):
        state = k.step_position_move(plan, state, 1000 / 60)
        if state.done:
            break
    assert state.done and (state.x, state.y) == plan.target


def test_window_fit_pinning_reach_small_area_and_deduplication() -> None:
    area = k.Rect(0, 0, 800, 600)
    args = (-100, 550, 210, 190, 150, 150, 20, 30)
    assert k.fit_window_in_area(*args) == k.WindowFit(-120, 520, 20, 30)
    assert k.fit_window_in_area(*args, area=area) == k.WindowFit(0, 410, 0, 40)
    fit = k.fit_window_in_area(*args, area=area, reach=k.ReachInset(left=60, bottom=130))
    assert fit == k.WindowFit(0, 410, -60, 140)
    assert k.window_fit_key(fit, 210, 190) == "0,410,210,190,-60,140"
    assert k.window_fit_key(replace(fit, offset_x=-59), 210, 190) != k.window_fit_key(fit, 210, 190)
    assert k.window_fit_key(k.WindowFit(-0.0, 1e-6, 1e-7, 1e21), 150.0, 150) == "0,0.000001,150,150,1e-7,1e+21"
    panel = k.Rect(-20, -30, 100, 100)
    assert k.fit_window_in_area(*args, area=area, pin=panel) == k.WindowFit(-20, -30, -80, 580)
    assert k.fit_window_in_area(*args, area=panel) == k.WindowFit(-20, -30, 0, 0)


@pytest.mark.parametrize(("roll", "kind", "fixed_kind"), [
    (0.0, "idle", "idle"), (0.0999, "idle", "idle"), (0.10, "turn", "action"),
    (0.15, "move", "action"), (0.1999, "move", "action"), (0.2, "action", "action"),
])
def test_weight_roll_paths_and_fixed_semantics(roll: float, kind: str, fixed_kind: str) -> None:
    assert k.roll_kind(roll) == kind
    assert k.roll_kind(roll, fixed_enabled=True) == fixed_kind


def test_weight_clamping_and_parsing() -> None:
    assert k.action_percent(k.DEFAULT_WEIGHTS) == 80
    assert k.action_percent(k.Weights(100, 5, 10)) == 0
    assert k.with_weight(k.DEFAULT_WEIGHTS, "idle", 99) == k.Weights(90, 5, 5)
    assert k.with_weight(k.DEFAULT_WEIGHTS, "turn", 6.5) == k.Weights(10, 7, 5)
    assert k.with_weight(k.DEFAULT_WEIGHTS, "move", nan) == k.Weights(10, 5, 0)
    assert k.with_weight(k.Weights(101, 0, 0), "turn", 1) == k.Weights(101, 0, 0)
    assert k.parse_weights({"idle": "10.5", "turn": 5, "move": 0}) == k.Weights(10.5, 5, 0)
    assert k.parse_weights({"idle": [], "turn": None, "move": True}) == k.Weights(0, 0, 1)
    assert k.parse_weights({"idle": 100, "turn": 50, "move": 5}) == k.Weights(100, 50, 5)
    for invalid in (None, [], {"idle": 10, "turn": 5}, {"idle": -1, "turn": 5, "move": 5},
                    {"idle": 10, "turn": inf, "move": 5}, {"idle": 10, "turn": "bad", "move": 5}):
        assert k.parse_weights(invalid) is None


def test_category_weights_no_mirror_fallback_and_repeat_avoidance() -> None:
    text = k.Category("text", 80, ("text-a", "text-b"), no_mirror=True)
    play = k.Category("play", 20, ("play-a", "play-b"))
    empty = k.Category("empty", 900, ())
    assert k.pick_weighted_category([empty, text, play], "left", _Rolls(0.8)) == text
    assert k.pick_weighted_category([empty, text, play], "left", _Rolls(0.801)) == play
    assert k.pick_weighted_category([empty, text, play], "right", _Rolls(0)) == play
    assert k.pick_weighted_category([empty, text], "right", _Rolls(0.2)) == text
    assert k.pick_weighted_category([empty], "left", _Rolls()) is None
    assert k.pick_category_action([text, play], [], "right", "play-b", _Rolls(0.3, 0.8)) == ("play", "play-a")
    assert k.pick_category_action([], ["rest"], "left", "rest", _Rolls(0.9)) == ("FALLBACK", "rest")
    assert k.pick([], rng=_Rolls()) is None


def test_sleep_machine_keeps_one_set_and_recovers_loop_after_override() -> None:
    sleep = k.SleepMachine()
    selected = k.SleepSet("start", "loop", "end")
    assert sleep.consume_ended() is None and sleep.phase is None
    assert sleep.apply(selected) == k.BehaviorCue("sleep", "start")
    assert sleep.apply(k.SleepSet("other", "other", "other")) is None
    assert sleep.consume_ended() == k.BehaviorCue("sleep", "loop", once=False)
    assert sleep.consume_ended() == k.BehaviorCue("sleep", "loop", once=False)
    assert sleep.apply(None) == k.BehaviorCue("sleep", "end")
    assert sleep.apply(None) is None and sleep.sleeping
    assert sleep.consume_ended() is None and not sleep.sleeping
    assert sleep.apply(selected).animation == "start"
    assert sleep.apply(None) is None and not sleep.sleeping
    assert sleep.consume_ended() is None


def test_behavior_turns_on_completion_then_moves_in_new_facing() -> None:
    planned = []

    def move_allowed(name: str, facing: str) -> bool:
        planned.append((name, facing))
        return True

    engine = k.PetBehaviorEngine(
        idle=["rest"], turn=["turn"], move=["walk"], move_allowed=move_allowed,
        categories=[k.Category("small", 10, ("action",))],
        rng=_Rolls(0.12, 0, 0.16, 0, 0.7, 0, 0, 0.01, 0),
    )
    turn = engine.pick_next()
    assert turn.kind == "turn" and engine.facing == "left"
    walk = engine.animation_ended(turn.sequence)
    assert walk.kind == "move" and engine.facing == "right"
    assert planned == [("walk", "right")]
    assert engine.animation_ended(turn.sequence) is None and engine.current == walk
    action = engine.animation_ended(walk.sequence)
    assert (action.kind, action.animation, action.category_id) == ("action", "action", "small")
    assert engine.animation_ended(action.sequence).animation == "rest"


def test_behavior_fixed_and_blocked_move_fall_back_to_action() -> None:
    category = k.Category("play", 10, ("act",))
    fixed = k.PetBehaviorEngine(
        turn=["turn"], move=["walk"], categories=[category], fixed_enabled=True,
        rng=_Rolls(0.12, 0, 0),
    )
    assert fixed.pick_next().kind == "action"
    assert fixed.facing == "left"
    blocked = k.PetBehaviorEngine(
        move=["walk"], categories=[category], move_allowed=lambda *_: False,
        rng=_Rolls(0.17, 0, 0, 0),
    )
    assert blocked.pick_next().animation == "act"


def test_behavior_sleep_refuses_notifications_and_wakes_after_loop() -> None:
    poses = [k.SleepSet("sit-start", "sit-loop", "sit-end"), k.SleepSet("lie-start", "lie-loop", "lie-end")]
    engine = k.PetBehaviorEngine(
        idle=["rest"], drag=["drag"], impacts=["impact"], sleep_sets=poses, weights=k.Weights(100, 0, 0),
        rng=_Rolls(0.75, 0, 0.9, 0, 0, 0),
    )
    start = engine.enter_sleep()
    assert start.animation == "lie-start" and start.once and start.text == k.DEFAULT_SLEEP_START_TEXTS[0]
    assert engine.pick_next() is None and engine.enter_sleep() is None
    assert engine.impact(4000) is None
    refuse = engine.notify("requested")
    assert refuse.kind == "refuse" and refuse.text == k.DEFAULT_SLEEP_REFUSE_TEXTS[2]
    assert engine.current == start
    assert engine.begin_drag() is None and engine.dragging
    loop = engine.animation_ended(start.sequence)
    assert loop.animation == "lie-loop" and not loop.once
    assert engine.end_drag() is None
    end = engine.click()
    assert end.animation == "lie-end" and end.once and end.text == k.DEFAULT_SLEEP_END_TEXTS[0]
    assert engine.sleeping and engine.wake() is None
    assert engine.animation_ended(end.sequence).animation == "rest"
    assert not engine.sleeping


def test_behavior_sleep_start_interruption_and_drag_click_impact_notify_overrides() -> None:
    engine = k.PetBehaviorEngine(
        idle=["idle"], clicks=["click"], drag=["drag"], impacts=["hit"], notifications=["notify"],
        sleep_sets=[k.SleepSet("start", "loop", "end")], rng=random.Random(7),
    )
    start = engine.enter_sleep()
    click = engine.click()
    assert click.animation == "click" and not engine.sleeping
    assert engine.animation_ended(start.sequence) is None
    assert engine.animation_ended(click.sequence).animation == "idle"
    drag = engine.begin_drag()
    assert drag.animation == "drag" and engine.dragging
    assert engine.pick_next() is None and engine.click() is None
    assert engine.animation_ended(drag.sequence) is None
    assert engine.end_drag().animation == "idle" and not engine.dragging
    assert engine.impact(1199) is None
    impact = engine.impact(1200)
    assert impact.animation == "hit" and engine.impact(5000) is None
    assert engine.animation_ended(impact.sequence).animation == "idle"
    notify = engine.notify("message")
    assert notify.animation == "notify" and notify.text == "message"
    assert engine.animation_ended(notify.sequence).animation == "idle"


def test_behavior_freeze_blocks_autonomy_and_allows_explicit_notify_or_user_takeover() -> None:
    engine = k.PetBehaviorEngine(
        idle=["idle"], turn=["turn"], clicks=["click"], notifications=["notify"],
        weights=k.Weights(0, 100, 0), rng=random.Random(1),
    )
    turn = engine.pick_next()
    assert engine.set_frozen(True) is None and engine.current == turn
    assert engine.animation_ended(turn.sequence) is None and engine.facing == "left"
    assert engine.pick_next() is None and engine.notify("auto") is None
    explicit = engine.notify("manual", explicit=True)
    assert explicit.animation == "notify" and engine.animation_ended(explicit.sequence) is None
    assert engine.set_frozen(False).animation == "idle"
    assert engine.set_frozen(False) is None
    engine.set_frozen(True)
    assert engine.click().animation == "click" and not engine.frozen
    sleep = engine.enter_sleep(k.SleepSet("start", "loop", "end"))
    engine.animation_ended(sleep.sequence)
    engine.set_frozen(True)
    restored = engine.set_frozen(False)
    assert restored.animation == "loop" and not restored.once


def test_behavior_empty_pools_and_disabled_impacts() -> None:
    engine = k.PetBehaviorEngine(
        impacts=["hit"], physics=replace(k.DEFAULT_PHYSICS, impact_anim_enabled=False), rng=random.Random(42),
    )
    assert engine.pick_next() is None
    assert engine.enter_sleep() is None
    assert engine.click() is None
    assert engine.impact(5000) is None
    assert engine.notify("text") == k.BehaviorCue("notify", text="text")
