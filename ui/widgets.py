import math
from collections import deque
from pathlib import Path
from typing import Deque

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget

from config import RESOURCE_DIR


def create_app_icon() -> QIcon:
    """优先加载高清专属 ICO 图标（兼容源码与 PyInstaller 免安装 exe），缺失时回退矢量绘制。"""
    ico_path = RESOURCE_DIR / "assets" / "liteguard.ico"
    if ico_path.exists():
        icon = QIcon(str(ico_path))
        if not icon.isNull():
            return icon

    size = 64
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    path = QPainterPath()
    path.moveTo(32, 5)
    path.lineTo(55, 14)
    path.lineTo(53, 34)
    path.quadTo(50, 51, 32, 59)
    path.quadTo(14, 51, 11, 34)
    path.lineTo(9, 14)
    path.closeSubpath()

    grad = QLinearGradient(10, 5, 54, 59)
    grad.setColorAt(0.0, QColor("#38BDF8"))
    grad.setColorAt(1.0, QColor("#0EA5E9"))
    p.setBrush(QBrush(grad))
    p.setPen(QPen(QColor("#BAE6FD"), 1.2))
    p.drawPath(path)

    bolt = QPolygonF([
        QPointF(34, 17),
        QPointF(23, 34),
        QPointF(31, 34),
        QPointF(29, 48),
        QPointF(42, 30),
        QPointF(33, 30),
    ])
    p.setBrush(QBrush(QColor("#090B10")))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawPolygon(bolt)

    p.end()
    return QIcon(pm)


