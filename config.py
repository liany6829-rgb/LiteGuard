import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

APP_NAME = "轻盾管家 LiteGuard"
APP_VERSION = "2.1.0"
IS_FROZEN = bool(getattr(sys, "frozen", False))
# 程序根目录（免安装 exe 为 exe 所在目录；源码运行为项目目录）
BASE_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent
# 静态资源目录（PyInstaller onedir 位于 _internal 或 _MEIPASS）
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR)) if IS_FROZEN else BASE_DIR


def _resolve_config_path() -> Path:
    """优先兼容同目录已存在的 config.json；若安装在只读目录（如 Program Files）则自动回退到 %LOCALAPPDATA%\\LiteGuard。"""
    local_cfg = BASE_DIR / "config.json"
    appdata_cfg = Path(os.environ.get("LOCALAPPDATA", str(BASE_DIR))) / "LiteGuard" / "config.json"
    if local_cfg.exists():
        if os.access(local_cfg, os.W_OK):
            return local_cfg
    if os.access(BASE_DIR, os.W_OK) and not str(BASE_DIR).lower().startswith(
        (os.environ.get("ProgramFiles", r"C:\Program Files").lower(), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)").lower())
    ):
        return local_cfg
    return appdata_cfg


CONFIG_PATH = _resolve_config_path()


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_encrypt_secret(plaintext: str) -> str:
    """使用 Windows 原生 DPAPI（仅当前 Windows 用户可解密）加密 API Key，避免磁盘明文泄露。"""
    raw = (plaintext or "").strip()
    if not raw or raw.startswith("dpapi:"):
        return raw
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        data_bytes = raw.encode("utf-8")
        buf = ctypes.create_string_buffer(data_bytes, len(data_bytes))
        blob_in = _DATA_BLOB(len(data_bytes), buf)
        blob_out = _DATA_BLOB()
        if crypt32.CryptProtectData(ctypes.byref(blob_in), "LiteGuardAPIKey", None, None, None, 0x01, ctypes.byref(blob_out)):
            try:
                enc = ctypes.string_at(blob_out.pbData, blob_out.cbData)
                return "dpapi:" + base64.b64encode(enc).decode("ascii")
            finally:
                kernel32.LocalFree(blob_out.pbData)
    except Exception:
        pass
    return raw


def _dpapi_decrypt_secret(stored: str) -> str:
    """透明解密 DPAPI 密文；若为历史明文则原样返回并在下次保存时自动加密。"""
    val = (stored or "").strip()
    if not val.startswith("dpapi:"):
        return val
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        enc = base64.b64decode(val[6:])
        buf = ctypes.create_string_buffer(enc, len(enc))
        blob_in = _DATA_BLOB(len(enc), buf)
        blob_out = _DATA_BLOB()
        if crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0x01, ctypes.byref(blob_out)):
            try:
                return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8", errors="ignore")
            finally:
                kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return ""
    return ""

# 绝对禁止停止或修改的系统核心 Windows 服务（小写）
PROTECTED_SYSTEM_SERVICES = {
    "rpcss",
    "dcomlaunch",
    "lsm",
    "samss",
    "windefend",
    "mpssvc",
    "bfe",
    "dhcp",
    "dnscache",
    "eventlog",
    "plugplay",
    "power",
    "profsvc",
    "schedule",
    "sens",
    "shellhwdetection",
    "spooler",
    "themes",
    "userprofile",
    "w32time",
    "winmgmt",
    "wuauserv",
    "audiosrv",
    "audioendpointbuilder",
    "cryptsvc",
    "lanmanworkstation",
    "lanmanserver",
    "netman",
    "nlasvc",
    "nsi",
    "trustedinstaller",
    "sgrmbroker",
    "nvdisplay.containerlocalsystem",
    "wsearch",
    "wslservice",
    "vmms",
    "vmcompute",
}

# 绝对禁止终止的系统核心进程（小写）
# 注意：远程控制/代理等第三方软件应放进用户可编辑的 whitelist，而非写死系统内核保护
PROTECTED_SYSTEM_PROCESSES = {
    "system",
    "system idle process",
    "registry",
    "memory compression",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "lsm.exe",
    "winlogon.exe",
    "dwm.exe",
    "explorer.exe",
    "svchost.exe",
    "fontdrvhost.exe",
    "sihost.exe",
    "taskhostw.exe",
    "ctfmon.exe",
    "runtimebroker.exe",
    "dllhost.exe",
    "audiodg.exe",
    "spoolsv.exe",
    "msmpeng.exe",
    "securityhealthservice.exe",
    "securityhealthsystray.exe",
    "searchindexer.exe",
    "wmiprvse.exe",
    "dashost.exe",
    "conhost.exe",
    "startmenuexperiencehost.exe",
    "shellexperiencehost.exe",
    "textinputhost.exe",
    "applicationframehost.exe",
    "vmmem",
    "vmmemwsl",
}

