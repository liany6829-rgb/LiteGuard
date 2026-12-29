from typing import Dict, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, Property, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton


_ICON_CACHE: Dict[Tuple[str, str, int], QIcon] = {}


def make_vector_icon(name: str, color: str = "#8B98AB", size: int = 18) -> QIcon:
    """绘制极简 1.6px 线性矢量图标，替代粗糙的系统 Emoji。"""
    key = (name, color, size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached

    dpr = 2
    px = size * dpr
    pm = QPixmap(px, px)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)

    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    s = float(size)
    m = s / 18.0  # 基于 18x18 网格缩放

    def pt(x: float, y: float) -> QPointF:
        return QPointF(x * m, y * m)

    def rect(x: float, y: float, w: float, h: float) -> QRectF:
        return QRectF(x * m, y * m, w * m, h * m)

    if name == "dashboard":
        p.drawRoundedRect(rect(2.5, 2.5, 5.5, 5.5), 1.6 * m, 1.6 * m)
        p.drawRoundedRect(rect(10.0, 2.5, 5.5, 5.5), 1.6 * m, 1.6 * m)
        p.drawRoundedRect(rect(2.5, 10.0, 5.5, 5.5), 1.6 * m, 1.6 * m)
        p.drawRoundedRect(rect(10.0, 10.0, 5.5, 5.5), 1.6 * m, 1.6 * m)

    elif name == "processes":
        path = QPainterPath()
        path.moveTo(pt(2.0, 9.5))
        path.lineTo(pt(5.2, 9.5))
        path.lineTo(pt(7.2, 4.2))
        path.lineTo(pt(10.5, 13.8))
        path.lineTo(pt(12.6, 8.2))
        path.lineTo(pt(16.0, 8.2))
        p.drawPath(path)

    elif name == "shield":
        path = QPainterPath()
        path.moveTo(pt(9.0, 2.2))
        path.lineTo(pt(14.8, 4.4))
        path.lineTo(pt(14.8, 9.2))
        path.quadTo(pt(14.8, 13.8), pt(9.0, 16.0))
        path.quadTo(pt(3.2, 13.8), pt(3.2, 9.2))
        path.lineTo(pt(3.2, 4.4))
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(pt(6.6, 9.2), pt(8.4, 11.0))
        p.drawLine(pt(8.4, 11.0), pt(11.6, 7.2))

    elif name == "clean":
        # 极简星辉清洁图标
        path = QPainterPath()
        path.moveTo(pt(9.0, 2.4))
        path.quadTo(pt(9.2, 8.8), pt(15.6, 9.0))
        path.quadTo(pt(9.2, 9.2), pt(9.0, 15.6))
        path.quadTo(pt(8.8, 9.2), pt(2.4, 9.0))
        path.quadTo(pt(8.8, 8.8), pt(9.0, 2.4))
        p.drawPath(path)

    elif name == "game":
        # 极简闪电曲速图标
        path = QPainterPath()
        path.moveTo(pt(10.2, 2.2))
        path.lineTo(pt(4.5, 10.0))
        path.lineTo(pt(9.0, 10.0))
        path.lineTo(pt(7.8, 15.8))
        path.lineTo(pt(13.5, 8.0))
        path.lineTo(pt(9.0, 8.0))
        path.closeSubpath()
        p.drawPath(path)

    elif name == "drive":
        p.drawRoundedRect(rect(2.5, 3.5, 13.0, 11.0), 2.2 * m, 2.2 * m)
        p.drawLine(pt(2.5, 10.8), pt(15.5, 10.8))
        p.drawEllipse(pt(12.8, 12.6), 0.7 * m, 0.7 * m)
        p.drawLine(pt(5.2, 12.6), pt(8.5, 12.6))

    elif name == "wallpaper":
        # 轨道星球图标
        p.drawEllipse(rect(5.0, 5.0, 8.0, 8.0))
        p.save()
        p.translate(pt(9.0, 9.0))
        p.rotate(-26)
        p.drawArc(QRectF(-7.6 * m, -2.5 * m, 15.2 * m, 5.0 * m), -40 * 16, 260 * 16)
        p.restore()

    elif name == "startup":
        p.drawArc(rect(3.5, 3.8, 11.0, 11.0), 130 * 16, 280 * 16)
        p.drawLine(pt(9.0, 2.2), pt(9.0, 8.2))

    elif name == "key":
        p.drawEllipse(rect(3.0, 6.2, 5.6, 5.6))
        p.drawLine(pt(8.6, 9.0), pt(15.2, 9.0))
        p.drawLine(pt(13.0, 9.0), pt(13.0, 11.4))
        p.drawLine(pt(15.0, 9.0), pt(15.0, 11.0))

    elif name == "refresh":
        p.drawArc(rect(3.2, 3.2, 11.6, 11.6), 30 * 16, 285 * 16)
        p.drawLine(pt(13.8, 3.2), pt(14.5, 6.4))
        p.drawLine(pt(14.5, 6.4), pt(11.4, 5.8))

    elif name == "gpu":
        # 精密显卡芯片图标
        p.drawRoundedRect(rect(4.2, 4.2, 9.6, 9.6), 1.6 * m, 1.6 * m)
        p.drawRoundedRect(rect(7.0, 7.0, 4.0, 4.0), 0.7 * m, 0.7 * m)
        for pos in (6.5, 9.0, 11.5):
            p.drawLine(pt(pos, 2.2), pt(pos, 4.2))
            p.drawLine(pt(pos, 13.8), pt(pos, 15.8))
            p.drawLine(pt(2.2, pos), pt(4.2, pos))
            p.drawLine(pt(13.8, pos), pt(15.8, pos))

    elif name == "win_min":
        p.drawLine(pt(4.5, 9.5), pt(13.5, 9.5))

    elif name == "win_max":
        p.drawRoundedRect(rect(4.5, 4.5, 9.0, 9.0), 1.4 * m, 1.4 * m)

    elif name == "win_restore":
        p.drawRoundedRect(rect(4.2, 6.0, 7.6, 7.6), 1.2 * m, 1.2 * m)
        path = QPainterPath()
        path.moveTo(pt(6.2, 6.0))
        path.lineTo(pt(6.2, 4.2))
        path.lineTo(pt(13.8, 4.2))
        path.lineTo(pt(13.8, 11.8))
        path.lineTo(pt(11.8, 11.8))
        p.drawPath(path)

    elif name == "win_close":
        p.drawLine(pt(5.0, 5.0), pt(13.0, 13.0))
        p.drawLine(pt(13.0, 5.0), pt(5.0, 13.0))

    elif name == "play":
        path = QPainterPath()
        path.moveTo(pt(5.8, 3.8))
        path.lineTo(pt(14.0, 9.0))
        path.lineTo(pt(5.8, 14.2))
        path.closeSubpath()
        p.drawPath(path)

    elif name == "pause":
        p.drawRoundedRect(rect(4.8, 4.0, 2.8, 10.0), 0.9 * m, 0.9 * m)
        p.drawRoundedRect(rect(10.4, 4.0, 2.8, 10.0), 0.9 * m, 0.9 * m)

    elif name == "leaf":
        path = QPainterPath()
        path.moveTo(pt(4.0, 14.0))
        path.quadTo(pt(4.2, 4.8), pt(14.2, 3.8))
        path.quadTo(pt(13.8, 13.6), pt(4.0, 14.0))
        p.drawPath(path)
        p.drawLine(pt(4.0, 14.0), pt(10.8, 7.2))

    elif name == "peak":
        path = QPainterPath()
        path.moveTo(pt(2.4, 13.2))
        path.lineTo(pt(6.2, 9.5))
        path.lineTo(pt(9.0, 4.0))
        path.lineTo(pt(12.2, 10.8))
        path.lineTo(pt(15.6, 8.0))
        p.drawPath(path)

    elif name == "live":
        p.drawEllipse(pt(9.0, 9.0), 2.2 * m, 2.2 * m)
        p.drawArc(rect(4.6, 4.6, 8.8, 8.8), 35 * 16, 110 * 16)
        p.drawArc(rect(4.6, 4.6, 8.8, 8.8), 215 * 16, 110 * 16)

    elif name == "history":
        p.drawArc(rect(3.2, 3.2, 11.6, 11.6), 45 * 16, 290 * 16)
        p.drawLine(pt(3.4, 4.0), pt(3.4, 7.2))
        p.drawLine(pt(3.4, 7.2), pt(6.6, 7.2))
        p.drawLine(pt(9.0, 6.2), pt(9.0, 9.4))
        p.drawLine(pt(9.0, 9.4), pt(11.6, 10.8))

    elif name == "chevron_down":
        path = QPainterPath()
        path.moveTo(pt(4.8, 6.8))
        path.lineTo(pt(9.0, 11.2))
        path.lineTo(pt(13.2, 6.8))
        p.drawPath(path)

    elif name == "chevron_right":
        path = QPainterPath()
        path.moveTo(pt(6.8, 4.8))
        path.lineTo(pt(11.2, 9.0))
        path.lineTo(pt(6.8, 13.2))
        p.drawPath(path)

    elif name == "more":
        for x in (4.5, 9.0, 13.5):
            p.drawEllipse(pt(x, 9.0), 1.0 * m, 1.0 * m)

    elif name == "cpu":
        p.drawRoundedRect(rect(4.8, 4.8, 8.4, 8.4), 1.4 * m, 1.4 * m)
        for pos in (7.0, 11.0):
            p.drawLine(pt(pos, 2.4), pt(pos, 4.8))
            p.drawLine(pt(pos, 13.2), pt(pos, 15.6))
            p.drawLine(pt(2.4, pos), pt(4.8, pos))
            p.drawLine(pt(13.2, pos), pt(15.6, pos))

    elif name == "memory":
        p.drawRoundedRect(rect(2.6, 5.2, 12.8, 7.6), 1.5 * m, 1.5 * m)
        for x in (5.6, 9.0, 12.4):
            p.drawLine(pt(x, 7.6), pt(x, 10.4))
        for x in (5.0, 8.0, 11.0, 13.0):
            p.drawLine(pt(x, 12.8), pt(x, 14.8))

    elif name == "ai_copilot":
        # 双星芒 AI 领航图标
        path = QPainterPath()
        path.moveTo(pt(7.8, 2.2))
        path.quadTo(pt(8.0, 7.6), pt(13.4, 7.8))
        path.quadTo(pt(8.0, 8.0), pt(7.8, 13.4))
        path.quadTo(pt(7.6, 8.0), pt(2.2, 7.8))
        path.quadTo(pt(7.6, 7.6), pt(7.8, 2.2))
        p.drawPath(path)
        small = QPainterPath()
        small.moveTo(pt(13.6, 10.6))
        small.quadTo(pt(13.7, 13.2), pt(16.2, 13.3))
        small.quadTo(pt(13.7, 13.4), pt(13.6, 16.0))
        small.quadTo(pt(13.5, 13.4), pt(11.0, 13.3))
        small.quadTo(pt(13.5, 13.2), pt(13.6, 10.6))
        p.drawPath(small)

    p.end()
    icon = QIcon(pm)
    _ICON_CACHE[key] = icon
    return icon


