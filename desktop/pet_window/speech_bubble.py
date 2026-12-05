"""桌宠聊天气泡悬浮窗：圆润白底、自适应小尖角、跟宠定位与轻弹入场。"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
from math import ceil
import re

from PySide6.QtCore import (
    QEasingCurve,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QTextDocument
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from desktop.ui_theme import TOKENS

#: 气泡外圈阴影留白（确保柔和投影不被窗口边缘裁切）。
SHADOW_LEFT = 10
SHADOW_RIGHT = 10
SHADOW_TOP = 8
SHADOW_BOTTOM = 12

#: 说话小尖角尺寸与圆角半径。
TAIL_HEIGHT = 10
TAIL_HALF_WIDTH = 8
BUBBLE_RADIUS = 15.0

#: 气泡内边距与文本宽度约束。
PAD_X = 14
PAD_Y = 9
MIN_TEXT_WIDTH = 44
MAX_TEXT_WIDTH = 236
ALERT_ACCENT_PAD = 10

#: 气泡在桌宠头顶的轻微叠入比例（贴合 dsh-pet 16:9 画布顶部的透明留白）。
HEAD_OVERLAP_RATIO = 0.08
FOOT_OVERLAP_RATIO = 0.04
SCREEN_MARGIN = 8
POP_OFFSET_PX = 8
POP_DURATION_MS = 180


_RICH_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")


def _is_rich_text(text: str) -> bool:
    return bool(_RICH_TAG_RE.search(text))


@dataclass(frozen=True)
class BubblePlacement:
    """气泡在屏幕上的最终位置与尖角朝向（tail_x 为气泡局部 X 坐标）。"""

    x: int
    y: int
    tail_side: str  # "bottom"（气泡在宠上方，尖角朝下）或 "top"（翻到下方，尖角朝上）
    tail_x: float


def compute_bubble_geometry(
    pet_rect: QRect,
    bubble_width: int,
    bubble_height: int,
    screen_rect: QRect | None,
    *,
    head_overlap_ratio: float = HEAD_OVERLAP_RATIO,
    foot_overlap_ratio: float = FOOT_OVERLAP_RATIO,
    screen_margin: int = SCREEN_MARGIN,
) -> BubblePlacement:
    """计算聊天气泡位置：默认居中浮于桌宠头顶，顶边放不下时自动翻到下方，并让尖角始终指向桌宠中心。"""
    pet_cx = pet_rect.x() + pet_rect.width() / 2.0
    raw_x = round(pet_cx - bubble_width / 2.0)

    head_anchor_y = pet_rect.y() + round(pet_rect.height() * head_overlap_ratio)
    above_y = head_anchor_y - (bubble_height - SHADOW_BOTTOM)

    foot_anchor_y = pet_rect.y() + pet_rect.height() - round(pet_rect.height() * foot_overlap_ratio)
    below_y = foot_anchor_y - SHADOW_TOP

    if screen_rect is not None and screen_rect.isValid():
        min_x = screen_rect.x() + screen_margin
        max_x = screen_rect.x() + screen_rect.width() - bubble_width - screen_margin
        x = min_x if max_x < min_x else max(min_x, min(raw_x, max_x))

        min_y = screen_rect.y() + screen_margin
        max_y = screen_rect.y() + screen_rect.height() - bubble_height - screen_margin
        if above_y >= min_y:
            tail_side = "bottom"
            y = min_y if max_y < min_y else min(above_y, max_y)
        else:
            tail_side = "top"
            y = min_y if max_y < min_y else max(min_y, min(below_y, max_y))
    else:
        x = raw_x
        y = above_y
        tail_side = "bottom"

    min_tx = SHADOW_LEFT + BUBBLE_RADIUS + TAIL_HALF_WIDTH + 2.0
    max_tx = bubble_width - SHADOW_RIGHT - BUBBLE_RADIUS - TAIL_HALF_WIDTH - 2.0
    if max_tx < min_tx:
        tail_x = bubble_width / 2.0
    else:
        tail_x = max(min_tx, min(pet_cx - x, max_tx))

    return BubblePlacement(x=int(x), y=int(y), tail_side=tail_side, tail_x=float(tail_x))


def format_alert_html(title: str, message: str, *, kind: str = "alert") -> str:
    """将预警/错误消息格式化为带清晰标题层与正文层的聊天气泡富文本。"""
    safe_title = escape(str(title or "新通知"))
    safe_message = escape(str(message or "")).replace("\n", "<br>")
    title_color = TOKENS["ink"]
    body_color = TOKENS["ink-2"]
    header = f'<div style="color:{title_color};font-weight:700;line-height:1.3;">{safe_title}</div>'
    if not safe_message:
        return header
    return (
        f"{header}"
        f'<div style="margin-top:4px;color:{body_color};line-height:1.42;">{safe_message}</div>'
    )


def format_speech_html(text: str) -> str:
    """将轻台词格式化为清爽易读的对话气泡富文本。"""
    safe_text = escape(str(text or "")).replace("\n", "<br>")
    if "<br>" in safe_text:
        return f'<div style="color:{TOKENS["ink"]};line-height:1.42;">{safe_text}</div>'
    return f'<span style="color:{TOKENS["ink"]};">{safe_text}</span>'


class PetSpeechBubble(QWidget):
    """独立置顶的透明聊天气泡窗口：不挤压桌宠本体，自带说话尖角、柔和投影与弹入动画。"""

    dismissed = Signal()

    def __init__(self, *, stay_on_top: bool = True, parent: QWidget | None = None):
        super().__init__(parent)
        flags = Qt.FramelessWindowHint | Qt.Tool
        if stay_on_top:
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.PointingHandCursor)

        self._kind = "speech"  # "speech" | "alert" | "error"
        self._tail_side = "bottom"
        self._tail_x = 60.0
        self._show_anim: QParallelAnimationGroup | None = None
        self._target_pos: QPoint | None = None

        self._layout = QVBoxLayout(self)
        self._layout.setSpacing(0)
        self.content_label = QLabel(self)
        self.content_label.setWordWrap(True)
        self.content_label.setTextFormat(Qt.AutoText)
        self.content_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.content_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._layout.addWidget(self.content_label)

        self._apply_content_margins()
        self.hide()

    @property
    def kind(self) -> str:
        """当前气泡类型（speech / alert / error）。"""
        return self._kind

    @property
    def tail_side(self) -> str:
        """尖角朝向（bottom 朝下 / top 朝上）。"""
        return self._tail_side

    @property
    def tail_x(self) -> float:
        """尖角尖端在气泡窗口内的水平坐标。"""
        return self._tail_x

    def _left_pad(self) -> int:
        extra = ALERT_ACCENT_PAD if self._kind in ("alert", "error") else 0
        return SHADOW_LEFT + PAD_X + extra

    def _apply_content_margins(self) -> None:
        left = self._left_pad()
        right = SHADOW_RIGHT + PAD_X
        if self._tail_side == "bottom":
            top = SHADOW_TOP + PAD_Y
            bottom = SHADOW_BOTTOM + TAIL_HEIGHT + PAD_Y
        else:
            top = SHADOW_TOP + TAIL_HEIGHT + PAD_Y
            bottom = SHADOW_BOTTOM + PAD_Y
        self._layout.setContentsMargins(left, top, right, bottom)

    def _measure_and_resize(self, text: str) -> None:
        self._apply_content_margins()
        self.content_label.ensurePolished()

        doc = QTextDocument()
        doc.setDefaultFont(self.content_label.font())
        doc.setDocumentMargin(0.0)
        if _is_rich_text(text):
            doc.setHtml(text)
        else:
            doc.setPlainText(text)

        ideal_w = ceil(doc.idealWidth())
        text_w = max(MIN_TEXT_WIDTH, min(MAX_TEXT_WIDTH, ideal_w + 2))
        doc.setTextWidth(float(text_w))
        text_h = max(18, ceil(doc.size().height()))

        self.content_label.setFixedSize(text_w, text_h)
        margins = self._layout.contentsMargins()
        total_w = text_w + margins.left() + margins.right()
        total_h = text_h + margins.top() + margins.bottom()
        self.setFixedSize(total_w, total_h)

    def show_content(
        self,
        text: str,
        *,
        kind: str = "speech",
        pet_rect: QRect | None = None,
        screen_rect: QRect | None = None,
    ) -> None:
        """更新气泡内容、重新测量尺寸并贴合桌宠位置弹出。"""
        was_visible = self.isVisible()
        self._kind = kind
        is_single_speech = kind == "speech" and "<br>" not in text and "\n" not in text
        self.content_label.setAlignment(
            Qt.AlignCenter if is_single_speech else (Qt.AlignLeft | Qt.AlignVCenter)
        )
        self.content_label.setText(text)
        self.content_label.show()
        self._measure_and_resize(text)

        if pet_rect is not None:
            placement = compute_bubble_geometry(pet_rect, self.width(), self.height(), screen_rect)
            self._apply_placement(placement)

        self._stop_animation()
        if not was_visible and self._target_pos is not None:
            offset_y = POP_OFFSET_PX if self._tail_side == "bottom" else -POP_OFFSET_PX
            start_pos = QPoint(self._target_pos.x(), self._target_pos.y() + offset_y)
            self.move(start_pos)
            self.setWindowOpacity(0.0)
            self.show()

            opacity_anim = QPropertyAnimation(self, b"windowOpacity", self)
            opacity_anim.setDuration(POP_DURATION_MS)
            opacity_anim.setStartValue(0.0)
            opacity_anim.setEndValue(1.0)
            opacity_anim.setEasingCurve(QEasingCurve.OutCubic)

            pos_anim = QPropertyAnimation(self, b"pos", self)
            pos_anim.setDuration(POP_DURATION_MS)
            pos_anim.setStartValue(start_pos)
            pos_anim.setEndValue(self._target_pos)
            pos_anim.setEasingCurve(QEasingCurve.OutCubic)

            group = QParallelAnimationGroup(self)
            group.addAnimation(opacity_anim)
            group.addAnimation(pos_anim)
            self._show_anim = group
            group.start()
        else:
            if self._target_pos is not None:
                self.move(self._target_pos)
            self.setWindowOpacity(1.0)
            self.show()
        self.update()

    def sync_position(self, pet_rect: QRect, screen_rect: QRect | None) -> None:
        """跟随桌宠移动实时更新气泡位置与尖角偏移。"""
        if not self.isVisible():
            return
        placement = compute_bubble_geometry(pet_rect, self.width(), self.height(), screen_rect)
        self._apply_placement(placement)
        self._stop_animation()
        self.setWindowOpacity(1.0)
        if self._target_pos is not None:
            self.move(self._target_pos)
        self.update()

    def _apply_placement(self, placement: BubblePlacement) -> None:
        side_changed = placement.tail_side != self._tail_side
        self._tail_side = placement.tail_side
        self._tail_x = placement.tail_x
        self._target_pos = QPoint(placement.x, placement.y)
        if side_changed:
            self._apply_content_margins()

    def _stop_animation(self) -> None:
        if self._show_anim is not None:
            self._show_anim.stop()
            self._show_anim = None

    def hide_bubble(self) -> None:
        """立即收起聊天气泡并停止入场动画。"""
        self._stop_animation()
        self.setWindowOpacity(1.0)
        self.hide()

    def mousePressEvent(self, event):
        """点击气泡即可轻戳收起，不阻挡桌宠交互。"""
        if event.button() == Qt.LeftButton:
            self.dismissed.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def _bubble_body_rect(self) -> QRectF:
        w = float(self.width())
        h = float(self.height())
        if self._tail_side == "bottom":
            return QRectF(
                SHADOW_LEFT,
                SHADOW_TOP,
                max(10.0, w - SHADOW_LEFT - SHADOW_RIGHT),
                max(10.0, h - SHADOW_TOP - SHADOW_BOTTOM - TAIL_HEIGHT),
            )
        return QRectF(
            SHADOW_LEFT,
            SHADOW_TOP + TAIL_HEIGHT,
            max(10.0, w - SHADOW_LEFT - SHADOW_RIGHT),
            max(10.0, h - SHADOW_TOP - SHADOW_BOTTOM - TAIL_HEIGHT),
        )

    def _build_bubble_path(self, body: QRectF) -> QPainterPath:
        """构建圆角气泡本体 + 平滑曲线尖角的连续闭环路径（无接缝）。"""
        x = body.x()
        y = body.y()
        bw = body.width()
        bh = body.height()
        r = min(BUBBLE_RADIUS, bw / 2.2, bh / 2.2)
        hw = min(float(TAIL_HALF_WIDTH), max(4.0, (bw - 2.0 * r) / 2.2))
        th = float(TAIL_HEIGHT)
        tx = max(x + r + hw + 1.0, min(self._tail_x, x + bw - r - hw - 1.0)) if bw > 2.0 * (r + hw + 1.0) else x + bw / 2.0

        path = QPainterPath()
        path.moveTo(x + r, y)

        if self._tail_side == "top":
            # 顶边从左向右：平滑隆起朝上的小尖角
            path.lineTo(tx - hw, y)
            path.quadTo(tx - hw * 0.35, y - th * 0.45, tx - 1.2, y - th + 0.8)
            path.quadTo(tx, y - th - 0.4, tx + 1.2, y - th + 0.8)
            path.quadTo(tx + hw * 0.35, y - th * 0.45, tx + hw, y)

        path.lineTo(x + bw - r, y)
        path.arcTo(x + bw - 2.0 * r, y, 2.0 * r, 2.0 * r, 90.0, -90.0)
        path.lineTo(x + bw, y + bh - r)
        path.arcTo(x + bw - 2.0 * r, y + bh - 2.0 * r, 2.0 * r, 2.0 * r, 0.0, -90.0)

        if self._tail_side == "bottom":
            # 底边从右向左：平滑探出朝下的说话小尖角
            path.lineTo(tx + hw, y + bh)
            path.quadTo(tx + hw * 0.35, y + bh + th * 0.45, tx + 1.2, y + bh + th - 0.8)
            path.quadTo(tx, y + bh + th + 0.4, tx - 1.2, y + bh + th - 0.8)
            path.quadTo(tx - hw * 0.35, y + bh + th * 0.45, tx - hw, y + bh)

        path.lineTo(x + r, y + bh)
        path.arcTo(x, y + bh - 2.0 * r, 2.0 * r, 2.0 * r, -90.0, -90.0)
        path.lineTo(x, y + r)
        path.arcTo(x, y, 2.0 * r, 2.0 * r, 180.0, -90.0)
        path.closeSubpath()
        return path

    def paintEvent(self, event):
        """绘制柔和多层投影、通透白底气泡与预警左侧细色条。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        body = self._bubble_body_rect()
        bubble_path = self._build_bubble_path(body)

        # 柔和多层投影：在浅色和深色壁纸上都能清晰浮起
        for dy, pen_w, alpha in ((4.0, 5.0, 7), (3.0, 3.0, 11), (1.5, 1.5, 16)):
            painter.save()
            painter.translate(0.0, dy)
            shadow_color = QColor(25, 25, 25, alpha)
            painter.fillPath(bubble_path, shadow_color)
            painter.strokePath(bubble_path, QPen(shadow_color, pen_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.restore()

        # 气泡主填充与细腻描边（严格遵循白色档案令牌）
        fill_color = QColor(255, 255, 255, 246)
        border_color = QColor(TOKENS["rule-2"])
        border_color.setAlpha(215)
        painter.fillPath(bubble_path, fill_color)
        painter.strokePath(bubble_path, QPen(border_color, 1.15, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

        # 预警/错误消息：气泡内左侧一条圆角细色条，保持说话感同时一眼可辨
        if self._kind in ("alert", "error"):
            accent = QColor(TOKENS["danger"])
            bar_x = body.x() + 11.0
            inset_y = min(13.0, body.height() * 0.24)
            bar_y = body.y() + inset_y
            bar_h = max(12.0, body.height() - inset_y * 2.0)
            painter.setPen(Qt.NoPen)
            painter.setBrush(accent)
            painter.drawRoundedRect(QRectF(bar_x, bar_y, 3.0, bar_h), 1.5, 1.5)

        painter.end()
