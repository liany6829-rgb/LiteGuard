from typing import List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.monitor import SystemMonitor, TimelineAppPeak, TimelinePoint
from ui.widgets import StutterTimelineChart


class StutterBacktrackDialog(QDialog):
    """「刚才卡在哪」——最近 15 分钟卡顿回溯分析窗口。"""

    locate_app = Signal(str)  # 发送应用 key 或名称，跳转任务管理器定位

    def __init__(self, monitor: SystemMonitor, parent=None) -> None:
        super().__init__(parent)
        self.monitor = monitor
        self._points: List[TimelinePoint] = []
        self._metric = "cpu"
        self.setWindowTitle("刚才卡在哪 · 最近 15 分钟卡顿回溯")
        self.resize(960, 650)
        self.setStyleSheet(
            "QDialog { background-color: #0B0F17; color: #E2E8F0; }"
            "QLabel { background: transparent; }"
            "QFrame#Panel { background-color: #111622; border: 1px solid #1E2738; border-radius: 12px; }"
            "QPushButton { background-color: #182132; color: #E2E8F0; border: 1px solid #2A3852; border-radius: 7px; padding: 6px 12px; font-weight: 600; }"
            "QPushButton:hover { border-color: #38BDF8; background-color: #1E2B42; }"
            "QPushButton:checked { background-color: #0EA5E9; color: #081018; border-color: #38BDF8; }"
            "QTableWidget { background-color: #0D1119; border: 1px solid #1E2738; border-radius: 8px; color: #E2E8F0; gridline-color: transparent; }"
            "QHeaderView::section { background-color: #141B29; color: #94A3B8; border: none; padding: 6px; font-weight: 600; }"
        )
        self._build_ui()
        self.refresh_timeline()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        t = QLabel("刚才卡在哪 · 最近 15 分钟负载回溯")
        t.setStyleSheet("font-size: 16px; font-weight: 700; color: #F8FAFC;")
        self.lbl_scope = QLabel("正在加载最近 15 分钟采样点...")
        self.lbl_scope.setStyleSheet("font-size: 12px; color: #94A3B8;")
        title_box.addWidget(t)
        title_box.addWidget(self.lbl_scope)
        hdr.addLayout(title_box, 1)

        self.btn_cpu = QPushButton("CPU 峰值")
        self.btn_mem = QPushButton("可用内存低谷")
        self.btn_disk = QPushButton("磁盘吞吐峰值")
        for b in (self.btn_cpu, self.btn_mem, self.btn_disk):
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cpu.setChecked(True)
        self.metric_group = QButtonGroup(self)
        self.metric_group.addButton(self.btn_cpu, 0)
        self.metric_group.addButton(self.btn_mem, 1)
        self.metric_group.addButton(self.btn_disk, 2)
        self.btn_cpu.clicked.connect(lambda: self._switch_metric("cpu"))
        self.btn_mem.clicked.connect(lambda: self._switch_metric("mem_free"))
        self.btn_disk.clicked.connect(lambda: self._switch_metric("disk"))

        btn_jump_peak = QPushButton("跳到最卡时刻")
        btn_jump_peak.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_jump_peak.clicked.connect(self._jump_to_peak)

        btn_refresh = QPushButton("刷新数据")
        btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_refresh.clicked.connect(self.refresh_timeline)

        hdr.addWidget(self.btn_cpu)
        hdr.addWidget(self.btn_mem)
        hdr.addWidget(self.btn_disk)
        hdr.addWidget(btn_jump_peak)
        hdr.addWidget(btn_refresh)
        lay.addLayout(hdr)

        self.chart = StutterTimelineChart(self)
        self.chart.point_selected.connect(self._on_point_selected)
        lay.addWidget(self.chart)

        info_card = QFrame()
        info_card.setObjectName("Panel")
        info_lay = QHBoxLayout(info_card)
        info_lay.setContentsMargins(14, 10, 14, 10)
        self.lbl_point_summary = QLabel("点击上方时间轴上的任意峰值点，查看当时系统指标与占用最高的应用。")
        self.lbl_point_summary.setStyleSheet("font-size: 13px; font-weight: 600; color: #38BDF8;")
        self.lbl_point_summary.setWordWrap(True)
        info_lay.addWidget(self.lbl_point_summary, 1)
        lay.addWidget(info_card)

        tables_row = QHBoxLayout()
        tables_row.setSpacing(12)

        self.tbl_cpu = self._make_rank_table("当时 CPU 最高", "CPU%")
        self.tbl_mem = self._make_rank_table("当时内存最高", "内存")
        self.tbl_io = self._make_rank_table("当时读写最高", "读写速率")

        tables_row.addWidget(self._wrap_table("CPU 占用最高应用", self.tbl_cpu), 1)
        tables_row.addWidget(self._wrap_table("内存占用最高应用", self.tbl_mem), 1)
        tables_row.addWidget(self._wrap_table("磁盘读写最高应用", self.tbl_io), 1)
        lay.addLayout(tables_row, 1)

        foot = QHBoxLayout()
        tip = QLabel("提示：双击下方任意应用行，可直接跳转到任务管理器定位该进程。")
        tip.setStyleSheet("color: #64748B; font-size: 11.5px;")
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.close)
        foot.addWidget(tip)
        foot.addStretch()
        foot.addWidget(btn_close)
        lay.addLayout(foot)

    def _make_rank_table(self, _title: str, val_col: str) -> QTableWidget:
        tbl = QTableWidget(0, 2)
        tbl.setHorizontalHeaderLabels(["应用名称", val_col])
        tbl.verticalHeader().setVisible(False)
        tbl.setShowGrid(False)
        tbl.verticalHeader().setDefaultSectionSize(32)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        hdr = tbl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        tbl.cellDoubleClicked.connect(lambda r, _c, t=tbl: self._on_row_double_clicked(t, r))
        return tbl

    def _wrap_table(self, title: str, tbl: QTableWidget) -> QFrame:
        box = QFrame()
        box.setObjectName("Panel")
        vl = QVBoxLayout(box)
        vl.setContentsMargins(10, 10, 10, 10)
        vl.setSpacing(6)
        lbl = QLabel(title)
        lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #CBD5E1;")
        vl.addWidget(lbl)
        vl.addWidget(tbl, 1)
        return box

    def _switch_metric(self, metric: str) -> None:
        self._metric = metric
        self.chart.set_data(self._points, metric=metric)
        pk = self.chart.peak_index()
        if pk >= 0:
            self._render_point(pk)

    def _jump_to_peak(self) -> None:
        pk = self.chart.peak_index()
        if pk >= 0:
            self.chart.select_index(pk)

    def refresh_timeline(self) -> None:
        self._points = self.monitor.get_timeline_history(window_sec=900.0)
        if self._points:
            span_sec = max(0.0, self._points[-1].timestamp - self._points[0].timestamp)
            span_min = span_sec / 60.0
            self.lbl_scope.setText(
                f"已记录最近 {span_min:.1f} 分钟（共 {len(self._points)} 个采样点，最长保留 15 分钟）· "
                f"时间范围 {self._points[0].time_str} ~ {self._points[-1].time_str}"
            )
        else:
            self.lbl_scope.setText("暂无历史采样点，请等待 2 秒后刷新。")
        self.chart.set_data(self._points, metric=self._metric)
        pk = self.chart.peak_index()
        if pk >= 0:
            self._render_point(pk)
        else:
            self._clear_tables()

    def _on_point_selected(self, idx: int) -> None:
        self._render_point(idx)

    def _clear_tables(self) -> None:
        for tbl in (self.tbl_cpu, self.tbl_mem, self.tbl_io):
            tbl.setRowCount(0)

    def _render_point(self, idx: int) -> None:
        if idx < 0 or idx >= len(self._points):
            return
        pt = self._points[idx]
        detail_hint = "（含该时刻进程详情）" if pt.has_process_detail else "（托盘轻量采样，沿用最近进程快照）"
        self.lbl_point_summary.setText(
            f"采样时间：{pt.time_str}   ·   CPU {pt.cpu_pct:.1f}%   ·   "
            f"可用内存 {pt.mem_free_gb:.2f} GB（已用 {pt.mem_pct:.1f}%）   ·   "
            f"磁盘吞吐 {pt.disk_total_mbs:.2f} MB/s（读 {pt.disk_read_mbs:.1f} / 写 {pt.disk_write_mbs:.1f}）  {detail_hint}"
        )
        self._fill_rank_table(self.tbl_cpu, pt.top_cpu, "cpu")
        self._fill_rank_table(self.tbl_mem, pt.top_mem, "mem")
        self._fill_rank_table(self.tbl_io, pt.top_io, "io")

    def _fill_rank_table(self, tbl: QTableWidget, items: List[TimelineAppPeak], mode: str) -> None:
        tbl.setRowCount(len(items))
        for r, item in enumerate(items):
            name_it = QTableWidgetItem(f"{item.label} ({item.name})")
            name_it.setData(Qt.ItemDataRole.UserRole, item.key)
            if mode == "cpu":
                val_str = f"{item.cpu_pct:.1f}%"
                col = QColor("#F87171") if item.cpu_pct >= 25 else QColor("#38BDF8")
            elif mode == "mem":
                val_str = f"{item.mem_mb / 1024:.2f} GB" if item.mem_mb >= 1024 else f"{item.mem_mb:.0f} MB"
                col = QColor("#F87171") if item.mem_mb >= 1500 else QColor("#34D399")
            else:
                val_str = f"{item.io_mbs:.2f} MB/s"
                col = QColor("#F87171") if item.io_mbs >= 10 else QColor("#FBBF24")
            val_it = QTableWidgetItem(val_str)
            val_it.setForeground(col)
            tbl.setItem(r, 0, name_it)
            tbl.setItem(r, 1, val_it)

    def _on_row_double_clicked(self, tbl: QTableWidget, row: int) -> None:
        it = tbl.item(row, 0)
        if not it:
            return
        key = it.data(Qt.ItemDataRole.UserRole)
        if key:
            self.locate_app.emit(str(key))
            self.close()
