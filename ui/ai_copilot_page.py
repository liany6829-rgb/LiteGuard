"""轻盾管家 Eclipse · AI 领航员极简主控页（单栏清爽对话 + 醒目居中确认弹窗 + 记忆回访）"""
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from core.ai_agent import (
    AIAgentEngine,
    AIAgentTurnResult,
    DAILY_CHECKUP_PROMPT,
    ProposedAction,
)
from ui.ai_confirm_dialog import (
    AIActionConfirmDialog,
    AIApiSettingsDialog,
    AIMemoryAndAuditDialog,
)
from ui.icons import make_vector_icon


class _AITurnWorker(QThread):
    progress_sig = Signal(str)
    finished_sig = Signal(object)
    failed_sig = Signal(str)

    def __init__(self, engine: AIAgentEngine, user_text: str, parent=None) -> None:
        super().__init__(parent)
        self.engine = engine
        self.user_text = user_text

    def run(self) -> None:
        try:
            res = self.engine.run_turn(self.user_text, progress_cb=self.progress_sig.emit)
            self.finished_sig.emit(res)
        except Exception as e:
            self.failed_sig.emit(f"AI 诊断过程出现异常：{e}")


class _CollapsibleTraceWidget(QWidget):
    """极简可折叠工具检测记录：平时只占一行浅灰标签，点击可展开细节。"""

    def __init__(self, traces: List[Any], parent=None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self._expanded = False
        self.btn_toggle = QPushButton(f"▸ 已采集 {len(traces)} 项本机实时数据（点击展开）")
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.setStyleSheet(
            "QPushButton { text-align: left; color: #7E8B9E; background: rgba(15, 23, 42, 0.55); "
            "border: 1px solid rgba(51, 65, 85, 0.45); border-radius: 6px; padding: 4px 8px; font-size: 11px; }"
            "QPushButton:hover { color: #CBD5E1; border-color: rgba(86, 204, 242, 0.35); }"
        )
        self.btn_toggle.clicked.connect(self._toggle)

        lines = []
        for tr in traces:
            icon = "✓" if tr.status == "ok" else ("★" if tr.status == "proposed" else "!")
            lines.append(f"{icon} {tr.label}：{tr.brief}")
        self.lbl_detail = QLabel("\n".join(lines))
        self.lbl_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_detail.setWordWrap(True)
        self.lbl_detail.setVisible(False)
        self.lbl_detail.setStyleSheet(
            "color: #94A3B8; font-size: 11px; padding: 6px 8px; border-radius: 6px; "
            "background: rgba(10, 18, 32, 0.72); border: 1px solid rgba(51, 65, 85, 0.4);"
        )

        lay.addWidget(self.btn_toggle)
        lay.addWidget(self.lbl_detail)

    def _toggle(self) -> None:
        self._expanded = not self._expanded
        self.lbl_detail.setVisible(self._expanded)
        prefix = "▾ 收起" if self._expanded else "▸ 展开"
        txt = self.btn_toggle.text()
        if "已采集" in txt:
            cnt = txt.split("已采集 ")[1].split(" 项")[0]
            self.btn_toggle.setText(f"{prefix} {cnt} 项本机检测依据")


class _InlineActionBanner(QFrame):
    """聊天流中的极简操作入口条：点击可再次呼出醒目居中确认弹窗。"""

    reopen_requested = Signal(list)

    def __init__(self, actions: List[ProposedAction], parent=None) -> None:
        super().__init__(parent)
        self.actions = list(actions)
        self.setStyleSheet(
            "QFrame { background: rgba(12, 26, 44, 0.8); border: 1px solid rgba(86, 204, 242, 0.36); border-radius: 8px; }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(8)

        titles = "、".join(a.title for a in self.actions[:2])
        if len(self.actions) > 2:
            titles += f" 等 {len(self.actions)} 项"
        self.lbl_info = QLabel(f"建议操作：{titles}")
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setStyleSheet("color: #E2E8F0; font-size: 12px; font-weight: 600; border: none; background: transparent;")

        self.btn_open = QPushButton("打开确认弹窗")
        self.btn_open.setObjectName("PrimaryBtn")
        self.btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open.setStyleSheet("padding: 4px 11px; font-size: 11.5px;")
        self.btn_open.clicked.connect(lambda: self.reopen_requested.emit(self.actions))

        lay.addWidget(self.lbl_info, 1)
        lay.addWidget(self.btn_open)

    def refresh_status(self) -> None:
        done = [a for a in self.actions if a.status == "executed"]
        pending = [a for a in self.actions if a.status == "pending"]
        if done and not pending:
            summary = "；".join(f"✓ {a.title}" for a in done[:2])
            self.lbl_info.setText(summary)
            self.lbl_info.setStyleSheet("color: #6EE7B7; font-size: 12px; font-weight: 600; border: none; background: transparent;")
            self.btn_open.setText("已执行")
            self.btn_open.setEnabled(False)
        elif not pending:
            self.lbl_info.setText("已处理 / 跳过建议操作")
            self.lbl_info.setStyleSheet("color: #94A3B8; font-size: 12px; border: none; background: transparent;")
            self.btn_open.setVisible(False)


class AICopilotPage(QWidget):
    """极简星舰 AI 领航员页面：单栏纯净对话 + 顶部紧凑入口 + 居中醒目操作确认与回访弹窗。"""

    def __init__(
        self,
        engine: AIAgentEngine,
        cfg: Dict[str, Any],
        on_action_executed: Optional[Callable[[ProposedAction, bool, str], None]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.engine = engine
        self.cfg = cfg
        self.on_action_executed = on_action_executed

        self._turn_worker: Optional[_AITurnWorker] = None
        self._pending_game_action: Optional[ProposedAction] = None
        self._compact_mode = False

        self._build_ui()
        self._refresh_api_status_badge()
        self._append_welcome_card()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        # 1. 顶部极简指挥栏（单行标题 + API 状态 + 弹窗式管理按钮）
        top_card = QFrame()
        top_card.setObjectName("Card")
        tc_lay = QVBoxLayout(top_card)
        tc_lay.setContentsMargins(14, 11, 14, 11)
        tc_lay.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(8)
        ico = QLabel()
        ico.setPixmap(make_vector_icon("ai_copilot", "#56CCF2", 20).pixmap(20, 20))
        ico.setStyleSheet("background: transparent; border: none;")

        title = QLabel("AI 领航员")
        title.setStyleSheet("color: #F8FAFC; font-size: 15px; font-weight: 700; background: transparent;")

        self.lbl_api_badge = QLabel("未配置 API")
        self.lbl_api_badge.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        self.btn_memory = QPushButton("问题与记忆")
        self.btn_memory.setObjectName("SecondaryBtn")
        self.btn_memory.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_memory.setStyleSheet("padding: 4px 10px; font-size: 11.5px;")
        self.btn_memory.clicked.connect(lambda: self._open_memory_dialog(0))

        self.btn_audit = QPushButton("操作日志")
        self.btn_audit.setObjectName("SecondaryBtn")
        self.btn_audit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_audit.setStyleSheet("padding: 4px 10px; font-size: 11.5px;")
        self.btn_audit.clicked.connect(lambda: self._open_memory_dialog(1))

        self.btn_api_cfg = QPushButton("API 设置")
        self.btn_api_cfg.setObjectName("HoloBtn")
        self.btn_api_cfg.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_api_cfg.setStyleSheet("padding: 4px 11px; font-size: 11.5px;")
        self.btn_api_cfg.clicked.connect(self._open_api_settings_dialog)

        head.addWidget(ico)
        head.addWidget(title)
        head.addWidget(self.lbl_api_badge)
        head.addStretch()
        head.addWidget(self.btn_memory)
        head.addWidget(self.btn_audit)
        head.addWidget(self.btn_api_cfg)
        tc_lay.addLayout(head)

        # 4 个极简高频快捷胶囊按钮
        quick_row = QHBoxLayout()
        quick_row.setSpacing(8)
        quick_specs = [
            ("一键体检", "PrimaryBtn", DAILY_CHECKUP_PROMPT),
            ("刚才为啥卡", "SecondaryBtn", "刚才为什么卡？查一下最近 3 分钟卡顿元凶，用最简短的话告诉我。"),
            ("帮我清一下", "SecondaryBtn", "检查当前可以安全清理的缓存和闲置高占用后台，给出最有效的 1~2 项执行方案。"),
            ("查显卡与驱动", "SecondaryBtn", "检查我的独显状态和缺驱动情况，告诉我最需要处理的是什么。"),
        ]
        self._quick_buttons: List[QPushButton] = []
        for label, obj_name, prompt in quick_specs:
            btn = QPushButton(label)
            btn.setObjectName(obj_name)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet("padding: 5px 12px; font-size: 12px;")
            btn.clicked.connect(lambda checked=False, p=prompt: self._send_prompt(p))
            quick_row.addWidget(btn)
            self._quick_buttons.append(btn)
        quick_row.addStretch()
        tc_lay.addLayout(quick_row)
        root.addWidget(top_card)

        # 2. 纯净宽敞单栏对话区
        chat_card = QFrame()
        chat_card.setObjectName("Card")
        chat_lay = QVBoxLayout(chat_card)
        chat_lay.setContentsMargins(14, 10, 14, 12)
        chat_lay.setSpacing(8)

        chat_head = QHBoxLayout()
        self.lbl_thinking = QLabel("随时提问，涉及系统操作会弹窗请您确认。")
        self.lbl_thinking.setStyleSheet("color: #7E8B9E; font-size: 11.5px; background: transparent;")
        btn_clear = QPushButton("新对话")
        btn_clear.setObjectName("SecondaryBtn")
        btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_clear.setStyleSheet("padding: 3px 10px; font-size: 11px;")
        btn_clear.clicked.connect(self._on_clear_chat)
        chat_head.addWidget(self.lbl_thinking, 1)
        chat_head.addWidget(btn_clear)
        chat_lay.addLayout(chat_head)

        self.chat_scroll = QScrollArea()
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.chat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chat_scroll.setStyleSheet("background: transparent;")

        self.chat_container = QWidget()
        self.chat_container.setStyleSheet("background: transparent;")
        self.chat_msgs_layout = QVBoxLayout(self.chat_container)
        self.chat_msgs_layout.setContentsMargins(2, 4, 6, 4)
        self.chat_msgs_layout.setSpacing(10)
        self.chat_msgs_layout.addStretch()
        self.chat_scroll.setWidget(self.chat_container)
        chat_lay.addWidget(self.chat_scroll, 1)

        # 当前选中程序上下文化提示条
        self.lbl_selected_app = QLabel()
        self.lbl_selected_app.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_selected_app.setWordWrap(True)
        self.lbl_selected_app.hide()
        chat_lay.addWidget(self.lbl_selected_app)

        # 底部简洁输入栏
        input_row = QHBoxLayout()
        input_row.setSpacing(8)
        self.inp_prompt = QLineEdit()
        self.inp_prompt.setPlaceholderText("直接输入问题，例如：内存怎么这么高？帮我清一下 / 这个程序能关吗？")
        self.inp_prompt.setMinimumHeight(38)
        self.inp_prompt.returnPressed.connect(self._on_send_clicked)

        self.btn_send = QPushButton("发送")
        self.btn_send.setObjectName("PrimaryBtn")
        self.btn_send.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_send.setMinimumHeight(38)
        self.btn_send.setStyleSheet("padding: 0 18px; font-size: 12.5px; font-weight: 700;")
        self.btn_send.clicked.connect(self._on_send_clicked)

        input_row.addWidget(self.inp_prompt, 1)
        input_row.addWidget(self.btn_send)
        chat_lay.addLayout(input_row)

        root.addWidget(chat_card, 1)

    def apply_compact_mode(self, compact: bool) -> None:
        self._compact_mode = compact

    def show_selected_app(self, app_name: str) -> None:
        if not app_name:
            self.lbl_selected_app.hide()
            return
        self.lbl_selected_app.setText(f"当前已带入选中程序：{app_name}（可直接问「它能关吗」「它在干嘛」）")
        self.lbl_selected_app.setStyleSheet(
            "color: #7DD3FC; font-size: 11.5px; padding: 5px 8px; border-radius: 6px; "
            "background: rgba(86, 204, 242, 0.1); border: 1px solid rgba(86, 204, 242, 0.25);"
        )
        self.lbl_selected_app.show()

    def run_quick_prompt(self, prompt_text: str) -> None:
        self._send_prompt(prompt_text)

    def _refresh_api_status_badge(self) -> None:
        client = self.engine.get_client()
        ok, _ = client.is_configured()
        if ok:
            model = client.model or "云端模型"
            self.lbl_api_badge.setText(f"● 已就绪 · {model}")
            self.lbl_api_badge.setStyleSheet(
                "padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 600;"
                "background: rgba(16, 185, 129, 0.16); color: #6EE7B7; border: 1px solid rgba(52, 211, 153, 0.35);"
            )
        else:
            self.lbl_api_badge.setText("● 未配置 API（点击右侧设置）")
            self.lbl_api_badge.setStyleSheet(
                "padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 600;"
                "background: rgba(245, 158, 11, 0.16); color: #FCD34D; border: 1px solid rgba(245, 158, 11, 0.35);"
            )

    def _open_api_settings_dialog(self) -> None:
        dlg = AIApiSettingsDialog(self.cfg, self)
        dlg.config_saved.connect(self._refresh_api_status_badge)
        dlg.exec()

    def _open_memory_dialog(self, initial_tab: int = 0) -> None:
        dlg = AIMemoryAndAuditDialog(self.engine, initial_tab=initial_tab, parent=self)
        dlg.run_playbook_requested.connect(self.open_playbook_confirm)
        dlg.exec()

    def open_playbook_confirm(self, playbook: Dict[str, Any]) -> None:
        """把用户已记住的有效方案弹出醒目确认窗执行。"""
        act = self.engine.propose_from_playbook(playbook)
        if act is None:
            self._append_assistant_block("该记住方案当前无法直接匹配目标（例如程序未运行或分类已清空），建议先点击「一键体检」重新查看。", [], [])
            return
        self.open_action_confirm_popup(
            [act],
            title="复用已记住的有效方案",
            subtitle=f"针对「{playbook.get('issue_title', '同类问题')}」，按你上次确认有效的方案执行：",
            issue_context={
                "issue_key": playbook.get("issue_key", ""),
                "category": playbook.get("category", ""),
                "title": playbook.get("issue_title", ""),
                "target_app": playbook.get("target_app", ""),
            },
        )

    def open_action_confirm_popup(
        self,
        actions: List[ProposedAction],
        title: str = "轻盾 AI 建议操作确认",
        subtitle: str = "以下优化操作由 AI 根据本机实测数据提出，请勾选确认后执行：",
        issue_context: Optional[Dict[str, Any]] = None,
        banner: Optional[_InlineActionBanner] = None,
    ) -> None:
        if not actions:
            return
        dlg = AIActionConfirmDialog(
            engine=self.engine,
            actions=actions,
            title=title,
            subtitle=subtitle,
            issue_context=issue_context,
            parent=self.window(),
        )
        dlg.action_completed.connect(self._on_popup_action_completed)
        dlg.exec()
        if banner is not None:
            banner.refresh_status()

    def _on_popup_action_completed(self, action: ProposedAction, ok: bool, msg: str) -> None:
        if action.status == "submitted":
            self._pending_game_action = action
            return
        if self.on_action_executed:
            self.on_action_executed(action, ok, msg)

    def finish_game_action(self, ok: bool, msg: str) -> None:
        act = self._pending_game_action
        if act is None:
            return
        self._pending_game_action = None
        self.engine.finish_action(act, ok, msg)
        if self.on_action_executed:
            self.on_action_executed(act, ok, msg)

    # ================= 对话流与消息渲染 ================= #

    def _append_welcome_card(self) -> None:
        pbs = self.engine.memory.list_playbooks()
        issues = self.engine.memory.get_frequent_issues(limit=2)
        extra = ""
        if pbs:
            extra += f"\n- 已记住 **{len(pbs)} 套** 你认可的有效方案，遇到同类问题会自动推荐一键执行。"
        if issues:
            top = issues[0]
            extra += f"\n- 后台近期常发问题：**{top.get('title')}**（累计 {top.get('count', 1)} 次）。"
        welcome = (
            "直接点击上方快捷按钮或发消息给我。回答只给重点结论，**需要修改电脑时会自动弹窗请你确认**。"
            + extra
        )
        self._append_assistant_block(welcome, [], [])

    def _on_clear_chat(self) -> None:
        self.engine.reset_conversation()
        self.show_selected_app("")
        while self.chat_msgs_layout.count() > 1:
            item = self.chat_msgs_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._append_welcome_card()

    def _on_send_clicked(self) -> None:
        txt = self.inp_prompt.text().strip()
        if not txt:
            return
        self.inp_prompt.clear()
        self._send_prompt(txt)

    def _send_prompt(self, text: str) -> None:
        if self._turn_worker and self._turn_worker.isRunning():
            return
        self._append_user_bubble(text)
        self._set_busy(True, "AI 正在读取本机状态并分析...")
        self._turn_worker = _AITurnWorker(self.engine, text, self)
        self._turn_worker.progress_sig.connect(lambda m: self.lbl_thinking.setText(m))
        self._turn_worker.finished_sig.connect(self._on_turn_done)
        self._turn_worker.failed_sig.connect(self._on_turn_failed)
        self._turn_worker.start()

    def _set_busy(self, busy: bool, tip: str = "") -> None:
        self.btn_send.setEnabled(not busy)
        self.inp_prompt.setEnabled(not busy)
        for btn in self._quick_buttons:
            btn.setEnabled(not busy)
        self.lbl_thinking.setText(tip if busy else "随时提问，涉及系统操作会弹窗请您确认。")

    def _on_turn_done(self, res: AIAgentTurnResult) -> None:
        self._set_busy(False)
        banner = self._append_assistant_block(res.reply, res.tool_traces, res.proposed_actions)
        if res.proposed_actions and bool(self.cfg.get("ai_auto_popup_confirm", True)):
            self.open_action_confirm_popup(res.proposed_actions, banner=banner)

    def _on_turn_failed(self, err: str) -> None:
        self._set_busy(False)
        self._append_assistant_block(f"**请求未完成**：{err}", [], [])

    def _append_user_bubble(self, text: str) -> None:
        wrap = QFrame()
        wrap.setStyleSheet(
            "QFrame { background: rgba(14, 165, 233, 0.14); border: 1px solid rgba(56, 189, 248, 0.30); border-radius: 10px; }"
        )
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(12, 8, 12, 8)
        body = QLabel(text)
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.PlainText)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setStyleSheet("color: #F8FAFC; font-size: 13px; border: none; background: transparent;")
        lay.addWidget(body)
        self._insert_chat_widget(wrap)

    def _append_assistant_block(
        self,
        markdown_text: str,
        traces: List[Any],
        actions: List[ProposedAction],
    ) -> Optional[_InlineActionBanner]:
        wrap = QFrame()
        wrap.setStyleSheet(
            "QFrame { background: rgba(11, 18, 32, 0.86); border: 1px solid #1E293B; border-radius: 10px; }"
        )
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(7)

        if traces:
            lay.addWidget(_CollapsibleTraceWidget(traces, wrap))

        viewer = QTextBrowser()
        viewer.setOpenExternalLinks(False)
        viewer.setFrameShape(QFrame.Shape.NoFrame)
        viewer.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        viewer.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        viewer.setStyleSheet("QTextBrowser { background: transparent; color: #E2E8F0; border: none; font-size: 13px; }")
        viewer.setMarkdown(markdown_text)
        vw = max(460, self.chat_scroll.viewport().width() - 56)
        viewer.document().setTextWidth(vw)
        doc_h = int(viewer.document().size().height()) + 14
        viewer.setMinimumHeight(max(36, min(doc_h, 760)))
        lay.addWidget(viewer)

        banner: Optional[_InlineActionBanner] = None
        if actions:
            banner = _InlineActionBanner(actions, wrap)
            banner.reopen_requested.connect(lambda acts, b=banner: self.open_action_confirm_popup(acts, banner=b))
            lay.addWidget(banner)

        self._insert_chat_widget(wrap)
        return banner

    def _insert_chat_widget(self, w: QWidget) -> None:
        idx = max(0, self.chat_msgs_layout.count() - 1)
        self.chat_msgs_layout.insertWidget(idx, w)
        sb = self.chat_scroll.verticalScrollBar()
        sb.setValue(sb.maximum())
