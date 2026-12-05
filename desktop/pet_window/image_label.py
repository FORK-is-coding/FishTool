"""Paint static and animated pet artwork with the same transforms."""

from __future__ import annotations

from PySide6.QtCore import Property, QRectF, QTimer, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QMovie, QPainter, QPixmap
from PySide6.QtWidgets import QLabel

from desktop.ui_theme import RADIUS_CARD, TOKENS


class PetImageLabel(QLabel):
    playback_finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scale_factor = 1.0
        self._pixmap = QPixmap()
        self._movie: QMovie | None = None
        self._movie_frame = -1
        self._movie_once = False
        self._movie_total_frames = 0
        self._movie_frame_delay_ms = 67
        self._once_end_timer = QTimer(self)
        self._once_end_timer.setSingleShot(True)
        self._once_end_timer.timeout.connect(self._emit_once_finished)
        self._score = 0
        self._score_origin = None
        self._score_animation = QVariantAnimation(self)
        self._score_animation.setStartValue(0.0)
        self._score_animation.setEndValue(1.0)
        self._score_animation.setDuration(700)
        self._score_animation.valueChanged.connect(self.update)
        self.setAlignment(Qt.AlignCenter)
        self.facing = "left"
        self.tilt_deg = 0.0
        self.squash_y = 1.0

    def set_transform(self, *, facing=None, tilt_deg=None, squash_y=None):
        if facing is not None:
            self.facing = facing
        if tilt_deg is not None:
            self.tilt_deg = tilt_deg
        if squash_y is not None:
            self.squash_y = squash_y
        self.update()

    def _stop_movie(self):
        self._once_end_timer.stop()
        if self._movie is not None:
            movie, self._movie = self._movie, None
            movie.stop()
            movie.deleteLater()
        self._movie_frame = -1
        self._movie_total_frames = 0

    def set_pet_pixmap(self, pixmap: QPixmap):
        self._stop_movie()
        self._pixmap = pixmap
        self.update()

    def set_pet_movie(self, path: str, fallback: QPixmap | None = None, *, once: bool = False) -> bool:
        movie = QMovie(path, parent=self)
        if not movie.isValid():
            movie.deleteLater()
            if fallback is not None and not fallback.isNull():
                self.set_pet_pixmap(fallback)
            return False

        self._stop_movie()
        self._movie = movie
        self._movie_once = once
        self._movie_frame = -1
        self._movie_total_frames = max(0, movie.frameCount())
        movie.jumpToFrame(0)
        delay = movie.nextFrameDelay()
        self._movie_frame_delay_ms = delay if delay > 0 else 67
        first_frame = movie.currentPixmap()
        if not first_frame.isNull():
            self._pixmap = first_frame
        elif fallback is not None and not fallback.isNull():
            self._pixmap = fallback
        movie.frameChanged.connect(self._on_movie_frame)
        movie.finished.connect(self._on_movie_finished)
        movie.start()
        self.update()
        return True

    def current_movie_duration_sec(self) -> float:
        """估算当前动图完整播放一轮的时长（秒）。"""
        if self._movie is not None and self._movie_total_frames > 1:
            return max(0.5, (self._movie_total_frames * self._movie_frame_delay_ms) / 1000.0)
        return 10.09

    def current_movie_time_sec(self) -> float:
        """估算当前动图已播放时刻（秒）。"""
        if self._movie is not None and self._movie_frame >= 0:
            return (self._movie_frame * self._movie_frame_delay_ms) / 1000.0
        return 0.0

    def _emit_once_finished(self):
        movie = self._movie
        if movie is not None and self._movie_once:
            movie.stop()
            self.playback_finished.emit()

    def _on_movie_frame(self, frame: int):
        movie = self._movie
        if self.sender() is not movie or movie is None:
            return
        if self._movie_once and frame <= self._movie_frame:
            self._once_end_timer.stop()
            movie.stop()
            self.playback_finished.emit()
            return
        self._movie_frame = frame
        current = movie.currentPixmap()
        if not current.isNull():
            self._pixmap = current
        self.update()
        if self._movie_once and self._movie_total_frames > 1 and frame >= self._movie_total_frames - 1:
            delay = movie.nextFrameDelay()
            self._once_end_timer.start(delay if delay > 0 else self._movie_frame_delay_ms)

    def _on_movie_finished(self):
        movie = self._movie
        if self.sender() is not movie or movie is None:
            return
        self._once_end_timer.stop()
        if self._movie_once:
            self.playback_finished.emit()
        elif self._movie_frame > 0:
            movie.start()

    def get_scale_factor(self) -> float:
        return self._scale_factor

    def set_scale_factor(self, value: float):
        self._scale_factor = max(1.0, min(float(value), 1.08))
        self.update()

    scale_factor = Property(float, get_scale_factor, set_scale_factor)

    def show_catch_score(self, score, origin=None):
        self._score = score
        self._score_origin = origin
        self._score_animation.stop()
        self._score_animation.start()
        self.update()

    def stop_playback(self):
        self._stop_movie()
        self._score_animation.stop()
        self._score = 0
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        if not self._pixmap.isNull():
            self._paint_pet(painter)
        if self._score_animation.state() == QVariantAnimation.Running and self._score:
            self._paint_score(painter)
        painter.end()

    def _paint_pet(self, painter):
        width = self._pixmap.width()
        height = self._pixmap.height()
        fit = min(self.width() / width, self.height() / height) * self._scale_factor
        width, height = width * fit, height * fit

        painter.save()
        painter.translate(self.width() / 2, self.height() / 2)
        painter.rotate(self.tilt_deg)
        painter.translate(0, height / 2)
        painter.scale(-1 if self.facing == "right" else 1, self.squash_y)
        painter.drawPixmap(
            QRectF(-width / 2, -height, width, height),
            self._pixmap,
            QRectF(self._pixmap.rect()),
        )
        painter.restore()

    def _paint_score(self, painter):
        progress = self._score_animation.currentValue()
        text = f"+{self._score}"
        font = painter.font()
        font.setBold(True)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(text) + 14
        height = metrics.height() + 6
        x = self._score_origin.x() if self._score_origin is not None else self.width() / 2
        y = self._score_origin.y() if self._score_origin is not None else self.height() / 2
        x = max(0, min(x - width / 2, self.width() - width))
        y = max(1, min(y, self.height() - height) - (height + 12) * progress)
        rect = QRectF(x, y, width, height)
        painter.setOpacity(1.0 - progress ** 2)
        painter.setPen(QColor(TOKENS["rule-2"]))
        painter.setBrush(QColor(TOKENS["paper"]))
        painter.drawRoundedRect(rect, RADIUS_CARD, RADIUS_CARD)
        painter.setPen(QColor(TOKENS["ink"]))
        painter.drawText(rect, Qt.AlignCenter, text)
