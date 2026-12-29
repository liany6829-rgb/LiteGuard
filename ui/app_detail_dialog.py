"""轻盾管家 Eclipse 应用详情轻量浮层（展示进程数、CPU/内存/读写/服务与近期趋势）"""
from typing import List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.eclipse_tokens import format_mem_mb


class _MiniAppTrend(QWidget):
    def __init__(self, history: List[Tuple[str, float, float, float]], parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(96)
        self._history = list(history)

    def paintEvent(self, event) -> None:
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        p.setBrush(QBrush(QColor("#0B1120")))
        p.setPen(QPen(QColor(148, 163, 184, 38), 0.9))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 10, 10)

        p.setFont(QFont("Microsoft YaHei UI", 8))
        p.setPen(QColor("#94A3B8"))
        p.drawText(QRectF(10, 5, w - 20, 16), Qt.AlignmentFlag.AlignLeft, "近期趋势（蓝: CPU% · 紫: 内存）")

        rect = QRectF(10, 24, max(10, w - 20), max(10, h - 34))
        if len(self._history) < 2:
            p.setPen(QColor("#64748B"))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "近期采样点不足，请稍候查看趋势")
            p.end()
            return

        n = len(self._history)
        max_cpu = max(10.0, max(x[1] for x in self._history))
        max_mem = max(64.0, max(x[2] for x in self._history))

        def _draw_series(vals: List[float], vmax: float, col: QColor) -> None:
            path = QPainterPath()
            for i, v in enumerate(vals):
                x = rect.left() + (i / max(1, n - 1)) * rect.width()
                y = rect.bottom() - (min(v, vmax) / vmax) * rect.height()
                if i == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, 1.6))
            p.drawPath(path)

        _draw_series([x[2] for x in self._history], max_mem, QColor("#A78BFA"))
        _draw_series([x[1] for x in self._history], max_cpu, QColor("#56CCF2"))
        p.end()


class AppDetailDialog(QDialog):
    """点击星球卫星或排行行时打开的应用详情面板"""

    locate_in_taskmgr = Signal(str)

    def __init__(
        self,
        app_key: str,
        label: str,
        proc_name: str,
        count: int,
        cpu_pct: float,
        mem_mb: float,
        io_mbs: float,
        gpu_mem_mb: Optional[float],
        service_names: List[str],
        history: List[Tuple[str, float, float, float]],
        replay_time: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._app_key = app_key
        self.setWindowTitle(f"应用详情 · {label}")
        self.setMinimumWidth(420)
        self.setMaximumWidth(520)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        t_col = QVBoxLayout()
        t_col.setSpacing(2)
        lbl_t = QLabel(label)
        lbl_t.setStyleSheet("color: #F8FAFC; font-size: 16px; font-weight: 700; background: transparent;")
        sub = f"{proc_name} · 回看时刻 {replay_time}" if replay_time else f"{proc_name} · 实时态势"
        lbl_s = QLabel(sub)
        lbl_s.setStyleSheet("color: #64748B; font-size: 11.5px; background: transparent;")
        t_col.addWidget(lbl_t)
        t_col.addWidget(lbl_s)
        hdr.addLayout(t_col, 1)
        lay.addLayout(hdr)

        # 关键指标网格
        grid_card = QFrame()
        grid_card.setObjectName("Card")
        grid = QGridLayout(grid_card)
        grid.setContentsMargins(14, 12, 14, 12)
        grid.setSpacing(10)

        gpu_txt = format_mem_mb(gpu_mem_mb) if gpu_mem_mb is not None else "暂无数据"
        metrics = [
            ("进程数量", f"{count} 个", "#E2E8F0"),
            ("CPU 占用", f"{cpu_pct:.1f}%", "#56CCF2"),
            ("内存占用", format_mem_mb(mem_mb), "#A78BFA"),
            ("磁盘读写", f"{io_mbs:.2f} MB/s", "#38BDF8"),
            ("显存占用", gpu_txt, "#2DD4BF" if gpu_mem_mb is not None else "#64748B"),
            ("关联服务", "、".join(service_names[:3]) if service_names else "无", "#CBD5E1"),
        ]
        for idx, (k, v, col) in enumerate(metrics):
            r, c = divmod(idx, 3)
            box = QVBoxLayout()
            box.setSpacing(2)
            lk = QLabel(k)
            lk.setStyleSheet("color: #64748B; font-size: 11px; background: transparent;")
            lv = QLabel(v)
            lv.setStyleSheet(f"color: {col}; font-family: 'Consolas', 'Microsoft YaHei UI', monospace; font-size: 13px; font-weight: 700; background: transparent;")
            lv.setWordWrap(True)
            box.addWidget(lk)
            box.addWidget(lv)
            grid.addLayout(box, r, c)
        lay.addWidget(grid_card)

        # 近期趋势图
        lay.addWidget(_MiniAppTrend(history))

        # 底部操作
        btns = QHBoxLayout()
        btns.addStretch()
        btn_close = QPushButton("关闭")
        btn_close.setObjectName("SecondaryBtn")
        btn_close.clicked.connect(self.close)

        btn_loc = QPushButton("在进程管理中定位")
        btn_loc.setObjectName("PrimaryBtn")
        btn_loc.clicked.connect(self._on_locate)

        btns.addWidget(btn_close)
        btns.addWidget(btn_loc)
        lay.addLayout(btns)

    def _on_locate(self) -> None:
        self.locate_in_taskmgr.emit(self._app_key)
        self.accept()
