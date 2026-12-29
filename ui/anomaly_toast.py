"""轻盾管家 · 右下角侧边高负载异常提醒卡片（醒目但不抢焦点）"""
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class AnomalyAlertToast(QWidget):
    """后台检测到 CPU/内存/GPU 飙高或 C 盘告急时，在屏幕右下角弹出醒目提醒卡片。"""

    quick_action_requested = Signal(dict)   # alert payload（一键清理 / 按记住方案执行）
    ask_ai_requested = Signal(dict)         # alert payload（打开 AI 分析该问题）
    mute_category_requested = Signal(str)   # category（今日暂不提示同类问题）

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedWidth(366)

        self._payload: Dict[str, Any] = {}
        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self.hide)

        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        self._card = QFrame()
        self._card.setStyleSheet(
            "QFrame { background-color: rgba(10, 16, 28, 246); "
            "border: 1px solid rgba(251, 146, 60, 0.58); border-radius: 12px; }"
        )
        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        # 顶行：状态徽章 + 标题 + 关闭
        top = QHBoxLayout()
        top.setSpacing(8)
        self.lbl_badge = QLabel("高负载提醒")
        self.lbl_badge.setStyleSheet(
            "background: rgba(251, 146, 60, 0.22); color: #FDBA74; "
            "border: none; border-radius: 4px; padding: 2px 7px; font-size: 11px; font-weight: 700;"
        )
        self.lbl_title = QLabel("系统负载偏高")
        self.lbl_title.setStyleSheet(
            "color: #F8FAFC; font-size: 13.5px; font-weight: 700; border: none; background: transparent;"
        )
        self.lbl_title.setWordWrap(True)

        btn_x = QPushButton("×")
        btn_x.setFixedSize(22, 22)
        btn_x.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_x.setStyleSheet(
            "QPushButton { background: transparent; color: #94A3B8; border: none; font-size: 15px; font-weight: 700; }"
            "QPushButton:hover { color: #F8FAFC; }"
        )
        btn_x.clicked.connect(self.hide)

        top.addWidget(self.lbl_badge, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(self.lbl_title, 1)
        top.addWidget(btn_x, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(top)

        # 简明详情
        self.lbl_detail = QLabel("")
        self.lbl_detail.setWordWrap(True)
        self.lbl_detail.setStyleSheet(
            "color: #CBD5E1; font-size: 12px; line-height: 1.4; border: none; background: transparent;"
        )
        lay.addWidget(self.lbl_detail)

        # 已记住方案提示条（匹配到用户历史有效方案时才显示）
        self.lbl_playbook = QLabel("")
        self.lbl_playbook.setWordWrap(True)
        self.lbl_playbook.setVisible(False)
        self.lbl_playbook.setStyleSheet(
            "color: #6EE7B7; font-size: 11.5px; padding: 5px 8px; border-radius: 6px; "
            "background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(52, 211, 153, 0.32);"
        )
        lay.addWidget(self.lbl_playbook)

        # 操作按钮区
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)

        self.btn_primary = QPushButton("一键处理")
        self.btn_primary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_primary.setStyleSheet(
            "QPushButton { background: #0EA5E9; color: #04101D; border: none; border-radius: 7px; "
            "padding: 6px 12px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background: #38BDF8; }"
        )
        self.btn_primary.clicked.connect(self._on_primary)

        self.btn_ai = QPushButton("问 AI")
        self.btn_ai.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ai.setStyleSheet(
            "QPushButton { background: rgba(30, 41, 59, 0.9); color: #E2E8F0; "
            "border: 1px solid #334155; border-radius: 7px; padding: 6px 10px; font-size: 12px; }"
            "QPushButton:hover { border-color: #56CCF2; color: #56CCF2; }"
        )
        self.btn_ai.clicked.connect(self._on_ask_ai)

        self.btn_mute = QPushButton("暂不提醒")
        self.btn_mute.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mute.setStyleSheet(
            "QPushButton { background: transparent; color: #94A3B8; border: none; "
            "padding: 6px 6px; font-size: 11.5px; }"
            "QPushButton:hover { color: #E2E8F0; }"
        )
        self.btn_mute.clicked.connect(self._on_mute)

        btn_row.addWidget(self.btn_primary)
        btn_row.addWidget(self.btn_ai)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_mute)
        lay.addLayout(btn_row)

        outer.addWidget(self._card)

    def show_alert(self, payload: Dict[str, Any], auto_hide_ms: int = 18000) -> None:
        self._payload = dict(payload)
        level = str(payload.get("level", "warn"))
        border_c = "rgba(248, 113, 113, 0.65)" if level == "danger" else "rgba(251, 146, 60, 0.58)"
        badge_bg = "rgba(248, 113, 113, 0.22)" if level == "danger" else "rgba(251, 146, 60, 0.22)"
        badge_fg = "#FCA5A5" if level == "danger" else "#FDBA74"

        self._card.setStyleSheet(
            f"QFrame {{ background-color: rgba(10, 16, 28, 246); "
            f"border: 1px solid {border_c}; border-radius: 12px; }}"
        )
        self.lbl_badge.setText(str(payload.get("badge", "性能提醒")))
        self.lbl_badge.setStyleSheet(
            f"background: {badge_bg}; color: {badge_fg}; "
            "border: none; border-radius: 4px; padding: 2px 7px; font-size: 11px; font-weight: 700;"
        )
        self.lbl_title.setText(str(payload.get("title", "检测到资源高占用")))
        self.lbl_detail.setText(str(payload.get("detail", "")))

        playbook: Optional[Dict[str, Any]] = payload.get("playbook")
        if playbook:
            pb_title = str(playbook.get("action_title", "上次有效方案"))
            cnt = int(playbook.get("success_count", 1))
            self.lbl_playbook.setText(f"★ 已记住你的有效方案（成功 {cnt} 次）：{pb_title}")
            self.lbl_playbook.setVisible(True)
            self.btn_primary.setText("按记住方案执行")
        else:
            self.lbl_playbook.setVisible(False)
            self.btn_primary.setText(str(payload.get("action_label", "一键清理/整理")))

        self.adjustSize()
        self._place_bottom_right()
        self.show()
        self._auto_hide_timer.start(max(6000, int(auto_hide_ms)))

    def _place_bottom_right(self) -> None:
        screen = QApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        x = geo.right() - self.width() - 18
        y = geo.bottom() - self.height() - 18
        self.move(max(geo.left() + 8, x), max(geo.top() + 8, y))

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        # 鼠标悬停时暂停自动隐藏，方便阅读和点击
        self._auto_hide_timer.stop()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        if self.isVisible():
            self._auto_hide_timer.start(7000)

    def _on_primary(self) -> None:
        self._auto_hide_timer.stop()
        self.hide()
        self.quick_action_requested.emit(dict(self._payload))

    def _on_ask_ai(self) -> None:
        self._auto_hide_timer.stop()
        self.hide()
        self.ask_ai_requested.emit(dict(self._payload))

    def _on_mute(self) -> None:
        self._auto_hide_timer.stop()
        self.hide()
        self.mute_category_requested.emit(str(self._payload.get("category", "")))
