from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QMouseEvent, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QApplication, QMenu, QWidget


class FloatingSpeedBall(QWidget):
    """极简黑曜石精密悬浮球（严格区分单击加速与双击打开主界面）。"""

    boost_requested = Signal()
    quick_clean_requested = Signal()
    ai_checkup_requested = Signal()
    open_main_requested = Signal()
    toggle_game_requested = Signal()
    toggle_wallpaper_requested = Signal()
    hide_requested = Signal()
    position_changed = Signal(int, int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(84, 84)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(
            "轻盾管家悬浮球\n"
            "左键单击：整理闲置内存\n"
            "左键双击：打开主界面\n"
            "左键拖动：移动位置\n"
            "右键：快捷控制"
        )

        self._mem_pct = 0.0
        self._cpu_pct = 0.0
        self._game_mode = False
        self._wallpaper_on = False
        self._low_power = False
        self._flash_text = ""
        self._radar_angle = 0.0
        self._drag_pos: QPoint | None = None
        self._moved = False
        self._ignore_next_release = False

        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.timeout.connect(self._emit_single_click)

        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._clear_flash)

        # 仅在悬浮球可见且非极致省电时运行低频雷达弧（250ms 约 4 FPS），隐藏时彻底停止
        self._radar_timer = QTimer(self)
        self._radar_timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._radar_timer.setInterval(250)
        self._radar_timer.timeout.connect(self._tick_radar)

    def _sync_radar_timer(self) -> None:
        if self.isVisible() and not self._low_power:
            if not self._radar_timer.isActive():
                self._radar_timer.start()
        else:
            if self._radar_timer.isActive():
                self._radar_timer.stop()

    def set_low_power(self, low_power: bool) -> None:
        self._low_power = bool(low_power)
        self._sync_radar_timer()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_radar_timer()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_radar_timer()

    def _tick_radar(self) -> None:
        if not self.isVisible() or self._low_power:
            self._radar_timer.stop()
            return
        self._radar_angle = (self._radar_angle + 9.0) % 360.0
        self.update()

    def update_metrics(
        self,
        mem_pct: float,
        cpu_pct: float,
        game_mode: bool = False,
        wallpaper_on: bool = False,
    ) -> None:
        self._mem_pct = mem_pct
        self._cpu_pct = cpu_pct
        self._game_mode = game_mode
        self._wallpaper_on = wallpaper_on
        self.update()

    def show_boost_result(self, delta_mb: float) -> None:
        if delta_mb >= 1024:
            self._flash_text = f"+{delta_mb / 1024:.1f}G"
        elif delta_mb >= 1:
            self._flash_text = f"+{int(delta_mb)}M"
        else:
            self._flash_text = "已整理"
        self.update()
        self._flash_timer.start(2200)

    def _clear_flash(self) -> None:
        self._flash_text = ""
        self.update()

    def _emit_single_click(self) -> None:
        self.boost_requested.emit()

    def _ring_color(self) -> QColor:
        if self._flash_text:
            return QColor("#34D399")
        if self._game_mode:
            return QColor("#818CF8")
        if self._mem_pct >= 82:
            return QColor("#F87171")
        if self._mem_pct >= 68:
            return QColor("#FBBF24")
        return QColor("#38BDF8")

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        ring_color = self._ring_color()

        # 克制的边缘微晕
        glow = QRadialGradient(cx, cy, w / 2.0)
        c_g = QColor(ring_color)
        c_g.setAlpha(34)
        glow.setColorAt(0.68, c_g)
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setBrush(glow)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(1, 1, w - 2, h - 2))

        # 黑曜石球体底板
        rect = QRectF(7, 7, w - 14, h - 14)
        p.setBrush(QBrush(QColor(13, 16, 23, 242)))
        p.setPen(QPen(QColor(38, 49, 69, 230), 1.2))
        p.drawEllipse(rect)

        # 极细雷达慢旋弧
        radar_rect = rect.adjusted(2, 2, -2, -2)
        c_rad = QColor(ring_color)
        c_rad.setAlpha(95)
        p.setPen(QPen(c_rad, 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(radar_rect, int(-self._radar_angle * 16), 48 * 16)

        # 内存进度轨道与前景弧
        arc_rect = rect.adjusted(6, 6, -6, -6)
        p.setPen(QPen(QColor("#1B2333"), 4.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(arc_rect, 0, 360 * 16)

        p.setPen(QPen(ring_color, 4.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        span = int(-(min(100.0, self._mem_pct) / 100.0) * 360 * 16)
        p.drawArc(arc_rect, 90 * 16, span)

        # 居中精密数值
        if self._flash_text:
            p.setPen(QColor("#34D399"))
            p.setFont(QFont("Consolas", 11, QFont.Weight.Bold))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._flash_text)
        else:
            p.setPen(QColor("#F8FAFC"))
            p.setFont(QFont("Consolas", 12.5, QFont.Weight.Bold))
            p.drawText(rect.adjusted(0, -9, 0, -2), Qt.AlignmentFlag.AlignCenter, f"{int(round(self._mem_pct))}%")

            sub = "GAME" if self._game_mode else f"CPU {int(round(self._cpu_pct))}%"
            p.setPen(ring_color if self._game_mode else QColor("#7E8B9E"))
            p.setFont(QFont("Consolas", 7.2, QFont.Weight.DemiBold))
            p.drawText(rect.adjusted(0, 20, 0, 4), Qt.AlignmentFlag.AlignCenter, sub)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._moved = False
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            new_pos = event.globalPosition().toPoint() - self._drag_pos
            if (new_pos - self.pos()).manhattanLength() > 4:
                self._moved = True
                if self._click_timer.isActive():
                    self._click_timer.stop()
            self.move(new_pos)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            was_moved = self._moved
            self._drag_pos = None
            self._moved = False

            if self._ignore_next_release:
                self._ignore_next_release = False
                event.accept()
                return

            if was_moved:
                self.position_changed.emit(self.x(), self.y())
            else:
                delay_ms = max(220, QApplication.doubleClickInterval())
                self._click_timer.start(delay_ms)
            event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._click_timer.isActive():
                self._click_timer.stop()
            self._ignore_next_release = True
            self.open_main_requested.emit()
            event.accept()

    def contextMenuEvent(self, event) -> None:
        menu = QMenu(self)
        act_open = menu.addAction("打开轻盾管家")
        act_clean = menu.addAction("一键清理（内存 + 安全缓存）")
        act_boost = menu.addAction("仅整理闲置内存")
        act_ai = menu.addAction("AI 智能体检")
        menu.addSeparator()
        act_game = menu.addAction("退出游戏模式" if self._game_mode else "开启游戏模式")
        act_wall = menu.addAction("退出星舰动态锁屏" if self._wallpaper_on else "启动星舰动态锁屏")
        menu.addSeparator()
        act_hide = menu.addAction("隐藏悬浮球")

        chosen = menu.exec(event.globalPos())
        if chosen == act_open:
            self.open_main_requested.emit()
        elif chosen == act_clean:
            self.quick_clean_requested.emit()
        elif chosen == act_boost:
            self.boost_requested.emit()
        elif chosen == act_ai:
            self.ai_checkup_requested.emit()
        elif chosen == act_game:
            self.toggle_game_requested.emit()
        elif chosen == act_wall:
            self.toggle_wallpaper_requested.emit()
        elif chosen == act_hide:
            self.hide_requested.emit()
