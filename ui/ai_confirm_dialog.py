"""轻盾管家 · AI 醒目操作确认与效果回访弹窗 + 设置/记忆管理弹窗"""
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from config import save_config
from core.ai_agent import AIAgentEngine, ProposedAction
from core.ai_client import AI_PROVIDER_PRESETS, OpenAICompatibleClient


class _BatchActionWorker(QThread):
    """后台逐项执行选中的非 UI 类 AI 拟议操作，避免阻塞主界面。"""

    item_done = Signal(int, bool, str)
    all_done = Signal()

    def __init__(self, engine: AIAgentEngine, items: List[tuple[int, ProposedAction]], parent=None) -> None:
        super().__init__(parent)
        self.engine = engine
        self.items = items

    def run(self) -> None:
        for idx, act in self.items:
            ok, msg = self.engine.execute_action(act)
            self.item_done.emit(idx, ok, msg)
        self.all_done.emit()


class _ApiTestWorker(QThread):
    finished_sig = Signal(bool, str)

    def __init__(self, ai_cfg: Dict[str, Any], parent=None) -> None:
        super().__init__(parent)
        self.ai_cfg = dict(ai_cfg)

    def run(self) -> None:
        client = OpenAICompatibleClient.from_config(self.ai_cfg)
        ok, msg = client.test_connection()
        self.finished_sig.emit(ok, msg)