class ToggleSwitch(QAbstractButton):
    """现代极简药丸滑动开关（替代原生 CheckBox）。"""

    def __init__(self, checked: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(36, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._offset = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate_to)

    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, val: float) -> None:
        self._offset = val
        self.update()

    offset = Property(float, _get_offset, _set_offset)

    def _animate_to(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def setChecked(self, checked: bool) -> None:
        super().setChecked(checked)
        self._offset = 1.0 if checked else 0.0
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        r = h / 2.0

        # 轨道颜色平滑过渡
        off_bg = QColor("#1E2636")
        on_bg = QColor("#38BDF8")
        t = self._offset
        track_color = QColor(
            int(off_bg.red() + (on_bg.red() - off_bg.red()) * t),
            int(off_bg.green() + (on_bg.green() - off_bg.green()) * t),
            int(off_bg.blue() + (on_bg.blue() - off_bg.blue()) * t),
        )
        border_color = QColor("#38BDF8") if t > 0.5 else QColor("#2D374B")

        p.setBrush(QBrush(track_color))
        p.setPen(QPen(border_color, 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), r, r)

        # 滑块圆点
        margin = 3.0
        knob_d = h - margin * 2.0
        knob_x = margin + (w - margin * 2.0 - knob_d) * t
        p.setBrush(QBrush(QColor("#F8FAFC") if t > 0.5 else QColor("#94A3B8")))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(knob_x, margin, knob_d, knob_d))
        p.end()
