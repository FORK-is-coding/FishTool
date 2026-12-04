"""Qt-free adapter from FishTool flight state to dsh-pet physics."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from math import hypot, isnan
from typing import Sequence

from .dsh_kernel.constants import DEAD_ZONE_SPEED, MAX_STEP_DT, MAX_THROW_SPEED
from .dsh_kernel.displays import Rect, clamp_point_in_rect
from .dsh_kernel.physics import (
    ContactEdge, DragSample, PhysicsParams, ThrowBounds, ThrowHit, ThrowSpace, ThrowState,
    estimate_release_velocity, soft_clamp_speed, throw_frame, throw_frame_region,
)

Sample = tuple[float, float, float]
Bounds = tuple[float, float, float, float]


@dataclass(frozen=True)
class InertiaConfig(PhysicsParams):
    max_flight_s: float = 15.0

    def to_physics_params(self) -> PhysicsParams:
        data = asdict(self)
        data.pop("max_flight_s", None)
        return PhysicsParams(**data)


DEFAULT_CONFIG = InertiaConfig()


@dataclass(frozen=True)
class FlightState(ThrowState):
    elapsed: float = 0.0
    hit: ThrowHit | None = None
    contacts: tuple[ContactEdge, ...] = ()

    @property
    def speed(self) -> float:
        return hypot(self.vx, self.vy)


def sample_velocity(
    samples: Sequence[Sample | DragSample], release_ms: float, config: InertiaConfig = DEFAULT_CONFIG,
) -> tuple[float, float] | None:
    trail = [item if isinstance(item, DragSample) else DragSample(*item) for item in samples]
    return estimate_release_velocity(trail, release_ms, config)


def should_throw(vx: float, vy: float, config: InertiaConfig = DEFAULT_CONFIG) -> bool:
    # The release gate in the kernel uses a fixed threshold after applying throw power.
    return hypot(vx, vy) >= DEAD_ZONE_SPEED


def clamp_speed(vx: float, vy: float, limit: float = MAX_THROW_SPEED) -> tuple[float, float]:
    speed = hypot(vx, vy)
    if speed == 0 or limit <= 0:
        return 0.0, 0.0
    softened = soft_clamp_speed(speed * (MAX_THROW_SPEED / limit)) * (limit / MAX_THROW_SPEED)
    return vx * (softened / speed), vy * (softened / speed)


def normalize_bounds(bounds: Bounds) -> Bounds:
    left, top, right, bottom = bounds
    return left, top, max(left, right), max(top, bottom)


def settle_into_bounds(x: float, y: float, bounds: Bounds) -> tuple[float, float]:
    left, top, right, bottom = normalize_bounds(bounds)
    return clamp_point_in_rect(Rect(left, top, right - left + 1, bottom - top + 1), x, y)


def step_flight(
    state: FlightState,
    dt: float,
    bounds: Bounds | ThrowBounds | ThrowSpace,
    config: PhysicsParams = DEFAULT_CONFIG,
    *,
    lock_screen: int = -1,
) -> tuple[FlightState, bool]:
    step = 0.0 if isnan(dt) else max(0.0, min(dt, MAX_STEP_DT))
    if step == 0:
        return FlightState(state.x, state.y, state.vx, state.vy, state.elapsed), False
    if isinstance(bounds, ThrowSpace):
        frame = throw_frame_region(state, step, bounds, config, lock_screen)
    else:
        limits = bounds if isinstance(bounds, ThrowBounds) else ThrowBounds(*normalize_bounds(bounds))
        frame = throw_frame(state, step, limits, config)
    elapsed = state.elapsed + step
    max_flight_s = getattr(config, "max_flight_s", DEFAULT_CONFIG.max_flight_s)
    finished = frame.at_rest or (max_flight_s > 0 and elapsed >= max_flight_s)
    vx, vy = (0.0, 0.0) if finished else (frame.vx, frame.vy)
    return FlightState(frame.x, frame.y, vx, vy, elapsed, frame.hit, frame.contacts), finished
