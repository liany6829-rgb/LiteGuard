"""轻盾管家 · 极简轻量软件升级与卸载去残留子页（借鉴 UniGetUI + BCUninstaller，零额外体积依赖）"""
from __future__ import annotations

import threading
from typing import Any, Dict, List

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.software_mgr import (
    InstalledApp,
    LeftoverItem,
    UpgradableApp,
    launch_app_uninstaller,
    list_installed_apps,
    list_upgradable_apps,
    recycle_leftover_paths,
    scan_app_leftovers,
    upgrade_app_via_winget,
)


class _LeftoverCleanDialog(QDialog):
    """卸载后残留目录预览与安全移入回收站确认弹窗。"""

    def __init__(self, app_name: str, items: List[LeftoverItem], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"卸载残留清理 · {app_name}")
        self.resize(700, 380)
        self.setStyleSheet(
            "QDialog { background: #0B1220; color: #E2E8F0; }"
            "QTableWidget { background: #0F172A; color: #E2E8F0; border: 1px solid #1E293B; border-radius: 8px; }"
            "QHeaderView::section { background: #131E33; color: #94A3B8; border: none; padding: 6px; }"
            "QPushButton { background: #1E293B; color: #E2E8F0; border: 1px solid #334155; border-radius: 7px; padding: 6px 14px; }"
            "QPushButton#Primary { background: #0EA5E9; color: #04101D; border: none; font-weight: 700; }"
        )
        self._items = list(items)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        total_mb = sum(x.size_mb for x in self._items)
        lbl = QLabel(
            f"为「{app_name}」扫描到 {len(self._items)} 个残留目录（约 {total_mb:.1f} MB）。\n"
            "勾选后将安全移入 Windows 回收站（可随时还原），不会触碰系统目录。"
        )
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #CBD5E1; font-size: 12.5px;")
        lay.addWidget(lbl)

        self.tbl = QTableWidget(len(self._items), 4)
        self.tbl.setHorizontalHeaderLabels(["清理", "位置类型", "体积", "目录路径"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        for r, item in enumerate(self._items):
            chk = QCheckBox()
            chk.setChecked(True)
            wrap = QFrame()
            wl = QHBoxLayout(wrap)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            wl.addWidget(chk)
            wrap.setProperty("chk_box", chk)
            self.tbl.setCellWidget(r, 0, wrap)
            self.tbl.setItem(r, 1, QTableWidgetItem(item.location_tag))
            self.tbl.setItem(r, 2, QTableWidgetItem(f"{item.size_mb:.1f} MB"))
            self.tbl.setItem(r, 3, QTableWidgetItem(item.path))
        lay.addWidget(self.tbl, 1)

        row = QHBoxLayout()
        btn_go = QPushButton("安全移入回收站")
        btn_go.setObjectName("Primary")
        btn_go.clicked.connect(self._do_clean)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        row.addStretch()
        row.addWidget(btn_go)
        row.addWidget(btn_cancel)
        lay.addLayout(row)

    def _do_clean(self) -> None:
        paths: List[str] = []
        for r in range(self.tbl.rowCount()):
            w = self.tbl.cellWidget(r, 0)
            chk = w.property("chk_box") if w else None
            if chk and chk.isChecked():
                paths.append(self._items[r].path)
        if not paths:
            return
        res = recycle_leftover_paths(paths)
        QMessageBox.information(self, "残留清理完成", str(res.get("message") or ""))
        self.accept()


class SoftwareManagerPage(QWidget):
    """极简软件更新（winget）+ 已装软件卸载与残留清理页（按需懒加载，不常驻扫描）。"""

    _upgrade_scan_done = Signal(dict)
    _upgrade_exec_done = Signal(str)
    _installed_loaded = Signal(list)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._upgradables: List[UpgradableApp] = []
        self._installed: List[InstalledApp] = []
        self._filtered_installed: List[InstalledApp] = []
        self._loaded_installed_once = False
        self._busy_upgrade = False

        self._upgrade_scan_done.connect(self._on_upgrade_scan_done)
        self._upgrade_exec_done.connect(self._on_upgrade_exec_done)
        self._installed_loaded.connect(self._on_installed_loaded)

        self._build_ui()

    def ensure_loaded(self) -> None:
        """切入页面时按需懒加载已安装软件列表（毫秒级），不自动联网跑 winget 以省流量和 CPU。"""
        if not self._loaded_installed_once:
            self._loaded_installed_once = True
            self._reload_installed()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.setStyleSheet(
            "QTabWidget::pane { border: 1px solid #1E293B; border-radius: 10px; background: rgba(12, 19, 32, 0.72); }"
            "QTabBar::tab { background: #111B2E; color: #94A3B8; padding: 7px 16px; border-top-left-radius: 8px; "
            "border-top-right-radius: 8px; margin-right: 4px; font-weight: 600; }"
            "QTabBar::tab:selected { background: #16243D; color: #38BDF8; border-bottom: 2px solid #38BDF8; }"
        )

        # ---- Tab 1: 软件一键更新（UniGetUI 思路） ----
        tab_upg = QWidget()
        ul = QVBoxLayout(tab_upg)
        ul.setContentsMargins(14, 12, 14, 12)
        ul.setSpacing(10)

        top_u = QHBoxLayout()
        self.lbl_upg_status = QLabel("点击「检查软件更新」扫描可静默升级的软件（基于微软 winget 官方源，纯净无捆绑）。")
        self.lbl_upg_status.setStyleSheet("color: #CBD5E1; font-size: 12.5px;")
        self.lbl_upg_status.setWordWrap(True)

        self.btn_check_upg = QPushButton("检查软件更新")
        self.btn_check_upg.setObjectName("PrimaryBtn")
        self.btn_check_upg.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_upg.clicked.connect(self._scan_upgrades)

        self.btn_run_upg = QPushButton("静默升级选中项")
        self.btn_run_upg.setEnabled(False)
        self.btn_run_upg.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_run_upg.clicked.connect(self._run_selected_upgrades)

        top_u.addWidget(self.lbl_upg_status, 1)
        top_u.addWidget(self.btn_check_upg)
        top_u.addWidget(self.btn_run_upg)
        ul.addLayout(top_u)

        self.tbl_upg = QTableWidget(0, 5)
        self.tbl_upg.setHorizontalHeaderLabels(["升级", "软件名称", "包 ID", "当前版本", "最新可用版本"])
        self.tbl_upg.verticalHeader().setVisible(False)
        self.tbl_upg.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hh = self.tbl_upg.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_upg.setColumnWidth(2, 210)
        ul.addWidget(self.tbl_upg, 1)

        # ---- Tab 2: 已安装软件卸载 + 残留清理（BCUninstaller 思路） ----
        tab_inst = QWidget()
        il = QVBoxLayout(tab_inst)
        il.setContentsMargins(14, 12, 14, 12)
        il.setSpacing(10)

        top_i = QHBoxLayout()
        self.edit_filter = QLineEdit()
        self.edit_filter.setPlaceholderText("搜索已安装软件名或厂商...")
        self.edit_filter.textChanged.connect(self._apply_installed_filter)

        self.lbl_inst_cnt = QLabel("已装软件：--")
        self.lbl_inst_cnt.setStyleSheet("color: #94A3B8; font-size: 12px;")

        btn_refresh = QPushButton("刷新列表")
        btn_refresh.clicked.connect(self._reload_installed)

        btn_uninst = QPushButton("卸载选中软件")
        btn_uninst.setObjectName("DangerBtn")
        btn_uninst.clicked.connect(self._uninstall_selected)

        btn_leftover = QPushButton("扫描卸载残留")
        btn_leftover.setObjectName("PrimaryBtn")
        btn_leftover.clicked.connect(self._scan_selected_leftovers)

        top_i.addWidget(self.edit_filter, 1)
        top_i.addWidget(self.lbl_inst_cnt)
        top_i.addWidget(btn_refresh)
        top_i.addWidget(btn_uninst)
        top_i.addWidget(btn_leftover)
        il.addLayout(top_i)

        self.tbl_inst = QTableWidget(0, 5)
        self.tbl_inst.setHorizontalHeaderLabels(["软件名称", "发布者", "版本", "估算体积", "安装目录"])
        self.tbl_inst.verticalHeader().setVisible(False)
        self.tbl_inst.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_inst.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        hh2 = self.tbl_inst.horizontalHeader()
        hh2.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh2.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hh2.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh2.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh2.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.tbl_inst.setColumnWidth(1, 150)
        self.tbl_inst.setColumnWidth(4, 240)
        il.addWidget(self.tbl_inst, 1)

        self.tabs.addTab(tab_upg, "软件一键升级 (winget)")
        self.tabs.addTab(tab_inst, "卸载与残留清理")
        lay.addWidget(self.tabs, 1)

    # ---------------- 逻辑回调 ---------------- #

    def _scan_upgrades(self) -> None:
        if self._busy_upgrade:
            return
        self._busy_upgrade = True
        self.btn_check_upg.setEnabled(False)
        self.btn_run_upg.setEnabled(False)
        self.lbl_upg_status.setText("正在通过 winget 官方源检测可升级软件（首次查询约需 5~15 秒）...")

        def _worker():
            self._upgrade_scan_done.emit(list_upgradable_apps())

        threading.Thread(target=_worker, daemon=True).start()

    def _on_upgrade_scan_done(self, res: Dict[str, Any]) -> None:
        self._busy_upgrade = False
        self.btn_check_upg.setEnabled(True)
        self.lbl_upg_status.setText(str(res.get("message") or ""))
        self._upgradables = list(res.get("apps") or [])
        self.tbl_upg.setRowCount(0)
        for app in self._upgradables:
            r = self.tbl_upg.rowCount()
            self.tbl_upg.insertRow(r)
            chk = QCheckBox()
            chk.setChecked(True)
            wrap = QFrame()
            wl = QHBoxLayout(wrap)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            wl.addWidget(chk)
            wrap.setProperty("chk_box", chk)
            self.tbl_upg.setCellWidget(r, 0, wrap)
            self.tbl_upg.setItem(r, 1, QTableWidgetItem(app.name))
            self.tbl_upg.setItem(r, 2, QTableWidgetItem(app.app_id))
            self.tbl_upg.setItem(r, 3, QTableWidgetItem(app.current_version))
            self.tbl_upg.setItem(r, 4, QTableWidgetItem(app.available_version))
        self.btn_run_upg.setEnabled(len(self._upgradables) > 0)

    def _run_selected_upgrades(self) -> None:
        if self._busy_upgrade:
            return
        targets: List[UpgradableApp] = []
        for r in range(self.tbl_upg.rowCount()):
            w = self.tbl_upg.cellWidget(r, 0)
            chk = w.property("chk_box") if w else None
            if chk and chk.isChecked() and r < len(self._upgradables):
                targets.append(self._upgradables[r])
        if not targets:
            QMessageBox.information(self, "提示", "请先勾选需要升级的软件。")
            return
        self._busy_upgrade = True
        self.btn_check_upg.setEnabled(False)
        self.btn_run_upg.setEnabled(False)
        self.lbl_upg_status.setText(f"正在后台静默升级 {len(targets)} 款软件，期间可正常使用电脑...")

        def _worker():
            lines: List[str] = []
            for idx, app in enumerate(targets, start=1):
                res = upgrade_app_via_winget(app.app_id, app.name)
                prefix = "✓" if res.get("ok") else "✗"
                lines.append(f"[{idx}/{len(targets)}] {prefix} {res.get('message')}")
            self._upgrade_exec_done.emit("\n".join(lines))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_upgrade_exec_done(self, report: str) -> None:
        self._busy_upgrade = False
        self.btn_check_upg.setEnabled(True)
        QMessageBox.information(self, "软件静默升级完成", report)
        self._scan_upgrades()

    def _reload_installed(self) -> None:
        def _worker():
            self._installed_loaded.emit(list_installed_apps())

        threading.Thread(target=_worker, daemon=True).start()

    def _on_installed_loaded(self, apps: List[InstalledApp]) -> None:
        self._installed = apps
        self._apply_installed_filter(self.edit_filter.text())

    def _apply_installed_filter(self, kw: str) -> None:
        q = (kw or "").strip().lower()
        if not q:
            self._filtered_installed = list(self._installed)
        else:
            self._filtered_installed = [
                a for a in self._installed if q in a.name.lower() or q in a.publisher.lower()
            ]
        self.lbl_inst_cnt.setText(f"已装软件：{len(self._filtered_installed)} / {len(self._installed)}")
        self.tbl_inst.setRowCount(len(self._filtered_installed))
        for r, a in enumerate(self._filtered_installed):
            self.tbl_inst.setItem(r, 0, QTableWidgetItem(a.name))
            self.tbl_inst.setItem(r, 1, QTableWidgetItem(a.publisher or "--"))
            self.tbl_inst.setItem(r, 2, QTableWidgetItem(a.version or "--"))
            sz_txt = f"{a.size_mb:.1f} MB" if a.size_mb > 0 else "--"
            self.tbl_inst.setItem(r, 3, QTableWidgetItem(sz_txt))
            self.tbl_inst.setItem(r, 4, QTableWidgetItem(a.install_location or "--"))

    def _selected_installed_app(self) -> InstalledApp | None:
        r = self.tbl_inst.currentRow()
        if 0 <= r < len(self._filtered_installed):
            return self._filtered_installed[r]
        return None

    def _uninstall_selected(self) -> None:
        app = self._selected_installed_app()
        if not app:
            QMessageBox.information(self, "提示", "请先在列表中选中要卸载的软件。")
            return
        ans = QMessageBox.question(self, "确认卸载", f"确定启动「{app.name}」的卸载程序吗？")
        if ans != QMessageBox.StandardButton.Yes:
            return
        ok, msg = launch_app_uninstaller(app)
        if ok:
            QMessageBox.information(self, "已启动卸载程序", msg)
        else:
            QMessageBox.warning(self, "卸载失败", msg)

    def _scan_selected_leftovers(self) -> None:
        app = self._selected_installed_app()
        if not app:
            QMessageBox.information(self, "提示", "请先在列表中选中一个软件（建议卸载完成后再扫描其残留）。")
            return
        items = scan_app_leftovers(app.name, app.publisher, app.install_location)
        if not items:
            QMessageBox.information(self, "残留扫描结果", f"未发现「{app.name}」的可清理残留目录。")
            return
        dlg = _LeftoverCleanDialog(app.name, items, parent=self)
        dlg.exec()
