"""轻盾管家 · 驱动自动匹配安装 / 旧驱动残留清理 / 文件占用解锁弹窗

设计原则：
1. 醒目清晰、步骤透明（显示微软官方来源、版本、系统适配度、还原点、验签与复扫结果）；
2. 零体积膨胀：全部基于核心轻量模块，后台线程执行不卡 UI；
3. 安全兜底：驱动安装自动建还原点+验签，旧驱动删除不加 /force，文件解锁明确展示 PID 与路径。
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
)

from core.driver_catalog import (
    CatalogDriverCandidate,
    batch_search_missing_drivers,
    download_and_install_catalog_driver,
    is_admin,
)
from core.driver_store import DriverStoreEntry, delete_obsolete_drivers, scan_obsolete_driver_store
from core.software_mgr import find_file_locking_processes


_DIALOG_QSS = """
QDialog {
    background-color: #0B1220;
    color: #E2E8F0;
}
QLabel {
    color: #E2E8F0;
    background: transparent;
}
QFrame#PanelCard {
    background-color: rgba(15, 23, 42, 0.92);
    border: 1px solid #1E293B;
    border-radius: 10px;
}
QTableWidget {
    background-color: #0F172A;
    color: #E2E8F0;
    gridline-color: #1E293B;
    border: 1px solid #1E293B;
    border-radius: 8px;
    selection-background-color: rgba(56, 189, 248, 0.22);
}
QHeaderView::section {
    background-color: #131E33;
    color: #94A3B8;
    border: none;
    border-bottom: 1px solid #1E293B;
    padding: 6px 8px;
    font-weight: 600;
}
QTextEdit {
    background-color: #09101D;
    color: #CBD5E1;
    border: 1px solid #1E293B;
    border-radius: 8px;
    font-family: Consolas, "Microsoft YaHei UI";
    font-size: 11.5px;
}
QLineEdit {
    background-color: #0F172A;
    color: #F1F5F9;
    border: 1px solid #334155;
    border-radius: 7px;
    padding: 6px 10px;
}
QPushButton {
    background-color: #1E293B;
    color: #E2E8F0;
    border: 1px solid #334155;
    border-radius: 7px;
    padding: 6px 14px;
    font-weight: 600;
}
QPushButton:hover {
    border-color: #38BDF8;
    color: #38BDF8;
}
QPushButton:disabled {
    color: #475569;
    border-color: #1E293B;
    background-color: #111827;
}
QPushButton#PrimaryBtn {
    background-color: #0EA5E9;
    color: #03101E;
    border: none;
}
QPushButton#PrimaryBtn:hover {
    background-color: #38BDF8;
    color: #03101E;
}
QPushButton#DangerBtn {
    background-color: rgba(239, 68, 68, 0.18);
    color: #FCA5A5;
    border: 1px solid rgba(248, 113, 113, 0.45);
}
QPushButton#DangerBtn:hover {
    background-color: rgba(239, 68, 68, 0.30);
    color: #FEE2E2;
}
"""


# ============================================================================
# 1. 微软官方驱动自动检索、下载、验签与一键安装对话框
# ============================================================================

class DriverCatalogInstallDialog(QDialog):
    _search_done = Signal(dict)
    _progress_sig = Signal(str, int)
    _install_done = Signal(dict)

    def __init__(
        self,
        driver_items: List[Any],
        board_os: str = "",
        on_installed_callback: Optional[Callable[[], None]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("微软官方驱动自动匹配与安全安装")
        self.resize(860, 560)
        self.setStyleSheet(_DIALOG_QSS)

        self._driver_items = list(driver_items or [])
        self._board_os = board_os
        self._on_installed_callback = on_installed_callback
        self._matched_entries: List[Dict[str, Any]] = []
        self._busy = False

        self._search_done.connect(self._on_search_finished)
        self._progress_sig.connect(self._on_install_progress)
        self._install_done.connect(self._on_install_finished)

        self._build_ui()
        self._start_search()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        # 顶部安全说明
        hdr = QFrame()
        hdr.setObjectName("PanelCard")
        hlay = QVBoxLayout(hdr)
        hlay.setContentsMargins(14, 10, 14, 10)
        hlay.setSpacing(4)
        lbl_t = QLabel("自动检索微软官方更新目录（Microsoft Update Catalog · WHQL 签名包）")
        lbl_t.setStyleSheet("font-size: 14px; font-weight: 700; color: #38BDF8;")
        self.lbl_status = QLabel("正在按硬件 ID 并发检索所有缺失驱动（代码 28），请稍候...")
        self.lbl_status.setStyleSheet("font-size: 12px; color: #CBD5E1;")
        self.lbl_status.setWordWrap(True)
        hlay.addWidget(lbl_t)
        hlay.addWidget(self.lbl_status)

        if not is_admin():
            warn = QLabel("提示：当前非管理员身份运行。你可以先预览检索结果，实际静默安装需右键「管理员身份启动轻盾管家.bat」。")
            warn.setStyleSheet("color: #FDBA74; font-size: 11.5px;")
            warn.setWordWrap(True)
            hlay.addWidget(warn)
        lay.addWidget(hdr)

        # 候选表格
        self.tbl = QTableWidget(0, 6)
        self.tbl.setHorizontalHeaderLabels(["安装", "缺失设备", "硬件 ID", "匹配到的微软官方驱动", "版本 / 大小", "系统适配"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.setColumnWidth(1, 165)
        lay.addWidget(self.tbl, 3)

        # 进度条与日志
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(6)
        self.progress.setTextVisible(False)
        self.progress.setStyleSheet(
            "QProgressBar { background: #1E293B; border: none; border-radius: 3px; }"
            "QProgressBar::chunk { background: #38BDF8; border-radius: 3px; }"
        )
        lay.addWidget(self.progress)

        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setFixedHeight(115)
        self.log_box.setPlaceholderText("这里会实时记录系统还原点、下载、签名校验与 pnputil 安装详情...")
        lay.addWidget(self.log_box)

        # 底部操作行
        bot = QHBoxLayout()
        self.chk_restore = QCheckBox("安装前自动创建 Windows 系统还原点（推荐）")
        self.chk_restore.setChecked(True)
        self.chk_restore.setStyleSheet("color: #94A3B8; font-size: 12px;")

        self.btn_install = QPushButton("一键下载并安装选中驱动")
        self.btn_install.setObjectName("PrimaryBtn")
        self.btn_install.setEnabled(False)
        self.btn_install.clicked.connect(self._start_install)

        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.close)

        bot.addWidget(self.chk_restore)
        bot.addStretch()
        bot.addWidget(self.btn_install)
        bot.addWidget(self.btn_close)
        lay.addLayout(bot)

    def _append_log(self, text: str) -> None:
        self.log_box.append(text)

    def _start_search(self) -> None:
        self._busy = True
        self.progress.setRange(0, 0)
        self.btn_install.setEnabled(False)

        def _worker():
            res = batch_search_missing_drivers(self._driver_items, os_caption=self._board_os)
            self._search_done.emit(res)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_search_finished(self, res: Dict[str, Any]) -> None:
        self._busy = False
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.lbl_status.setText(str(res.get("message") or "检索完成"))
        self._matched_entries = list(res.get("matched") or [])
        unmatched = list(res.get("unmatched") or [])

        self.tbl.setRowCount(0)
        for entry in self._matched_entries:
            cand: CatalogDriverCandidate = entry["candidate"]
            row = self.tbl.rowCount()
            self.tbl.insertRow(row)

            chk = QCheckBox()
            chk.setChecked(True)
            wrap = QFrame()
            wl = QHBoxLayout(wrap)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            wl.addWidget(chk)
            wrap.setProperty("chk_box", chk)
            self.tbl.setCellWidget(row, 0, wrap)

            self.tbl.setItem(row, 1, QTableWidgetItem(str(entry.get("device_name") or "")))
            self.tbl.setItem(row, 2, QTableWidgetItem(str(cand.matched_hw_id or "")))
            self.tbl.setItem(row, 3, QTableWidgetItem(str(cand.title or "")))
            self.tbl.setItem(row, 4, QTableWidgetItem(f"{cand.version} · {cand.size_text}"))
            self.tbl.setItem(row, 5, QTableWidgetItem(str(cand.os_match_note or "")))

        if unmatched:
            self._append_log(f"有 {len(unmatched)} 个设备未在微软目录查到直接匹配包：")
            for u in unmatched:
                self._append_log(f"  - {u.get('device_name')} ({u.get('hardware_id')}): {u.get('reason')}")

        self.btn_install.setEnabled(len(self._matched_entries) > 0)

    def _start_install(self) -> None:
        if self._busy:
            return
        selected: List[Dict[str, Any]] = []
        for row in range(self.tbl.rowCount()):
            w = self.tbl.cellWidget(row, 0)
            chk = w.property("chk_box") if w else None
            if chk and chk.isChecked() and row < len(self._matched_entries):
                selected.append(self._matched_entries[row])

        if not selected:
            QMessageBox.information(self, "提示", "请先勾选至少一项要安装的驱动。")
            return
        if not is_admin():
            QMessageBox.warning(
                self,
                "需要管理员权限",
                "静默安装系统驱动需要管理员权限。\n\n请关闭当前程序，右键点击「管理员身份启动轻盾管家.bat」以管理员身份启动后再执行一键安装。",
            )
            return

        # 对相同微软 update_id 的设备自动去重下载安装，避免重复下载同一个 INF 包
        self._busy = True
        self.btn_install.setEnabled(False)
        self.btn_close.setEnabled(False)
        self.progress.setRange(0, len(selected))
        self.progress.setValue(0)
        create_rp = self.chk_restore.isChecked()
        self._append_log(f"开始安全安装 {len(selected)} 项选中的微软官方驱动...")

        def _worker():
            installed_uids = set()
            ok_cnt = 0
            reboot_needed = False
            fail_cnt = 0
            rp_created = False
            for idx, entry in enumerate(selected, start=1):
                cand: CatalogDriverCandidate = entry["candidate"]
                dname = str(entry.get("device_name") or cand.device_name)
                if cand.update_id in installed_uids:
                    self._progress_sig.emit(f"[{idx}/{len(selected)}] {dname} 共用已安装的同一官方驱动包，已自动覆写关联。", idx)
                    ok_cnt += 1
                    continue

                def _cb(msg: str, i=idx, n=len(selected), dn=dname):
                    self._progress_sig.emit(f"[{i}/{n}] {dn}: {msg}", i - 1)

                res = download_and_install_catalog_driver(
                    cand,
                    create_restore=(create_rp and not rp_created),
                    progress_cb=_cb,
                )
                if create_rp and not rp_created:
                    rp_created = True
                    if res.get("restore_note"):
                        self._progress_sig.emit(f"  系统还原点：{res['restore_note']}", idx - 1)

                if res.get("ok"):
                    installed_uids.add(cand.update_id)
                    ok_cnt += 1
                    if res.get("status") == "reboot_required":
                        reboot_needed = True
                    self._progress_sig.emit(f"  ✓ {res.get('message')}", idx)
                else:
                    fail_cnt += 1
                    self._progress_sig.emit(f"  ✗ {res.get('message')}", idx)

            self._install_done.emit(
                {
                    "ok_count": ok_cnt,
                    "fail_count": fail_cnt,
                    "reboot_required": reboot_needed,
                }
            )

        threading.Thread(target=_worker, daemon=True).start()

    def _on_install_progress(self, msg: str, val: int) -> None:
        self._append_log(msg)
        if val >= 0:
            self.progress.setValue(min(self.progress.maximum(), val))

    def _on_install_finished(self, summary: Dict[str, Any]) -> None:
        self._busy = False
        self.btn_close.setEnabled(True)
        self.btn_install.setEnabled(True)
        self.progress.setValue(self.progress.maximum())
        ok_cnt = int(summary.get("ok_count") or 0)
        fail_cnt = int(summary.get("fail_count") or 0)
        reboot = bool(summary.get("reboot_required"))
        tail = "部分驱动需要重启电脑后生效。" if reboot else "已自动触发驱动页复查，请核对缺失数量变化。"
        done_msg = f"安装任务结束：成功 {ok_cnt} 项，失败 {fail_cnt} 项。{tail}"
        self.lbl_status.setText(done_msg)
        self._append_log("—" * 48)
        self._append_log(done_msg)
        if ok_cnt > 0 and self._on_installed_callback:
            try:
                self._on_installed_callback()
            except Exception:
                pass


# ============================================================================
# 2. 旧驱动残留安全清理对话框（借鉴 DriverStore Explorer）
# ============================================================================

class DriverStoreCleanDialog(QDialog):
    _scan_done = Signal(dict)
    _delete_done = Signal(dict)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("旧驱动残留清理（DriverStore 安全瘦身）")
        self.resize(780, 480)
        self.setStyleSheet(_DIALOG_QSS)
        self._entries: List[DriverStoreEntry] = []

        self._scan_done.connect(self._on_scan_done)
        self._delete_done.connect(self._on_delete_done)

        self._build_ui()
        self._start_scan()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        self.lbl_summary = QLabel("正在扫描 Windows 驱动仓库（DriverStore）中未使用的历代旧驱动包...")
        self.lbl_summary.setStyleSheet("font-size: 13px; font-weight: 600; color: #38BDF8;")
        self.lbl_summary.setWordWrap(True)
        lay.addWidget(self.lbl_summary)

        tip = QLabel("安全规则：仅列出「当前无任何设备占用」且「已有更新版本替代」的旧驱动包；删除时不强删，由 Windows 内核兜底保护。")
        tip.setStyleSheet("font-size: 11.5px; color: #94A3B8;")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        self.tbl = QTableWidget(0, 6)
        self.tbl.setHorizontalHeaderLabels(["清理", "发布名", "原始 INF", "厂商", "版本 / 日期", "占用体积"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        lay.addWidget(self.tbl, 1)

        row = QHBoxLayout()
        self.btn_rescan = QPushButton("重新扫描")
        self.btn_rescan.clicked.connect(self._start_scan)
        self.btn_clean = QPushButton("安全清理选中旧驱动")
        self.btn_clean.setObjectName("PrimaryBtn")
        self.btn_clean.setEnabled(False)
        self.btn_clean.clicked.connect(self._start_delete)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.close)
        row.addWidget(self.btn_rescan)
        row.addStretch()
        row.addWidget(self.btn_clean)
        row.addWidget(btn_close)
        lay.addLayout(row)

    def _start_scan(self) -> None:
        self.btn_rescan.setEnabled(False)
        self.btn_clean.setEnabled(False)
        self.lbl_summary.setText("正在扫描 DriverStore 第三方驱动与占用体积...")

        def _worker():
            self._scan_done.emit(scan_obsolete_driver_store())

        threading.Thread(target=_worker, daemon=True).start()

    def _on_scan_done(self, res: Dict[str, Any]) -> None:
        self.btn_rescan.setEnabled(True)
        self.lbl_summary.setText(str(res.get("message") or ""))
        self._entries = list(res.get("obsolete_entries") or [])
        self.tbl.setRowCount(0)
        for e in self._entries:
            r = self.tbl.rowCount()
            self.tbl.insertRow(r)
            chk = QCheckBox()
            chk.setChecked(True)
            wrap = QFrame()
            wl = QHBoxLayout(wrap)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            wl.addWidget(chk)
            wrap.setProperty("chk_box", chk)
            self.tbl.setCellWidget(r, 0, wrap)
            self.tbl.setItem(r, 1, QTableWidgetItem(e.published_name))
            self.tbl.setItem(r, 2, QTableWidgetItem(e.original_name))
            self.tbl.setItem(r, 3, QTableWidgetItem(e.provider))
            self.tbl.setItem(r, 4, QTableWidgetItem(f"{e.version} ({e.date})"))
            self.tbl.setItem(r, 5, QTableWidgetItem(f"{e.size_mb:.1f} MB"))
        self.btn_clean.setEnabled(len(self._entries) > 0)

    def _start_delete(self) -> None:
        names: List[str] = []
        for r in range(self.tbl.rowCount()):
            w = self.tbl.cellWidget(r, 0)
            chk = w.property("chk_box") if w else None
            if chk and chk.isChecked() and r < len(self._entries):
                names.append(self._entries[r].published_name)
        if not names:
            return
        self.btn_clean.setEnabled(False)
        self.lbl_summary.setText(f"正在安全卸载 {len(names)} 个旧驱动包...")

        def _worker():
            self._delete_done.emit(delete_obsolete_drivers(names))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_delete_done(self, res: Dict[str, Any]) -> None:
        msg = str(res.get("message") or "")
        if res.get("need_admin"):
            QMessageBox.warning(self, "需要管理员权限", msg)
            self.btn_clean.setEnabled(True)
            return
        QMessageBox.information(self, "旧驱动清理结果", msg)
        self._start_scan()


# ============================================================================
# 3. 文件占用排查与解除弹窗（借鉴 System Informer · Windows Restart Manager API）
# ============================================================================

class FileLockUnlockDialog(QDialog):
    def __init__(self, kill_pid_callback: Optional[Callable[[int, str], Tuple[bool, str]]] = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("文件占用排查与一键解除")
        self.resize(680, 420)
        self.setStyleSheet(_DIALOG_QSS)
        self._kill_pid_cb = kill_pid_callback
        self._lockers: List[Dict[str, Any]] = []
        self._build_ui()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        tip = QLabel("删除或移动文件时提示“文件正在被另一程序占用”？选择该文件或文件夹，即可精准查出锁定进程。")
        tip.setStyleSheet("font-size: 12.5px; color: #CBD5E1;")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        pick_row = QHBoxLayout()
        self.edit_path = QLineEdit()
        self.edit_path.setPlaceholderText("输入或选择被占用的文件 / 文件夹路径...")
        btn_file = QPushButton("选文件")
        btn_file.clicked.connect(self._pick_file)
        btn_dir = QPushButton("选文件夹")
        btn_dir.clicked.connect(self._pick_dir)
        btn_scan = QPushButton("排查占用")
        btn_scan.setObjectName("PrimaryBtn")
        btn_scan.clicked.connect(self._do_scan)
        pick_row.addWidget(self.edit_path, 1)
        pick_row.addWidget(btn_file)
        pick_row.addWidget(btn_dir)
        pick_row.addWidget(btn_scan)
        lay.addLayout(pick_row)

        self.lbl_res = QLabel("等待选择目标路径...")
        self.lbl_res.setStyleSheet("font-size: 12px; color: #38BDF8;")
        self.lbl_res.setWordWrap(True)
        lay.addWidget(self.lbl_res)

        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["进程名", "PID", "服务标识", "可执行文件路径"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.tbl, 1)

        bot = QHBoxLayout()
        self.btn_kill = QPushButton("结束选中占用进程")
        self.btn_kill.setObjectName("DangerBtn")
        self.btn_kill.setEnabled(False)
        self.btn_kill.clicked.connect(self._kill_selected)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.close)
        bot.addWidget(self.btn_kill)
        bot.addStretch()
        bot.addWidget(btn_close)
        lay.addLayout(bot)

    def _pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择被占用的文件")
        if path:
            self.edit_path.setText(path)
            self._do_scan()

    def _pick_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择被占用的文件夹")
        if path:
            self.edit_path.setText(path)
            self._do_scan()

    def _do_scan(self) -> None:
        target = self.edit_path.text().strip().strip('"')
        if not target:
            return
        res = find_file_locking_processes(target)
        self.lbl_res.setText(str(res.get("message") or ""))
        self._lockers = list(res.get("lockers") or [])
        self.tbl.setRowCount(0)
        for lk in self._lockers:
            r = self.tbl.rowCount()
            self.tbl.insertRow(r)
            self.tbl.setItem(r, 0, QTableWidgetItem(str(lk.get("name") or "")))
            self.tbl.setItem(r, 1, QTableWidgetItem(str(lk.get("pid") or "")))
            self.tbl.setItem(r, 2, QTableWidgetItem(str(lk.get("service_name") or "--")))
            self.tbl.setItem(r, 3, QTableWidgetItem(str(lk.get("exe_path") or "--")))
        self.btn_kill.setEnabled(len(self._lockers) > 0)

    def _kill_selected(self) -> None:
        row = self.tbl.currentRow()
        if row < 0 or row >= len(self._lockers):
            QMessageBox.information(self, "提示", "请先在列表中选中一个占用进程。")
            return
        lk = self._lockers[row]
        pid = int(lk["pid"])
        name = str(lk["name"])
        if lk.get("is_explorer"):
            ans = QMessageBox.question(
                self,
                "确认提示",
                "占用该文件的是 Windows 资源管理器（explorer.exe）。直接结束会导致桌面任务栏短暂闪烁重启，确认继续吗？",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        else:
            ans = QMessageBox.question(
                self,
                "确认结束进程",
                f"确定结束占用进程「{name}」(PID {pid}) 以解除文件锁定吗？\n请确保该程序内没有未保存的数据。",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        ok = False
        msg = ""
        if self._kill_pid_cb:
            ok, msg = self._kill_pid_cb(pid, name)
        else:
            try:
                import psutil
                psutil.Process(pid).terminate()
                ok, msg = True, f"已请求结束 {name} (PID {pid})"
            except Exception as exc:
                ok, msg = False, f"结束进程失败：{exc}"
        if ok:
            self.lbl_res.setText(f"✓ {msg}，正在重新复查占用...")
            self._do_scan()
        else:
            QMessageBox.warning(self, "解除失败", msg)
