"""显示器工作区的矩形、并集与坐标换算。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import inf
from typing import NamedTuple


class Point(NamedTuple):
    """屏幕坐标中的二维点。"""

    x: float
    y: float


@dataclass(frozen=True)
class Rect:
    """左上角与尺寸，右缘和下缘不含在区域内。"""

    x: float
    y: float
    width: float
    height: float


def rect_right(rect: Rect) -> float:
    """返回矩形右缘。"""
    return rect.x + rect.width


def rect_bottom(rect: Rect) -> float:
    """返回矩形下缘。"""
    return rect.y + rect.height


def bounding_rect(rects: Sequence[Rect]) -> Rect:
    """返回所有工作区的外接矩形，空列表返回零矩形。"""
    if not rects:
        return Rect(0, 0, 0, 0)
    x = min(rect.x for rect in rects)
    y = min(rect.y for rect in rects)
    return Rect(x, y, max(map(rect_right, rects)) - x, max(map(rect_bottom, rects)) - y)


def point_in_rect(rect: Rect, x: float, y: float) -> bool:
    """判断坐标是否落在半开矩形内。"""
    return rect.x <= x < rect_right(rect) and rect.y <= y < rect_bottom(rect)


def rect_at_point(rects: Sequence[Rect], x: float, y: float) -> Rect | None:
    """返回第一个覆盖坐标的工作区。"""
    index = index_at_point(rects, x, y)
    return rects[index] if index >= 0 else None


def index_at_point(rects: Sequence[Rect], x: float, y: float) -> int:
    """返回第一个覆盖坐标的下标，无覆盖时返回 −1。"""
    for index, rect in enumerate(rects):
        if point_in_rect(rect, x, y):
            return index
    return -1


def dist_to_rect_sq(rect: Rect, x: float, y: float) -> float:
    """返回点到矩形的最短距离平方。"""
    dx = max(rect.x - x, 0, x - rect_right(rect))
    dy = max(rect.y - y, 0, y - rect_bottom(rect))
    return dx * dx + dy * dy


def nearest_index(rects: Sequence[Rect], x: float, y: float) -> int:
    """返回距离最近的工作区下标，等距时取第一块。"""
    nearest = -1
    best_distance = inf
    for index, rect in enumerate(rects):
        distance = dist_to_rect_sq(rect, x, y)
        if distance < best_distance:
            nearest = index
            best_distance = distance
    return nearest


def resolve_rect(rects: Sequence[Rect], x: float, y: float) -> Rect | None:
    """优先返回覆盖坐标的工作区，空洞中取最近工作区。"""
    index = index_at_point(rects, x, y)
    if index < 0:
        index = nearest_index(rects, x, y)
    return rects[index] if index >= 0 else None


def clamp_point_in_rect(rect: Rect, x: float, y: float) -> Point:
    """把坐标夹进工作区，右缘和下缘留一像素。"""
    return Point(
        min(max(x, rect.x), rect_right(rect) - 1),
        min(max(y, rect.y), rect_bottom(rect) - 1),
    )


def clamp_point_to_region(rects: Sequence[Rect], x: float, y: float) -> Point:
    """保留并集内的点，将空洞中的点夹进最近工作区。"""
    if index_at_point(rects, x, y) >= 0:
        return Point(x, y)
    index = nearest_index(rects, x, y)
    return clamp_point_in_rect(rects[index], x, y) if index >= 0 else Point(x, y)


def rebase_center(
    center: Point, from_view: Point, to_view: Point, areas: Sequence[Rect]
) -> Point:
    """保留宠物中心的世界坐标，再按新工作区调整空洞中的点。"""
    return clamp_point_to_region(
        areas, center.x + from_view.x - to_view.x, center.y + from_view.y - to_view.y
    )


def region_area(rects: Sequence[Rect]) -> float:
    """累计工作区面积，重叠部分会重复计入。"""
    return sum(rect.width * rect.height for rect in rects)


def region_hole_ratio(rects: Sequence[Rect]) -> float:
    """返回外接矩形的空洞占比，工作区互不重叠时精确。"""
    hull = bounding_rect(rects)
    area = hull.width * hull.height
    return max(0, 1 - region_area(rects) / area) if area > 0 else 0


def translate_rects(rects: Sequence[Rect], dx: float, dy: float) -> list[Rect]:
    """统一平移工作区，保留各自尺寸与次序。"""
    return [Rect(rect.x + dx, rect.y + dy, rect.width, rect.height) for rect in rects]