# 常见软件中文识别与分类字典: 进程名(不含.exe, 小写) -> (中文名, 分类, 默认建议)
# 分类: "系统核心" | "娱乐影音" | "浏览器" | "AI与开发" | "通讯办公" | "远程与工具" | "硬件驱动与浮层" | "后台残留"
# 默认建议: "system" | "keep" | "clean_daily" | "clean_game" | "normal"
KNOWN_APPS: Dict[str, Dict[str, str]] = {
    "chrome": {"label": "Google Chrome 浏览器", "category": "浏览器", "advice": "clean_game", "desc": "多标签 Chromium 浏览器进程，标签过多时内存占用高"},
    "msedge": {"label": "Microsoft Edge 浏览器", "category": "浏览器", "advice": "clean_game", "desc": "系统内置 Chromium 浏览器进程"},
    "firefox": {"label": "Mozilla Firefox 浏览器", "category": "浏览器", "advice": "clean_game", "desc": "独立内核网页浏览器"},
    "brave": {"label": "Brave 浏览器", "category": "浏览器", "advice": "clean_game", "desc": "Chromium 隐私浏览器"},
    "msedgewebview2": {"label": "Edge WebView2 渲染内核", "category": "系统组件", "advice": "normal", "desc": "多个桌面软件共用的网页渲染引擎"},
    "weixin": {"label": "微信桌面版", "category": "通讯办公", "advice": "keep", "desc": "即时通讯主程序"},
    "wechat": {"label": "微信桌面版", "category": "通讯办公", "advice": "keep", "desc": "即时通讯主程序"},
    "wechatappex": {"label": "微信小程序 / 内置浏览器", "category": "通讯办公", "advice": "clean_daily", "desc": "微信打开小程序或文章后残留的浏览器内核，关闭不影响收发消息"},
    "qq": {"label": "QQ 桌面版", "category": "通讯办公", "advice": "keep", "desc": "即时通讯主程序"},
    "dingtalk": {"label": "钉钉", "category": "通讯办公", "advice": "normal", "desc": "企业办公协作客户端"},
    "feishu": {"label": "飞书", "category": "通讯办公", "advice": "normal", "desc": "企业办公协作客户端"},
    "wxwork": {"label": "企业微信", "category": "通讯办公", "advice": "normal", "desc": "企业通讯客户端"},
    "discord": {"label": "Discord", "category": "通讯办公", "advice": "normal", "desc": "语音社区与协作客户端"},
    "wps": {"label": "WPS Office", "category": "通讯办公", "advice": "normal", "desc": "办公文档套件"},
    "winword": {"label": "Microsoft Word", "category": "通讯办公", "advice": "keep", "desc": "文档编辑器"},
    "excel": {"label": "Microsoft Excel", "category": "通讯办公", "advice": "keep", "desc": "电子表格工具"},
    "powerpnt": {"label": "Microsoft PowerPoint", "category": "通讯办公", "advice": "keep", "desc": "演示文稿工具"},
    "code": {"label": "VS Code", "category": "开发与创作", "advice": "normal", "desc": "代码编辑器"},
    "cursor": {"label": "Cursor 编辑器", "category": "开发与创作", "advice": "normal", "desc": "AI 辅助代码编辑器"},
    "jianyingpro": {"label": "剪映专业版", "category": "开发与创作", "advice": "normal", "desc": "视频剪辑软件，渲染时占用较高 CPU/GPU"},
    "photoshop": {"label": "Adobe Photoshop", "category": "开发与创作", "advice": "normal", "desc": "图像处理软件"},
    "adobe premiere pro": {"label": "Adobe Premiere Pro", "category": "开发与创作", "advice": "normal", "desc": "专业视频剪辑软件"},
    "blender": {"label": "Blender", "category": "开发与创作", "advice": "normal", "desc": "开源 3D 建模与渲染软件"},
    "obs64": {"label": "OBS Studio", "category": "开发与创作", "advice": "normal", "desc": "开源录屏与直播推流软件"},
    "docker desktop": {"label": "Docker Desktop", "category": "开发与创作", "advice": "clean_daily", "desc": "容器虚拟化工具，不开容器时极耗内存"},
    "node": {"label": "Node.js 后台服务", "category": "开发与创作", "advice": "normal", "desc": "开发脚本或本地服务进程"},
    "python": {"label": "Python 进程", "category": "开发与创作", "advice": "normal", "desc": "Python 运行脚本"},
    "ollama": {"label": "Ollama 本地大模型", "category": "开发与创作", "advice": "normal", "desc": "本地离线 AI 推理服务"},
    "chatgpt": {"label": "ChatGPT 桌面版", "category": "开发与创作", "advice": "clean_game", "desc": "AI 桌面客户端"},
    "doubao": {"label": "豆包桌面端", "category": "开发与创作", "advice": "clean_daily", "desc": "AI 客户端常驻后台"},
    "douyin": {"label": "抖音桌面版", "category": "娱乐影音", "advice": "clean_daily", "desc": "短视频客户端，后台视频解码与缓存占用较高"},
    "bilibili": {"label": "哔哩哔哩桌面端", "category": "娱乐影音", "advice": "clean_daily", "desc": "视频客户端"},
    "qqlive": {"label": "腾讯视频", "category": "娱乐影音", "advice": "clean_daily", "desc": "视频客户端"},
    "qiyiclient": {"label": "爱奇艺客户端", "category": "娱乐影音", "advice": "clean_daily", "desc": "视频客户端"},
    "cloudmusic": {"label": "网易云音乐", "category": "娱乐影音", "advice": "clean_game", "desc": "音乐客户端"},
    "qqmusic": {"label": "QQ音乐", "category": "娱乐影音", "advice": "clean_game", "desc": "音乐客户端"},
    "potplayer64": {"label": "PotPlayer", "category": "娱乐影音", "advice": "normal", "desc": "本地高清视频播放器"},
    "baidunetdisk": {"label": "百度网盘", "category": "远程与工具", "advice": "clean_daily", "desc": "网盘客户端，后台上传与同步占用较高"},
    "thunder": {"label": "迅雷下载", "category": "远程与工具", "advice": "clean_daily", "desc": "下载工具，后台可能持续占用上传带宽"},
    "todesk": {"label": "ToDesk 远程控制", "category": "远程与工具", "advice": "normal", "desc": "远程控制软件"},
    "rustdesk": {"label": "RustDesk 远程控制", "category": "远程与工具", "advice": "normal", "desc": "开源远程控制软件"},
    "nvidia overlay": {"label": "NVIDIA 浮层 (Overlay)", "category": "硬件驱动与浮层", "advice": "clean_daily", "desc": "游戏录屏/浮层服务，日常办公无需常驻"},
    "nvcontainer": {"label": "NVIDIA 容器服务", "category": "硬件驱动与浮层", "advice": "normal", "desc": "显卡驱动服务"},
    "nvdisplay.container": {"label": "NVIDIA 显示容器", "category": "硬件驱动与浮层", "advice": "system", "desc": "显卡核心显示服务"},
    "nvfvsdksvc_x64": {"label": "NVIDIA FrameView 帧率监控", "category": "硬件驱动与浮层", "advice": "clean_daily", "desc": "NVIDIA 性能采集服务，平时办公可关闭"},
    "steam": {"label": "Steam 游戏平台", "category": "娱乐影音", "advice": "normal", "desc": "PC 游戏平台"},
    "epicgameslauncher": {"label": "Epic Games 启动器", "category": "娱乐影音", "advice": "clean_daily", "desc": "游戏平台启动器"},
    "wegame": {"label": "WeGame 游戏平台", "category": "娱乐影音", "advice": "normal", "desc": "游戏平台"},
    "explorer": {"label": "Windows 资源管理器", "category": "系统核心", "advice": "system", "desc": "桌面与任务栏"},
    "svchost": {"label": "Windows 服务宿主", "category": "系统核心", "advice": "system", "desc": "系统核心服务组"},
    "dwm": {"label": "桌面窗口管理器", "category": "系统核心", "advice": "system", "desc": "窗口合成渲染"},
    "searchapp": {"label": "Windows 搜索", "category": "系统核心", "advice": "system", "desc": "系统搜索组件"},
    "searchindexer": {"label": "Windows 搜索索引", "category": "系统核心", "advice": "system", "desc": "文件索引服务"},
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "whitelist": [
        "explorer",
        "weixin",
        "wechat",
        "qq",
    ],
    "daily_clean_targets": [
        "douyin",
        "nvidia overlay",
        "wechatappex",
        "bilibili",
        "qqlive",
        "qiyiclient",
        "baidunetdisk",
    ],
    "game_mode_close_targets": [
        "douyin",
        "wechatappex",
        "bilibili",
        "qqlive",
        "qiyiclient",
        "baidunetdisk",
        "nvidia overlay",
    ],
    "watched_games": [
        "league of legends.exe",
        "valorant-win64-shipping.exe",
        "cs2.exe",
        "yuanshen.exe",
        "genshinimpact.exe",
        "b1-win64-shipping.exe",
        "tslgame.exe",
        "naraka.exe",
        "deltaforceclient-win64-shipping.exe",
        "r5apex.exe",
        "dota2.exe",
    ],
    "show_floating_ball": True,
    "minimize_to_tray": True,
    "auto_game_detect": True,
    "game_auto_restore_after_exit": True,
    "game_auto_restore_delay_sec": 30,
    "refresh_interval_ms": 2000,
    "ball_pos": None,
    "suppressed_apps": [],
    "suppression_enabled": True,
    "wallpaper_enabled": False,
    "wallpaper_style": "minimal_horizon",
    "wallpaper_layout": "center",
    "wallpaper_theme": "starfleet_cyan",
    "wallpaper_fps": 20,
    "wallpaper_pause_fullscreen": True,
    "animation_paused": False,
    "low_power_mode": False,
    "performance_mode": "balanced",  # "eco" | "balanced" | "visual"
    "auto_eco_enabled": True,
    "auto_eco_idle_minutes": 30,
    "anomaly_alert_enabled": True,
    "ai_auto_popup_confirm": True,
    "ai_memory_recall_enabled": True,
    "ai_config": {
        "provider": "custom",
        "base_url": "",
        "api_key": "",
        "model": "",
        "temperature": 0.3,
        "timeout_sec": 60,
        "max_tool_rounds": 6,
    },
    "ai_audit_log": [],
}


