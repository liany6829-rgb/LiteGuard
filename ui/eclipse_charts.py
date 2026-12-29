"""轻盾管家 Eclipse 右侧三指标切换面板、交互式趋势图与 90 秒负载回放控制条"""
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from core.monitor import TimelinePoint
from ui.eclipse_tokens import GAME_ACCENT, METRIC_PALETTES
from ui.icons import make_vector_icon


class EclipseTrendChart(QWidget):
    """可点击交互的深空折线面积趋势图（点击任意时刻触发回放定位）"""

    point_clicked = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(132)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._metric_key = "cpu"
        self._game_mode = False
        self._values: List[Optional[float]] = []
        self._times: List[str] = []
        self._selected_idx: int = -1  # -1 表示实时最新点
        self._peak_idx: int = -1

    def set_data(
        self,
        metric_key: str,
        values: List[Optional[float]],
        times: List[str],
        selected_idx: int = -1,
        game_mode: bool = False,
    ) -> None:
        self._metric_key = metric_key
        self._values = list(values)
        self._times = list(times)
        self._selected_idx = selected_idx
        self._game_mode = game_mode

        best_val = -1.0
        best_i = -1
        for i, v in enumerate(self._values):
            if v is not None and v > best_val:
                best_val = v
                best_i = i
        self._peak_idx = best_i
        self.update()

    def _active_color(self) -> QColor:
        if self._game_mode:
            return QColor(GAME_ACCENT)
        pal = METRIC_PALETTES.get(self._metric_key, METRIC_PALETTES["cpu"])
        return QColor(pal.primary)

    def _plot_rect(self) -> QRectF:
        return QRectF(34, 24, max(10, self.width() - 46), max(10, self.height() - 44))

    def paintEvent(self, event) -> None:
        w, h = self.width(), self.height()
        if w < 20 or h < 20:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        color = self._active_color()

        # 极简深空底板
        bg_c = QColor("#0B1120") if not self._game_mode else QColor("#160C0A")
        bd_c = QColor(color)
        bd_c.setAlpha(42)
        p.setBrush(QBrush(bg_c))
        p.setPen(QPen(bd_c, 0.9))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 12, 12)

        pal = METRIC_PALETTES.get(self._metric_key, METRIC_PALETTES["cpu"])
        hdr_font = QFont("Microsoft YaHei UI", 8)
        hdr_font.setWeight(QFont.Weight.DemiBold)
        p.setFont(hdr_font)
        p.setPen(QColor("#94A3B8"))
        p.drawText(QRectF(12, 5, w - 140, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{pal.title} · 90秒趋势")

        p.setPen(QColor("#64748B"))
        p.drawText(QRectF(w - 135, 5, 123, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "点击曲线回看")

        rect = self._plot_rect()

        # 水平参考网格（0 / 50 / 100%）
        grid_font = QFont("Consolas", 7)
        p.setFont(grid_font)
        for pct in (0, 50, 100):
            y = rect.bottom() - (pct / 100.0) * rect.height()
            p.setPen(QPen(QColor(148, 163, 184, 24), 0.8))
            p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            p.setPen(QColor("#475569"))
            p.drawText(QRectF(2, y - 7, 28, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{pct}")

        valid_pairs = [(i, v) for i, v in enumerate(self._values) if v is not None]
        if not valid_pairs:
            p.setFont(QFont("Microsoft YaHei UI", 9))
            p.setPen(QColor("#64748B"))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "暂无数据")
            p.end()
            return

        n = len(self._values)
        denom = max(1, n - 1)

        def _xy(idx: int, val: float) -> QPointF:
            x = rect.left() + (idx / denom) * rect.width() if n > 1 else rect.right()
            y = rect.bottom() - (max(0.0, min(100.0, val)) / 100.0) * rect.height()
            return QPointF(x, y)

        # 连续有效段折线 + 柔和渐变填充
        segments: List[List[Tuple[int, float]]] = []
        cur_seg: List[Tuple[int, float]] = []
        for i, v in enumerate(self._values):
            if v is not None:
                cur_seg.append((i, v))
            elif cur_seg:
                segments.append(cur_seg)
                cur_seg = []
        if cur_seg:
            segments.append(cur_seg)

        for seg in segments:
            if len(seg) == 1:
                pt = _xy(seg[0][0], seg[0][1])
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(color))
                p.drawEllipse(pt, 2.8, 2.8)
                continue

            line_path = QPainterPath()
            fill_path = QPainterPath()
            p0 = _xy(seg[0][0], seg[0][1])
            line_path.moveTo(p0)
            fill_path.moveTo(QPointF(p0.x(), rect.bottom()))
            fill_path.lineTo(p0)
            for idx, val in seg[1:]:
                pt = _xy(idx, val)
                line_path.lineTo(pt)
                fill_path.lineTo(pt)
            last_pt = _xy(seg[-1][0], seg[-1][1])
            fill_path.lineTo(QPointF(last_pt.x(), rect.bottom()))
            fill_path.closeSubpath()

            grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
            c_top = QColor(color)
            c_top.setAlpha(68)
            c_bot = QColor(color)
            c_bot.setAlpha(4)
            grad.setColorAt(0.0, c_top)
            grad.setColorAt(1.0, c_bot)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(grad))
            p.drawPath(fill_path)

            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(line_path)

        # 峰值标记
        if 0 <= self._peak_idx < n and self._values[self._peak_idx] is not None:
            pk_pt = _xy(self._peak_idx, self._values[self._peak_idx])
            p.setPen(QPen(QColor("#FBBF24"), 1.2))
            p.setBrush(QBrush(QColor("#0B1120")))
            p.drawEllipse(pk_pt, 3.6, 3.6)

        # 当前回放游标（非实时或选中特定点）
        active_idx = self._selected_idx if 0 <= self._selected_idx < n else (n - 1)
        if 0 <= active_idx < n and self._values[active_idx] is not None:
            sel_pt = _xy(active_idx, self._values[active_idx])
            cursor_c = QColor("#FBBF24") if 0 <= self._selected_idx < n else color
            cursor_c_line = QColor(cursor_c)
            cursor_c_line.setAlpha(130)
            p.setPen(QPen(cursor_c_line, 1.0, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(sel_pt.x(), rect.top()), QPointF(sel_pt.x(), rect.bottom()))
            p.setPen(QPen(QColor("#FFFFFF"), 1.2))
            p.setBrush(QBrush(cursor_c))
            p.drawEllipse(sel_pt, 3.8, 3.8)

        # 底部起止时间戳
        p.setFont(grid_font)
        p.setPen(QColor("#64748B"))
        if self._times:
            p.drawText(QRectF(rect.left(), rect.bottom() + 2, 70, 14), Qt.AlignmentFlag.AlignLeft, self._times[0])
            p.drawText(QRectF(rect.right() - 70, rect.bottom() + 2, 70, 14), Qt.AlignmentFlag.AlignRight, self._times[-1])

        p.end()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and len(self._values) > 0:
            rect = self._plot_rect()
            x = event.position().x()
            if rect.left() - 6 <= x <= rect.right() + 6:
                ratio = max(0.0, min(1.0, (x - rect.left()) / max(1.0, rect.width())))
                idx = int(round(ratio * max(0, len(self._values) - 1)))
                self.point_clicked.emit(idx)
                return
        super().mousePressEvent(event)


class _MetricSwitchCard(QFrame):
    """右侧单个指标切换卡（精简弱边框，点击切换星球与趋势图指标）"""

    clicked = Signal(str)

    def __init__(self, metric_key: str, parent=None) -> None:
        super().__init__(parent)
        self.metric_key = metric_key
        self._selected = False
        self._game_mode = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(64)

        pal = METRIC_PALETTES[metric_key]
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)

        icon_name = {"cpu": "cpu", "mem": "memory", "gpu": "gpu"}.get(metric_key, "cpu")
        self.lbl_icon = QLabel()
        self.lbl_icon.setFixedSize(20, 20)
        self.lbl_icon.setStyleSheet("background: transparent;")
        self.lbl_icon.setPixmap(make_vector_icon(icon_name, pal.primary, 18).pixmap(18, 18))
        lay.addWidget(self.lbl_icon)

        mid = QVBoxLayout()
        mid.setSpacing(2)
        self.lbl_title = QLabel(pal.title)
        self.lbl_title.setStyleSheet("color: #CBD5E1; font-size: 12px; font-weight: 600; background: transparent;")
        self.lbl_sub = QLabel("等待采样")
        self.lbl_sub.setStyleSheet("color: #64748B; font-size: 11px; background: transparent;")
        mid.addWidget(self.lbl_title)
        mid.addWidget(self.lbl_sub)
        lay.addLayout(mid, 1)

        self.lbl_value = QLabel("--")
        self.lbl_value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_value.setStyleSheet(
            f"color: {pal.primary}; font-family: 'Consolas', monospace; font-size: 18px; font-weight: 700; background: transparent;"
        )
        lay.addWidget(self.lbl_value)
        self._apply_style()

    def set_state(self, selected: bool, game_mode: bool = False) -> None:
        if selected == self._selected and game_mode == self._game_mode:
            return
        self._selected = selected
        self._game_mode = game_mode
        self._apply_style()

    def set_reading(self, value_text: str, sub_text: str, available: bool = True) -> None:
        self.lbl_value.setText(value_text if available else "暂无数据")
        self.lbl_sub.setText(sub_text)
        pal = METRIC_PALETTES[self.metric_key]
        accent = GAME_ACCENT.name() if (self._game_mode and self._selected) else pal.primary
        if available:
            self.lbl_value.setStyleSheet(
                f"color: {accent}; font-family: 'Consolas', monospace; font-size: 18px; font-weight: 700; background: transparent;"
            )
        else:
            self.lbl_value.setStyleSheet(
                "color: #64748B; font-family: 'Microsoft YaHei UI', sans-serif; font-size: 12px; font-weight: 600; background: transparent;"
            )

    def _apply_style(self) -> None:
        pal = METRIC_PALETTES[self.metric_key]
        accent = GAME_ACCENT.name() if (self._game_mode and self._selected) else pal.primary
        icon_name = {"cpu": "cpu", "mem": "memory", "gpu": "gpu"}.get(self.metric_key, "cpu")
        self.lbl_icon.setPixmap(make_vector_icon(icon_name, accent if self._selected else "#64748B", 18).pixmap(18, 18))

        if self._selected:
            bg = "rgba(255, 107, 53, 0.12)" if self._game_mode else pal.soft_bg
            self.setStyleSheet(
                f"QFrame {{ background-color: {bg}; border: 1px solid {accent}; border-radius: 11px; }}"
            )
            self.lbl_title.setStyleSheet("color: #F8FAFC; font-size: 12px; font-weight: 700; background: transparent;")
        else:
            self.setStyleSheet(
                "QFrame { background-color: rgba(11, 17, 32, 0.72); border: 1px solid rgba(148, 163, 184, 0.14); border-radius: 11px; }"
                "QFrame:hover { border: 1px solid rgba(148, 163, 184, 0.34); background-color: rgba(17, 25, 45, 0.85); }"
            )
            self.lbl_title.setStyleSheet("color: #94A3B8; font-size: 12px; font-weight: 600; background: transparent;")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.metric_key)
        super().mousePressEvent(event)


class EclipseMetricPanel(QWidget):
    """首页右侧面板：CPU / 内存 / 显卡三指标切换 + 趋势图 + 游戏模式/快捷控制条"""

    metric_changed = Signal(str)
    chart_point_clicked = Signal(int)
    quick_clean_clicked = Signal()
    boost_clicked = Signal()
    game_mode_clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._current_metric = "cpu"
        self._game_mode = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self._cards: Dict[str, _MetricSwitchCard] = {}
        for key in ("cpu", "mem", "gpu"):
            card = _MetricSwitchCard(key)
            card.clicked.connect(self._on_card_clicked)
            self._cards[key] = card
            lay.addWidget(card)

        self.trend_chart = EclipseTrendChart()
        self.trend_chart.point_clicked.connect(self.chart_point_clicked.emit)
        lay.addWidget(self.trend_chart, 1)

        # 底部精简态势与快捷操作舱（双行排布，兼顾 1020x660 窄窗不截断）
        foot = QFrame()
        foot.setStyleSheet(
            "QFrame { background-color: rgba(11, 17, 32, 0.78); border: 1px solid rgba(148, 163, 184, 0.16); border-radius: 10px; }"
        )
        f_col = QVBoxLayout(foot)
        f_col.setContentsMargins(10, 8, 10, 8)
        f_col.setSpacing(6)

        self.lbl_power_hint = QLabel("常规巡航 · 电源计划读取中")
        self.lbl_power_hint.setStyleSheet("color: #94A3B8; font-size: 11.5px; background: transparent;")
        self.lbl_power_hint.setWordWrap(False)
        f_col.addWidget(self.lbl_power_hint)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(6)

        self.btn_quick_clean = QPushButton("一键清理")
        self.btn_quick_clean.setObjectName("PrimaryBtn")
        self.btn_quick_clean.setIcon(make_vector_icon("clean", "#E0F7FF", 14))
        self.btn_quick_clean.setIconSize(QSize(14, 14))
        self.btn_quick_clean.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_quick_clean.setToolTip("快速整理闲置内存并安全清理 C 盘临时缓存（默认跳过白名单与回收站）")
        self.btn_quick_clean.setStyleSheet("padding: 5px 11px; font-size: 12px;")
        self.btn_quick_clean.clicked.connect(self.quick_clean_clicked.emit)

        self.btn_trim = QPushButton("整理内存")
        self.btn_trim.setObjectName("SecondaryBtn")
        self.btn_trim.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_trim.setToolTip("仅整理后台进程闲置内存工作集，不关闭任何运行中的软件")
        self.btn_trim.setStyleSheet("padding: 5px 10px; font-size: 11.5px;")
        self.btn_trim.clicked.connect(self.boost_clicked.emit)

        self.btn_game = QPushButton("游戏模式")
        self.btn_game.setObjectName("HoloBtn")
        self.btn_game.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_game.setStyleSheet("padding: 5px 10px; font-size: 11.5px;")
        self.btn_game.clicked.connect(self.game_mode_clicked.emit)

        btn_row.addWidget(self.btn_quick_clean, 1)
        btn_row.addWidget(self.btn_trim)
        btn_row.addWidget(self.btn_game)
        f_col.addLayout(btn_row)

        self.lbl_clean_feedback = QLabel("")
        self.lbl_clean_feedback.setVisible(False)
        self.lbl_clean_feedback.setWordWrap(True)
        self.lbl_clean_feedback.setStyleSheet("color: #34D399; font-size: 11px; background: transparent;")
        f_col.addWidget(self.lbl_clean_feedback)
        lay.addWidget(foot)

        self.set_metric("cpu")

    def set_clean_feedback(self, text: str, tone: str = "ok") -> None:
        msg = (text or "").strip()
        if not msg:
            self.lbl_clean_feedback.setVisible(False)
            self.lbl_clean_feedback.setText("")
            return
        col = "#FBBF24" if tone == "warn" else ("#56CCF2" if tone == "info" else "#34D399")
        self.lbl_clean_feedback.setStyleSheet(f"color: {col}; font-size: 11px; font-weight: 600; background: transparent;")
        self.lbl_clean_feedback.setText(msg)
        self.lbl_clean_feedback.setVisible(True)

    def _on_card_clicked(self, key: str) -> None:
        self.set_metric(key)
        self.metric_changed.emit(key)

    def set_metric(self, key: str) -> None:
        if key not in self._cards:
            return
        self._current_metric = key
        for k, card in self._cards.items():
            card.set_state(k == key, self._game_mode)

    def set_game_mode(
        self,
        active: bool,
        power_plan: str = "",
        restore_failed: bool = False,
        prev_power_plan: str = "",
    ) -> None:
        self._game_mode = bool(active)
        for k, card in self._cards.items():
            card.set_state(k == self._current_metric, self._game_mode)
        if active and restore_failed:
            self.btn_game.setText("重试恢复电源")
            self.btn_game.setStyleSheet(
                "padding: 4px 10px; font-size: 11.5px; background-color: rgba(245, 158, 11, 0.24); "
                "color: #FDE68A; border: 1px solid rgba(245, 158, 11, 0.72); border-radius: 7px;"
            )
            target_txt = prev_power_plan or "原计划"
            self.lbl_power_hint.setText(f"恢复失败，待重试（原: {target_txt}）")
            self.lbl_power_hint.setStyleSheet("color: #FBBF24; font-size: 11.5px; font-weight: 600; background: transparent;")
        elif active:
            self.btn_game.setText("退出游戏模式")
            self.btn_game.setStyleSheet(
                "padding: 4px 10px; font-size: 11.5px; background-color: rgba(255, 107, 53, 0.22); "
                "color: #FED7AA; border: 1px solid rgba(255, 107, 53, 0.65); border-radius: 7px;"
            )
            plan_txt = power_plan or "高性能"
            self.lbl_power_hint.setText(f"游戏模式 · 电源: {plan_txt}")
            self.lbl_power_hint.setStyleSheet("color: #FDBA74; font-size: 11.5px; font-weight: 600; background: transparent;")
        else:
            self.btn_game.setText("游戏模式")
            self.btn_game.setStyleSheet("padding: 4px 10px; font-size: 11.5px;")
            plan_txt = power_plan or "常规"
            self.lbl_power_hint.setText(f"常规模式 · 电源: {plan_txt}")
            self.lbl_power_hint.setStyleSheet("color: #94A3B8; font-size: 11.5px; background: transparent;")

    def update_readings(
        self,
        cpu_pct: Optional[float],
        cpu_sub: str,
        mem_pct: Optional[float],
        mem_sub: str,
        gpu_pct: Optional[float],
        gpu_sub: str,
    ) -> None:
        self._cards["cpu"].set_reading(
            f"{cpu_pct:.0f}%" if cpu_pct is not None else "暂无数据",
            cpu_sub,
            available=(cpu_pct is not None),
        )
        self._cards["mem"].set_reading(
            f"{mem_pct:.0f}%" if mem_pct is not None else "暂无数据",
            mem_sub,
            available=(mem_pct is not None),
        )
        self._cards["gpu"].set_reading(
            f"{gpu_pct:.0f}%" if gpu_pct is not None else "暂无数据",
            gpu_sub,
            available=(gpu_pct is not None),
        )

    def update_chart(
        self,
        metric_key: str,
        points: List[TimelinePoint],
        selected_idx: int = -1,
    ) -> None:
        times = [pt.time_str for pt in points]
        if metric_key == "cpu":
            vals: List[Optional[float]] = [pt.cpu_pct for pt in points]
        elif metric_key == "mem":
            vals = [pt.mem_pct for pt in points]
        else:
            vals = [pt.gpu_pct if pt.gpu_available else None for pt in points]
        self.trend_chart.set_data(metric_key, vals, times, selected_idx=selected_idx, game_mode=self._game_mode)


class EclipseTimelineBar(QFrame):
    """首页 90 秒负载回放控制条（支持拖动时间轴、定位峰值、播放回放、返回实时）"""

    index_changed = Signal(int)      # >=0 表示回看该索引，-1 表示实时监控
    locate_peak_clicked = Signal()
    open_15m_clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(42)
        self.setStyleSheet(
            "QFrame { background-color: rgba(10, 15, 28, 0.78); border: 1px solid rgba(148, 163, 184, 0.14); border-radius: 10px; }"
        )

        self._point_count = 0
        self._replay_index = -1  # -1 = 实时
        self._playing = False
        self._internal_change = False

        self._play_timer = QTimer(self)
        self._play_timer.setInterval(450)
        self._play_timer.timeout.connect(self._on_play_step)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 4, 12, 4)
        lay.setSpacing(8)

        self.btn_play = QPushButton()
        self.btn_play.setObjectName("SecondaryBtn")
        self.btn_play.setFixedSize(28, 26)
        self.btn_play.setIcon(make_vector_icon("play", "#CBD5E1", 14))
        self.btn_play.setToolTip("播放 / 暂停 90 秒负载回放")
        self.btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play.clicked.connect(self.toggle_play)

        self.lbl_state = QLabel("实时监控 · 0s / 90s")
        self.lbl_state.setMinimumWidth(148)
        self.lbl_state.setStyleSheet(
            "color: #56CCF2; font-family: 'Consolas', 'Microsoft YaHei UI', monospace; font-size: 11.5px; font-weight: 600; background: transparent;"
        )

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.setEnabled(False)
        self.slider.setCursor(Qt.CursorShape.PointingHandCursor)
        self.slider.setStyleSheet(
            "QSlider::groove:horizontal { height: 4px; background: rgba(148, 163, 184, 0.22); border-radius: 2px; }"
            "QSlider::sub-page:horizontal { background: #38BDF8; border-radius: 2px; }"
            "QSlider::handle:horizontal { width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; background: #F8FAFC; border: 2px solid #38BDF8; }"
        )
        self.slider.valueChanged.connect(self._on_slider_changed)

        self.btn_peak = QPushButton("峰值")
        self.btn_peak.setObjectName("SecondaryBtn")
        self.btn_peak.setIcon(make_vector_icon("peak", "#FBBF24", 13))
        self.btn_peak.setStyleSheet("padding: 3px 9px; font-size: 11.5px;")
        self.btn_peak.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_peak.clicked.connect(self.locate_peak_clicked.emit)

        self.btn_live = QPushButton("返回实时")
        self.btn_live.setObjectName("HoloBtn")
        self.btn_live.setIcon(make_vector_icon("live", "#56CCF2", 13))
        self.btn_live.setStyleSheet("padding: 3px 9px; font-size: 11.5px;")
        self.btn_live.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_live.setVisible(False)
        self.btn_live.clicked.connect(self.return_to_live)

        self.btn_15m = QPushButton("15分钟回溯")
        self.btn_15m.setObjectName("SecondaryBtn")
        self.btn_15m.setIcon(make_vector_icon("history", "#94A3B8", 13))
        self.btn_15m.setStyleSheet("padding: 3px 9px; font-size: 11.5px;")
        self.btn_15m.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_15m.clicked.connect(self.open_15m_clicked.emit)

        lay.addWidget(self.btn_play)
        lay.addWidget(self.lbl_state)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.btn_peak)
        lay.addWidget(self.btn_live)
        lay.addWidget(self.btn_15m)

    def is_replay_mode(self) -> bool:
        return self._replay_index >= 0

    def replay_index(self) -> int:
        return self._replay_index

    def sync_points(self, points: List[TimelinePoint]) -> None:
        self._point_count = len(points)
        self._internal_change = True
        try:
            if self._point_count <= 1:
                self.slider.setRange(0, 0)
                self.slider.setValue(0)
                self.slider.setEnabled(False)
            else:
                self.slider.setRange(0, self._point_count - 1)
                self.slider.setEnabled(True)
                if self._replay_index < 0:
                    self.slider.setValue(self._point_count - 1)
                else:
                    self._replay_index = min(self._replay_index, self._point_count - 1)
                    self.slider.setValue(self._replay_index)
        finally:
            self._internal_change = False

        span_sec = 0
        if len(points) >= 2:
            span_sec = max(1, int(round(points[-1].timestamp - points[0].timestamp)))
        if self._replay_index >= 0 and 0 <= self._replay_index < len(points):
            pt = points[self._replay_index]
            self.lbl_state.setText(f"回看 {pt.time_str} ({self._replay_index + 1}/{len(points)})")
            self.lbl_state.setStyleSheet(
                "color: #FBBF24; font-family: 'Consolas', 'Microsoft YaHei UI', monospace; font-size: 11.5px; font-weight: 700; background: transparent;"
            )
            self.btn_live.setVisible(True)
        else:
            self.lbl_state.setText(f"实时监控 · 已采 {span_sec}s / 90s")
            self.lbl_state.setStyleSheet(
                "color: #56CCF2; font-family: 'Consolas', 'Microsoft YaHei UI', monospace; font-size: 11.5px; font-weight: 600; background: transparent;"
            )
            self.btn_live.setVisible(False)

    def select_index(self, idx: int) -> None:
        if self._point_count <= 0:
            return
        clamped = max(0, min(self._point_count - 1, int(idx)))
        self._replay_index = clamped
        self._internal_change = True
        try:
            self.slider.setValue(clamped)
        finally:
            self._internal_change = False
        self.btn_live.setVisible(True)
        self.index_changed.emit(clamped)

    def return_to_live(self) -> None:
        self.stop_play()
        self._replay_index = -1
        self._internal_change = True
        try:
            if self._point_count > 0:
                self.slider.setValue(self._point_count - 1)
        finally:
            self._internal_change = False
        self.btn_live.setVisible(False)
        self.index_changed.emit(-1)

    def toggle_play(self) -> None:
        if self._point_count < 2:
            return
        if self._playing:
            self.stop_play()
        else:
            self._playing = True
            self.btn_play.setIcon(make_vector_icon("pause", "#FBBF24", 14))
            if self._replay_index < 0 or self._replay_index >= self._point_count - 1:
                self.select_index(0)
            self._play_timer.start()

    def stop_play(self) -> None:
        self._playing = False
        if self._play_timer.isActive():
            self._play_timer.stop()
        self.btn_play.setIcon(make_vector_icon("play", "#CBD5E1", 14))

    def _on_play_step(self) -> None:
        if self._point_count < 2:
            self.stop_play()
            return
        nxt = self._replay_index + 1
        if nxt >= self._point_count:
            self.stop_play()
            return
        self.select_index(nxt)

    def _on_slider_changed(self, value: int) -> None:
        if self._internal_change:
            return
        self.stop_play()
        if self._point_count > 0 and value >= self._point_count - 1 and self._replay_index < 0:
            return
        self._replay_index = value
        self.btn_live.setVisible(True)
        self.index_changed.emit(value)
