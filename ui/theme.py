"""轻盾管家 LiteGuard 2.0 · Eclipse 深空星舰控制台主题"""


def build_eclipse_stylesheet(game_mode: bool = False) -> str:
    if game_mode:
        bg_main = "#0B0709"
        bg_side = "#0F090B"
        bg_top = "#0E080A"
        bg_card = "#140D0E"
        bg_table = "#100A0C"
        border_soft = "rgba(255, 130, 80, 0.16)"
        border_hi = "rgba(255, 107, 53, 0.42)"
        accent = "#FF6B35"
        accent_light = "#FDBA74"
        accent_soft = "rgba(255, 107, 53, 0.14)"
        hero_grad = "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #1B0E0D, stop:1 #11090A)"
    else:
        bg_main = "#060A13"
        bg_side = "#080D18"
        bg_top = "#070C16"
        bg_card = "#0B1120"
        bg_table = "#090E1B"
        border_soft = "rgba(148, 178, 224, 0.13)"
        border_hi = "rgba(86, 204, 242, 0.36)"
        accent = "#56CCF2"
        accent_light = "#BAE6FD"
        accent_soft = "rgba(86, 204, 242, 0.12)"
        hero_grad = "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0E1629, stop:1 #090F1E)"

    return f"""
QMainWindow, QWidget {{
    background-color: {bg_main};
    color: #E2E8F0;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}}

QFrame#WindowShell {{
    background-color: {bg_main};
    border: 1px solid {border_soft};
    border-radius: 10px;
}}

/* ---------------- 左侧深空导航栏 ---------------- */
QFrame#Sidebar {{
    background-color: {bg_side};
    border-right: 1px solid {border_soft};
}}

QLabel#BrandTitle {{
    color: #F8FAFC;
    font-size: 15px;
    font-weight: 700;
    letter-spacing: 0.4px;
    background: transparent;
}}

QLabel#BrandBadge {{
    color: {accent_light};
    font-family: "Consolas", "Segoe UI", monospace;
    font-size: 10px;
    font-weight: 700;
    background-color: {accent_soft};
    border: 1px solid {border_hi};
    border-radius: 6px;
    padding: 1px 6px;
}}

QLabel#BrandSubtitle {{
    color: #5C6B82;
    font-family: "Consolas", "Segoe UI", monospace;
    font-size: 10px;
    letter-spacing: 0.6px;
    background: transparent;
}}

QLabel#NavGroupLabel {{
    color: #4D5E78;
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 0.8px;
    padding: 8px 10px 3px 10px;
    background: transparent;
}}

QPushButton#NavBtn {{
    text-align: left;
    padding: 8px 11px;
    border-radius: 8px;
    border: 1px solid transparent;
    border-left: 2.5px solid transparent;
    background-color: transparent;
    color: #8494AC;
    font-size: 12.5px;
    font-weight: 500;
}}

QPushButton#NavBtn:hover {{
    background-color: rgba(255, 255, 255, 0.04);
    color: #E2E8F0;
}}

QPushButton#NavBtn[active="true"] {{
    background-color: {accent_soft};
    color: #F8FAFC;
    font-weight: 600;
    border: 1px solid {border_soft};
    border-left: 2.5px solid {accent};
}}

QFrame#SidebarFooter {{
    background-color: rgba(255, 255, 255, 0.02);
    border: 1px solid {border_soft};
    border-radius: 10px;
}}

QLabel#FooterSwitchLabel {{
    color: #94A3B8;
    font-size: 12px;
    font-weight: 500;
    background: transparent;
}}

QLabel#GuardOnlineLabel {{
    color: #64748B;
    font-size: 11px;
    font-weight: 500;
    background: transparent;
}}

/* ---------------- 顶部一体化指挥栏 ---------------- */
QFrame#TopBridgeBar {{
    background-color: {bg_top};
    border-bottom: 1px solid {border_soft};
}}

QLabel#TopPageTitle {{
    color: #F1F5F9;
    font-size: 13.5px;
    font-weight: 700;
    letter-spacing: 0.3px;
    background: transparent;
}}

QLabel#TopPageSub {{
    color: #64748B;
    font-size: 11.5px;
    background: transparent;
}}

QLabel#TelemetryPill {{
    color: #94A3B8;
    font-family: "Consolas", "Microsoft YaHei UI", monospace;
    font-size: 11px;
    font-weight: 600;
    background-color: rgba(255, 255, 255, 0.03);
    border: 1px solid {border_soft};
    border-radius: 12px;
    padding: 3px 10px;
}}

QPushButton#WinCtrlBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    min-width: 28px;
    max-width: 28px;
    min-height: 26px;
    max-height: 26px;
    padding: 0px;
}}

QPushButton#WinCtrlBtn:hover {{
    background-color: rgba(255, 255, 255, 0.08);
}}

QPushButton#WinCloseBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    min-width: 28px;
    max-width: 28px;
    min-height: 26px;
    max-height: 26px;
    padding: 0px;
}}

QPushButton#WinCloseBtn:hover {{
    background-color: rgba(248, 113, 113, 0.24);
}}

/* ---------------- 轻量化空间容器（去厚重边框） ---------------- */
QFrame#Card {{
    background-color: {bg_card};
    border: 1px solid {border_soft};
    border-radius: 12px;
}}

QFrame#HeroCard {{
    background-color: {hero_grad};
    border: 1px solid {border_soft};
    border-top: 1px solid {border_hi};
    border-radius: 14px;
}}

QFrame#GameHeroActive {{
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #23110D, stop:1 #130A0B);
    border: 1px solid rgba(255, 107, 53, 0.45);
    border-top: 1px solid rgba(251, 146, 60, 0.72);
    border-radius: 14px;
}}

QFrame#AlertCard {{
    background-color: rgba(248, 113, 113, 0.07);
    border: 1px solid rgba(248, 113, 113, 0.24);
    border-left: 3px solid #F87171;
    border-radius: 10px;
}}

QFrame#CleanBottomBar {{
    background-color: rgba(11, 17, 32, 0.94);
    border: 1px solid {border_hi};
    border-radius: 11px;
}}

/* ---------------- 排版与层级 ---------------- */
QLabel#PageTitle {{
    font-size: 17px;
    font-weight: 700;
    color: #F8FAFC;
    letter-spacing: 0.2px;
    background: transparent;
}}

QLabel#PageDesc {{
    font-size: 12px;
    color: #7E8B9E;
    background: transparent;
}}

QLabel#SectionTitle {{
    font-size: 13px;
    font-weight: 600;
    color: #E2E8F0;
    background: transparent;
}}

QLabel#MutedText {{
    color: #6B7A90;
    font-size: 11.5px;
    background: transparent;
}}

QLabel#MetricValue {{
    font-family: "Consolas", "Microsoft YaHei UI", monospace;
    font-size: 20px;
    font-weight: 700;
    color: {accent};
    background: transparent;
}}

/* ---------------- 克制按钮系统（去大面积高饱和色块） ---------------- */
QPushButton {{
    background-color: rgba(24, 34, 54, 0.85);
    color: #E2E8F0;
    font-weight: 600;
    font-size: 12px;
    padding: 6px 12px;
    border-radius: 8px;
    border: 1px solid {border_soft};
}}

QPushButton:hover {{
    background-color: rgba(34, 48, 74, 0.95);
    border: 1px solid {border_hi};
    color: #FFFFFF;
}}

QPushButton:pressed {{
    background-color: rgba(15, 22, 36, 0.95);
}}

QPushButton:disabled {{
    background-color: rgba(17, 22, 34, 0.6);
    color: #475569;
    border: 1px solid rgba(148, 163, 184, 0.08);
}}

QPushButton#PrimaryBtn {{
    background-color: {accent_soft};
    color: {accent_light};
    font-weight: 700;
    font-size: 12.5px;
    padding: 7px 14px;
    border-radius: 8px;
    border: 1px solid {accent};
}}

QPushButton#PrimaryBtn:hover {{
    background-color: {accent};
    color: #04101A;
}}

QPushButton#PrimaryBtn:disabled {{
    background-color: rgba(20, 27, 39, 0.7);
    color: #4D5B70;
    border: 1px solid rgba(148, 163, 184, 0.10);
}}

QPushButton#HoloBtn {{
    background-color: {accent_soft};
    color: {accent_light};
    font-weight: 600;
    font-size: 12px;
    padding: 6px 12px;
    border-radius: 8px;
    border: 1px solid {border_hi};
}}

QPushButton#HoloBtn:hover {{
    background-color: rgba(86, 204, 242, 0.24);
    border: 1px solid {accent};
    color: #FFFFFF;
}}

QPushButton#HoloBtn[active="true"] {{
    background-color: rgba(45, 212, 191, 0.18);
    color: #5EEAD4;
    border: 1px solid rgba(45, 212, 191, 0.52);
}}

QPushButton#AmberBtn {{
    background-color: rgba(251, 191, 36, 0.12);
    color: #FDE68A;
    font-weight: 600;
    font-size: 12px;
    padding: 6px 12px;
    border-radius: 8px;
    border: 1px solid rgba(251, 191, 36, 0.42);
}}

QPushButton#AmberBtn:hover {{
    background-color: rgba(251, 191, 36, 0.24);
    border: 1px solid #FBBF24;
    color: #FFFFFF;
}}

QPushButton#GameBtn {{
    background-color: rgba(255, 107, 53, 0.18);
    color: #FED7AA;
    font-weight: 700;
    font-size: 13px;
    padding: 9px 18px;
    border-radius: 9px;
    border: 1px solid rgba(255, 107, 53, 0.65);
}}

QPushButton#GameBtn:hover {{
    background-color: #FF6B35;
    color: #120603;
}}

QPushButton#DangerBtn {{
    background-color: rgba(248, 113, 113, 0.12);
    color: #FECACA;
    font-weight: 600;
    padding: 6px 12px;
    border-radius: 8px;
    border: 1px solid rgba(248, 113, 113, 0.42);
}}

QPushButton#DangerBtn:hover {{
    background-color: rgba(248, 113, 113, 0.26);
    border: 1px solid #F87171;
    color: #FFFFFF;
}}

QPushButton#SecondaryBtn {{
    background-color: rgba(20, 28, 44, 0.85);
    color: #CBD5E1;
    font-weight: 500;
    padding: 6px 12px;
    border-radius: 8px;
    border: 1px solid {border_soft};
}}

QPushButton#SecondaryBtn:hover {{
    background-color: rgba(30, 42, 64, 0.95);
    border: 1px solid {border_hi};
    color: #F8FAFC;
}}

/* ---------------- 输入框与下拉框 ---------------- */
QLineEdit, QComboBox, QSpinBox {{
    background-color: {bg_table};
    color: #E2E8F0;
    border: 1px solid {border_soft};
    border-radius: 8px;
    padding: 6px 10px;
    selection-background-color: {accent};
    selection-color: #04101C;
}}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
    border: 1px solid {accent};
}}

QComboBox::drop-down {{
    border: none;
    width: 22px;
}}

QComboBox QAbstractItemView {{
    background-color: {bg_card};
    color: #E2E8F0;
    border: 1px solid {border_hi};
    selection-background-color: {accent_soft};
    selection-color: #F8FAFC;
    outline: none;
}}

/* ---------------- 精密表格与列表 ---------------- */
QTableWidget, QListWidget {{
    background-color: {bg_table};
    alternate-background-color: rgba(255, 255, 255, 0.015);
    color: #DCE4F0;
    border: 1px solid {border_soft};
    border-radius: 10px;
    gridline-color: rgba(148, 163, 184, 0.08);
    outline: none;
}}

QTableWidget::item, QListWidget::item {{
    padding: 6px 9px;
    border-bottom: 1px solid rgba(148, 163, 184, 0.07);
}}

QTableWidget::item:selected, QListWidget::item:selected {{
    background-color: rgba(86, 204, 242, 0.22);
    color: #F8FAFC;
}}

QTableWidget::item:selected:!active, QListWidget::item:selected:!active {{
    background-color: rgba(86, 204, 242, 0.16);
    color: #F8FAFC;
}}

QHeaderView::section {{
    background-color: {bg_card};
    color: #7E8FA8;
    font-weight: 600;
    font-size: 11px;
    padding: 7px 9px;
    border: none;
    border-bottom: 1px solid {border_soft};
}}

/* ---------------- 进度条与标签页 ---------------- */
QProgressBar {{
    background-color: rgba(148, 163, 184, 0.12);
    border: none;
    border-radius: 3px;
    height: 6px;
    text-align: center;
    color: transparent;
}}

QProgressBar::chunk {{
    border-radius: 3px;
    background-color: {accent};
}}

QTabWidget::pane {{
    border: 1px solid {border_soft};
    border-radius: 11px;
    background-color: {bg_card};
    top: -1px;
}}

QTabBar::tab {{
    background-color: transparent;
    color: #7E8B9E;
    padding: 7px 14px;
    border-radius: 8px;
    margin-right: 4px;
    margin-bottom: 6px;
    font-weight: 600;
    border: 1px solid transparent;
}}

QTabBar::tab:hover {{
    color: #E2E8F0;
    background-color: rgba(255, 255, 255, 0.04);
}}

QTabBar::tab:selected {{
    background-color: {accent_soft};
    color: {accent_light};
    border: 1px solid {border_hi};
}}

QCheckBox {{
    spacing: 8px;
    color: #CBD5E1;
    background: transparent;
}}

QCheckBox::indicator {{
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid #334155;
    background-color: {bg_table};
}}

QCheckBox::indicator:checked {{
    background-color: {accent};
    border: 1px solid {accent_light};
}}

QScrollArea {{
    background: transparent;
    border: none;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 6px;
    margin: 4px 1px;
}}

QScrollBar::handle:vertical {{
    background: rgba(148, 163, 184, 0.24);
    min-height: 28px;
    border-radius: 3px;
}}

QScrollBar::handle:vertical:hover {{
    background: rgba(148, 163, 184, 0.42);
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 6px;
    margin: 1px 4px;
}}

QScrollBar::handle:horizontal {{
    background: rgba(148, 163, 184, 0.24);
    min-width: 28px;
    border-radius: 3px;
}}

QScrollBar::handle:horizontal:hover {{
    background: rgba(148, 163, 184, 0.42);
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}

QMenu {{
    background-color: {bg_card};
    color: #E2E8F0;
    border: 1px solid {border_hi};
    border-radius: 10px;
    padding: 5px;
}}

QMenu::item {{
    padding: 7px 16px;
    border-radius: 6px;
}}

QMenu::item:selected {{
    background-color: {accent_soft};
    color: #F8FAFC;
}}

QMenu::separator {{
    height: 1px;
    background: {border_soft};
    margin: 4px 8px;
}}

QMessageBox {{
    background-color: {bg_card};
}}

QMessageBox QLabel {{
    color: #E2E8F0;
    background: transparent;
}}
"""


DARK_STYLESHEET = build_eclipse_stylesheet(False)
