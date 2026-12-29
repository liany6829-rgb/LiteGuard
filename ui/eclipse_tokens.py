"""轻盾管家 Eclipse 星舰控制台 · 统一设计令牌与动效参数"""
from dataclasses import dataclass
from typing import Dict

from PySide6.QtGui import QColor


@dataclass(frozen=True)
class MetricPalette:
    key: str
    title: str
    short_title: str
    primary: str
    secondary: str
    glow: str
    soft_bg: str


# 三大指标色彩规范：CPU 冰蓝、内存 紫、显卡 青绿
METRIC_PALETTES: Dict[str, MetricPalette] = {
    "cpu": MetricPalette(
        key="cpu",
        title="CPU 处理器",
        short_title="CPU",
        primary="#56CCF2",
        secondary="#38BDF8",
        glow="#1D8FE1",
        soft_bg="rgba(86, 204, 242, 0.10)",
    ),
    "mem": MetricPalette(
        key="mem",
        title="物理内存",
        short_title="内存",
        primary="#A78BFA",
        secondary="#8B5CF6",
        glow="#6D28D9",
        soft_bg="rgba(167, 139, 250, 0.10)",
    ),
    "gpu": MetricPalette(
        key="gpu",
        title="独立显卡",
        short_title="显卡",
        primary="#2DD4BF",
        secondary="#14B8A6",
        glow="#0F766E",
        soft_bg="rgba(45, 212, 191, 0.10)",
    ),
}

# 游戏模式深空橙红配色
GAME_ACCENT = QColor("#FF6B35")
GAME_SECONDARY = QColor("#FB923C")
GAME_GLOW = QColor("#DC2626")

# 深空背景色系
SPACE_BG_DEEP = QColor("#050811")
SPACE_BG_MID = QColor("#090F1E")
SPACE_BG_GAME = QColor("#140908")
TEXT_PRIMARY = QColor("#F1F5F9")
TEXT_SECONDARY = QColor("#94A3B8")
TEXT_MUTED = QColor("#64748B")

# 统一动效参数（与监控采样解耦）
FPS_NORMAL = 30
FPS_LOW_POWER = 15
FRAME_MS_NORMAL = int(1000 / FPS_NORMAL)
FRAME_MS_LOW_POWER = int(1000 / FPS_LOW_POWER)
VALUE_SMOOTHING = 0.16
THEME_TRANSITION_STEP = 0.08


def lerp(a: float, b: float, t: float) -> float:
    t = max(0.0, min(1.0, t))
    return a + (b - a) * t


def lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(
        int(c1.red() + (c2.red() - c1.red()) * t),
        int(c1.green() + (c2.green() - c1.green()) * t),
        int(c1.blue() + (c2.blue() - c1.blue()) * t),
        int(c1.alpha() + (c2.alpha() - c1.alpha()) * t),
    )


def format_mem_mb(mb: float) -> str:
    if mb >= 1024.0:
        return f"{mb / 1024.0:.2f} GB"
    return f"{mb:.0f} MB"
