import ctypes
import math
import os
import random
import socket
import subprocess
import time
from collections import deque
from ctypes import wintypes
from pathlib import Path
from typing import Deque, Dict, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QKeyEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QWidget

from core.monitor import AppGroup, SystemSnapshot

# ---------------- Win32 桌面底层 WorkerW 嵌入 API ---------------- #

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_HWND = wintypes.HWND
for _name, _result, _args in (
    ("FindWindowW", _HWND, [wintypes.LPCWSTR, wintypes.LPCWSTR]),
    ("FindWindowExW", _HWND, [_HWND, _HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]),
    ("GetClassNameW", ctypes.c_int, [_HWND, wintypes.LPWSTR, ctypes.c_int]),
    ("SendMessageTimeoutW", wintypes.LPARAM, [_HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                          wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]),
    ("EnumWindows", wintypes.BOOL, [_WNDENUMPROC, wintypes.LPARAM]),
    ("GetForegroundWindow", _HWND, []),
    ("GetWindowRect", wintypes.BOOL, [_HWND, ctypes.POINTER(wintypes.RECT)]),
    ("GetSystemMetrics", ctypes.c_int, [ctypes.c_int]),
    ("IsWindow", wintypes.BOOL, [_HWND]),
    ("GetParent", _HWND, [_HWND]),
    ("GetWindowLongW", wintypes.LONG, [_HWND, ctypes.c_int]),
    ("SetWindowLongW", wintypes.LONG, [_HWND, ctypes.c_int, wintypes.LONG]),
    ("SetParent", _HWND, [_HWND, _HWND]),
    ("SetWindowPos", wintypes.BOOL, [_HWND, _HWND, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wintypes.UINT]),
    ("InvalidateRect", wintypes.BOOL, [_HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL]),
):
    _fn = getattr(_user32, _name)
    _fn.argtypes = _args
    _fn.restype = _result


def _checked_window_call(fn, *args):
    ctypes.set_last_error(0)
    result = fn(*args)
    if not result and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    return result


SMTO_NORMAL = 0x0000
SWP_FRAMECHANGED = 0x0020
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
GWL_STYLE = -16
WS_CHILD = 0x40000000
WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000


def _get_window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def find_desktop_workerw() -> int:
    progman = _user32.FindWindowW("Progman", None)
    if not progman:
        return 0

    res = ctypes.c_size_t(0)
    _user32.SendMessageTimeoutW(progman, 0x052C, 0x0000000D, 0x00000001, SMTO_NORMAL, 1000, ctypes.byref(res))
    _user32.SendMessageTimeoutW(progman, 0x052C, 0, 0, SMTO_NORMAL, 1000, ctypes.byref(res))

    workerw_found = 0

    def _enum_cb(top_hwnd, _lparam):
        nonlocal workerw_found
        defview = _user32.FindWindowExW(top_hwnd, 0, "SHELLDLL_DefView", None)
        if defview:
            w = _user32.FindWindowExW(0, top_hwnd, "WorkerW", None)
            if w and not _user32.FindWindowExW(w, 0, "SHELLDLL_DefView", None):
                workerw_found = int(w)
                return False
        return True

    cb = _WNDENUMPROC(_enum_cb)
    _user32.EnumWindows(cb, 0)

    if not workerw_found:
        child_w = _user32.FindWindowExW(progman, 0, "WorkerW", None)
        if child_w and not _user32.FindWindowExW(child_w, 0, "SHELLDLL_DefView", None):
            workerw_found = int(child_w)

    return workerw_found


def refresh_windows_wallpaper() -> None:
    desktop = _user32.FindWindowW("Progman", None)
    if desktop:
        _user32.InvalidateRect(desktop, None, True)


def is_desktop_occluded_by_fullscreen() -> bool:
    try:
        fg = _user32.GetForegroundWindow()
        if not fg:
            return False
        cls = _get_window_class(fg)
        if cls in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", ""):
            return False
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(fg, ctypes.byref(rect)):
            return False
        sw = _user32.GetSystemMetrics(0)
        sh = _user32.GetSystemMetrics(1)
        if sw <= 0 or sh <= 0:
            return False
        win_w = max(0, rect.right - rect.left)
        win_h = max(0, rect.bottom - rect.top)
        return (win_w * win_h) / float(sw * sh) >= 0.88
    except Exception:
        return False


# ---------------- 电影级科幻全息主题色板 ---------------- #

WALLPAPER_THEMES: Dict[str, Dict[str, str]] = {
    "starfleet_cyan": {
        "name": "深空冰川 · Orbital HUD",
        "bg_0": "#03060C",
        "bg_1": "#070D1A",
        "nebula_a": "#0EA5E9",
        "nebula_b": "#6366F1",
        "primary": "#38BDF8",
        "secondary": "#818CF8",
        "accent": "#34D399",
        "warn": "#FBBF24",
        "danger": "#F87171",
        "panel": "#0A101C",
        "text": "#F1F5F9",
        "muted": "#64748B",
    },
    "solaris_gold": {
        "name": "太阳神琥珀 · Solaris Command",
        "bg_0": "#070605",
        "bg_1": "#120E09",
        "nebula_a": "#D97706",
        "nebula_b": "#7C2D12",
        "primary": "#F59E0B",
        "secondary": "#FDE68A",
        "accent": "#38BDF8",
        "warn": "#FB923C",
        "danger": "#EF4444",
        "panel": "#130F0B",
        "text": "#FEF3C7",
        "muted": "#92816D",
    },
    "emerald_matrix": {
        "name": "量子翡翠 · Quantum Matrix",
        "bg_0": "#030907",
        "bg_1": "#061511",
        "nebula_a": "#10B981",
        "nebula_b": "#0284C7",
        "primary": "#10B981",
        "secondary": "#2DD4BF",
        "accent": "#38BDF8",
        "warn": "#FBBF24",
        "danger": "#F87171",
        "panel": "#071410",
        "text": "#ECFDF5",
        "muted": "#5E8B7E",
    },
}


