"""轻盾管家 Eclipse 首页「一键清理」安全预览与执行弹窗"""
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.cleaner import (
    CleanCategory,
    clean_selected_categories_detailed,
    format_size,
    scan_safe_c_drive_junk,
)
from core.monitor import trim_all_safe_memory
from ui.icons import make_vector_icon


def _format_mem_delta(delta_mb: float) -> str:
    if delta_mb >= 0.5:
        return f"+{delta_mb:.0f} MB"
    if delta_mb <= -0.5:
        return f"{delta_mb:.0f} MB"
    return "0 MB（当前已较充裕）"


class _QuickCleanScanWorker(QThread):
    progress = Signal(str, int)
    finished_scan = Signal(list, bool)

    def __init__(self, scan_fn: Optional[Callable] = None) -> None:
        super().__init__()
        self._cancel = False
        self._scan_fn = scan_fn or scan_safe_c_drive_junk

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            cats = self._scan_fn(
                progress_cb=lambda msg, pct: self.progress.emit(msg, pct),
                cancel_check=lambda: self._cancel,
            )
        except Exception:
            cats = []
        self.finished_scan.emit(list(cats or []), self._cancel)


class _QuickCleanExecWorker(QThread):
    progress = Signal(str, int)
    finished_clean = Signal(object)

    def __init__(
        self,
        do_trim: bool,
        categories: List[CleanCategory],
        trim_fn: Optional[Callable] = None,
        clean_fn: Optional[Callable] = None,
    ) -> None:
        super().__init__()
        self.do_trim = bool(do_trim)
        self.categories = list(categories)
        self._trim_fn = trim_fn or trim_all_safe_memory
        self._clean_fn = clean_fn or clean_selected_categories_detailed

    def run(self) -> None:
        trimmed_procs = 0
        mem_delta_mb = 0.0
        trim_error = ""

        has_cats = len(self.categories) > 0
        if self.do_trim:
            self.progress.emit("正在整理后台闲置内存工作集...", 12 if has_cats else 35)
            try:
                trimmed_procs, mem_delta_mb = self._trim_fn()
            except Exception as exc:
                trim_error = str(exc)

        junk_report: Dict[str, Any] = {
            "freed_bytes": 0,
            "deleted_files": 0,
            "skipped_files": 0,
            "failed_files": 0,
            "failure_reasons": [],
        }

        if has_cats:
            base = 25 if self.do_trim else 0
            span = 100 - base

            def _on_prog(msg: str, pct: int) -> None:
                mapped = min(99, base + int(pct * span / 100))
                self.progress.emit(msg, mapped)

            junk_report = self._clean_fn(self.categories, progress_cb=_on_prog)

        self.progress.emit("一键清理已完成", 100)
        self.finished_clean.emit(
            {
                "did_trim": self.do_trim,
                "trimmed_procs": int(trimmed_procs),
                "mem_delta_mb": float(mem_delta_mb),
                "trim_error": trim_error,
                "cleaned_categories": len(self.categories),
                "cleaned_ids": [c.id for c in self.categories],
                "freed_bytes": int(junk_report.get("freed_bytes", 0)),
                "deleted_files": int(junk_report.get("deleted_files", 0)),
                "skipped_files": int(junk_report.get("skipped_files", 0)),
                "failed_files": int(junk_report.get("failed_files", 0)),
                "failure_reasons": list(junk_report.get("failure_reasons", [])),
            }
        )


