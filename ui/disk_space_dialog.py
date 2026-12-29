import os
import subprocess
from typing import List, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
)

from core.cleaner import DiskSpaceReport, FolderSpaceEntry, analyze_disk_space_usage, format_size


class DiskSpaceScanWorker(QThread):
    progress = Signal(str)
    finished_report = Signal(object)

    def __init__(self, target_path: str, max_items: int = 30, recent_days: int = 7) -> None:
        super().__init__()
        self.target_path = target_path
        self.max_items = max_items
        self.recent_days = recent_days

    def run(self) -> None:
        report = analyze_disk_space_usage(
            self.target_path,
            max_items=self.max_items,
            recent_days=self.recent_days,
            progress_cb=lambda msg: self.progress.emit(msg),
            cancel_check=self.isInterruptionRequested,
        )
        self.finished_report.emit(report)


class DiskSpaceDialog(QDialog):
    """任意磁盘空间去向分析弹窗：占用最大文件夹、近期增长最快目录、支持逐层展开。"""

    def __init__(self, root_device: str, parent=None) -> None:
        super().__init__(parent)
        root_norm = root_device.strip()
        if len(root_norm) == 2 and root_norm[1] == ":":
            root_norm += "\\"
        self._root_path = root_norm
        self._current_path = root_norm
        self._history: List[str] = []
        self._worker: Optional[DiskSpaceScanWorker] = None

        self.setWindowTitle(f"磁盘空间去向 · {root_device}")
        self.resize(920, 620)
        self.setStyleSheet(
            "QDialog { background-color: #0B0F17; color: #E2E8F0; }"
            "QLabel { background: transparent; }"
            "QFrame#Panel { background-color: #111622; border: 1px solid #1E2738; border-radius: 10px; }"
            "QPushButton { background-color: #182132; color: #E2E8F0; border: 1px solid #2A3852; border-radius: 7px; padding: 6px 12px; font-weight: 600; }"
            "QPushButton:hover { border-color: #38BDF8; background-color: #1E2B42; }"
            "QTabWidget::pane { border: 1px solid #1E2738; border-radius: 8px; background: #0D1119; }"
            "QTabBar::tab { background: #141B29; color: #94A3B8; padding: 8px 16px; border-top-left-radius: 8px; border-top-right-radius: 8px; margin-right: 4px; }"
            "QTabBar::tab:selected { background: #1E2B42; color: #38BDF8; font-weight: 700; }"
            "QTableWidget { background-color: #0D1119; border: none; color: #E2E8F0; gridline-color: transparent; }"
            "QHeaderView::section { background-color: #141B29; color: #94A3B8; border: none; padding: 6px; font-weight: 600; }"
        )
        self._build_ui()
        self._start_scan(self._current_path)

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        nav = QHBoxLayout()
        self.btn_up = QPushButton("← 返回上级")
        self.btn_up.clicked.connect(self._go_up)
        self.btn_root = QPushButton("回到盘根")
        self.btn_root.clicked.connect(self._go_root)
        self.btn_open_cur = QPushButton("打开当前目录")
        self.btn_open_cur.clicked.connect(lambda: self._open_in_explorer(self._current_path))
        self.btn_rescan = QPushButton("重新扫描")
        self.btn_rescan.clicked.connect(lambda: self._start_scan(self._current_path))

        self.lbl_path = QLabel(f"当前路径：{self._current_path}")
        self.lbl_path.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #F8FAFC;")

        nav.addWidget(self.btn_up)
        nav.addWidget(self.btn_root)
        nav.addWidget(self.lbl_path, 1)
        nav.addWidget(self.btn_open_cur)
        nav.addWidget(self.btn_rescan)
        lay.addLayout(nav)

        scope_card = QFrame()
        scope_card.setObjectName("Panel")
        sc_lay = QVBoxLayout(scope_card)
        sc_lay.setContentsMargins(12, 8, 12, 8)
        sc_lay.setSpacing(3)
        self.lbl_scope = QLabel("正在准备扫描...")
        self.lbl_scope.setWordWrap(True)
        self.lbl_scope.setStyleSheet("color: #94A3B8; font-size: 12px;")
        self.lbl_progress = QLabel("")
        self.lbl_progress.setStyleSheet("color: #38BDF8; font-size: 12px; font-weight: 600;")
        sc_lay.addWidget(self.lbl_scope)
        sc_lay.addWidget(self.lbl_progress)
        lay.addWidget(scope_card)

        self.tabs = QTabWidget()
        self.tbl_top = self._make_folder_table("总占用空间")
        self.tbl_recent = self._make_folder_table("近 7 天新增/修改体积")
        self.tabs.addTab(self.tbl_top, "占用最大的文件夹")
        self.tabs.addTab(self.tbl_recent, "近期增长最快的目录（近 7 天）")
        lay.addWidget(self.tabs, 1)

        foot = QHBoxLayout()
        tip = QLabel("提示：双击任意文件夹可逐层展开下钻查看；选中行后可点击右侧按钮在资源管理器中定位。")
        tip.setStyleSheet("color: #64748B; font-size: 11.5px;")
        btn_open_sel = QPushButton("打开选中目录")
        btn_open_sel.clicked.connect(self._open_selected_dir)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.close)
        foot.addWidget(tip)
        foot.addStretch()
        foot.addWidget(btn_open_sel)
        foot.addWidget(btn_close)
        lay.addLayout(foot)

    def _make_folder_table(self, primary_label: str) -> QTableWidget:
        tbl = QTableWidget(0, 5)
        tbl.setHorizontalHeaderLabels(["文件夹名称", primary_label, "近 7 天增长", "文件数", "完整路径"])
        tbl.verticalHeader().setVisible(False)
        tbl.setShowGrid(False)
        tbl.verticalHeader().setDefaultSectionSize(34)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        hdr = tbl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        tbl.cellDoubleClicked.connect(lambda r, _c, t=tbl: self._on_drill_down(t, r))
        return tbl

    def _stop_worker(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.requestInterruption()
            self._worker.wait(1200)

    def _start_scan(self, target_path: str) -> None:
        self._stop_worker()
        self._current_path = target_path
        self.lbl_path.setText(f"当前路径：{self._current_path}")
        self.btn_up.setEnabled(os.path.normcase(self._current_path) != os.path.normcase(self._root_path))
        self.lbl_progress.setText(f"正在扫描 {target_path}，请稍候...")
        self.lbl_scope.setText("扫描范围：当前目录下一级子目录与散落文件（展示上限：每栏最多 30 项）")

        self._worker = DiskSpaceScanWorker(target_path, max_items=30, recent_days=7)
        self._worker.progress.connect(self.lbl_progress.setText)
        self._worker.finished_report.connect(self._on_scan_done)
        self._worker.start()

    def _on_scan_done(self, report: DiskSpaceReport) -> None:
        self.lbl_scope.setText(report.scope_desc)
        self.lbl_progress.setText(
            f"扫描完成：统计 {report.scanned_files:,} 个文件，跳过受限/系统目录 {report.skipped_dirs} 个"
        )
        self._fill_table(self.tbl_top, report.top_folders, primary_recent=False)
        self._fill_table(self.tbl_recent, report.recent_growth_folders, primary_recent=True)

    def _fill_table(self, tbl: QTableWidget, entries: List[FolderSpaceEntry], primary_recent: bool) -> None:
        tbl.setRowCount(len(entries))
        for r, item in enumerate(entries):
            prefix = "📁 " if item.has_subdirs else "📄 "
            name_it = QTableWidgetItem(f"{prefix}{item.name}")
            name_it.setData(Qt.ItemDataRole.UserRole, (item.path, item.has_subdirs))

            sz_str = format_size(item.size_bytes)
            rec_str = format_size(item.recent_bytes) if item.recent_bytes > 0 else "0 B"
            if primary_recent:
                col1 = QTableWidgetItem(rec_str)
                col1.setForeground(QColor("#FBBF24") if item.recent_bytes >= 500 * 1024 * 1024 else QColor("#38BDF8"))
                col2 = QTableWidgetItem(sz_str)
            else:
                col1 = QTableWidgetItem(sz_str)
                col1.setForeground(QColor("#F87171") if item.size_bytes >= 10 * 1024 ** 3 else QColor("#34D399"))
                col2 = QTableWidgetItem(rec_str)

            cnt_it = QTableWidgetItem(f"{item.file_count:,}")
            path_it = QTableWidgetItem(item.path)
            path_it.setForeground(QColor("#94A3B8"))

            tbl.setItem(r, 0, name_it)
            tbl.setItem(r, 1, col1)
            tbl.setItem(r, 2, col2)
            tbl.setItem(r, 3, cnt_it)
            tbl.setItem(r, 4, path_it)

    def _on_drill_down(self, tbl: QTableWidget, row: int) -> None:
        it = tbl.item(row, 0)
        if not it:
            return
        data = it.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        path, has_subdirs = data
        if os.path.isdir(path) and os.path.normcase(path) != os.path.normcase(self._current_path):
            self._history.append(self._current_path)
            self._start_scan(path)

    def _go_up(self) -> None:
        if self._history:
            prev = self._history.pop()
            self._start_scan(prev)
            return
        parent = os.path.dirname(self._current_path.rstrip("\\"))
        if parent and len(parent) >= 2:
            if len(parent) == 2 and parent[1] == ":":
                parent += "\\"
            self._start_scan(parent)

    def _go_root(self) -> None:
        self._history.clear()
        self._start_scan(self._root_path)

    def _open_selected_dir(self) -> None:
        tbl = self.tbl_top if self.tabs.currentIndex() == 0 else self.tbl_recent
        row = tbl.currentRow()
        if row < 0:
            self._open_in_explorer(self._current_path)
            return
        it = tbl.item(row, 0)
        if it and it.data(Qt.ItemDataRole.UserRole):
            path, _ = it.data(Qt.ItemDataRole.UserRole)
            self._open_in_explorer(path)

    def _open_in_explorer(self, path: str) -> None:
        if os.path.exists(path):
            try:
                subprocess.Popen(["explorer.exe", path])
            except Exception:
                pass

    def closeEvent(self, event) -> None:
        self._stop_worker()
        super().closeEvent(event)