def _chamfered_path(rect: QRectF, cut: float = 12.0) -> QPainterPath:
    """生成精密切角科幻 HUD 多边形路径。"""
    x1, y1, x2, y2 = rect.left(), rect.top(), rect.right(), rect.bottom()
    c = min(cut, rect.width() * 0.2, rect.height() * 0.2)
    path = QPainterPath()
    path.moveTo(x1 + c, y1)
    path.lineTo(x2 - c, y1)
    path.lineTo(x2, y1 + c)
    path.lineTo(x2, y2 - c)
    path.lineTo(x2 - c, y2)
    path.lineTo(x1 + c, y2)
    path.lineTo(x1, y2 - c)
    path.lineTo(x1, y1 + c)
    path.closeSubpath()
    return path


def _draw_hud_panel(p: QPainter, rect: QRectF, panel_bg: QColor, border_col: QColor, cut: float = 11.0) -> None:
    """绘制电影级半透切角玻璃 HUD 面板 + 四角精密瞄准线。"""
    path = _chamfered_path(rect, cut)
    bg = QColor(panel_bg)
    bg.setAlpha(178)
    p.setBrush(QBrush(bg))
    b_dim = QColor(border_col)
    b_dim.setAlpha(65)
    p.setPen(QPen(b_dim, 1.0))
    p.drawPath(path)

    # 顶部细亮边线与四角精密角标
    bright = QColor(border_col)
    bright.setAlpha(190)
    p.setPen(QPen(bright, 1.5))
    x1, y1, x2, y2 = rect.left(), rect.top(), rect.right(), rect.bottom()
    arm = min(14.0, rect.width() * 0.14)
    p.drawLine(QPointF(x1 + cut, y1), QPointF(x1 + cut + arm * 1.4, y1))
    p.drawLine(QPointF(x2 - cut - arm, y2), QPointF(x2 - cut, y2))