class QuickCleanDialog(QDialog):
    """首页「一键清理」弹窗：整理闲置内存 + 清理安全级 C 盘临时缓存"""

    open_daily_clean = Signal()
    open_c_drive_clean = Signal()
    clean_completed = Signal(object)

    def __init__(
        self,
        mem_summary: str = "",
        parent=None,
        auto_scan: bool = True,
        scan_fn: Optional[Callable] = None,
        trim_fn: Optional[Callable] = None,
        clean_fn: Optional[Callable] = None,
    ) -> None:
        super().__init__(parent)
        self._scan_fn = scan_fn
        self._trim_fn = trim_fn
        self._clean_fn = clean_fn
        self._categories: List[CleanCategory] = []
        self._scan_worker: Optional[_QuickCleanScanWorker] = None
        self._exec_worker: Optional[_QuickCleanExecWorker] = None
        self._has_finished_once = False

        self.setWindowTitle("一键清理 · 安全内存整理与缓存清理")
        self.setMinimumWidth(640)
        self.setMinimumHeight(480)
        self.resize(700, 530)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        # 头部标题与安全边界说明
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        icon_lbl = QLabel()
        icon_lbl.setPixmap(make_vector_icon("clean", "#56CCF2", 22).pixmap(22, 22))
        icon_lbl.setStyleSheet("background: transparent;")
        hdr.addWidget(icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        lbl_title = QLabel("一键清理（安全模式）")
        lbl_title.setStyleSheet("font-size: 16px; font-weight: 700; color: #F8FAFC; background: transparent;")
        lbl_desc = QLabel("整理后台闲置内存工作集，并清理安全级 C 盘临时缓存；默认跳过白名单进程与回收站，不关闭正在使用的软件。")
        lbl_desc.setStyleSheet("font-size: 12px; color: #94A3B8; background: transparent;")
        lbl_desc.setWordWrap(True)
        title_col.addWidget(lbl_title)
        title_col.addWidget(lbl_desc)
        hdr.addLayout(title_col, 1)
        lay.addLayout(hdr)

        # 状态与进度条卡片
        status_card = QFrame()
        status_card.setObjectName("Card")
        st_lay = QVBoxLayout(status_card)
        st_lay.setContentsMargins(14, 10, 14, 10)
        st_lay.setSpacing(8)

        st_top = QHBoxLayout()
        st_top.setSpacing(8)
        self.lbl_phase = QLabel("准备扫描")
        self.lbl_phase.setStyleSheet(
            "color: #56CCF2; background-color: rgba(86, 204, 242, 0.14); "
            "border: 1px solid rgba(86, 204, 242, 0.42); border-radius: 10px; "
            "padding: 2px 10px; font-size: 11.5px; font-weight: 600;"
        )
        self.lbl_status = QLabel("正在扫描安全级 C 盘临时缓存...")
        self.lbl_status.setStyleSheet("color: #CBD5E1; font-size: 12px; background: transparent;")
        self.lbl_status.setWordWrap(True)
        self.btn_rescan = QPushButton("重新扫描")
        self.btn_rescan.setObjectName("SecondaryBtn")
        self.btn_rescan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rescan.setStyleSheet("padding: 4px 10px; font-size: 11.5px;")
        self.btn_rescan.clicked.connect(self.start_scan)
        st_top.addWidget(self.lbl_phase)
        st_top.addWidget(self.lbl_status, 1)
        st_top.addWidget(self.btn_rescan)
        st_lay.addLayout(st_top)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFixedHeight(8)
        st_lay.addWidget(self.progress)
        lay.addWidget(status_card)

        # 清理结果反馈横幅（执行完成后显示）
        self.result_card = QFrame()
        self.result_card.setObjectName("Card")
        self.result_card.setVisible(False)
        rc_lay = QVBoxLayout(self.result_card)
        rc_lay.setContentsMargins(14, 10, 14, 10)
        rc_lay.setSpacing(4)
        self.lbl_result_title = QLabel("")
        self.lbl_result_title.setStyleSheet("color: #34D399; font-weight: 700; font-size: 13px; background: transparent;")
        self.lbl_result_detail = QLabel("")
        self.lbl_result_detail.setWordWrap(True)
        self.lbl_result_detail.setStyleSheet("color: #E2E8F0; font-size: 12px; background: transparent;")
        rc_lay.addWidget(self.lbl_result_title)
        rc_lay.addWidget(self.lbl_result_detail)
        lay.addWidget(self.result_card)

        # 内存整理勾选卡片
        mem_card = QFrame()
        mem_card.setObjectName("Card")
        m_lay = QHBoxLayout(mem_card)
        m_lay.setContentsMargins(14, 10, 14, 10)
        m_lay.setSpacing(10)

        self.chk_trim_mem = QCheckBox("整理闲置内存工作集")
        self.chk_trim_mem.setChecked(True)
        self.chk_trim_mem.setStyleSheet("font-weight: 700; color: #F8FAFC; font-size: 12.5px; background: transparent;")
        self.chk_trim_mem.stateChanged.connect(self._update_summary)

        mem_hint_txt = f"不关闭运行中的程序，安全释放后台闲置占用{(' · 当前 ' + mem_summary) if mem_summary else ''}"
        self.lbl_mem_hint = QLabel(mem_hint_txt)
        self.lbl_mem_hint.setStyleSheet("color: #94A3B8; font-size: 11.5px; background: transparent;")
        self.lbl_mem_hint.setWordWrap(True)

        m_lay.addWidget(self.chk_trim_mem)
        m_lay.addWidget(self.lbl_mem_hint, 1)
        lay.addWidget(mem_card)

        # 安全级 C 盘缓存预览表
        lbl_tbl = QLabel("安全级 C 盘临时缓存（不含回收站与系统更新包）")
        lbl_tbl.setObjectName("SectionTitle")
        lay.addWidget(lbl_tbl)

        self.tbl_cats = QTableWidget(0, 5)
        self.tbl_cats.setHorizontalHeaderLabels(["清理", "缓存分类", "文件数", "预计释放", "说明"])
        self.tbl_cats.verticalHeader().setVisible(False)
        self.tbl_cats.setShowGrid(False)
        self.tbl_cats.verticalHeader().setDefaultSectionSize(34)
        self.tbl_cats.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_cats.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_cats.setAlternatingRowColors(True)
        self.tbl_cats.itemChanged.connect(self._update_summary)

        hdr_view = self.tbl_cats.horizontalHeader()
        hdr_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.tbl_cats.setColumnWidth(0, 44)
        self.tbl_cats.setColumnWidth(1, 185)
        self.tbl_cats.setColumnWidth(2, 68)
        self.tbl_cats.setColumnWidth(3, 86)
        lay.addWidget(self.tbl_cats, 1)

        # 汇总与执行操作栏
        action_bar = QFrame()
        action_bar.setObjectName("CleanBottomBar")
        ab_lay = QHBoxLayout(action_bar)
        ab_lay.setContentsMargins(14, 10, 14, 10)
        ab_lay.setSpacing(10)

        self.lbl_summary = QLabel("正在统计可安全清理项...")
        self.lbl_summary.setStyleSheet("color: #F8FAFC; font-weight: 600; font-size: 12.5px; background: transparent;")
        self.lbl_summary.setWordWrap(True)

        self.btn_execute = QPushButton("立即一键清理")
        self.btn_execute.setObjectName("PrimaryBtn")
        self.btn_execute.setIcon(make_vector_icon("clean", "#E0F7FF", 15))
        self.btn_execute.setIconSize(QSize(15, 15))
        self.btn_execute.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_execute.setEnabled(False)
        self.btn_execute.clicked.connect(self.start_clean)

        self.btn_close = QPushButton("关闭")
        self.btn_close.setObjectName("SecondaryBtn")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.close)

        ab_lay.addWidget(self.lbl_summary, 1)
        ab_lay.addWidget(self.btn_execute)
        ab_lay.addWidget(self.btn_close)
        lay.addWidget(action_bar)

        # 底部进阶直达入口
        nav_row = QHBoxLayout()
        nav_row.setSpacing(8)
        lbl_more = QLabel("需要进一步清理？")
        lbl_more.setObjectName("MutedText")

        self.btn_go_daily = QPushButton("前往日常后台清理 →")
        self.btn_go_daily.setObjectName("SecondaryBtn")
        self.btn_go_daily.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_go_daily.setStyleSheet("padding: 4px 10px; font-size: 11.5px;")
        self.btn_go_daily.clicked.connect(self._on_go_daily)

        self.btn_go_cdrive = QPushButton("前往 C 盘深度清理 →")
        self.btn_go_cdrive.setObjectName("SecondaryBtn")
        self.btn_go_cdrive.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_go_cdrive.setStyleSheet("padding: 4px 10px; font-size: 11.5px;")
        self.btn_go_cdrive.clicked.connect(self._on_go_cdrive)

        nav_row.addWidget(lbl_more)
        nav_row.addWidget(self.btn_go_daily)
        nav_row.addWidget(self.btn_go_cdrive)
        nav_row.addStretch()
        lay.addLayout(nav_row)

        if auto_scan:
            self.start_scan()

    def is_cleaning_running(self) -> bool:
        return bool(self._exec_worker and self._exec_worker.isRunning())

    def _set_phase(self, text: str, tone: str = "info") -> None:
        palettes = {
            "info": ("#56CCF2", "rgba(86, 204, 242, 0.14)", "rgba(86, 204, 242, 0.42)"),
            "ok": ("#34D399", "rgba(52, 211, 153, 0.14)", "rgba(52, 211, 153, 0.42)"),
            "warn": ("#FBBF24", "rgba(251, 191, 36, 0.14)", "rgba(251, 191, 36, 0.42)"),
        }
        fg, bg, bd = palettes.get(tone, palettes["info"])
        self.lbl_phase.setText(text)
        self.lbl_phase.setStyleSheet(
            f"color: {fg}; background-color: {bg}; border: 1px solid {bd}; "
            "border-radius: 10px; padding: 2px 10px; font-size: 11.5px; font-weight: 600;"
        )

    def start_scan(self) -> None:
        if self.is_cleaning_running():
            return
        if self._scan_worker and self._scan_worker.isRunning():
            return
        self.result_card.setVisible(False)
        self._set_phase("扫描中", "info")
        self.lbl_status.setText("正在扫描安全级 C 盘临时缓存（自动跳过回收站与系统更新包）...")
        self.progress.setValue(8)
        self.btn_rescan.setEnabled(False)
        self.btn_execute.setEnabled(False)
        self.chk_trim_mem.setEnabled(False)
        self.tbl_cats.setEnabled(False)

        self._scan_worker = _QuickCleanScanWorker(scan_fn=self._scan_fn)
        self._scan_worker.progress.connect(self._on_progress)
        self._scan_worker.finished_scan.connect(self._on_scan_done)
        self._scan_worker.start()

    def _on_progress(self, msg: str, pct: int) -> None:
        self.lbl_status.setText(msg)
        self.progress.setValue(max(0, min(100, int(pct))))

    def _on_scan_done(self, categories: List[CleanCategory], cancelled: bool) -> None:
        self.btn_rescan.setEnabled(True)
        self.chk_trim_mem.setEnabled(True)
        self.tbl_cats.setEnabled(True)
        if cancelled:
            self._set_phase("已取消", "warn")
            self.lbl_status.setText("扫描已取消，可点击「重新扫描」再次检测。")
            return

        self._categories = list(categories)
        self._populate_table()
        total_bytes = sum(c.size_bytes for c in self._categories)
        total_files = sum(c.file_count for c in self._categories)
        self.progress.setValue(100)
        self._set_phase("可安全清理", "ok")
        self.lbl_status.setText(
            f"扫描完成：发现 {len(self._categories)} 类安全缓存，共 {total_files} 个文件（{format_size(total_bytes)}）"
        )
        self._update_summary()

    def _populate_table(self) -> None:
        self.tbl_cats.blockSignals(True)
        self.tbl_cats.setRowCount(0)
        for cat in self._categories:
            row = self.tbl_cats.rowCount()
            self.tbl_cats.insertRow(row)

            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(
                Qt.CheckState.Checked if cat.size_bytes > 0 else Qt.CheckState.Unchecked
            )
            chk.setData(Qt.ItemDataRole.UserRole, cat.id)
            self.tbl_cats.setItem(row, 0, chk)

            it_title = QTableWidgetItem(cat.title)
            it_cnt = QTableWidgetItem(str(cat.file_count))
            it_cnt.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_sz = QTableWidgetItem(format_size(cat.size_bytes))
            it_sz.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if cat.size_bytes >= 50 * 1024 * 1024:
                it_sz.setForeground(QColor("#FBBF24"))
            elif cat.size_bytes > 0:
                it_sz.setForeground(QColor("#56CCF2"))
            else:
                it_sz.setForeground(QColor("#64748B"))
            it_desc = QTableWidgetItem(cat.desc)
            it_desc.setForeground(QColor("#94A3B8"))

            self.tbl_cats.setItem(row, 1, it_title)
            self.tbl_cats.setItem(row, 2, it_cnt)
            self.tbl_cats.setItem(row, 3, it_sz)
            self.tbl_cats.setItem(row, 4, it_desc)
        self.tbl_cats.blockSignals(False)

    def _selected_categories(self) -> List[CleanCategory]:
        by_id = {c.id: c for c in self._categories}
        selected: List[CleanCategory] = []
        for row in range(self.tbl_cats.rowCount()):
            chk = self.tbl_cats.item(row, 0)
            if chk and chk.checkState() == Qt.CheckState.Checked:
                cid = chk.data(Qt.ItemDataRole.UserRole)
                cat = by_id.get(cid)
                if cat is not None and cat.size_bytes > 0:
                    selected.append(cat)
        return selected

    def _update_summary(self) -> None:
        if self.is_cleaning_running() or (self._scan_worker and self._scan_worker.isRunning()):
            return
        do_trim = self.chk_trim_mem.isChecked()
        selected = self._selected_categories()
        est_bytes = sum(c.size_bytes for c in selected)

        parts: List[str] = []
        if do_trim:
            parts.append("整理闲置内存")
        if selected:
            parts.append(f"{len(selected)} 类安全缓存（预计释放 {format_size(est_bytes)}）")

        if parts:
            self.lbl_summary.setText("已选：" + " + ".join(parts))
            self.btn_execute.setEnabled(True)
            self.btn_execute.setText("再次一键清理" if self._has_finished_once else "立即一键清理")
        else:
            self.lbl_summary.setText("未勾选清理项（请至少勾选「整理闲置内存」或一项安全缓存）")
            self.btn_execute.setEnabled(False)

    def start_clean(self) -> None:
        if self.is_cleaning_running() or (self._scan_worker and self._scan_worker.isRunning()):
            return
        do_trim = self.chk_trim_mem.isChecked()
        selected = self._selected_categories()
        if not do_trim and not selected:
            return

        self.result_card.setVisible(False)
        self._set_phase("清理中", "info")
        self.lbl_status.setText("正在执行安全一键清理，请稍候...")
        self.progress.setValue(6)
        self.btn_execute.setEnabled(False)
        self.btn_rescan.setEnabled(False)
        self.chk_trim_mem.setEnabled(False)
        self.tbl_cats.setEnabled(False)
        self.btn_go_daily.setEnabled(False)
        self.btn_go_cdrive.setEnabled(False)

        self._exec_worker = _QuickCleanExecWorker(
            do_trim=do_trim,
            categories=selected,
            trim_fn=self._trim_fn,
            clean_fn=self._clean_fn,
        )
        self._exec_worker.progress.connect(self._on_progress)
        self._exec_worker.finished_clean.connect(self._on_clean_done)
        self._exec_worker.start()

    def _on_clean_done(self, report: Dict[str, Any]) -> None:
        self._has_finished_once = True
        self.btn_rescan.setEnabled(True)
        self.chk_trim_mem.setEnabled(True)
        self.tbl_cats.setEnabled(True)
        self.btn_go_daily.setEnabled(True)
        self.btn_go_cdrive.setEnabled(True)
        self.progress.setValue(100)

        did_trim = bool(report.get("did_trim", False))
        trimmed_procs = int(report.get("trimmed_procs", 0))
        mem_delta_mb = float(report.get("mem_delta_mb", 0.0))
        trim_error = str(report.get("trim_error", "") or "")
        cleaned_cats = int(report.get("cleaned_categories", 0))
        freed_bytes = int(report.get("freed_bytes", 0))
        deleted_files = int(report.get("deleted_files", 0))
        skipped_files = int(report.get("skipped_files", 0))
        failed_files = int(report.get("failed_files", 0))
        failure_reasons = list(report.get("failure_reasons", []))

        has_issue = bool(trim_error) or failed_files > 0
        if has_issue:
            self._set_phase("部分完成", "warn")
            self.lbl_result_title.setText("一键清理已结束（部分文件被占用或权限不足）")
            self.lbl_result_title.setStyleSheet(
                "color: #FBBF24; font-weight: 700; font-size: 13px; background: transparent;"
            )
        else:
            self._set_phase("清理完成", "ok")
            self.lbl_result_title.setText("一键清理完成")
            self.lbl_result_title.setStyleSheet(
                "color: #34D399; font-weight: 700; font-size: 13px; background: transparent;"
            )

        lines: List[str] = []
        if did_trim:
            if trim_error:
                lines.append(f"• 内存整理：执行异常（{trim_error}）")
            else:
                lines.append(
                    f"• 内存整理：扫描 {trimmed_procs} 个后台进程，可用物理内存变化 {_format_mem_delta(mem_delta_mb)}"
                )
        if cleaned_cats > 0:
            line = f"• C 盘安全缓存：清理 {deleted_files} 个文件，释放 {format_size(freed_bytes)}"
            extra: List[str] = []
            if skipped_files > 0:
                extra.append(f"跳过占用 {skipped_files} 项")
            if failed_files > 0:
                extra.append(f"失败 {failed_files} 项")
            if extra:
                line += "（" + "，".join(extra) + "）"
            lines.append(line)
        elif not did_trim:
            lines.append("• 未执行任何清理项。")

        if failure_reasons:
            lines.append("• 说明：" + "；".join(failure_reasons[:3]))

        self.lbl_result_detail.setText("\n".join(lines))
        self.result_card.setVisible(True)
        self.lbl_status.setText(
            f"本次释放磁盘 {format_size(freed_bytes)}"
            + (f" · 可用内存变化 {_format_mem_delta(mem_delta_mb)}" if did_trim and not trim_error else "")
        )

        # 将已执行过的缓存行清空并取消勾选，避免重复误点
        cleaned_ids = set(report.get("cleaned_ids", []))
        for cat in self._categories:
            if cat.id in cleaned_ids:
                cat.size_bytes = 0
                cat.file_count = 0
        self._populate_table()
        self._update_summary()
        self.clean_completed.emit(report)

    def _on_go_daily(self) -> None:
        if self.is_cleaning_running():
            return
        self.close()
        self.open_daily_clean.emit()

    def _on_go_cdrive(self) -> None:
        if self.is_cleaning_running():
            return
        self.close()
        self.open_c_drive_clean.emit()

    def closeEvent(self, event) -> None:
        if self.is_cleaning_running():
            ans = QMessageBox.question(
                self,
                "一键清理正在执行",
                "安全一键清理尚未完成，建议等待几秒自动结束。\n\n是否强制关闭弹窗？（当前文件操作完成后自动停止）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        if self._scan_worker and self._scan_worker.isRunning():
            self._scan_worker.cancel()
            self._scan_worker.wait(1500)
        super().closeEvent(event)
