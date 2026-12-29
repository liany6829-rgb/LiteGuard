"""轻盾管家 Eclipse 动态星球与应用卫星核心组件"""
from dataclasses import dataclass
import math
import random
from typing import List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from ui.eclipse_tokens import (
    FRAME_MS_LOW_POWER,
    FRAME_MS_NORMAL,
    GAME_ACCENT,
    GAME_GLOW,
    GAME_SECONDARY,
    METRIC_PALETTES,
    SPACE_BG_DEEP,
    SPACE_BG_GAME,
    SPACE_BG_MID,
    THEME_TRANSITION_STEP,
    VALUE_SMOOTHING,
    lerp,
    lerp_color,
)


@dataclass
class SatelliteApp:
    key: str
    label: str
    value_text: str
    sub_text: str
    weight: float = 0.0  # 0..1 相对占比
    available: bool = True


class EclipsePlanetWidget(QWidget):
    """深空星舰控制台核心：动态 3D 粒子星球、遮挡轨道、四个可交互应用卫星。"""

    app_hovered = Signal(str)  # key or ""
    app_clicked = Signal(str)  # key

    # 四个稳定象限槽位（角度与半径倍率，避免卫星乱跑或互相重叠）
    _SAT_SLOTS: List[Tuple[float, float, float]] = [
        (-146.0, 1.56, 0.0),   # 左上
        (-34.0, 1.56, 1.5),    # 右上
        (148.0, 1.58, 3.1),    # 左下
        (32.0, 1.58, 4.6),     # 右下
    ]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(340, 280)

        # 状态数据
        self._metric_key = "cpu"
        self._target_value: Optional[float] = 0.0
        self._display_value: float = 0.0
        self._value_available: bool = True
        self._center_subtitle: str = "等待采样..."
        self._replay_badge: str = ""  # 非空时显示“回看 HH:MM:SS”
        self._empty_sat_text: str = "暂无数据"
        self._satellites: List[SatelliteApp] = []

        # 主题与游戏模式平滑过渡
        self._game_mode = False
        self._game_blend = 0.0
        self._color_primary = QColor(METRIC_PALETTES["cpu"].primary)
        self._color_secondary = QColor(METRIC_PALETTES["cpu"].secondary)
        self._color_glow = QColor(METRIC_PALETTES["cpu"].glow)

        # 交互状态（视差 + 悬停联动）
        self._mouse_norm = QPointF(0.0, 0.0)
        self._parallax = QPointF(0.0, 0.0)
        self._hovered_key: str = ""
        self._external_hover_key: str = ""
        self._sat_rects: List[Tuple[str, QRectF, QPointF]] = []

        # 动效状态
        self._phase = 0.0
        self._paused = False
        self._low_power = False
        self._rendering_active = True

        # 预生成 3D 球面经纬粒子点（固定集合，避免每帧分配）
        self._sphere_points: List[Tuple[float, float, float]] = []
        for lat_i in range(-4, 5):
            lat = lat_i * (math.pi / 10.5)
            r_ring = math.cos(lat)
            y = math.sin(lat)
            n_lon = max(6, int(round(20 * r_ring)))
            for lon_i in range(n_lon):
                lon = (2.0 * math.pi * lon_i) / n_lon
                self._sphere_points.append((r_ring * math.cos(lon), y, r_ring * math.sin(lon)))

        # 预生成星点（远/中/近三层）
        rng = random.Random(20260928)
        self._stars: List[Tuple[float, float, float, float, int]] = []
        for _ in range(95):
            depth = rng.choice([0, 0, 1, 1, 2])
            self._stars.append(
                (
                    rng.random(),
                    rng.random(),
                    0.7 + depth * 0.55 + rng.random() * 0.4,
                    0.22 + depth * 0.22 + rng.random() * 0.25,
                    depth,
                )
            )

        # 轨道定义：(倾角 deg, 椭圆长轴倍率, 椭圆短轴倍率, 角速度, 初始相位, 光点数)
        self._orbits = [
            (-22.0, 1.32, 0.42, 0.55, 0.3, 2),
            (18.0, 1.48, 0.34, -0.38, 2.1, 2),
            (-5.0, 1.18, 0.25, 0.72, 4.2, 1),
        ]

        # 静态层缓存（星云 + 星点 + 静态刻度）
        self._bg_cache: Optional[QPixmap] = None
        self._bg_cache_key: Tuple[int, int, str, int, bool] = (0, 0, "", -1, False)
        self._ticks_cache: Optional[QPixmap] = None
        self._ticks_cache_key: Tuple[int, str, int] = (0, "", -1)

        self._anim_timer = QTimer(self)
        self._anim_timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._anim_timer.timeout.connect(self._on_tick)
        self._sync_timer()

    # ---------------- 外部状态接口 ---------------- #

    def set_metric(self, metric_key: str) -> None:
        if metric_key not in METRIC_PALETTES:
            return
        self._metric_key = metric_key
        self._bg_cache = None
        self.update()

    def set_game_mode(self, active: bool) -> None:
        self._game_mode = bool(active)
        if not self._anim_timer.isActive():
            self._game_blend = 1.0 if self._game_mode else 0.0
            self._sync_colors(instant=True)
            self._bg_cache = None
            self.update()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self._sync_timer()
        self.update()

    def set_low_power(self, low_power: bool) -> None:
        self._low_power = bool(low_power)
        self._bg_cache = None
        self._sync_timer()
        self.update()

    def set_active_rendering(self, active: bool) -> None:
        self._rendering_active = bool(active)
        self._sync_timer()

    def set_external_hover(self, app_key: str) -> None:
        key = app_key or ""
        if key != self._external_hover_key:
            self._external_hover_key = key
            self.update()

    def update_data(
        self,
        metric_key: str,
        value: Optional[float],
        subtitle: str,
        satellites: List[SatelliteApp],
        replay_badge: str = "",
        empty_sat_text: str = "暂无数据",
    ) -> None:
        if metric_key in METRIC_PALETTES and metric_key != self._metric_key:
            self._metric_key = metric_key
            self._bg_cache = None
        self._value_available = value is not None
        self._target_value = None if value is None else max(0.0, min(100.0, float(value)))
        if self._paused and self._target_value is not None:
            self._display_value = self._target_value
        self._center_subtitle = subtitle or ""
        self._replay_badge = replay_badge or ""
        self._empty_sat_text = empty_sat_text or "暂无数据"
        self._satellites = list(satellites[:4])
        self.update()

    def is_animating(self) -> bool:
        return self._anim_timer.isActive()

    # ---------------- 定时器与节流 ---------------- #

    def _sync_timer(self) -> None:
        should_run = self._rendering_active and (not self._paused) and self.isVisible()
        if should_run:
            interval = FRAME_MS_LOW_POWER if self._low_power else FRAME_MS_NORMAL
            if self._anim_timer.interval() != interval:
                self._anim_timer.setInterval(interval)
            if not self._anim_timer.isActive():
                self._anim_timer.start()
        else:
            if self._anim_timer.isActive():
                self._anim_timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_timer()

    def _target_colors(self) -> Tuple[QColor, QColor, QColor]:
        pal = METRIC_PALETTES.get(self._metric_key, METRIC_PALETTES["cpu"])
        p_col = lerp_color(QColor(pal.primary), GAME_ACCENT, self._game_blend)
        s_col = lerp_color(QColor(pal.secondary), GAME_SECONDARY, self._game_blend)
        g_col = lerp_color(QColor(pal.glow), GAME_GLOW, self._game_blend)
        return p_col, s_col, g_col

    def _sync_colors(self, instant: bool = False) -> None:
        tp, ts, tg = self._target_colors()
        step = 1.0 if instant else 0.14
        self._color_primary = lerp_color(self._color_primary, tp, step)
        self._color_secondary = lerp_color(self._color_secondary, ts, step)
        self._color_glow = lerp_color(self._color_glow, tg, step)

    def _on_tick(self) -> None:
        # 1) 游戏模式色彩平滑过渡
        target_g = 1.0 if self._game_mode else 0.0
        if abs(self._game_blend - target_g) > 0.005:
            if self._game_blend < target_g:
                self._game_blend = min(target_g, self._game_blend + THEME_TRANSITION_STEP)
            else:
                self._game_blend = max(target_g, self._game_blend - THEME_TRANSITION_STEP)

        self._sync_colors(instant=False)

        # 2) 数值平滑阻尼（避免数字与光环跳动）
        if self._target_value is not None:
            diff = self._target_value - self._display_value
            if abs(diff) < 0.08:
                self._display_value = self._target_value
            else:
                self._display_value += diff * VALUE_SMOOTHING

        # 3) 鼠标视差阻尼
        self._parallax = QPointF(
            lerp(self._parallax.x(), self._mouse_norm.x(), 0.12),
            lerp(self._parallax.y(), self._mouse_norm.y(), 0.12),
        )

        # 4) 负载驱动角速度：低负载安静、高负载与游戏模式加速
        load_norm = (self._display_value / 100.0) if self._value_available else 0.12
        speed_mul = (0.35 + 1.15 * load_norm) * (1.0 + 0.85 * self._game_blend)
        dt = (FRAME_MS_LOW_POWER if self._low_power else FRAME_MS_NORMAL) / 1000.0
        self._phase = (self._phase + dt * speed_mul) % (math.pi * 200.0)
        self.update()

    # ---------------- 缓存静态层（星云、背景、刻度） ---------------- #

    def _ensure_bg_cache(self) -> QPixmap:
        w = max(1, self.width())
        h = max(1, self.height())
        blend_bucket = int(round(self._game_blend * 10))
        key = (w, h, self._metric_key, blend_bucket, self._low_power)
        if self._bg_cache is not None and self._bg_cache_key == key:
            return self._bg_cache

        pm = QPixmap(w, h)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 深蓝黑底色（游戏模式微暖暗红）
        bg_base = lerp_color(SPACE_BG_DEEP, SPACE_BG_GAME, self._game_blend * 0.72)
        bg_mid = lerp_color(SPACE_BG_MID, QColor("#1A0D0A"), self._game_blend * 0.65)
        grad = QLinearGradient(0, 0, w, h)
        grad.setColorAt(0.0, bg_base)
        grad.setColorAt(0.55, bg_mid)
        grad.setColorAt(1.0, bg_base)
        p.setBrush(QBrush(grad))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(0, 0, w, h), 14, 14)

        tp, ts, tg = self._target_colors()

        # 低亮度星云（柔和环境光）
        neb1 = QRadialGradient(w * 0.48, h * 0.50, max(w, h) * 0.46)
        c1 = QColor(tg)
        c1.setAlpha(46 if not self._low_power else 32)
        c2 = QColor(ts)
        c2.setAlpha(16)
        neb1.setColorAt(0.0, c1)
        neb1.setColorAt(0.5, c2)
        neb1.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setBrush(QBrush(neb1))
        p.drawRect(0, 0, w, h)

        if not self._low_power:
            neb2 = QRadialGradient(w * 0.22, h * 0.24, max(w, h) * 0.34)
            n2c = QColor(tp)
            n2c.setAlpha(20)
            neb2.setColorAt(0.0, n2c)
            neb2.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(QBrush(neb2))
            p.drawRect(0, 0, w, h)

            neb3 = QRadialGradient(w * 0.80, h * 0.76, max(w, h) * 0.32)
            n3c = QColor("#6366F1") if self._game_blend < 0.5 else QColor("#EF4444")
            n3c.setAlpha(18)
            neb3.setColorAt(0.0, n3c)
            neb3.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(QBrush(neb3))
            p.drawRect(0, 0, w, h)

        # 远近不同的静态星点
        star_limit = 45 if self._low_power else len(self._stars)
        for sx, sy, sr, sa, depth in self._stars[:star_limit]:
            sc = QColor(226, 236, 255, int(sa * 175))
            if depth == 2:
                sc = lerp_color(sc, tp, 0.28)
            p.setBrush(QBrush(sc))
            p.drawEllipse(QPointF(sx * w, sy * h), sr * 0.8, sr * 0.8)

        # 极细外框线（去厚重边框）
        border_c = QColor(tp)
        border_c.setAlpha(38)
        p.setPen(QPen(border_c, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 14, 14)

        p.end()
        self._bg_cache = pm
        self._bg_cache_key = key
        return pm

    def _ensure_ticks_cache(self, radius: int) -> QPixmap:
        blend_bucket = int(round(self._game_blend * 10))
        key = (radius, self._metric_key, blend_bucket)
        if self._ticks_cache is not None and self._ticks_cache_key == key:
            return self._ticks_cache

        size = int(radius * 2.55)
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = cy = size / 2.0
        tp, _, _ = self._target_colors()

        # 细密外圈刻度（72 刻度，每 6 个加长）
        r_in = radius * 1.04
        for i in range(72):
            ang = math.radians(i * 5.0 - 90.0)
            is_major = (i % 6 == 0)
            r_out = radius * (1.11 if is_major else 1.075)
            c = QColor(tp if is_major else QColor("#94A3B8"))
            c.setAlpha(115 if is_major else 48)
            p.setPen(QPen(c, 1.2 if is_major else 0.8))
            p.drawLine(
                QPointF(cx + math.cos(ang) * r_in, cy + math.sin(ang) * r_in),
                QPointF(cx + math.cos(ang) * r_out, cy + math.sin(ang) * r_out),
            )

        # 细微虚线外仪轨
        ring_c = QColor(tp)
        ring_c.setAlpha(36)
        pen = QPen(ring_c, 0.9, Qt.PenStyle.DashLine)
        pen.setDashPattern([3, 6])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), radius * 1.17, radius * 1.17)

        p.end()
        self._ticks_cache = pm
        self._ticks_cache_key = key
        return pm

    # ---------------- 主绘制 ---------------- #

    def paintEvent(self, event) -> None:
        w, h = self.width(), self.height()
        if w < 10 or h < 10:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 1) 缓存深空星云与星点背景
        p.drawPixmap(0, 0, self._ensure_bg_cache())

        cx = w * 0.5 + self._parallax.x() * 6.0
        cy = h * 0.52 + self._parallax.y() * 4.5
        radius = max(58.0, min(w * 0.215, h * 0.295))
        load_norm = (self._display_value / 100.0) if self._value_available else 0.1

        # 2) 背面轨道与背面尾迹光点（z < 0，被星球遮挡）
        self._draw_orbits(p, cx, cy, radius, front=False)

        # 3) 缓存静态细密刻度盘
        ticks_pm = self._ensure_ticks_cache(int(radius))
        p.drawPixmap(int(cx - ticks_pm.width() / 2.0), int(cy - ticks_pm.height() / 2.0), ticks_pm)

        # 4) 球体本体（暗面立体渐层 + 柔和外光晕）
        halo = QRadialGradient(cx, cy, radius * 1.38)
        hc = QColor(self._color_glow)
        hc.setAlpha(int(48 + 56 * load_norm))
        halo.setColorAt(0.55, hc)
        halo.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setBrush(QBrush(halo))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), radius * 1.38, radius * 1.38)

        sphere_grad = QRadialGradient(cx - radius * 0.28, cy - radius * 0.30, radius * 1.25)
        c_hi = lerp_color(QColor("#14223B"), self._color_primary, 0.22 + 0.14 * load_norm)
        c_mid = lerp_color(QColor("#0A1224"), QColor("#1D0D0B"), self._game_blend * 0.65)
        c_edge = QColor("#04070F")
        sphere_grad.setColorAt(0.0, c_hi)
        sphere_grad.setColorAt(0.62, c_mid)
        sphere_grad.setColorAt(1.0, c_edge)
        p.setBrush(QBrush(sphere_grad))
        rim_c = QColor(self._color_primary)
        rim_c.setAlpha(int(85 + 65 * load_norm))
        p.setPen(QPen(rim_c, 1.15))
        p.drawEllipse(QPointF(cx, cy), radius, radius)

        # 5) 球面粒子网格与经纬弧线（裁剪在球内）
        p.save()
        clip = QPainterPath()
        clip.addEllipse(QPointF(cx, cy), radius - 1.0, radius - 1.0)
        p.setClipPath(clip)
        self._draw_sphere_grid(p, cx, cy, radius, load_norm)
        p.restore()

        # 6) 发光进度弧环（随指标百分比平滑过渡）
        self._draw_progress_arc(p, cx, cy, radius, load_norm)

        # 7) 前景轨道与前景尾迹光点（z >= 0，凌越星球前方）
        self._draw_orbits(p, cx, cy, radius, front=True)

        # 8) 四个应用卫星 + 细光线 + 流动微光粒子
        self._draw_satellites(p, cx, cy, radius, w, h)

        # 9) 星球中央核心数值与状态读数
        self._draw_center_readout(p, cx, cy, radius)

        # 10) 左上角极简回放/模式角标
        self._draw_corner_status(p, w)

        p.end()

    def _draw_sphere_grid(self, p: QPainter, cx: float, cy: float, radius: float, load_norm: float) -> None:
        rot_y = self._phase * 0.42
        tilt_x = 0.28 + self._parallax.y() * 0.12
        cos_y, sin_y = math.cos(rot_y), math.sin(rot_y)
        cos_x, sin_x = math.cos(tilt_x), math.sin(tilt_x)

        # 球面细微经纬弧线
        arc_c = QColor(self._color_primary)
        arc_c.setAlpha(34)
        p.setPen(QPen(arc_c, 0.85))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for ratio in (0.36, 0.68):
            p.drawEllipse(QPointF(cx, cy), radius * ratio, radius * 0.96)
            p.drawEllipse(QPointF(cx, cy), radius * 0.96, radius * ratio * 0.55)

        # 粒子网格点（低功耗减半）
        step = 2 if self._low_power else 1
        p.setPen(Qt.PenStyle.NoPen)
        for idx in range(0, len(self._sphere_points), step):
            x0, y0, z0 = self._sphere_points[idx]
            # 绕 Y 轴自转
            x1 = x0 * cos_y + z0 * sin_y
            z1 = -x0 * sin_y + z0 * cos_y
            # 绕 X 轴倾角
            y2 = y0 * cos_x - z1 * sin_x
            z2 = y0 * sin_x + z1 * cos_x
            if z2 < -0.15:
                continue
            alpha = int((0.18 + 0.72 * max(0.0, z2)) * (135 + 80 * load_norm))
            pt_c = QColor(self._color_primary)
            pt_c.setAlpha(min(235, alpha))
            p.setBrush(QBrush(pt_c))
            r_dot = 1.05 + 0.85 * max(0.0, z2)
            p.drawEllipse(QPointF(cx + x1 * radius * 0.93, cy + y2 * radius * 0.93), r_dot, r_dot)

    def _draw_progress_arc(self, p: QPainter, cx: float, cy: float, radius: float, load_norm: float) -> None:
        arc_r = radius * 1.035
        rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2.0, arc_r * 2.0)

        # 底轨
        track_c = QColor("#1E293B")
        track_c.setAlpha(155)
        p.setPen(QPen(track_c, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(rect, 0, 360 * 16)

        if not self._value_available:
            return

        span_deg = max(4.0, (self._display_value / 100.0) * 360.0)
        start_angle = 90 * 16
        span_angle = -int(span_deg * 16)

        # 外层柔和光晕弧
        glow_c = QColor(self._color_primary)
        glow_c.setAlpha(int(50 + 55 * load_norm))
        p.setPen(QPen(glow_c, 7.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(rect, start_angle, span_angle)

        # 主发光进度弧
        p.setPen(QPen(self._color_primary, 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(rect, start_angle, span_angle)

        # 进度端头高亮点
        end_rad = math.radians(90.0 - span_deg)
        ex = cx + math.cos(end_rad) * arc_r
        ey = cy - math.sin(end_rad) * arc_r
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor("#FFFFFF")))
        p.drawEllipse(QPointF(ex, ey), 2.8, 2.8)

    def _draw_orbits(self, p: QPainter, cx: float, cy: float, radius: float, front: bool) -> None:
        ox_shift = self._parallax.x() * (9.0 if front else -5.0)
        oy_shift = self._parallax.y() * (6.0 if front else -3.5)

        for idx, (tilt_deg, rx_m, ry_m, speed, init_p, dot_count) in enumerate(self._orbits):
            if self._low_power and idx == 2:
                continue
            tilt = math.radians(tilt_deg)
            cos_t, sin_t = math.cos(tilt), math.sin(tilt)
            rx = radius * rx_m
            ry = radius * ry_m

            # 绘制轨道前半段或后半段弧线
            orbit_c = QColor(self._color_primary if idx == 0 else self._color_secondary)
            orbit_c.setAlpha(72 if front else 30)
            p.setPen(QPen(orbit_c, 1.0 if front else 0.8))
            p.setBrush(Qt.BrushStyle.NoBrush)

            path = QPainterPath()
            steps = 36
            start_a = 0.0 if front else math.pi
            end_a = math.pi if front else math.pi * 2.0
            for s in range(steps + 1):
                a = start_a + (end_a - start_a) * (s / steps)
                lx = math.cos(a) * rx
                ly = math.sin(a) * ry
                px = cx + ox_shift + lx * cos_t - ly * sin_t
                py = cy + oy_shift + lx * sin_t + ly * cos_t
                if s == 0:
                    path.moveTo(px, py)
                else:
                    path.lineTo(px, py)
            p.drawPath(path)

            # 轨道上带短尾迹的飞行光点（按 sin(a) >= 0 判前景，< 0 判背面遮挡）
            for d_i in range(dot_count):
                base_a = (self._phase * speed + init_p + d_i * math.pi) % (math.pi * 2.0)
                is_front_dot = math.sin(base_a) >= 0.0
                if is_front_dot != front:
                    continue

                trail_len = 5 if self._low_power else 8
                step_a = -0.055 if speed >= 0 else 0.055
                for t_i in range(trail_len, -1, -1):
                    aa = base_a + t_i * step_a
                    if (math.sin(aa) >= 0.0) != front:
                        continue
                    lx = math.cos(aa) * rx
                    ly = math.sin(aa) * ry
                    px = cx + ox_shift + lx * cos_t - ly * sin_t
                    py = cy + oy_shift + lx * sin_t + ly * cos_t
                    frac = 1.0 - (t_i / max(1, trail_len))
                    dc = QColor("#FFFFFF") if t_i == 0 else QColor(self._color_primary)
                    dc.setAlpha(int((225 if front else 85) * (frac ** 1.6)))
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QBrush(dc))
                    dr = (2.3 if t_i == 0 else 1.7 * frac) * (1.0 if front else 0.75)
                    p.drawEllipse(QPointF(px, py), dr, dr)

    def _draw_satellites(self, p: QPainter, cx: float, cy: float, radius: float, w: int, h: int) -> None:
        self._sat_rects = []
        active_hover = self._hovered_key or self._external_hover_key

        card_w = max(112.0, min(146.0, w * 0.265))
        card_h = 44.0
        pad_x = 12.0
        pad_y = 14.0

        for idx in range(4):
            sat = self._satellites[idx] if idx < len(self._satellites) else None
            ang_deg, dist_m, phase_off = self._SAT_SLOTS[idx]
            ang = math.radians(ang_deg)

            # 极微弱呼吸浮游 + 鼠标视差，保证标签稳定可读绝不乱跑
            breathe_y = math.sin(self._phase * 0.7 + phase_off) * (0.0 if self._paused else 2.2)
            dist_x = max(radius * dist_m, radius + card_w * 0.44 + 14.0)
            dist_y = max(radius * 1.02, radius * 0.96 + 18.0)

            sx = cx + math.cos(ang) * dist_x + self._parallax.x() * 5.0
            sy = cy + math.sin(ang) * dist_y + breathe_y + self._parallax.y() * 3.5

            # 边界钳位，保证 1020x660 下 4 个卫星完全可见
            sx = max(pad_x + card_w / 2.0, min(w - pad_x - card_w / 2.0, sx))
            sy = max(pad_y + card_h / 2.0 + 18.0, min(h - pad_y - card_h / 2.0, sy))

            rect = QRectF(sx - card_w / 2.0, sy - card_h / 2.0, card_w, card_h)
            is_hi = bool(sat and sat.key and sat.key == active_hover)

            # 星球边缘到卫星的细光线与流动粒子
            dx = sx - cx
            dy = sy - cy
            d_len = max(1.0, math.hypot(dx, dy))
            p0 = QPointF(cx + (dx / d_len) * (radius * 1.07), cy + (dy / d_len) * (radius * 1.07))
            # 连接到卡片靠近星球的一侧
            anchor_x = rect.right() if sx < cx else rect.left()
            p1 = QPointF(anchor_x, sy)

            line_c = QColor(self._color_primary)
            line_c.setAlpha(185 if is_hi else (72 if sat else 28))
            p.setPen(QPen(line_c, 1.5 if is_hi else 0.9))
            p.drawLine(p0, p1)

            # 沿光线流动的微光粒子
            if sat and not self._paused:
                flow_t = ((self._phase * 0.45 + idx * 0.27) % 1.0)
                fx = lerp(p0.x(), p1.x(), flow_t)
                fy = lerp(p0.y(), p1.y(), flow_t)
                pc = QColor("#FFFFFF") if is_hi else QColor(self._color_primary)
                pc.setAlpha(210 if is_hi else 155)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(pc))
                p.drawEllipse(QPointF(fx, fy), 2.1 if is_hi else 1.5, 2.1 if is_hi else 1.5)

            # 卫星节点锚点圆
            p.setPen(Qt.PenStyle.NoPen)
            dot_c = QColor(self._color_primary)
            dot_c.setAlpha(235 if is_hi else (155 if sat else 55))
            p.setBrush(QBrush(dot_c))
            p.drawEllipse(p1, 3.0 if is_hi else 2.2, 3.0 if is_hi else 2.2)

            # 卫星玻璃胶囊（无厚重边框）
            bg_c = QColor("#0F182B") if not is_hi else lerp_color(QColor("#132038"), self._color_primary, 0.16)
            bg_c.setAlpha(215 if sat else 120)
            bd_c = QColor(self._color_primary)
            bd_c.setAlpha(195 if is_hi else (60 if sat else 25))
            p.setBrush(QBrush(bg_c))
            p.setPen(QPen(bd_c, 1.2 if is_hi else 0.85))
            p.drawRoundedRect(rect, 9.0, 9.0)

            # 卫星文案（名称 + 数值）
            name_font = QFont("Microsoft YaHei UI", 9)
            name_font.setWeight(QFont.Weight.DemiBold)
            val_font = QFont("Consolas", 9)
            val_font.setWeight(QFont.Weight.Bold)

            inner = rect.adjusted(9, 5, -9, -5)
            if sat:
                self._sat_rects.append((sat.key, rect, p1))
                p.setFont(name_font)
                fm = QFontMetrics(name_font)
                elided = fm.elidedText(sat.label, Qt.TextElideMode.ElideRight, int(inner.width()))
                p.setPen(QColor("#F8FAFC") if is_hi else QColor("#DCE6F5"))
                p.drawText(QRectF(inner.left(), inner.top(), inner.width(), 17), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided)

                p.setFont(val_font)
                p.setPen(self._color_primary if sat.available else QColor("#64748B"))
                val_txt = sat.value_text if sat.available else "暂无数据"
                p.drawText(QRectF(inner.left(), inner.top() + 17, inner.width(), 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, val_txt)

                # 右侧轻量序号指示
                p.setPen(QColor("#64748B"))
                p.drawText(QRectF(inner.left(), inner.top() + 17, inner.width(), 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"#{idx + 1}")
            else:
                p.setFont(name_font)
                p.setPen(QColor("#64748B") if self._empty_sat_text == "正在建立基线" else QColor("#475569"))
                p.drawText(inner, Qt.AlignmentFlag.AlignCenter, self._empty_sat_text)

    def _draw_center_readout(self, p: QPainter, cx: float, cy: float, radius: float) -> None:
        pal = METRIC_PALETTES.get(self._metric_key, METRIC_PALETTES["cpu"])

        # 指标标题
        title_font = QFont("Microsoft YaHei UI", 9)
        title_font.setWeight(QFont.Weight.DemiBold)
        p.setFont(title_font)
        p.setPen(QColor("#94A3B8"))
        p.drawText(
            QRectF(cx - radius * 0.85, cy - radius * 0.44, radius * 1.7, 20),
            Qt.AlignmentFlag.AlignCenter,
            pal.title,
        )

        # 中央等宽稳定大数字
        if self._value_available:
            num_size = max(20, int(radius * 0.31))
            num_font = QFont("Consolas", num_size)
            num_font.setWeight(QFont.Weight.Bold)
            p.setFont(num_font)
            p.setPen(QColor("#F8FAFC"))
            val_str = f"{self._display_value:.0f}%"
        else:
            num_font = QFont("Microsoft YaHei UI", max(13, int(radius * 0.17)))
            num_font.setWeight(QFont.Weight.Bold)
            p.setFont(num_font)
            p.setPen(QColor("#94A3B8"))
            val_str = "暂无数据"

        p.drawText(
            QRectF(cx - radius * 0.90, cy - radius * 0.22, radius * 1.8, radius * 0.46),
            Qt.AlignmentFlag.AlignCenter,
            val_str,
        )

        # 补充信息
        sub_font = QFont("Microsoft YaHei UI", 8)
        p.setFont(sub_font)
        p.setPen(self._color_primary if self._value_available else QColor("#64748B"))
        fm = QFontMetrics(sub_font)
        sub_txt = fm.elidedText(self._center_subtitle, Qt.TextElideMode.ElideRight, int(radius * 1.55))
        p.drawText(
            QRectF(cx - radius * 0.82, cy + radius * 0.26, radius * 1.64, 20),
            Qt.AlignmentFlag.AlignCenter,
            sub_txt,
        )

    def _draw_corner_status(self, p: QPainter, w: int) -> None:
        # 左上角：实时 / 回看时间戳 / 游戏模式
        font = QFont("Microsoft YaHei UI", 8)
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)

        if self._replay_badge:
            badge_txt = f"● {self._replay_badge}"
            col = QColor("#FBBF24")
        elif self._game_mode:
            badge_txt = "● 游戏加速已开启"
            col = GAME_ACCENT
        else:
            badge_txt = "● 实时监控"
            col = self._color_primary

        fm = QFontMetrics(font)
        bw = fm.horizontalAdvance(badge_txt) + 18
        rect = QRectF(14, 12, bw, 22)
        bg = QColor(col)
        bg.setAlpha(24)
        bd = QColor(col)
        bd.setAlpha(85)
        p.setBrush(QBrush(bg))
        p.setPen(QPen(bd, 0.9))
        p.drawRoundedRect(rect, 11, 11)
        p.setPen(col)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, badge_txt)

        # 右上角：动效暂停 / 低功耗提示
        if self._paused or self._low_power:
            note = "动效已暂停" if self._paused else "低功耗 15fps"
            nw = fm.horizontalAdvance(note) + 14
            nrect = QRectF(w - nw - 14, 12, nw, 22)
            p.setBrush(QBrush(QColor(15, 23, 42, 180)))
            p.setPen(QPen(QColor(148, 163, 184, 65), 0.8))
            p.drawRoundedRect(nrect, 11, 11)
            p.setPen(QColor("#94A3B8"))
            p.drawText(nrect, Qt.AlignmentFlag.AlignCenter, note)

    # ---------------- 鼠标交互 ---------------- #

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        w, h = max(1, self.width()), max(1, self.height())
        self._mouse_norm = QPointF((pos.x() / w - 0.5) * 2.0, (pos.y() / h - 0.5) * 2.0)

        found_key = ""
        for key, rect, _ in self._sat_rects:
            if rect.contains(pos):
                found_key = key
                break
        if found_key != self._hovered_key:
            self._hovered_key = found_key
            self.setCursor(Qt.CursorShape.PointingHandCursor if found_key else Qt.CursorShape.ArrowCursor)
            self.app_hovered.emit(found_key)
            self.update()
        elif self._paused:
            # 暂停动效时不触发额外重绘，保持 0 CPU
            pass

    def leaveEvent(self, event) -> None:
        self._mouse_norm = QPointF(0.0, 0.0)
        if self._hovered_key:
            self._hovered_key = ""
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.app_hovered.emit("")
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for key, rect, _ in self._sat_rects:
                if rect.contains(pos) and key:
                    self.app_clicked.emit(key)
                    return
        super().mousePressEvent(event)