class StarshipTelemetryCanvas(QWidget):
    """电影级深空轨道全息 HUD 动态壁纸画布（支持真实硬件与独显 GPU 实时驱动）。"""

    def __init__(self, preview_mode: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.preview_mode = preview_mode
        self._theme_key = "starfleet_cyan"
        self._layout_mode = "avoid_left"
        self._fps = 24
        self._pause_when_occluded = True
        self._is_occluded = False

        self._phase = 0.0
        self._hostname = socket.gethostname().upper()
        self._snapshot: Optional[SystemSnapshot] = None
        self._groups: List[AppGroup] = []
        self._gpu_info: Dict[str, object] = {}
        self._intercept_count = 0
        self._game_mode = False
        self._last_sample_ts = 0.0
        self._rotation_start = time.monotonic()

        self._cpu_hist: Deque[float] = deque([0.0] * 56, maxlen=56)
        self._ram_hist: Deque[float] = deque([0.0] * 56, maxlen=56)
        self._gpu_hist: Deque[float] = deque([0.0] * 56, maxlen=56)
        self._bridge_logs: Deque[str] = deque(
            ["全息轨道遥测系统已就绪 · 等待实时采样..."],
            maxlen=6,
        )

        # 三层深空视差星尘 + 径向曲速粒子
        rng = random.Random(2026)
        self._stars: List[Tuple[float, float, float, float, int]] = [
            (rng.random(), rng.random(), rng.uniform(0.6, 2.0), rng.uniform(0.00018, 0.00075), rng.randint(0, 2))
            for _ in range(110)
        ]
        self._warp_particles: List[List[float]] = [
            [rng.uniform(0, math.tau), rng.uniform(0.15, 1.0), rng.uniform(0.004, 0.012)]
            for _ in range(36)
        ]

        self._bg_cache: Optional[QPixmap] = None
        self._bg_cache_key: Tuple[int, int, str, str] = (0, 0, "", "")

        # 按需启停定时器：隐藏/未展示时彻底停止，杜绝后台空转唤醒
        self._anim_timer = QTimer(self)
        self._anim_timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._anim_timer.setInterval(int(1000 / max(8, self._fps)))
        self._anim_timer.timeout.connect(self._on_frame)

        self._occ_timer = QTimer(self)
        self._occ_timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._occ_timer.setInterval(1800)
        self._occ_timer.timeout.connect(self._check_occlusion)

    def _sync_timers(self) -> None:
        if self.isVisible():
            if not self._anim_timer.isActive():
                self._anim_timer.start()
            if (not self.preview_mode) and (not self._occ_timer.isActive()):
                self._occ_timer.start()
        else:
            if self._anim_timer.isActive():
                self._anim_timer.stop()
            if self._occ_timer.isActive():
                self._occ_timer.stop()

    def stop_timers(self) -> None:
        if self._anim_timer.isActive():
            self._anim_timer.stop()
        if self._occ_timer.isActive():
            self._occ_timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_timers()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_timers()

    def set_theme(self, theme_key: str) -> None:
        if theme_key in WALLPAPER_THEMES:
            self._theme_key = theme_key
            self._bg_cache = None
            self.update()

    def set_layout_mode(self, mode: str) -> None:
        self._layout_mode = mode
        self._bg_cache = None
        self.update()

    def set_fps(self, fps: int) -> None:
        self._fps = max(10, min(30, int(fps)))
        self._anim_timer.setInterval(int(1000 / self._fps))

    def set_pause_when_occluded(self, enabled: bool) -> None:
        self._pause_when_occluded = bool(enabled)
        if not enabled:
            self._is_occluded = False

    def push_log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self._bridge_logs.appendleft(f"[{ts}] {msg}")
        self.update()

    def update_gpu_telemetry(self, gpu_info: Dict[str, object]) -> None:
        self._gpu_info = dict(gpu_info or {})
        util = float(self._gpu_info.get("gpu_util", 0.0) or 0.0)
        self._gpu_hist.append(util)
        self.update()

    def update_telemetry(
        self,
        snap: Optional[SystemSnapshot],
        groups: Optional[List[AppGroup]],
        intercept_count: int = 0,
        game_mode: bool = False,
        new_logs: Optional[List[str]] = None,
    ) -> None:
        self._snapshot = snap
        if groups is not None:
            self._groups = [g for g in groups if not g.protected][:24]
        self._intercept_count = intercept_count
        self._game_mode = game_mode
        if snap is not None:
            self._last_sample_ts = time.monotonic()
            self._cpu_hist.append(float(getattr(snap, "cpu_pct", 0.0)))
            self._ram_hist.append(float(getattr(snap, "mem_pct", 0.0)))
        if new_logs:
            for item in new_logs:
                self.push_log(item)
        self.update()

    def _check_occlusion(self) -> None:
        if self.preview_mode or not self._pause_when_occluded:
            self._is_occluded = False
            return
        self._is_occluded = is_desktop_occluded_by_fullscreen()

    def _on_frame(self) -> None:
        if not self.isVisible() or self._is_occluded:
            return
        cpu_boost = 1.0
        if self._snapshot:
            cpu_boost = 1.0 + (float(getattr(self._snapshot, "cpu_pct", 0.0)) / 100.0) * 1.4
        if self._game_mode:
            cpu_boost *= 1.5
        self._phase = (self._phase + 0.75 * cpu_boost) % 3600.0

        # 推进曲速粒子
        for pt in self._warp_particles:
            pt[1] += pt[2] * cpu_boost
            if pt[1] > 1.0:
                pt[1] = 0.14
                pt[0] = (pt[0] + 0.618 * math.tau) % math.tau

        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = float(self.width()), float(self.height())
        if w < 100 or h < 80:
            return

        theme = WALLPAPER_THEMES.get(self._theme_key, WALLPAPER_THEMES["starfleet_cyan"])
        c_primary = QColor(theme["primary"])
        c_secondary = QColor(theme["secondary"])
        c_accent = QColor(theme["accent"])
        c_warn = QColor(theme["warn"])
        c_danger = QColor(theme["danger"])
        c_panel = QColor(theme["panel"])
        c_text = QColor(theme["text"])
        c_muted = QColor(theme["muted"])

        compact = w < 900
        scale = max(0.45, min(1.0, w / 1600.0))

        # 1 & 2) 静态深空背景 + 双源星云 + 精密暗网格（QPixmap 缓存，仅尺寸/主题/布局变更时重绘）
        cx_frac = 0.56 if self._layout_mode == "avoid_left" else 0.50
        core_cx = w * cx_frac
        core_cy = h * 0.47

        cache_key = (int(w), int(h), self._theme_key, self._layout_mode)
        if self._bg_cache is None or self._bg_cache_key != cache_key:
            pm = QPixmap(int(w), int(h))
            bp = QPainter(pm)
            bg_grad = QLinearGradient(0, 0, w, h)
            bg_grad.setColorAt(0.0, QColor(theme["bg_0"]))
            bg_grad.setColorAt(0.5, QColor(theme["bg_1"]))
            bg_grad.setColorAt(1.0, QColor(theme["bg_0"]))
            bp.fillRect(0, 0, int(w), int(h), bg_grad)

            neb_a = QRadialGradient(QPointF(core_cx, core_cy), max(w, h) * 0.45)
            na = QColor(theme["nebula_a"])
            na.setAlpha(34)
            neb_a.setColorAt(0.0, na)
            neb_a.setColorAt(0.55, QColor(na.red(), na.green(), na.blue(), 10))
            neb_a.setColorAt(1.0, QColor(0, 0, 0, 0))
            bp.fillRect(0, 0, int(w), int(h), neb_a)

            neb_b = QRadialGradient(QPointF(w * 0.84, h * 0.18), max(w, h) * 0.34)
            nb = QColor(theme["nebula_b"])
            nb.setAlpha(28)
            neb_b.setColorAt(0.0, nb)
            neb_b.setColorAt(1.0, QColor(0, 0, 0, 0))
            bp.fillRect(0, 0, int(w), int(h), neb_b)

            grid_step = max(36.0, 56.0 * scale)
            bp.setPen(QPen(QColor(c_primary.red(), c_primary.green(), c_primary.blue(), 12), 1.0))
            gx = 0.0
            while gx < w:
                bp.drawLine(QPointF(gx, 0), QPointF(gx, h))
                gx += grid_step
            gy = 0.0
            while gy < h:
                bp.drawLine(QPointF(0, gy), QPointF(w, gy))
                gy += grid_step
            bp.end()
            self._bg_cache = pm
            self._bg_cache_key = cache_key

        p.drawPixmap(0, 0, self._bg_cache)

        # 3) 三层视差星尘
        for sx, sy, sr, spd, layer in self._stars:
            px = ((sx + self._phase * spd) % 1.0) * w
            py = sy * h
            twinkle = 0.45 + 0.55 * math.sin(self._phase * 0.06 + sx * 19.0)
            col = c_secondary if layer == 1 else QColor("#E2E8F0")
            col = QColor(col)
            col.setAlpha(int((55 + layer * 40) * twinkle))
            p.setBrush(QBrush(col))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(px, py), sr * scale, sr * scale)

        # 避让桌面左侧图标区
        safe_left = (w * 0.16) if (self._layout_mode == "avoid_left" and not compact) else (16.0 * scale)
        safe_right = w - 22.0 * scale
        safe_top = 18.0 * scale
        safe_bottom = h - 22.0 * scale

        # 4) 顶部电影感 HUD 标题栏
        self._draw_top_hud(p, safe_left, safe_top, safe_right - safe_left, scale, compact, c_primary, c_secondary, c_accent, c_text, c_muted)

        # 5) 中心「全息轨道核心 + 72 柱环形频谱 + 曲速粒子流」
        core_r = min(w * 0.19, h * 0.27)
        if compact:
            core_r = min(w * 0.20, h * 0.26)
        self._draw_orbital_core(
            p, core_cx, core_cy, core_r, scale, compact,
            c_primary, c_secondary, c_accent, c_warn, c_danger, c_text, c_muted,
        )

        # 6) 左侧（安全区内）：CPU / RAM / GPU 三路平滑贝塞尔遥测翼
        wing_w = max(165.0, min(330.0, (core_cx - core_r - safe_left) - 24.0 * scale))
        if wing_w >= 145.0:
            self._draw_telemetry_wing(
                p, QRectF(safe_left, safe_top + 46.0 * scale, wing_w, safe_bottom - safe_top - 118.0 * scale),
                scale, compact, c_panel, c_primary, c_secondary, c_accent, c_warn, c_text, c_muted,
            )

        # 7) 右侧：进程星轨卫星节点 + 活动状态（含 GPU 标识）
        right_x = core_cx + core_r + 26.0 * scale
        right_w = safe_right - right_x
        if right_w >= 160.0:
            self._draw_process_satellites(
                p, QRectF(right_x, safe_top + 46.0 * scale, right_w, safe_bottom - safe_top - 118.0 * scale),
                core_cx, core_cy, core_r, scale, compact,
                c_panel, c_primary, c_secondary, c_accent, c_warn, c_text, c_muted,
            )

        # 8) 底部实时遥测与磁盘状态栏
        log_h = max(46.0, 62.0 * scale)
        self._draw_bottom_dock(
            p, QRectF(safe_left, safe_bottom - log_h, safe_right - safe_left, log_h),
            scale, compact, c_panel, c_primary, c_secondary, c_accent, c_text, c_muted,
        )

    def _draw_top_hud(
        self, p: QPainter, x: float, y: float, width: float, scale: float, compact: bool,
        c_primary: QColor, c_secondary: QColor, c_accent: QColor, c_text: QColor, c_muted: QColor,
    ) -> None:
        now_str = time.strftime("%H:%M:%S")
        date_str = time.strftime("%Y.%m.%d")
        mode_tag = "WARP BOOST" if self._game_mode else "ORBITAL TELEMETRY"

        p.setPen(c_primary)
        p.setFont(QFont("Consolas", max(7, int(10.5 * scale)), QFont.Weight.Bold))
        p.drawText(QRectF(x, y, width * 0.55, 22 * scale), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   f"LITEGUARD // {self._hostname}  ·  {mode_tag}")

        p.setPen(c_text)
        p.setFont(QFont("Consolas", max(8, int(13.0 * scale)), QFont.Weight.Bold))
        p.drawText(QRectF(x, y, width, 24 * scale), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   f"{now_str}   {date_str}" if not compact else now_str)

        # 细装饰分割线
        line_y = y + 28 * scale
        grad = QLinearGradient(x, line_y, x + width, line_y)
        c1 = QColor(c_primary); c1.setAlpha(150)
        c2 = QColor(c_secondary); c2.setAlpha(60)
        c3 = QColor(c_primary); c3.setAlpha(0)
        grad.setColorAt(0.0, c1)
        grad.setColorAt(0.55, c2)
        grad.setColorAt(1.0, c3)
        p.setPen(QPen(QBrush(grad), 1.2))
        p.drawLine(QPointF(x, line_y), QPointF(x + width, line_y))

    def _draw_orbital_core(
        self, p: QPainter, cx: float, cy: float, r: float, scale: float, compact: bool,
        c_primary: QColor, c_secondary: QColor, c_accent: QColor, c_warn: QColor, c_danger: QColor,
        c_text: QColor, c_muted: QColor,
    ) -> None:
        snap = self._snapshot
        cpu = float(getattr(snap, "cpu_pct", 0.0)) if snap else 0.0
        ram = float(getattr(snap, "mem_pct", 0.0)) if snap else 0.0
        gpu_util = float(self._gpu_info.get("gpu_util", 0.0) or 0.0)
        gpu_temp = float(self._gpu_info.get("temp_c", 0.0) or 0.0)
        has_gpu = bool(self._gpu_info.get("available", False))

        # 1) 径向曲速粒子轨迹
        for ang, dist, _ in self._warp_particles:
            r1 = r * (0.42 + dist * 0.72)
            r2 = r1 + r * 0.07 * (1.2 if self._game_mode else 0.7)
            alpha = int(125 * (1.0 - abs(dist - 0.55) * 1.6))
            if alpha > 8:
                pc = QColor(c_secondary if self._game_mode else c_primary)
                pc.setAlpha(max(0, min(160, alpha)))
                p.setPen(QPen(pc, 1.3 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(
                    QPointF(cx + math.cos(ang) * r1, cy + math.sin(ang) * r1),
                    QPointF(cx + math.cos(ang) * r2, cy + math.sin(ang) * r2),
                )

        # 2) 最外层精密刻度星环（慢速顺时针）
        outer_r = r * 1.06
        p.save()
        p.translate(cx, cy)
        p.rotate(self._phase * 0.18)
        for i in range(72):
            ang = math.radians(i * 5)
            major = (i % 6 == 0)
            t1 = outer_r - (7.0 if major else 3.0) * scale
            t2 = outer_r
            tc = QColor(c_primary if major else c_muted)
            tc.setAlpha(150 if major else 60)
            p.setPen(QPen(tc, (1.4 if major else 0.9) * scale))
            p.drawLine(
                QPointF(math.cos(ang) * t1, math.sin(ang) * t1),
                QPointF(math.cos(ang) * t2, math.sin(ang) * t2),
            )
        p.restore()

        # 3) 中层反向旋转断续轨道弧
        arc_r1 = r * 0.94
        rect1 = QRectF(cx - arc_r1, cy - arc_r1, arc_r1 * 2, arc_r1 * 2)
        c_arc1 = QColor(c_primary); c_arc1.setAlpha(135)
        p.setPen(QPen(c_arc1, 2.0 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        base_a = int(-self._phase * 0.8 * 16)
        for offset, span in ((0, 52), (120, 68), (240, 46)):
            p.drawArc(rect1, base_a + offset * 16, span * 16)

        arc_r2 = r * 0.85
        rect2 = QRectF(cx - arc_r2, cy - arc_r2, arc_r2 * 2, arc_r2 * 2)
        c_arc2 = QColor(c_secondary); c_arc2.setAlpha(110)
        p.setPen(QPen(c_arc2, 1.4 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        base_b = int(self._phase * 1.15 * 16)
        for offset, span in ((30, 80), (195, 95)):
            p.drawArc(rect2, base_b + offset * 16, span * 16)

        # 4) 72 根动态全息环形频谱柱（随 CPU/RAM/GPU 实时律动）
        spec_inner = r * 0.62
        energy = 0.25 + 0.75 * max(cpu, ram * 0.6, gpu_util) / 100.0
        bars = 60 if compact else 72
        for i in range(bars):
            ang = math.radians(i * (360.0 / bars) - 90.0)
            wave = (
                0.5
                + 0.32 * math.sin(self._phase * 0.12 + i * 0.42)
                + 0.18 * math.cos(self._phase * 0.08 - i * 0.75)
            )
            bar_len = (4.0 + 18.0 * energy * wave) * scale
            p1 = QPointF(cx + math.cos(ang) * spec_inner, cy + math.sin(ang) * spec_inner)
            p2 = QPointF(cx + math.cos(ang) * (spec_inner + bar_len), cy + math.sin(ang) * (spec_inner + bar_len))
            bc = QColor(c_accent if (i % 3 == 0) else c_primary)
            bc.setAlpha(int(110 + 115 * wave))
            p.setPen(QPen(bc, max(1.2, 2.0 * scale), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(p1, p2)

        # 5) 内存 & CPU 双半环精确进度轨道
        prog_r = r * 0.54
        prog_rect = QRectF(cx - prog_r, cy - prog_r, prog_r * 2, prog_r * 2)
        p.setPen(QPen(QColor(255, 255, 255, 20), 4.2 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(prog_rect, 0, 360 * 16)

        # 左侧半弧：CPU；右侧半弧：RAM
        cpu_col = c_danger if cpu >= 85 else (c_warn if cpu >= 65 else c_primary)
        p.setPen(QPen(cpu_col, 4.2 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(prog_rect, 95 * 16, int((min(100.0, cpu) / 100.0) * 165 * 16))

        ram_col = c_danger if ram >= 85 else (c_warn if ram >= 72 else c_accent)
        p.setPen(QPen(ram_col, 4.2 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(prog_rect, 85 * 16, int(-(min(100.0, ram) / 100.0) * 165 * 16))

        # 6) 核心中心深黑玻璃圆盘与高精度数字
        core_inner = r * 0.45
        core_glow = QRadialGradient(QPointF(cx, cy), core_inner)
        cg = QColor(c_primary); cg.setAlpha(28)
        core_glow.setColorAt(0.0, cg)
        core_glow.setColorAt(1.0, QColor(5, 9, 17, 235))
        p.setBrush(QBrush(core_glow))
        p.setPen(QPen(QColor(c_primary.red(), c_primary.green(), c_primary.blue(), 95), 1.1))
        p.drawEllipse(QPointF(cx, cy), core_inner, core_inner)

        if snap is None:
            p.setPen(c_muted)
            p.setFont(QFont("Microsoft YaHei UI", max(7, int(10 * scale))))
            p.drawText(QRectF(cx - core_inner, cy - 14, core_inner * 2, 28), Qt.AlignmentFlag.AlignCenter, "等待采样")
        else:
            p.setPen(c_text)
            p.setFont(QFont("Consolas", max(11, int(24 * scale)), QFont.Weight.Bold))
            p.drawText(QRectF(cx - core_inner, cy - 26 * scale, core_inner * 2, 32 * scale),
                       Qt.AlignmentFlag.AlignCenter, f"{int(round(cpu))}%")

            p.setPen(c_primary)
            p.setFont(QFont("Consolas", max(6, int(8.2 * scale)), QFont.Weight.Bold))
            p.drawText(QRectF(cx - core_inner, cy + 4 * scale, core_inner * 2, 16 * scale),
                       Qt.AlignmentFlag.AlignCenter, f"CPU  ·  RAM {int(round(ram))}%")

            if has_gpu and not compact:
                p.setPen(c_accent)
                p.setFont(QFont("Consolas", max(6, int(7.8 * scale))))
                p.drawText(QRectF(cx - core_inner, cy + 20 * scale, core_inner * 2, 16 * scale),
                           Qt.AlignmentFlag.AlignCenter, f"GPU {int(round(gpu_util))}% · {int(round(gpu_temp))}°C")

    def _draw_smooth_wave(self, p: QPainter, rect: QRectF, data: Deque[float], color: QColor, max_val: float = 100.0) -> None:
        vals = list(data)
        n = len(vals)
        if n < 2:
            return
        pts = [
            QPointF(
                rect.left() + (i / (n - 1)) * rect.width(),
                rect.bottom() - min(1.0, max(0.0, v / max(1.0, max_val))) * rect.height(),
            )
            for i, v in enumerate(vals)
        ]

        # 平滑三次贝塞尔曲线
        line = QPainterPath()
        line.moveTo(pts[0])
        for i in range(1, n):
            mid = QPointF((pts[i - 1].x() + pts[i].x()) / 2.0, (pts[i - 1].y() + pts[i].y()) / 2.0)
            line.quadTo(pts[i - 1], mid)
        line.lineTo(pts[-1])

        fill = QPainterPath(line)
        fill.lineTo(rect.right(), rect.bottom())
        fill.lineTo(rect.left(), rect.bottom())
        fill.closeSubpath()

        grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
        c1 = QColor(color); c1.setAlpha(58)
        c2 = QColor(color); c2.setAlpha(0)
        grad.setColorAt(0.0, c1)
        grad.setColorAt(1.0, c2)
        p.setBrush(grad)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(fill)

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPath(line)

        # 末端发光点
        p.setBrush(QBrush(QColor("#F8FAFC")))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(pts[-1], 2.4, 2.4)

    def _draw_telemetry_wing(
        self, p: QPainter, area: QRectF, scale: float, compact: bool,
        c_panel: QColor, c_primary: QColor, c_secondary: QColor, c_accent: QColor, c_warn: QColor,
        c_text: QColor, c_muted: QColor,
    ) -> None:
        snap = self._snapshot
        gap = 12.0 * scale
        card_h = (area.height() - gap * 2) / 3.0

        gpu_avail = bool(self._gpu_info.get("available", False))
        gpu_name = str(self._gpu_info.get("name", "独立显卡"))
        if len(gpu_name) > 22:
            gpu_name = gpu_name.replace("NVIDIA GeForce ", "")
        gpu_util = float(self._gpu_info.get("gpu_util", 0.0) or 0.0)
        gpu_mem_used = float(self._gpu_info.get("mem_used_mb", 0.0) or 0.0) / 1024.0
        gpu_mem_tot = float(self._gpu_info.get("mem_total_mb", 0.0) or 0.0) / 1024.0
        gpu_temp = float(self._gpu_info.get("temp_c", 0.0) or 0.0)

        cards = [
            (
                "CPU 核心负载",
                f"{getattr(snap, 'cpu_pct', 0.0):.1f}%" if snap else "--",
                f"{snap.process_count} 进程 · 负载波形" if snap else "等待采样",
                self._cpu_hist,
                c_primary,
            ),
            (
                "物理内存占用",
                f"{getattr(snap, 'mem_pct', 0.0):.1f}%" if snap else "--",
                f"{snap.mem_used_gb:.1f} / {snap.mem_total_gb:.0f} GB" if snap else "等待采样",
                self._ram_hist,
                c_accent,
            ),
            (
                f"独显 · {gpu_name}" if gpu_avail else "独立显卡遥测",
                f"{gpu_util:.0f}%" if gpu_avail else "--",
                f"显存 {gpu_mem_used:.1f}/{gpu_mem_tot:.0f}G · {gpu_temp:.0f}°C" if gpu_avail else "等待显卡数据",
                self._gpu_hist,
                c_secondary,
            ),
        ]

        for idx, (title, val, sub, hist, col) in enumerate(cards):
            rect = QRectF(area.left(), area.top() + idx * (card_h + gap), area.width(), card_h)
            _draw_hud_panel(p, rect, c_panel, col, cut=10.0 * scale)

            pad = 12.0 * scale
            p.setPen(c_muted)
            p.setFont(QFont("Microsoft YaHei UI", max(6, int(8.8 * scale)), QFont.Weight.DemiBold))
            p.drawText(QRectF(rect.left() + pad, rect.top() + 7 * scale, rect.width() - pad * 2, 18 * scale),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)

            p.setPen(c_text)
            p.setFont(QFont("Consolas", max(8, int(13.0 * scale)), QFont.Weight.Bold))
            p.drawText(QRectF(rect.left() + pad, rect.top() + 5 * scale, rect.width() - pad * 2, 22 * scale),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, val)

            p.setPen(col)
            p.setFont(QFont("Consolas", max(6, int(7.8 * scale))))
            p.drawText(QRectF(rect.left() + pad, rect.top() + 24 * scale, rect.width() - pad * 2, 15 * scale),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, sub)

            wave_rect = QRectF(
                rect.left() + pad,
                rect.top() + 44 * scale,
                rect.width() - pad * 2,
                max(18.0, rect.height() - 54 * scale),
            )
            self._draw_smooth_wave(p, wave_rect, hist, col, 100.0)

    def _draw_process_satellites(
        self, p: QPainter, area: QRectF, core_cx: float, core_cy: float, core_r: float,
        scale: float, compact: bool,
        c_panel: QColor, c_primary: QColor, c_secondary: QColor, c_accent: QColor, c_warn: QColor,
        c_text: QColor, c_muted: QColor,
    ) -> None:
        _draw_hud_panel(p, area, c_panel, c_primary, cut=12.0 * scale)
        pad = 13.0 * scale

        gpu_proc_names = {str(n).lower() for n in (self._gpu_info.get("process_names") or [])}

        # 每 8 秒自动轮换下一页应用
        page_size = 5 if compact else 7
        total = len(self._groups)
        pages = max(1, (total + page_size - 1) // page_size)
        cur_page = int((time.monotonic() - self._rotation_start) / 8.0) % pages
        visible = self._groups[cur_page * page_size : (cur_page + 1) * page_size]

        p.setPen(c_primary)
        p.setFont(QFont("Microsoft YaHei UI", max(7, int(9.5 * scale)), QFont.Weight.Bold))
        p.drawText(
            QRectF(area.left() + pad, area.top() + 8 * scale, area.width() - pad * 2, 20 * scale),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"后台软件实时星轨  ({cur_page + 1}/{pages})",
        )

        if not visible:
            p.setPen(c_muted)
            p.setFont(QFont("Microsoft YaHei UI", max(7, int(9.0 * scale))))
            p.drawText(area, Qt.AlignmentFlag.AlignCenter, "正在采集活跃软件...")
            return

        list_top = area.top() + 34 * scale
        row_h = (area.bottom() - list_top - 10 * scale) / max(len(visible), 1)
        max_mem = max((g.total_mem_mb for g in visible), default=500.0)

        for i, g in enumerate(visible):
            ry = list_top + i * row_h
            row_rect = QRectF(area.left() + pad, ry + 2 * scale, area.width() - pad * 2, row_h - 6 * scale)

            is_gpu = (f"{g.key}.exe".lower() in gpu_proc_names) or (g.key.lower() in gpu_proc_names)
            dot_col = c_secondary if is_gpu else (c_warn if g.total_mem_mb >= 800 else c_accent)

            # 细弱连接线（首个/GPU 节点高亮呼应）
            if not compact and i < 4:
                tether = QColor(dot_col); tether.setAlpha(45)
                p.setPen(QPen(tether, 1.0, Qt.PenStyle.DashLine))
                anchor_y = row_rect.center().y()
                p.drawLine(QPointF(core_cx + core_r * 1.04, core_cy + (anchor_y - core_cy) * 0.45),
                           QPointF(area.left(), anchor_y))

            # 状态发光圆点
            p.setBrush(QBrush(dot_col))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(row_rect.left() + 5 * scale, row_rect.top() + 11 * scale), 3.2 * scale, 3.2 * scale)

            # 软件名 + GPU 徽标
            title = g.label
            if len(title) > 16:
                title = title[:15] + "…"
            if is_gpu:
                title += "  [GPU]"

            p.setPen(c_text)
            p.setFont(QFont("Microsoft YaHei UI", max(7, int(9.2 * scale)), QFont.Weight.DemiBold))
            p.drawText(QRectF(row_rect.left() + 14 * scale, row_rect.top(), row_rect.width() * 0.68, 20 * scale),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)

            # 内存占用右对齐
            mem_str = f"{g.total_mem_mb / 1024:.1f} GB" if g.total_mem_mb >= 1024 else f"{g.total_mem_mb:.0f} MB"
            p.setPen(dot_col)
            p.setFont(QFont("Consolas", max(7, int(9.0 * scale)), QFont.Weight.Bold))
            p.drawText(QRectF(row_rect.left(), row_rect.top(), row_rect.width(), 20 * scale),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, mem_str)

            # 活动描述
            act = getattr(g, "activity_tag", "") or "后台运行中"
            if len(act) > 22:
                act = act[:21] + "…"
            p.setPen(c_muted)
            p.setFont(QFont("Microsoft YaHei UI", max(6, int(8.0 * scale))))
            p.drawText(QRectF(row_rect.left() + 14 * scale, row_rect.top() + 19 * scale, row_rect.width() - 14 * scale, 16 * scale),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, act)

            # 底部极细比例条
            bar_y = row_rect.bottom() - 3 * scale
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(255, 255, 255, 16)))
            p.drawRoundedRect(QRectF(row_rect.left() + 14 * scale, bar_y, row_rect.width() - 14 * scale, 2.6 * scale), 1.3, 1.3)
            ratio = min(1.0, g.total_mem_mb / max(200.0, max_mem))
            p.setBrush(QBrush(dot_col))
            p.drawRoundedRect(QRectF(row_rect.left() + 14 * scale, bar_y, (row_rect.width() - 14 * scale) * ratio, 2.6 * scale), 1.3, 1.3)

    def _draw_bottom_dock(
        self, p: QPainter, rect: QRectF, scale: float, compact: bool,
        c_panel: QColor, c_primary: QColor, c_secondary: QColor, c_accent: QColor,
        c_text: QColor, c_muted: QColor,
    ) -> None:
        _draw_hud_panel(p, rect, c_panel, c_secondary, cut=9.0 * scale)
        pad = 14.0 * scale
        snap = self._snapshot

        disk_str = ""
        if snap and snap.disks:
            disk_str = "   ·   ".join(f"{d.device} {d.percent:.0f}% (余{d.free_gb:.0f}G)" for d in snap.disks[:3])

        p.setPen(c_secondary)
        p.setFont(QFont("Consolas", max(6, int(8.6 * scale)), QFont.Weight.Bold))
        p.drawText(
            QRectF(rect.left() + pad, rect.top() + 5 * scale, rect.width() - pad * 2, 18 * scale),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"TELEMETRY FEED   {('·   ' + disk_str) if (disk_str and not compact) else ''}",
        )

        logs = list(self._bridge_logs)[:2]
        line_h = max(13.0, (rect.height() - 26 * scale) / max(len(logs), 1))
        p.setFont(QFont("Microsoft YaHei UI", max(6, int(8.6 * scale))))
        for i, line in enumerate(logs):
            p.setPen(c_text if i == 0 else c_muted)
            p.drawText(
                QRectF(rect.left() + pad, rect.top() + 24 * scale + i * line_h, rect.width() - pad * 2, line_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                line,
            )


class FullscreenPreviewWindow(QWidget):
    """独立全屏动态星舰锁屏屏保窗口（按 ESC 或双击即可退出）。"""

    closed_signal = Signal()

    def __init__(self, theme_key: str, layout_mode: str, fps: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("星舰动态锁屏 · 全屏屏保（按 ESC 退出）")
        self.canvas = StarshipTelemetryCanvas(preview_mode=True, parent=self)
        self.canvas.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.canvas.set_pause_when_occluded(False)
        self.canvas.set_theme(theme_key)
        self.canvas.set_layout_mode(layout_mode)
        self.canvas.set_fps(fps)
        self.canvas.push_log("星舰动态锁屏已启动 · 按 ESC 或双击画面退出")

    def resizeEvent(self, event) -> None:
        self.canvas.setGeometry(self.rect())
        super().resizeEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()

    def mouseDoubleClickEvent(self, event) -> None:
        self.close()

    def closeEvent(self, event) -> None:
        self.canvas.stop_timers()
        self.closed_signal.emit()
        super().closeEvent(event)


def render_lockscreen_wallpaper_png(
    theme_key: str,
    layout_mode: str,
    snap: Optional[SystemSnapshot] = None,
    groups: Optional[List[AppGroup]] = None,
    gpu_info: Optional[Dict[str, object]] = None,
    intercept_count: int = 0,
    game_mode: bool = False,
    out_path: Optional[Path] = None,
) -> Tuple[bool, str]:
    """按主显示器原生分辨率离屏渲染高清星舰锁屏壁纸 PNG，渲染完成后立刻释放画布。"""
    screen = QApplication.primaryScreen()
    if screen is not None:
        geo = screen.geometry()
        dpr = screen.devicePixelRatio() or 1.0
        width = max(1280, min(3840, int(round(geo.width() * dpr))))
        height = max(720, min(2160, int(round(geo.height() * dpr))))
    else:
        width, height = 1920, 1080

    save_dir = Path(os.environ.get("LOCALAPPDATA", ".")) / "LiteGuard" / "lockscreen"
    save_dir.mkdir(parents=True, exist_ok=True)
    target = out_path or (save_dir / f"liteguard_lockscreen_{theme_key}_{int(time.time())}.png")

    canvas = StarshipTelemetryCanvas(preview_mode=True)
    try:
        canvas.stop_timers()
        canvas.set_theme(theme_key)
        canvas.set_layout_mode(layout_mode)
        canvas.update_telemetry(snap, groups, intercept_count, game_mode)
        if gpu_info:
            canvas.update_gpu_telemetry(gpu_info)
        canvas.resize(width, height)
        pm = canvas.grab()
        if pm.isNull() or not pm.save(str(target), "PNG"):
            return False, "生成高清星舰锁屏壁纸图片失败。"
        # 清理超过 5 张的历史临时锁屏图，避免占空间
        old_files = sorted(save_dir.glob("liteguard_lockscreen_*.png"), key=lambda f: f.stat().st_mtime, reverse=True)
        for old in old_files[5:]:
            try:
                old.unlink(missing_ok=True)
            except OSError:
                pass
        return True, str(target)
    except Exception as exc:
        return False, f"渲染锁屏壁纸异常：{exc}"
    finally:
        canvas.stop_timers()
        canvas.deleteLater()


def apply_windows_lockscreen_image(image_path: str) -> Tuple[bool, str]:
    """调用 Windows 原生 WinRT LockScreen.SetImageFileAsync 将图片设为系统锁屏壁纸（Win+L 即刻可见）。"""
    p = Path(image_path).resolve()
    if not p.exists() or not p.is_file():
        return False, f"找不到锁屏壁纸文件：{image_path}"

    safe_path = str(p).replace("'", "''")
    ps_script = f"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}})[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
}})[0]
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.System.UserProfile.LockScreen,Windows.System.UserProfile,ContentType=WindowsRuntime] | Out-Null
$fileOp = [Windows.Storage.StorageFile]::GetFileFromPathAsync('{safe_path}')
$fileTask = $asTaskGeneric.MakeGenericMethod([Windows.Storage.StorageFile]).Invoke($null, @($fileOp))
$fileTask.Wait()
$storageFile = $fileTask.Result
$setOp = [Windows.System.UserProfile.LockScreen]::SetImageFileAsync($storageFile)
$setTask = $asTaskAction.Invoke($null, @($setOp))
$setTask.Wait()
Write-Output 'LOCKSCREEN_APPLIED_OK'
"""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            timeout=20.0,
            creationflags=creationflags,
        )
        out = res.stdout.decode("utf-8", errors="ignore").strip()
        err = res.stderr.decode("utf-8", errors="ignore").strip()
        if res.returncode == 0 and "LOCKSCREEN_APPLIED_OK" in out:
            return True, f"已设为 Windows 系统锁屏壁纸！按 Win + L 锁屏即可查看效果。\n图片已保存至：{p}"
        detail = err or out or f"退出码 {res.returncode}"
        return False, f"调用 Windows 锁屏接口未成功（可能是系统组策略锁定了锁屏背景）：{detail[:180]}\n高清图片已生成至：{p}，可在系统「设置 → 个性化 → 锁屏界面」手动选用。"
    except subprocess.TimeoutExpired:
        return False, f"设置系统锁屏壁纸超时。高清图片已保存至：{p}。"
    except Exception as exc:
        return False, f"设置系统锁屏壁纸失败：{exc}\n高清图片已保存至：{p}。"


def open_windows_lockscreen_settings() -> Tuple[bool, str]:
    """打开 Windows 原生锁屏个性化设置页面。"""
    try:
        os.startfile("ms-settings:lockscreen")
        return True, "已请求打开 Windows 锁屏界面设置。"
    except Exception as exc:
        return False, f"打开系统锁屏设置失败：{exc}"


class LockscreenOverlayHost:
    """管理全屏动态星舰锁屏屏保生命周期（纯按需触发，退出即释放）。"""

    def __init__(self) -> None:
        self.window: Optional[FullscreenPreviewWindow] = None
        self.attached: bool = False

    def start(self, theme_key: str, layout_mode: str, fps: int, pause_fullscreen: bool = True) -> Tuple[bool, str]:
        _ = pause_fullscreen
        if self.attached and self.window is not None and self.window.isVisible():
            self.update_settings(theme_key, layout_mode, fps, pause_fullscreen)
            return True, "星舰动态锁屏已在运行中"
        win = FullscreenPreviewWindow(theme_key, layout_mode, fps)
        win.closed_signal.connect(self._on_closed)
        self.window = win
        self.attached = True
        win.showFullScreen()
        return True, "已启动全屏星舰动态锁屏，按 ESC 或双击屏幕即可退出。"

    def _on_closed(self) -> None:
        self.attached = False
        self.window = None

    def update_settings(self, theme_key: str, layout_mode: str, fps: int, pause_fullscreen: bool = True) -> None:
        _ = pause_fullscreen
        if self.window is not None:
            self.window.canvas.set_theme(theme_key)
            self.window.canvas.set_layout_mode(layout_mode)
            self.window.canvas.set_fps(fps)

    def update_gpu_telemetry(self, gpu_info: Dict[str, object]) -> None:
        if self.attached and self.window is not None:
            self.window.canvas.update_gpu_telemetry(gpu_info)

    def update_telemetry(
        self,
        snap: Optional[SystemSnapshot],
        groups: Optional[List[AppGroup]],
        intercept_count: int = 0,
        game_mode: bool = False,
        new_logs: Optional[List[str]] = None,
    ) -> None:
        if self.attached and self.window is not None:
            self.window.canvas.update_telemetry(snap, groups, intercept_count, game_mode, new_logs)

    def push_log(self, msg: str) -> None:
        if self.attached and self.window is not None:
            self.window.canvas.push_log(msg)

    def stop(self) -> None:
        win = self.window
        self.window = None
        self.attached = False
        if win is not None:
            try:
                win.close()
            except Exception:
                pass


# 兼容旧名称引用
DesktopWallpaperHost = LockscreenOverlayHost