def load_config() -> Dict[str, Any]:
    if not CONFIG_PATH.exists():
        save_config(DEFAULT_CONFIG)
        return json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        merged = json.loads(json.dumps(DEFAULT_CONFIG))
        merged.update(data)
        # 深合并 ai_config，确保新增字段不会缺失，并自动解密 DPAPI 存储的 API Key
        if isinstance(data.get("ai_config"), dict):
            ai_merged = json.loads(json.dumps(DEFAULT_CONFIG["ai_config"]))
            ai_merged.update(data["ai_config"])
            raw_key = str(ai_merged.get("api_key") or "")
            ai_merged["api_key"] = _dpapi_decrypt_secret(raw_key)
            merged["ai_config"] = ai_merged
        return merged
    except Exception:
        return json.loads(json.dumps(DEFAULT_CONFIG))


def save_config(cfg: Dict[str, Any]) -> None:
    try:
        to_write = json.loads(json.dumps(cfg))
        if isinstance(to_write.get("ai_config"), dict):
            raw_key = str(to_write["ai_config"].get("api_key") or "")
            if raw_key:
                to_write["ai_config"]["api_key"] = _dpapi_encrypt_secret(raw_key)
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(to_write, f, ensure_ascii=False, indent=2)
        tmp.replace(CONFIG_PATH)
    except Exception:
        pass


def normalize_proc_key(name: str) -> str:
    low = (name or "").strip().lower()
    if low.endswith(".exe"):
        low = low[:-4]
    return low


def is_protected_process_name(name: str) -> bool:
    low = (name or "").strip().lower()
    base = normalize_proc_key(low)
    return low in PROTECTED_SYSTEM_PROCESSES or f"{base}.exe" in PROTECTED_SYSTEM_PROCESSES or base in PROTECTED_SYSTEM_PROCESSES


def is_protected_process(name: str, pid: Optional[int] = None) -> bool:
    if pid is not None and pid >= 0 and (pid in (0, 4) or pid == os.getpid()):
        return True
    return is_protected_process_name(name)


def lookup_app_meta(name: str) -> Dict[str, str]:
    key = normalize_proc_key(name)
    if key in KNOWN_APPS:
        return KNOWN_APPS[key]
    if is_protected_process(name):
        return {"label": name, "category": "系统核心", "advice": "system", "desc": "Windows 核心进程，受保护不可结束"}
    return {"label": name, "category": "其他应用", "advice": "normal", "desc": "常规应用程序"}