class HealthGaugeWidget(QWidget):
    """精密深空健康仪表环（低饱和克制发光 + 细刻度微旋）。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._score = 88
        self._phase = 0.0
        self.setMinimumSize(156, 156)
        self.setMaximumSize(168, 168)

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._tick)
        self._anim_timer.start(80)

    def _tick(self) -> None:
        if not self.isVisible():
            return
        self._phase = (self._phase + 1.5) % 360.0
        self.update()

    def set_score(self, score: int) -> None:
        self._score = max(0, min(100, int(score)))
        self.update()

    def _score_color(self) -> QColor:
        if self._score >= 82:
            return QColor("#38BDF8")
        if self._score >= 65:
            return QColor("#FBBF24")
        return QColor("#F87171")

    def _status_text(self) -> str:
        if self._score >= 85:
            return "运行平稳"
        if self._score >= 70:
            return "可释放空间"
        if self._score >= 55:
            return "负载偏高"
        return "建议清理"

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        side = min(w, h)
        r_outer = side / 2.0 - 5.0
        color = self._score_color()

        # 1) 克制的径向微光底座
        glow = QRadialGradient(QPointF(cx, cy), r_outer)
        c_core = QColor(color)
        c_core.setAlpha(24)
        glow.setColorAt(0.0, c_core)
        glow.setColorAt(0.68, QColor(color.red(), color.green(), color.blue(), 6))
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setBrush(glow)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), r_outer, r_outer)

        # 2) 极细精密外刻度（慢速旋转）
        p.save()
        p.translate(cx, cy)
        p.rotate(self._phase * 0.25)
        for i in range(36):
            ang = math.radians(i * 10)
            major = (i % 3 == 0)
            r1 = r_outer - (4.0 if major else 2.0)
            r2 = r_outer
            pen_c = QColor("#64748B")
            pen_c.setAlpha(110 if major else 45)
            p.setPen(QPen(pen_c, 1.0))
            p.drawLine(
                QPointF(math.cos(ang) * r1, math.sin(ang) * r1),
                QPointF(math.cos(ang) * r2, math.sin(ang) * r2),
            )
        p.restore()

        # 3) 仪表盘底轨与主进度弧
        arc_r = r_outer - 13.0
        arc_rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2, arc_r * 2)
        p.setPen(QPen(QColor("#1B2333"), 6.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(arc_rect, 225 * 16, -270 * 16)

        span = int(-(self._score / 100.0) * 270 * 16)
        # 轻微柔和外晕
        soft = QColor(color)
        soft.setAlpha(42)
        p.setPen(QPen(soft, 11.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(arc_rect, 225 * 16, span)

        p.setPen(QPen(color, 6.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(arc_rect, 225 * 16, span)

        # 4) 内圆深色玻璃核心
        inner_r = arc_r - 11.0
        p.setBrush(QBrush(QColor("#0D1119")))
        p.setPen(QPen(QColor("#1E2636"), 1.0))
        p.drawEllipse(QPointF(cx, cy), inner_r, inner_r)

        # 5) 居中精密等宽数字与状态文字
        p.setPen(QColor("#F8FAFC"))
        p.setFont(QFont("Consolas", 30, QFont.Weight.Bold))
        p.drawText(QRectF(0, cy - 28, w, 38), Qt.AlignmentFlag.AlignCenter, str(self._score))

        p.setPen(color)
        p.setFont(QFont("Microsoft YaHei UI", 9.5, QFont.Weight.DemiBold))
        p.drawText(QRectF(0, cy + 12, w, 20), Qt.AlignmentFlag.AlignCenter, self._status_text())


class LiveMetricChart(QWidget):
    """黑曜石精密实时遥测波形卡片。"""

    def __init__(
        self,
        title: str,
        line_color: str = "#38BDF8",
        fixed_max: float = 100.0,
        max_points: int = 45,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.title = title
        # 将旧版高饱和霓虹色柔和化映射
        color_map = {
            "#00F0FF": "#38BDF8",
            "#00E5A0": "#34D399",
            "#A78BFA": "#818CF8",
            "#FFB020": "#FBBF24",
            "#FF3B5C": "#F87171",
        }
        self.line_color = QColor(color_map.get(line_color.upper(), line_color))
        self.fixed_max = fixed_max
        self.values: Deque[float] = deque([0.0] * max_points, maxlen=max_points)
        self.value_text = "--"
        self.sub_text = ""
        self.setMinimumHeight(148)

    def push_value(self, value: float, value_text: str, sub_text: str = "") -> None:
        self.values.append(max(0.0, float(value)))
        self.value_text = value_text
        self.sub_text = sub_text
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = self.height()

        # 精密双层边框卡片底座
        p.setBrush(QBrush(QColor("#11151E")))
        p.setPen(QPen(QColor("#1E2534"), 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 13, 13)

        # 标题与大字遥测读数
        p.setPen(QColor("#8B9BB2"))
        p.setFont(QFont("Microsoft YaHei UI", 9.5, QFont.Weight.DemiBold))
        p.drawText(16, 25, self.title)

        p.setPen(QColor("#F8FAFC"))
        p.setFont(QFont("Consolas", 14.5, QFont.Weight.Bold))
        p.drawText(
            QRectF(16, 8, w - 32, 26),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            self.value_text,
        )

        if self.sub_text:
            p.setPen(QColor("#64748B"))
            p.setFont(QFont("Consolas", 8.5))
            p.drawText(16, 42, self.sub_text)

        # 绘图区极细水平参考线
        top = 52.0
        bottom = h - 14.0
        left = 14.0
        right = w - 14.0
        plot_h = max(12.0, bottom - top)
        plot_w = max(12.0, right - left)

        p.setPen(QPen(QColor(255, 255, 255, 11), 1.0))
        for ratio in (0.0, 0.33, 0.66, 1.0):
            y = top + plot_h * ratio
            p.drawLine(QPointF(left, y), QPointF(right, y))

        vals = list(self.values)
        n = len(vals)
        if n < 2:
            return

        ymax = self.fixed_max if self.fixed_max > 0 else max(max(vals) * 1.25, 10.0)
        pts = []
        for i, v in enumerate(vals):
            x = left + (i / (n - 1)) * plot_w
            norm = min(1.0, v / ymax)
            y = bottom - norm * plot_h
            pts.append(QPointF(x, y))

        # 柔和渐变面积填充
        fill_path = QPainterPath()
        fill_path.moveTo(left, bottom)
        for pt in pts:
            fill_path.lineTo(pt)
        fill_path.lineTo(right, bottom)
        fill_path.closeSubpath()

        grad = QLinearGradient(0, top, 0, bottom)
        c1 = QColor(self.line_color)
        c1.setAlpha(46)
        c2 = QColor(self.line_color)
        c2.setAlpha(0)
        grad.setColorAt(0.0, c1)
        grad.setColorAt(1.0, c2)
        p.setBrush(grad)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(fill_path)

        # 精密清晰折线 + 柔和末端点
        line_path = QPainterPath()
        line_path.moveTo(pts[0])
        for pt in pts[1:]:
            line_path.lineTo(pt)
        p.setBrush(Qt.BrushStyle.NoBrush)

        p.setPen(QPen(self.line_color, 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(line_path)

        last_pt = pts[-1]
        dot_glow = QColor(self.line_color)
        dot_glow.setAlpha(75)
        p.setBrush(dot_glow)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(last_pt, 4.8, 4.8)
        p.setBrush(QColor("#F8FAFC"))
        p.drawEllipse(last_pt, 2.0, 2.0)


class DiskBarWidget(QFrame):
    """精密存储卷容量条（支持点击打开磁盘空间去向分析）。"""

    clicked = Signal(str)

    def __init__(self, device: str, parent=None) -> None:
        super().__init__(parent)
        self.device = device
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"点击查看 {device} 占用最大的文件夹与近期增长目录")
        self.setStyleSheet(
            "QFrame { background-color: #0D1119; border-radius: 10px; border: 1px solid #1C2332; }"
            "QFrame:hover { border: 1px solid #38BDF8; background-color: #111826; }"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.lbl_name = QLabel(f"本地磁盘 ({device})")
        self.lbl_name.setStyleSheet("font-weight: 600; color: #E2E8F0; font-size: 12px; border: none; background: transparent;")
        self.lbl_info = QLabel("")
        self.lbl_info.setStyleSheet(
            "color: #8B9BB2; font-family: 'Consolas', 'Microsoft YaHei UI'; font-size: 11px; border: none; background: transparent;"
        )
        top.addWidget(self.lbl_name)
        top.addStretch()
        top.addWidget(self.lbl_info)
        lay.addLayout(top)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setFixedHeight(6)
        lay.addWidget(self.bar)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.device)
        super().mousePressEvent(event)

    def update_usage(self, used_gb: float, total_gb: float, free_gb: float, percent: float) -> None:
        self.bar.setValue(int(round(percent)))
        self.lbl_info.setText(
            f"{used_gb:.0f}/{total_gb:.0f}G · 剩 {free_gb:.0f}G ({percent:.0f}%)"
        )
        if percent >= 88:
            color = "#F87171"
        elif percent >= 75:
            color = "#FBBF24"
        else:
            color = "#38BDF8"
        self.bar.setStyleSheet(
            f"QProgressBar {{ background-color: #161C28; border: none; border-radius: 3px; }}"
            f"QProgressBar::chunk {{ background-color: {color}; border-radius: 3px; }}"
        )

    update_stat = update_usage


SparklineChart = LiveMetricChart


class ProcessVisualizerWidget(QWidget):
    """进程资源可视化双图表（左：Top 8 内存占用分布条；右：Top 6 CPU 热点条，支持点击定位）。"""

    app_selected = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._mem_items = []  # [(key, label, mem_mb, pct, is_locked)]
        self._cpu_items = []  # [(key, label, cpu_pct)]
        self._total_mem_gb = 16.0
        self._hit_rects = []  # [(QRectF, key)]
        self.setMinimumHeight(208)
        self.setMaximumHeight(228)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def update_groups(self, groups, total_mem_gb: float = 16.0, locked_keys=None) -> None:
        self._total_mem_gb = max(1.0, float(total_mem_gb or 16.0))
        locked = set(locked_keys or [])
        user_groups = [g for g in (groups or []) if not getattr(g, "protected", False)]
        by_mem = sorted(user_groups, key=lambda g: g.total_mem_mb, reverse=True)[:8]
        total_mb = self._total_mem_gb * 1024.0
        self._mem_items = [
            (
                g.key,
                g.label,
                float(g.total_mem_mb),
                min(100.0, float(g.total_mem_mb) / total_mb * 100.0),
                g.key in locked,
            )
            for g in by_mem
        ]
        by_cpu = sorted(user_groups, key=lambda g: g.total_cpu_pct, reverse=True)[:6]
        self._cpu_items = [
            (g.key, g.label, float(g.total_cpu_pct))
            for g in by_cpu
        ]
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for rect, key in self._hit_rects:
                if rect.contains(pos):
                    self.app_selected.emit(key)
                    return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        if w < 240 or h < 120:
            return

        self._hit_rects = []
        gap = 12.0
        left_w = (w - gap) * 0.58
        right_w = (w - gap) * 0.42
        left_rect = QRectF(0.5, 0.5, left_w - 1.0, h - 1.0)
        right_rect = QRectF(left_w + gap + 0.5, 0.5, right_w - 1.0, h - 1.0)

        # 绘制左右双黑曜石卡片底板
        for rc in (left_rect, right_rect):
            p.setBrush(QBrush(QColor("#11151E")))
            p.setPen(QPen(QColor("#1E2534"), 1.0))
            p.drawRoundedRect(rc, 12, 12)

        # 左卡片：Top 8 内存占用可视化柱状分布
        p.setPen(QColor("#E2E8F0"))
        p.setFont(QFont("Microsoft YaHei UI", 9.5, QFont.Weight.Bold))
        p.drawText(QRectF(left_rect.left() + 14, left_rect.top() + 8, left_rect.width() - 28, 22),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "内存占用分布 Top 8（点击条目定位进程）")

        if not self._mem_items:
            p.setPen(QColor("#64748B"))
            p.setFont(QFont("Microsoft YaHei UI", 9.0))
            p.drawText(left_rect, Qt.AlignmentFlag.AlignCenter, "等待采样数据...")
        else:
            max_mem = max((x[2] for x in self._mem_items), default=500.0)
            top_y = left_rect.top() + 34.0
            row_h = (left_rect.height() - 44.0) / max(len(self._mem_items), 1)
            palette = ["#38BDF8", "#60A5FA", "#818CF8", "#34D399", "#2DD4BF", "#FBBF24", "#FB923C", "#94A3B8"]
            for i, (key, label, mem_mb, pct, is_locked) in enumerate(self._mem_items):
                ry = top_y + i * row_h
                hit = QRectF(left_rect.left() + 10, ry, left_rect.width() - 20, row_h)
                self._hit_rects.append((hit, key))

                name_txt = label if len(label) <= 13 else label[:12] + "…"
                if is_locked:
                    name_txt = "[封停] " + name_txt
                p.setPen(QColor("#F87171") if is_locked else QColor("#CBD5E1"))
                p.setFont(QFont("Microsoft YaHei UI", 8.5, QFont.Weight.DemiBold))
                p.drawText(QRectF(left_rect.left() + 14, ry, 118, row_h),
                           Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name_txt)

                bar_x = left_rect.left() + 136
                bar_w = max(40.0, left_rect.width() - 242)
                bar_y = ry + (row_h - 8.0) / 2.0
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(QColor("#1A2233")))
                p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, 8.0), 4.0, 4.0)

                col = QColor("#F87171") if mem_mb >= 1200 else QColor(palette[i % len(palette)])
                fill_w = max(4.0, bar_w * min(1.0, mem_mb / max(120.0, max_mem)))
                p.setBrush(QBrush(col))
                p.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, 8.0), 4.0, 4.0)

                val_txt = f"{mem_mb / 1024:.1f}G ({pct:.0f}%)" if mem_mb >= 1024 else f"{mem_mb:.0f}M ({pct:.0f}%)"
                p.setPen(QColor("#94A3B8"))
                p.setFont(QFont("Consolas", 8.5, QFont.Weight.Bold))
                p.drawText(QRectF(bar_x + bar_w + 8, ry, 92, row_h),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, val_txt)

        # 右卡片：CPU 实时热点 Top 6
        p.setPen(QColor("#E2E8F0"))
        p.setFont(QFont("Microsoft YaHei UI", 9.5, QFont.Weight.Bold))
        p.drawText(QRectF(right_rect.left() + 14, right_rect.top() + 8, right_rect.width() - 28, 22),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "CPU 实时热点 Top 6")

        if not self._cpu_items:
            p.setPen(QColor("#64748B"))
            p.setFont(QFont("Microsoft YaHei UI", 9.0))
            p.drawText(right_rect, Qt.AlignmentFlag.AlignCenter, "等待采样数据...")
        else:
            max_cpu = max(max((x[2] for x in self._cpu_items), default=10.0), 20.0)
            top_y = right_rect.top() + 36.0
            row_h = (right_rect.height() - 46.0) / max(len(self._cpu_items), 1)
            for i, (key, label, cpu_pct) in enumerate(self._cpu_items):
                ry = top_y + i * row_h
                hit = QRectF(right_rect.left() + 10, ry, right_rect.width() - 20, row_h)
                self._hit_rects.append((hit, key))

                name_txt = label if len(label) <= 12 else label[:11] + "…"
                p.setPen(QColor("#CBD5E1"))
                p.setFont(QFont("Microsoft YaHei UI", 8.5, QFont.Weight.DemiBold))
                p.drawText(QRectF(right_rect.left() + 14, ry, 108, row_h),
                           Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name_txt)

                bar_x = right_rect.left() + 126
                bar_w = max(35.0, right_rect.width() - 196)
                bar_y = ry + (row_h - 8.0) / 2.0
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(QColor("#1A2233")))
                p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, 8.0), 4.0, 4.0)

                col = QColor("#F87171") if cpu_pct >= 25 else (QColor("#FBBF24") if cpu_pct >= 8 else QColor("#34D399"))
                fill_w = max(3.0, bar_w * min(1.0, cpu_pct / max_cpu))
                p.setBrush(QBrush(col))
                p.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, 8.0), 4.0, 4.0)

                p.setPen(col)
                p.setFont(QFont("Consolas", 8.5, QFont.Weight.Bold))
                p.drawText(QRectF(bar_x + bar_w + 6, ry, 54, row_h),
                           Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{cpu_pct:.1f}%")




class StutterTimelineChart(QWidget):
    """最近 15 分钟卡顿回溯交互式时间轴（支持点击/拖动定位峰值）。"""

    point_selected = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._points = []
        self._metric = "cpu"  # "cpu" | "mem_free" | "disk"
        self._selected_idx = -1
        self._peak_idx = -1
        self.setMinimumHeight(210)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_data(self, points, metric: str = "cpu", selected_idx: int = -1) -> None:
        self._points = list(points or [])
        self._metric = metric
        if not self._points:
            self._selected_idx = -1
            self._peak_idx = -1
            self.update()
            return
        if metric == "cpu":
            self._peak_idx = max(range(len(self._points)), key=lambda i: self._points[i].cpu_pct)
        elif metric == "mem_free":
            self._peak_idx = min(range(len(self._points)), key=lambda i: self._points[i].mem_free_gb)
        else:
            self._peak_idx = max(range(len(self._points)), key=lambda i: self._points[i].disk_total_mbs)

        if 0 <= selected_idx < len(self._points):
            self._selected_idx = selected_idx
        else:
            self._selected_idx = self._peak_idx
        self.update()

    def select_index(self, idx: int) -> None:
        if 0 <= idx < len(self._points):
            self._selected_idx = idx
            self.update()
            self.point_selected.emit(idx)

    def peak_index(self) -> int:
        return self._peak_idx

    def _x_to_index(self, x: float) -> int:
        n = len(self._points)
        if n <= 1:
            return 0 if n == 1 else -1
        left = 54.0
        right = max(left + 10.0, self.width() - 20.0)
        ratio = max(0.0, min(1.0, (x - left) / (right - left)))
        return int(round(ratio * (n - 1)))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._points:
            idx = self._x_to_index(event.position().x())
            if idx >= 0:
                self.select_index(idx)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton and self._points:
            idx = self._x_to_index(event.position().x())
            if idx >= 0 and idx != self._selected_idx:
                self.select_index(idx)
        super().mouseMoveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        p.setBrush(QBrush(QColor("#0D1119")))
        p.setPen(QPen(QColor("#1E2636"), 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 12, 12)

        if not self._points:
            p.setPen(QColor("#64748B"))
            p.setFont(QFont("Microsoft YaHei UI", 10))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "正在积累最近 15 分钟采样点，请稍候...")
            return

        left, right = 54.0, max(74.0, w - 20.0)
        top, bottom = 30.0, h - 28.0
        plot_w = max(20.0, right - left)
        plot_h = max(30.0, bottom - top)

        if self._metric == "cpu":
            vals = [pt.cpu_pct for pt in self._points]
            max_v = 100.0
            color = QColor("#38BDF8")
            unit = "%"
            title = "CPU 使用率 (%) · 点击曲线任意位置查看当时卡顿元凶"
        elif self._metric == "mem_free":
            vals = [pt.mem_free_gb for pt in self._points]
            max_v = max(max(vals, default=8.0) * 1.15, 4.0)
            color = QColor("#34D399")
            unit = "GB"
            title = "可用物理内存 (GB，越低越容易卡顿) · 点击曲线任意位置回溯"
        else:
            vals = [pt.disk_total_mbs for pt in self._points]
            max_v = max(max(vals, default=10.0) * 1.2, 20.0)
            color = QColor("#FBBF24")
            unit = "MB/s"
            title = "磁盘总吞吐 (MB/s) · 点击曲线任意位置查看高读写应用"

        p.setPen(QColor("#94A3B8"))
        p.setFont(QFont("Microsoft YaHei UI", 9, QFont.Weight.DemiBold))
        p.drawText(QRectF(14, 6, w - 28, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)

        # 参考线与 Y 轴刻度
        p.setFont(QFont("Consolas", 8))
        for ratio in (0.0, 0.5, 1.0):
            y = top + plot_h * ratio
            p.setPen(QPen(QColor(255, 255, 255, 14), 1.0))
            p.drawLine(QPointF(left, y), QPointF(right, y))
            tick_v = max_v * (1.0 - ratio)
            p.setPen(QColor("#64748B"))
            lbl = f"{tick_v:.0f}{unit}" if max_v >= 10 else f"{tick_v:.1f}{unit}"
            p.drawText(QRectF(4, y - 8, left - 8, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, lbl)

        n = len(vals)
        pts = []
        for i, v in enumerate(vals):
            x = left + (plot_w * i / max(n - 1, 1))
            y = bottom - (max(0.0, min(v, max_v)) / max_v) * plot_h
            pts.append(QPointF(x, y))

        if n >= 2:
            line_path = QPainterPath()
            line_path.moveTo(pts[0])
            for pt in pts[1:]:
                line_path.lineTo(pt)

            fill_path = QPainterPath(line_path)
            fill_path.lineTo(pts[-1].x(), bottom)
            fill_path.lineTo(pts[0].x(), bottom)
            fill_path.closeSubpath()

            grad = QLinearGradient(0, top, 0, bottom)
            c1 = QColor(color)
            c1.setAlpha(70)
            c2 = QColor(color)
            c2.setAlpha(4)
            grad.setColorAt(0.0, c1)
            grad.setColorAt(1.0, c2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(grad))
            p.drawPath(fill_path)

            p.setPen(QPen(color, 1.8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(line_path)

        # 峰值标记（红/橙点）
        if 0 <= self._peak_idx < len(pts):
            pk = pts[self._peak_idx]
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor("#F87171")))
            p.drawEllipse(pk, 4.2, 4.2)

        # 当前选中时间点游标
        if 0 <= self._selected_idx < len(pts):
            sel = pts[self._selected_idx]
            p.setPen(QPen(QColor("#E2E8F0"), 1.2, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(sel.x(), top), QPointF(sel.x(), bottom))
            p.setPen(QPen(QColor("#0D1119"), 1.5))
            p.setBrush(QBrush(QColor("#FFFFFF")))
            p.drawEllipse(sel, 5.0, 5.0)

        # X 轴时间刻度（首、中、尾）
        p.setPen(QColor("#64748B"))
        p.setFont(QFont("Consolas", 8))
        p.drawText(QRectF(left, bottom + 4, 80, 18), Qt.AlignmentFlag.AlignLeft, self._points[0].time_str)
        if n >= 3:
            mid = self._points[n // 2].time_str
            p.drawText(QRectF(left + plot_w / 2 - 40, bottom + 4, 80, 18), Qt.AlignmentFlag.AlignCenter, mid)
        p.drawText(QRectF(right - 80, bottom + 4, 80, 18), Qt.AlignmentFlag.AlignRight, self._points[-1].time_str)
