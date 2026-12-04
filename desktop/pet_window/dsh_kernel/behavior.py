"""动画权重、睡眠阶段与桌宠行为的决策状态机。"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from math import floor, isfinite, nan
from typing import Literal, NamedTuple, TypeVar

from .constants import DEFAULT_SLEEP_END_TEXTS, DEFAULT_SLEEP_REFUSE_TEXTS, DEFAULT_SLEEP_START_TEXTS
from .physics import DEFAULT_PHYSICS, PhysicsParams, impact_anim_ready

Facing = Literal["left", "right"]
RollKind = Literal["idle", "turn", "move", "action"]
SleepPhase = Literal["start", "loop", "end"]
BehaviorKind = RollKind | Literal["drag", "click", "impact", "notify", "sleep", "refuse"]
WeightKey = Literal["idle", "turn", "move"]
WEIGHT_KEYS = ("idle", "turn", "move")
WEIGHTS_TOTAL = 100


@dataclass(frozen=True)
class Weights:
    """待机、转向与移动的百分比权重，随机动作使用余量。"""

    idle: float = 10
    turn: float = 5
    move: float = 5


DEFAULT_WEIGHTS = Weights()


def action_percent(weights: Weights) -> float:
    """计算留给随机动作的百分比。"""
    return max(0, WEIGHTS_TOTAL - weights.idle - weights.turn - weights.move)


def with_weight(weights: Weights, key: WeightKey, value: float) -> Weights:
    """更新一项权重，按半进位取整，并给其他项保留原配额。"""
    others = weights.idle + weights.turn + weights.move - getattr(weights, key)
    rounded = 0
    if isfinite(value):
        bottom = floor(value)
        rounded = bottom + int(value - bottom >= 0.5)
    return replace(weights, **{key: min(max(rounded, 0), max(0, WEIGHTS_TOTAL - others))})


def _array_number_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ",".join(map(_array_number_text, value))
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def _weight_number(value: object) -> float:
    # 权重解析沿用成品配置的 Number() 转换，缺字段由调用方单独判断。
    if value is None:
        return 0
    if isinstance(value, list):
        value = _array_number_text(value)
    try:
        if isinstance(value, str):
            value = value.strip().strip("\ufeff").strip()
            if not value:
                return 0
            if "_" in value:
                return nan
            if value.lower().startswith(("0x", "0b", "0o")):
                return float(int(value, 0))
        if isinstance(value, (int, float, str)):
            return float(value)
    except (ValueError, OverflowError):
        return nan
    return nan


def parse_weights(raw: object) -> Weights | None:
    """仅在三项权重都能转换为非负有限数时采用配置。"""
    if not isinstance(raw, Mapping) or not all(key in raw for key in WEIGHT_KEYS):
        return None
    idle, turn, move = (_weight_number(raw[key]) for key in WEIGHT_KEYS)
    if any(not isfinite(value) or value < 0 for value in (idle, turn, move)):
        return None
    return Weights(idle, turn, move)


@dataclass(frozen=True)
class Category:
    """带权重的动作分类，可要求动作不被镜像。"""

    id: str
    weight: float
    actions: Sequence[str]
    no_mirror: bool = False


class CategoryAction(NamedTuple):
    """抽中的分类及动画名，空池时动画名为空。"""

    id: str
    name: str | None


def roll_kind(roll: float, weights: Weights = DEFAULT_WEIGHTS, fixed_enabled: bool = False) -> RollKind:
    """把均匀随机数映射到自主动画类型，固定时将转向和移动的份额归给动作。"""
    turn = 0 if fixed_enabled else weights.turn
    move = 0 if fixed_enabled else weights.move
    if roll < weights.idle / WEIGHTS_TOTAL:
        return "idle"
    if roll < (weights.idle + turn) / WEIGHTS_TOTAL:
        return "turn"
    if roll < (weights.idle + turn + move) / WEIGHTS_TOTAL:
        return "move"
    return "action"


_Item = TypeVar("_Item")


def pick(pool: Sequence[_Item], exclude: _Item | None = None, rng: random.Random | None = None) -> _Item | None:
    """等概率抽取一项，尽量避开上一项，空池时返回空值。"""
    source = ([item for item in pool if item != exclude] if exclude else pool) or pool
    if not source:
        return None
    roll = rng.random() if rng is not None else random.random()
    return source[floor(roll * len(source))]


def pick_weighted_category(
    categories: Sequence[Category], facing: Facing, rng: random.Random | None = None
) -> Category | None:
    """从非空分类按权重抽取，朝右时优先只考虑可镜像分类。"""
    populated = [category for category in categories if category.actions]
    eligible = [category for category in populated if not (category.no_mirror and facing == "right")]
    eligible = eligible or populated
    if not eligible:
        return None
    roll = rng.random() if rng is not None else random.random()
    remaining = roll * (sum(category.weight for category in eligible) or 1)
    for category in eligible:
        remaining -= category.weight
        if remaining <= 0:
            return category
    return eligible[-1]


def pick_category_action(
    categories: Sequence[Category],
    idle_pool: Sequence[str],
    facing: Facing,
    current: str | None,
    rng: random.Random | None = None,
) -> CategoryAction:
    """从抽中的分类选动作，无分类时从待机池选。"""
    category = pick_weighted_category(categories, facing, rng)
    if category is None:
        return CategoryAction("FALLBACK", pick(idle_pool, current, rng))
    return CategoryAction(category.id, pick(category.actions, current, rng))


@dataclass(frozen=True)
class SleepSet:
    """一次睡眠选定的三段动画名。"""

    start: str
    loop: str
    end: str


@dataclass(frozen=True)
class BehaviorCue:
    """一次行为输出，文本可单独显示，序号用于识别当前播放的回执。"""

    kind: BehaviorKind
    animation: str | None = None
    once: bool = True
    text: str | None = None
    category_id: str | None = None
    sequence: int | None = None


class SleepMachine:
    """管理同一套睡眠动画的入睡、循环与醒来阶段。"""

    def __init__(self) -> None:
        self._phase: SleepPhase | None = None
        self._set: SleepSet | None = None

    @property
    def phase(self) -> SleepPhase | None:
        """返回当前阶段，醒着时为空。"""
        return self._phase

    @property
    def sleeping(self) -> bool:
        """睡眠包括入睡和醒来过渡。"""
        return self._phase is not None

    def current_cue(self) -> BehaviorCue | None:
        """返回当前睡眠阶段的播放提示。"""
        if self._set is None or self._phase is None:
            return None
        return BehaviorCue("sleep", getattr(self._set, self._phase), once=self._phase != "loop")

    def apply(self, sleep_set: SleepSet | None) -> BehaviorCue | None:
        """应用入睡或醒来请求，入睡途中叫醒时直接取消。"""
        if sleep_set is not None:
            if self.sleeping:
                return None
            self._set, self._phase = sleep_set, "start"
        elif self._phase == "start":
            self._set = self._phase = None
        elif self._phase == "loop":
            self._phase = "end"
        else:
            return None
        return self.current_cue()

    def consume_ended(self) -> BehaviorCue | None:
        """入睡完成后进循环，醒来完成后清除状态，循环被打断时恢复睡姿。"""
        if self._phase == "start":
            self._phase = "loop"
        elif self._phase == "end":
            self._set = self._phase = None
        return self.current_cue()


class PetBehaviorEngine:
    """由输入事件和播放回执推进的桌宠行为状态机。"""

    def __init__(
        self,
        *,
        idle: Sequence[str] = (),
        turn: Sequence[str] = (),
        move: Sequence[str] = (),
        categories: Sequence[Category] = (),
        clicks: Sequence[str] = (),
        drag: Sequence[str] = (),
        impacts: Sequence[str] = (),
        notifications: Sequence[str] = (),
        sleep_sets: Sequence[SleepSet] = (),
        sleep_start_texts: Sequence[str] = DEFAULT_SLEEP_START_TEXTS,
        sleep_end_texts: Sequence[str] = DEFAULT_SLEEP_END_TEXTS,
        sleep_refuse_texts: Sequence[str] = DEFAULT_SLEEP_REFUSE_TEXTS,
        weights: Weights = DEFAULT_WEIGHTS,
        physics: PhysicsParams = DEFAULT_PHYSICS,
        facing: Facing = "left",
        fixed_enabled: bool = False,
        move_allowed: Callable[[str, Facing], bool] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._pools = {
            "idle": tuple(idle),
            "turn": tuple(turn),
            "move": tuple(move),
            "click": tuple(clicks),
            "drag": tuple(drag),
            "impact": tuple(impacts),
            "notify": tuple(notifications),
        }
        self._categories = tuple(categories)
        self._sleep_sets = tuple(sleep_sets)
        self._sleep_start_texts = tuple(sleep_start_texts)
        self._sleep_end_texts = tuple(sleep_end_texts)
        self._sleep_refuse_texts = tuple(sleep_refuse_texts)
        self._move_allowed = move_allowed
        self._rng = rng if rng is not None else random.Random()
        self._sequence = 0
        self._last_animation: str | None = None
        self.weights = weights
        self.physics = physics
        self.facing = facing
        self.fixed_enabled = fixed_enabled
        self.frozen = False
        self.dragging = False
        self.current: BehaviorCue | None = None
        self.sleep = SleepMachine()

    @property
    def sleeping(self) -> bool:
        """返回当前是否处于睡眠动画链。"""
        return self.sleep.sleeping

    def _emit(self, cue: BehaviorCue) -> BehaviorCue | None:
        if cue.animation is None:
            return cue if cue.text is not None else None
        self._sequence += 1
        self._last_animation = cue.animation
        self.current = replace(cue, sequence=self._sequence)
        return self.current

    def _play_pool(self, kind: BehaviorKind, *, avoid_repeat: bool = True, text: str | None = None) -> BehaviorCue | None:
        previous = self._last_animation if avoid_repeat else None
        name = pick(self._pools[kind], previous, self._rng)
        return self._emit(BehaviorCue(kind, name, text=text))

    def pick_next(self) -> BehaviorCue | None:
        """从自主动画链抽取下一段，移动落点不可达时回退到分类动作。"""
        if self.frozen or self.sleeping or self.dragging:
            return None
        kind = roll_kind(self._rng.random(), self.weights, self.fixed_enabled)
        if kind in ("idle", "turn") and self._pools[kind]:
            return self._play_pool(kind)
        if kind == "move":
            name = pick(self._pools["move"], rng=self._rng)
            if name is not None and (self._move_allowed is None or self._move_allowed(name, self.facing)):
                return self._emit(BehaviorCue("move", name))
        action = pick_category_action(
            self._categories, self._pools["idle"], self.facing, self._last_animation, self._rng
        )
        return self._emit(BehaviorCue("action", action.name, category_id=action.id))

    def animation_ended(self, sequence: int | None = None) -> BehaviorCue | None:
        """处理前台播放回执，忽略已经被接管的旧播放回执。"""
        if self.frozen or (sequence is not None and (self.current is None or sequence != self.current.sequence)):
            return None
        previous, self.current = self.current, None
        if self.sleeping:
            cue = self.sleep.consume_ended()
            return self._emit(cue) if cue is not None else self.pick_next()
        if self.dragging:
            return None
        if previous is not None:
            if previous.kind == "turn":
                self.facing = "right" if self.facing == "left" else "left"
            if previous.kind in ("drag", "click", "impact", "notify"):
                return self._play_pool("idle")
        return self.pick_next()

    def enter_sleep(self, sleep_set: SleepSet | None = None) -> BehaviorCue | None:
        """选定一整套睡眠动画，开始播放入睡过渡。"""
        if self.frozen or self.sleeping:
            return None
        chosen = sleep_set if sleep_set is not None else pick(self._sleep_sets, rng=self._rng)
        if chosen is None:
            return None
        cue = self.sleep.apply(chosen)
        if cue is None:
            return None
        return self._emit(replace(cue, text=pick(self._sleep_start_texts, rng=self._rng)))

    def wake(self) -> BehaviorCue | None:
        """从睡眠循环进入醒来过渡，入睡途中只取消睡眠。"""
        if self.sleep.phase not in ("start", "loop"):
            return None
        cue = self.sleep.apply(None)
        text = pick(self._sleep_end_texts, rng=self._rng)
        return self._emit(replace(cue or BehaviorCue("sleep"), text=text))

    def refuse_while_sleeping(self) -> BehaviorCue | None:
        """睡眠期间按配置抽取拒绝台词，维持当前睡姿。"""
        if not self.sleeping:
            return None
        return self._emit(BehaviorCue("refuse", text=pick(self._sleep_refuse_texts, rng=self._rng)))

    def click(self) -> BehaviorCue | None:
        """用户点击解除占用锁，叫醒宠物或播放点击回应。"""
        if self.dragging:
            return None
        resumed = self.set_frozen(False)
        if self.sleeping:
            during_start = self.sleep.phase == "start"
            cue = self.wake()
            if during_start:
                return self._play_pool("click", avoid_repeat=False, text=cue.text if cue is not None else None)
            return cue or resumed
        return self._play_pool("click", avoid_repeat=False) or resumed

    def begin_drag(self) -> BehaviorCue | None:
        """用户开始拖拽，睡眠期间维持原有动画。"""
        if self.dragging:
            return None
        resumed = self.set_frozen(False)
        self.dragging = True
        if self.sleeping:
            return resumed
        return self._play_pool("drag", avoid_repeat=False) or resumed

    def end_drag(self) -> BehaviorCue | None:
        """结束拖拽，醒着时先回待机，再由播放回执接回自主链。"""
        if not self.dragging:
            return None
        self.dragging = False
        if self.sleeping or self.frozen:
            return None
        return self._play_pool("idle")

    def impact(self, speed: float) -> BehaviorCue | None:
        """在满足速度与重播门槛时播放撞击回应。"""
        current = self.current.animation if self.current is not None else None
        enabled = self.physics.impact_anim_enabled and not (self.sleeping or self.frozen or self.dragging)
        if not impact_anim_ready(self._pools["impact"], enabled, current, speed):
            return None
        return self._play_pool("impact", avoid_repeat=False)

    def notify(self, text: str | None = None, *, explicit: bool = False) -> BehaviorCue | None:
        """触发通知，自动通知受占用锁限制，睡眠中返回拒绝气泡。"""
        if self.dragging or (self.frozen and not explicit):
            return None
        if self.sleeping:
            return self.refuse_while_sleeping()
        return self._play_pool("notify", text=text)

    def set_frozen(self, frozen: bool) -> BehaviorCue | None:
        """设置占用锁，解冻时恢复睡姿或播放一段待机。"""
        if self.frozen == frozen:
            return None
        self.frozen = frozen
        if frozen:
            return None
        cue = self.sleep.current_cue()
        if cue is not None:
            return self._emit(cue)
        return None if self.dragging else self._play_pool("idle")