class AIActionConfirmDialog(QDialog):
    """居中醒目的 AI 建议执行确认弹窗 + 执行成功后效果回访与“记住此方案”闭环。"""

    action_completed = Signal(object, bool, str)  # (ProposedAction, ok, msg)

    def __init__(
        self,
        engine: AIAgentEngine,
        actions: List[ProposedAction],
        title: str = "轻盾 AI 建议操作确认",
        subtitle: str = "以下操作由 AI 根据本机真实检测数据提出，请勾选确认后执行：",
        issue_context: Optional[Dict[str, Any]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.engine = engine
        self.actions = list(actions)
        self.issue_context = dict(issue_context or {})
        self._worker: Optional[_BatchActionWorker] = None
        self._row_checks: List[QCheckBox] = []
        self._row_status_labels: List[QLabel] = []
        self._succeeded_actions: List[ProposedAction] = []
        self._has_executed = False

        self.setWindowTitle(title)
        self.setModal(True)
        self.resize(580, min(620, 290 + len(self.actions) * 108))
        self.setMinimumWidth(500)
        self.setStyleSheet(
            "QDialog { background-color: #080E1A; color: #E2E8F0; border: 1px solid #1E3A5F; }"
        )
        self._build_ui(title, subtitle)

    def _build_ui(self, title: str, subtitle: str) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        # 顶栏标题
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        badge = QLabel("AI 执行确认")
        badge.setStyleSheet(
            "background: rgba(86, 204, 242, 0.18); color: #7DD3FC; border: 1px solid rgba(86, 204, 242, 0.4);"
            "border-radius: 6px; padding: 3px 9px; font-size: 11.5px; font-weight: 700;"
        )
        lbl_t = QLabel(title)
        lbl_t.setStyleSheet("color: #F8FAFC; font-size: 15.5px; font-weight: 700; background: transparent;")
        hdr.addWidget(badge)
        hdr.addWidget(lbl_t, 1)
        root.addLayout(hdr)

        lbl_sub = QLabel(subtitle)
        lbl_sub.setWordWrap(True)
        lbl_sub.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        root.addWidget(lbl_sub)

        # 拟议操作清单（滚动区）
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("background: transparent;")

        box = QWidget()
        box.setStyleSheet("background: transparent;")
        b_lay = QVBoxLayout(box)
        b_lay.setContentsMargins(0, 2, 4, 2)
        b_lay.setSpacing(10)

        for act in self.actions:
            is_high = act.risk == "high"
            border_c = "rgba(251, 146, 60, 0.48)" if is_high else "rgba(86, 204, 242, 0.36)"
            bg_c = "rgba(38, 20, 16, 0.65)" if is_high else "rgba(13, 24, 42, 0.78)"
            card = QFrame()
            card.setStyleSheet(
                f"QFrame {{ background: {bg_c}; border: 1px solid {border_c}; border-radius: 10px; }}"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(13, 11, 13, 11)
            cl.setSpacing(6)

            top = QHBoxLayout()
            top.setSpacing(8)
            chk = QCheckBox(act.title)
            chk.setChecked(True)
            chk.setStyleSheet(
                "QCheckBox { color: #F8FAFC; font-size: 13.5px; font-weight: 700; background: transparent; spacing: 8px; }"
            )
            risk_lbl = QLabel("需谨慎确认" if is_high else "可逆优化")
            risk_lbl.setStyleSheet(
                "font-size: 11px; font-weight: 700; padding: 2px 7px; border-radius: 4px; border: none;"
                + (
                    "background: rgba(251, 146, 60, 0.24); color: #FDBA74;"
                    if is_high
                    else "background: rgba(52, 211, 153, 0.20); color: #6EE7B7;"
                )
            )
            top.addWidget(chk, 1)
            top.addWidget(risk_lbl)
            cl.addLayout(top)

            if act.summary:
                lbl_s = QLabel(f"依据：{act.summary}")
                lbl_s.setWordWrap(True)
                lbl_s.setStyleSheet("color: #CBD5E1; font-size: 12px; border: none; background: transparent;")
                cl.addWidget(lbl_s)

            if act.impact:
                lbl_i = QLabel(f"影响：{act.impact}")
                lbl_i.setWordWrap(True)
                lbl_i.setStyleSheet("color: #94A3B8; font-size: 11.5px; border: none; background: transparent;")
                cl.addWidget(lbl_i)

            lbl_st = QLabel("")
            lbl_st.setWordWrap(True)
            lbl_st.setVisible(False)
            lbl_st.setStyleSheet("color: #7DD3FC; font-size: 12px; font-weight: 600; border: none; background: transparent;")
            cl.addWidget(lbl_st)

            self._row_checks.append(chk)
            self._row_status_labels.append(lbl_st)
            b_lay.addWidget(card)

        b_lay.addStretch()
        scroll.setWidget(box)
        root.addWidget(scroll, 1)

        # 执行成功后回访与“记住此方案”卡片（初始隐藏）
        self._recall_card = QFrame()
        self._recall_card.setVisible(False)
        self._recall_card.setStyleSheet(
            "QFrame { background: rgba(10, 34, 32, 0.88); border: 1px solid rgba(52, 211, 153, 0.45); border-radius: 10px; }"
        )
        rc_lay = QVBoxLayout(self._recall_card)
        rc_lay.setContentsMargins(14, 11, 14, 11)
        rc_lay.setSpacing(8)

        self.lbl_recall_title = QLabel("✓ 已执行完成 · 效果回访")
        self.lbl_recall_title.setStyleSheet("color: #6EE7B7; font-size: 13px; font-weight: 700; border: none; background: transparent;")
        self.lbl_recall_desc = QLabel(
            "如果这次处理让电脑变流畅了，点击「记住此方案」，以后再遇到同样问题，管家会直接弹窗推荐按此方案一键处理。"
        )
        self.lbl_recall_desc.setWordWrap(True)
        self.lbl_recall_desc.setStyleSheet("color: #D1FAE5; font-size: 12px; border: none; background: transparent;")

        rc_btns = QHBoxLayout()
        rc_btns.setSpacing(8)
        self.btn_remember = QPushButton("★ 记住此方案（下次同类直接推荐）")
        self.btn_remember.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_remember.setStyleSheet(
            "QPushButton { background: #10B981; color: #031510; border: none; border-radius: 7px; "
            "padding: 6px 14px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background: #34D399; }"
        )
        self.btn_remember.clicked.connect(self._on_remember_solution)

        self.btn_ok_no_mem = QPushButton("本次有效，暂不记住")
        self.btn_ok_no_mem.setObjectName("SecondaryBtn")
        self.btn_ok_no_mem.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ok_no_mem.clicked.connect(self._on_satisfied_only)

        self.btn_not_helpful = QPushButton("效果一般")
        self.btn_not_helpful.setObjectName("SecondaryBtn")
        self.btn_not_helpful.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_not_helpful.clicked.connect(self._on_not_helpful)

        rc_btns.addWidget(self.btn_remember)
        rc_btns.addWidget(self.btn_ok_no_mem)
        rc_btns.addWidget(self.btn_not_helpful)
        rc_lay.addWidget(self.lbl_recall_title)
        rc_lay.addWidget(self.lbl_recall_desc)
        rc_lay.addLayout(rc_btns)
        root.addWidget(self._recall_card)

        # 底部主按钮区
        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.lbl_progress = QLabel("安全保护墙全程生效，不会关闭系统核心进程或你的白名单应用。")
        self.lbl_progress.setStyleSheet("color: #64748B; font-size: 11.5px; background: transparent;")

        self.btn_cancel = QPushButton("暂不处理")
        self.btn_cancel.setObjectName("SecondaryBtn")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self._on_cancel)

        self.btn_confirm = QPushButton("确认执行选中项")
        self.btn_confirm.setObjectName("PrimaryBtn")
        self.btn_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_confirm.setStyleSheet(
            "QPushButton { background: #0EA5E9; color: #04101D; border: none; border-radius: 8px; "
            "padding: 7px 18px; font-size: 12.5px; font-weight: 700; }"
            "QPushButton:hover { background: #38BDF8; }"
            "QPushButton:disabled { background: #1E293B; color: #64748B; }"
        )
        self.btn_confirm.clicked.connect(self._on_confirm)

        foot.addWidget(self.lbl_progress, 1)
        foot.addWidget(self.btn_cancel)
        foot.addWidget(self.btn_confirm)
        root.addLayout(foot)

    def _on_cancel(self) -> None:
        if self._worker and self._worker.isRunning():
            return
        if not self._has_executed:
            for act in self.actions:
                if act.status == "pending":
                    act.status = "skipped"
                    act.result_text = "用户在弹窗中选择暂不处理。"
                    self.engine.record_action_feedback(act)
        self.reject()

    def _on_confirm(self) -> None:
        selected: List[tuple[int, ProposedAction]] = []
        for idx, (chk, act) in enumerate(zip(self._row_checks, self.actions)):
            if chk.isChecked() and act.status == "pending":
                selected.append((idx, act))
            elif not chk.isChecked() and act.status == "pending":
                act.status = "skipped"
                act.result_text = "用户未勾选此项。"
                self.engine.record_action_feedback(act)
                self._row_status_labels[idx].setText("已跳过")
                self._row_status_labels[idx].setStyleSheet("color: #94A3B8; font-size: 11.5px; border: none; background: transparent;")
                self._row_status_labels[idx].setVisible(True)

        if not selected:
            self.lbl_progress.setText("请至少勾选 1 项操作，或点击「暂不处理」。")
            return

        self._has_executed = True
        self.btn_confirm.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        for chk in self._row_checks:
            chk.setEnabled(False)
        self.lbl_progress.setText("正在安全执行中，请稍候...")

        bg_items: List[tuple[int, ProposedAction]] = []
        for idx, act in selected:
            self._row_status_labels[idx].setText("⏳ 执行中...")
            self._row_status_labels[idx].setVisible(True)
            if act.tool_name in ("navigate_to_page", "toggle_game_mode"):
                ok, msg = self.engine.execute_action(act)
                self._on_item_done(idx, ok, msg)
            else:
                bg_items.append((idx, act))

        if bg_items:
            self._worker = _BatchActionWorker(self.engine, bg_items, self)
            self._worker.item_done.connect(self._on_item_done)
            self._worker.all_done.connect(self._on_all_done)
            self._worker.start()
        else:
            self._on_all_done()

    def _on_item_done(self, idx: int, ok: bool, msg: str) -> None:
        act = self.actions[idx]
        lbl = self._row_status_labels[idx]
        if act.status == "submitted":
            lbl.setText(f"↗ {msg}")
            lbl.setStyleSheet("color: #7DD3FC; font-size: 12px; font-weight: 600; border: none; background: transparent;")
        elif ok:
            lbl.setText(f"✓ {msg}")
            lbl.setStyleSheet("color: #6EE7B7; font-size: 12px; font-weight: 600; border: none; background: transparent;")
            if act.tool_name != "navigate_to_page":
                self._succeeded_actions.append(act)
        else:
            lbl.setText(f"! {msg}")
            lbl.setStyleSheet("color: #FCA5A5; font-size: 12px; font-weight: 600; border: none; background: transparent;")
        lbl.setVisible(True)
        self.action_completed.emit(act, ok, msg)

    def _on_all_done(self) -> None:
        self.btn_cancel.setEnabled(True)
        self.btn_cancel.setText("完成关闭")
        self.btn_confirm.setVisible(False)
        if self._succeeded_actions and bool(self.engine.cfg.get("ai_memory_recall_enabled", True)):
            self.lbl_progress.setText(f"已成功执行 {len(self._succeeded_actions)} 项优化。")
            self._recall_card.setVisible(True)
            self.adjustSize()
        else:
            self.lbl_progress.setText("所选操作已处理完毕。")

    def _on_remember_solution(self) -> None:
        ikey = str(self.issue_context.get("issue_key", ""))
        cat = str(self.issue_context.get("category", ""))
        ititle = str(self.issue_context.get("title", ""))
        tapp = str(self.issue_context.get("target_app", ""))
        for act in self._succeeded_actions:
            pb = self.engine.remember_executed_action(
                act, issue_key=ikey, category=cat, issue_title=ititle, target_app=tapp
            )
            self.engine.memory.record_feedback(
                action_title=act.title,
                tool_name=act.tool_name,
                satisfied=True,
                remembered=True,
                issue_key=pb.get("issue_key", ikey),
                effect_summary=act.result_text,
            )
        self.btn_remember.setEnabled(False)
        self.btn_ok_no_mem.setEnabled(False)
        self.btn_not_helpful.setEnabled(False)
        self.lbl_recall_title.setText("★ 已记住此方案！")
        self.lbl_recall_desc.setText("下次电脑再出现同类问题时，侧边提醒弹窗与 AI 领航员都会优先推荐按本次方案一键执行。")

    def _on_satisfied_only(self) -> None:
        for act in self._succeeded_actions:
            inf_key, _, _, _ = self.engine.infer_issue_context(act)
            self.engine.memory.record_feedback(
                action_title=act.title,
                tool_name=act.tool_name,
                satisfied=True,
                remembered=False,
                issue_key=str(self.issue_context.get("issue_key", "")) or inf_key,
                effect_summary=act.result_text,
            )
        self.accept()

    def _on_not_helpful(self) -> None:
        for act in self._succeeded_actions:
            inf_key, _, _, _ = self.engine.infer_issue_context(act)
            self.engine.memory.record_feedback(
                action_title=act.title,
                tool_name=act.tool_name,
                satisfied=False,
                remembered=False,
                issue_key=str(self.issue_context.get("issue_key", "")) or inf_key,
                effect_summary=act.result_text,
            )
        self.lbl_recall_title.setText("已记录反馈")
        self.lbl_recall_desc.setText("收到！后续遇到同类问题不会重复推荐该方案，你可以继续让 AI 深入排查其他根因。")
        self.btn_remember.setEnabled(False)
        self.btn_ok_no_mem.setEnabled(False)
        self.btn_not_helpful.setEnabled(False)


class AIApiSettingsDialog(QDialog):
    """独立清爽的云端 API 设置弹窗（平时不占对话区空间）。"""

    config_saved = Signal()

    def __init__(self, cfg: Dict[str, Any], parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self._preset_syncing = False
        self._test_worker: Optional[_ApiTestWorker] = None

        self.setWindowTitle("AI 模型接入与偏好设置")
        self.setModal(True)
        self.resize(485, 520)
        self.setStyleSheet("QDialog { background-color: #080E1A; color: #E2E8F0; }")
        self._build_ui()
        self._load_form()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        tip = QLabel("开放兼容任意 OpenAI 协议接口：不绑定任何厂商，可自由接入本地 Ollama / LM Studio（离线免 Key）、各云端官方 API 或聚合中转。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        lay.addWidget(tip)

        lay.addWidget(self._lbl("接入方式 / 快捷模板（可自由选择或自定义）"))
        self.cmb_provider = QComboBox()
        for p in AI_PROVIDER_PRESETS:
            self.cmb_provider.addItem(p["name"], p["id"])
        self.cmb_provider.currentIndexChanged.connect(self._on_provider_changed)
        lay.addWidget(self.cmb_provider)

        lay.addWidget(self._lbl("API Base URL"))
        self.inp_base_url = QLineEdit()
        self.inp_base_url.setPlaceholderText("例如 http://127.0.0.1:11434/v1 或 https://你的接口地址/v1")
        lay.addWidget(self.inp_base_url)

        lay.addWidget(self._lbl("API Key（Windows DPAPI 加密存于本机，本地模型可留空）"))
        kr = QHBoxLayout()
        self.inp_api_key = QLineEdit()
        self.inp_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.inp_api_key.setPlaceholderText("云端接口填入你的 API Key；本地 Ollama/LM Studio 可留空")
        self.btn_eye = QPushButton("显示")
        self.btn_eye.setObjectName("SecondaryBtn")
        self.btn_eye.clicked.connect(self._toggle_key)
        kr.addWidget(self.inp_api_key, 1)
        kr.addWidget(self.btn_eye)
        lay.addLayout(kr)

        lay.addWidget(self._lbl("模型名称 (Model)"))
        self.inp_model = QLineEdit()
        self.inp_model.setPlaceholderText("填写该接口支持的任意模型名（建议支持 Function Calling）")
        lay.addWidget(self.inp_model)

        pr = QHBoxLayout()
        t_col = QVBoxLayout()
        t_col.addWidget(self._lbl("超时 (秒)"))
        self.spn_timeout = QSpinBox()
        self.spn_timeout.setRange(15, 180)
        t_col.addWidget(self.spn_timeout)

        tp_col = QVBoxLayout()
        tp_col.addWidget(self._lbl("严谨度 (Temperature)"))
        self.spn_temp = QDoubleSpinBox()
        self.spn_temp.setRange(0.0, 1.0)
        self.spn_temp.setSingleStep(0.1)
        self.spn_temp.setDecimals(1)
        tp_col.addWidget(self.spn_temp)
        pr.addLayout(t_col, 1)
        pr.addLayout(tp_col, 1)
        lay.addLayout(pr)

        self.chk_auto_popup = QCheckBox("AI 提出操作建议时，自动弹出居中醒目确认窗口")
        self.chk_auto_popup.setStyleSheet("color: #CBD5E1; font-size: 12px;")
        self.chk_recall = QCheckBox("执行成功后回访效果，允许记住有效方案供下次复用")
        self.chk_recall.setStyleSheet("color: #CBD5E1; font-size: 12px;")
        lay.addWidget(self.chk_auto_popup)
        lay.addWidget(self.chk_recall)

        self.lbl_feedback = QLabel("")
        self.lbl_feedback.setWordWrap(True)
        self.lbl_feedback.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        lay.addWidget(self.lbl_feedback)

        lay.addStretch()

        btns = QHBoxLayout()
        self.btn_test = QPushButton("测试工具调用")
        self.btn_test.setObjectName("SecondaryBtn")
        self.btn_test.clicked.connect(self._on_test)

        self.btn_save = QPushButton("保存并应用")
        self.btn_save.setObjectName("PrimaryBtn")
        self.btn_save.clicked.connect(self._on_save)
        btns.addWidget(self.btn_test, 1)
        btns.addWidget(self.btn_save, 1)
        lay.addLayout(btns)

    @staticmethod
    def _lbl(t: str) -> QLabel:
        l = QLabel(t)
        l.setStyleSheet("color: #CBD5E1; font-size: 12px; font-weight: 600; background: transparent;")
        return l

    def _load_form(self) -> None:
        ai_cfg = self.cfg.get("ai_config") or {}
        self._preset_syncing = True
        provider = str(ai_cfg.get("provider", "custom"))
        idx = self.cmb_provider.findData(provider)
        self.cmb_provider.setCurrentIndex(idx if idx >= 0 else 0)
        self.inp_base_url.setText(str(ai_cfg.get("base_url", "")))
        self.inp_api_key.setText(str(ai_cfg.get("api_key", "")))
        self.inp_model.setText(str(ai_cfg.get("model", "")))
        self.spn_timeout.setValue(int(ai_cfg.get("timeout_sec", 60)))
        self.spn_temp.setValue(float(ai_cfg.get("temperature", 0.3)))
        self.chk_auto_popup.setChecked(bool(self.cfg.get("ai_auto_popup_confirm", True)))
        self.chk_recall.setChecked(bool(self.cfg.get("ai_memory_recall_enabled", True)))
        self._preset_syncing = False

    def _collect_ai_cfg(self) -> Dict[str, Any]:
        old = dict(self.cfg.get("ai_config") or {})
        old.update(
            {
                "provider": str(self.cmb_provider.currentData() or "custom"),
                "base_url": self.inp_base_url.text().strip(),
                "api_key": self.inp_api_key.text().strip(),
                "model": self.inp_model.text().strip(),
                "timeout_sec": int(self.spn_timeout.value()),
                "temperature": round(float(self.spn_temp.value()), 2),
            }
        )
        return old

    def _on_provider_changed(self, idx: int) -> None:
        if self._preset_syncing or idx < 0 or idx >= len(AI_PROVIDER_PRESETS):
            return
        preset = AI_PROVIDER_PRESETS[idx]
        if preset["id"] != "custom":
            self.inp_base_url.setText(preset["base_url"])
            self.inp_model.setText(preset["model"])
        self.lbl_feedback.setText(preset["hint"])

    def _toggle_key(self) -> None:
        if self.inp_api_key.echoMode() == QLineEdit.EchoMode.Password:
            self.inp_api_key.setEchoMode(QLineEdit.EchoMode.Normal)
            self.btn_eye.setText("隐藏")
        else:
            self.inp_api_key.setEchoMode(QLineEdit.EchoMode.Password)
            self.btn_eye.setText("显示")

    def _on_test(self) -> None:
        if self._test_worker and self._test_worker.isRunning():
            return
        self.btn_test.setEnabled(False)
        self.lbl_feedback.setText("正在测试连通性与工具调用能力...")
        self.lbl_feedback.setStyleSheet("color: #7DD3FC; font-size: 12px; background: transparent;")
        self._test_worker = _ApiTestWorker(self._collect_ai_cfg(), self)
        self._test_worker.finished_sig.connect(self._on_test_done)
        self._test_worker.start()

    def _on_test_done(self, ok: bool, msg: str) -> None:
        self.btn_test.setEnabled(True)
        self.lbl_feedback.setText(msg)
        color = "#6EE7B7" if ok else "#FCA5A5"
        self.lbl_feedback.setStyleSheet(f"color: {color}; font-size: 12px; background: transparent;")

    def _on_save(self) -> None:
        self.cfg["ai_config"] = self._collect_ai_cfg()
        self.cfg["ai_auto_popup_confirm"] = self.chk_auto_popup.isChecked()
        self.cfg["ai_memory_recall_enabled"] = self.chk_recall.isChecked()
        save_config(self.cfg)
        self.config_saved.emit()
        self.accept()


class AIMemoryAndAuditDialog(QDialog):
    """后台常发问题日志 + 用户已记住的有效方案 + 操作审计日志统一管理弹窗。"""

    run_playbook_requested = Signal(dict)

    def __init__(self, engine: AIAgentEngine, initial_tab: int = 0, parent=None) -> None:
        super().__init__(parent)
        self.engine = engine
        self.setWindowTitle("AI 检测日志、方案记忆与审计")
        self.setModal(True)
        self.resize(680, 520)
        self.setStyleSheet("QDialog { background-color: #080E1A; color: #E2E8F0; }")
        self._build_ui(initial_tab)
        self._refresh_all()

    def _build_ui(self, initial_tab: int) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_memory_tab(), "已记住方案与常发问题")
        self.tabs.addTab(self._build_audit_tab(), "操作审计日志")
        self.tabs.setCurrentIndex(max(0, min(1, initial_tab)))
        lay.addWidget(self.tabs, 1)

        btn_close = QPushButton("关闭")
        btn_close.setObjectName("SecondaryBtn")
        btn_close.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(btn_close)
        lay.addLayout(row)

    def _build_memory_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 6)
        lay.setSpacing(10)

        lbl1 = QLabel("★ 已记住的有效方案（遇到同类问题时，弹窗与 AI 将优先推荐按此执行）")
        lbl1.setStyleSheet("color: #6EE7B7; font-size: 12.5px; font-weight: 700; background: transparent;")
        lay.addWidget(lbl1)

        self.pb_scroll = QScrollArea()
        self.pb_scroll.setWidgetResizable(True)
        self.pb_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.pb_scroll.setMinimumHeight(175)
        self.pb_box = QWidget()
        self.pb_layout = QVBoxLayout(self.pb_box)
        self.pb_layout.setContentsMargins(0, 0, 4, 0)
        self.pb_layout.setSpacing(6)
        self.pb_scroll.setWidget(self.pb_box)
        lay.addWidget(self.pb_scroll, 1)

        hdr2 = QHBoxLayout()
        lbl2 = QLabel("📋 后台自动检测到的常发问题日志")
        lbl2.setStyleSheet("color: #7DD3FC; font-size: 12.5px; font-weight: 700; background: transparent;")
        btn_clr_issues = QPushButton("清空问题日志")
        btn_clr_issues.setObjectName("SecondaryBtn")
        btn_clr_issues.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        btn_clr_issues.clicked.connect(self._on_clear_issues)
        hdr2.addWidget(lbl2)
        hdr2.addStretch()
        hdr2.addWidget(btn_clr_issues)
        lay.addLayout(hdr2)

        self.issues_browser = QTextBrowser()
        self.issues_browser.setMinimumHeight(130)
        self.issues_browser.setStyleSheet(
            "QTextBrowser { background: rgba(6, 12, 24, 0.72); color: #CBD5E1; border: 1px solid #1E293B; border-radius: 8px; padding: 8px; font-size: 12px; }"
        )
        lay.addWidget(self.issues_browser, 1)
        return w

    def _build_audit_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 10, 6, 6)
        self.audit_browser = QTextBrowser()
        self.audit_browser.setStyleSheet(
            "QTextBrowser { background: rgba(6, 12, 24, 0.72); color: #CBD5E1; border: 1px solid #1E293B; border-radius: 8px; padding: 10px; font-size: 12px; }"
        )
        lay.addWidget(self.audit_browser, 1)
        return w

    def _refresh_all(self) -> None:
        # 1) 刷新已记住方案列表
        while self.pb_layout.count():
            it = self.pb_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        pbs = self.engine.memory.list_playbooks()
        if not pbs:
            empty = QLabel("暂无已记住方案。每当 AI 或一键建议执行成功后，你可以在回访卡片中点击「记住此方案」。")
            empty.setWordWrap(True)
            empty.setStyleSheet("color: #64748B; font-size: 12px; padding: 10px; background: rgba(15, 23, 42, 0.5); border-radius: 8px;")
            self.pb_layout.addWidget(empty)
        else:
            for pb in pbs:
                card = QFrame()
                card.setStyleSheet(
                    "QFrame { background: rgba(13, 28, 36, 0.8); border: 1px solid rgba(52, 211, 153, 0.3); border-radius: 8px; }"
                )
                row = QHBoxLayout(card)
                row.setContentsMargins(10, 8, 10, 8)
                col = QVBoxLayout()
                col.setSpacing(2)
                t = QLabel(f"针对「{pb.get('issue_title')}」 → {pb.get('action_title')}")
                t.setStyleSheet("color: #F1F5F9; font-size: 12.5px; font-weight: 600; border: none; background: transparent;")
                s = QLabel(
                    f"累计成功 {pb.get('success_count', 1)} 次 · 更新于 {pb.get('updated_at', '')}"
                    + (f" · 上次效果：{pb.get('last_effect', '')[:60]}" if pb.get("last_effect") else "")
                )
                s.setWordWrap(True)
                s.setStyleSheet("color: #94A3B8; font-size: 11px; border: none; background: transparent;")
                col.addWidget(t)
                col.addWidget(s)

                btn_run = QPushButton("立即复用")
                btn_run.setObjectName("HoloBtn")
                btn_run.setStyleSheet("padding: 4px 10px; font-size: 11.5px;")
                btn_run.clicked.connect(lambda _=False, p=dict(pb): self._on_run_pb(p))

                btn_del = QPushButton("移除")
                btn_del.setObjectName("SecondaryBtn")
                btn_del.setStyleSheet("padding: 4px 8px; font-size: 11.5px;")
                btn_del.clicked.connect(lambda _=False, pid=str(pb.get("id", "")): self._on_remove_pb(pid))

                row.addLayout(col, 1)
                row.addWidget(btn_run)
                row.addWidget(btn_del)
                self.pb_layout.addWidget(card)
        self.pb_layout.addStretch()

        # 2) 刷新常发问题日志
        issues = self.engine.memory.get_frequent_issues(limit=20)
        if not issues:
            self.issues_browser.setPlainText("后台暂未记录到反复出现的高负载或空间异常，电脑目前运行很平稳。")
        else:
            lines = []
            for it in issues:
                lines.append(
                    f"- **{it.get('title')}**（累计 **{it.get('count', 1)} 次** · 峰值 {it.get('peak_value', 0)} · 最近 `{it.get('last_seen', '')}`）\n"
                    f"  {it.get('detail', '')}"
                )
            self.issues_browser.setMarkdown("\n\n".join(lines))

        # 3) 刷新操作审计日志
        logs = self.engine.cfg.get("ai_audit_log") or []
        if not logs:
            self.audit_browser.setPlainText("暂无操作执行记录。AI 的全部写操作都需经你弹窗确认后才会执行并留痕。")
        else:
            alines = []
            for item in logs[:40]:
                icon = "✓" if item.get("ok") else "✗"
                alines.append(
                    f"- **{icon} {item.get('title', '')}**（`{item.get('time', '')}`）\n"
                    f"  {item.get('result', '')}"
                )
            self.audit_browser.setMarkdown("\n\n".join(alines))

    def _on_remove_pb(self, pid: str) -> None:
        self.engine.memory.remove_playbook(pid)
        self._refresh_all()

    def _on_clear_issues(self) -> None:
        self.engine.memory.clear_issues()
        self._refresh_all()

    def _on_run_pb(self, pb: Dict[str, Any]) -> None:
        self.accept()
        self.run_playbook_requested.emit(pb)
