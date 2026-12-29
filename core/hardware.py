import ctypes
import json
import os
import re
import shutil
import subprocess
import threading
import urllib.parse
import webbrowser
import winreg
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil


CREATE_NO_WINDOW = 0x08000000

GPU_PREF_REG_PATH = r"Software\Microsoft\DirectX\UserGpuPreferences"
HAGS_REG_PATH = r"SYSTEM\CurrentControlSet\Control\GraphicsDrivers"

# 常见 Windows 设备管理器错误码中文说明
CM_ERROR_MAP: Dict[int, str] = {
    0: "正常",
    1: "设备未正确配置",
    10: "设备无法启动",
    12: "资源不足",
    14: "需要重启计算机以完成生效",
    18: "需要重新安装驱动",
    19: "注册表配置不完整",
    22: "设备已禁用",
    24: "设备不存在、未连接或工作异常",
    28: "未安装驱动程序",
    31: "无法加载驱动程序",
    39: "驱动损坏或缺失",
    43: "设备报告故障并已停止",
    45: "当前未连接到计算机",
    52: "驱动数字签名未验证",
}

# 官方说明与文档链接常量
URL_MS_CODE_28 = "https://learn.microsoft.com/en-us/windows-hardware/drivers/install/cm-prob-failed-install"
URL_MS_CODE_24 = "https://learn.microsoft.com/en-gb/windows-hardware/drivers/install/cm-prob-device-not-there"
URL_INTEL_CHIPSET_DOC = "https://www.intel.com/content/www/us/en/support/articles/000005621/boards-and-kits.html"
URL_INTEL_ME_DOC = "https://www.intel.com/content/www/us/en/support/articles/000058834/software.html"
URL_INTEL_DSA_LIMIT = "https://www.intel.com/content/www/us/en/support/articles/000032252/software/software-applications.html"
URL_INTEL_DSA_DOWNLOAD = "https://www.intel.cn/content/www/cn/zh/support/detect.html"
URL_NVIDIA_APP_PAGE = "https://www.nvidia.cn/software/nvidia-app/"
URL_NVIDIA_DRIVERS = "https://www.nvidia.cn/drivers/"
URL_COLORFUL_DOWNLOAD_CENTER = "https://www.colorful.cn/home/download"

# 链接类型中文显示
LINK_TYPE_LABELS: Dict[str, str] = {
    "support_page": "官方支持页",
    "download_center": "厂商下载中心",
    "doc_page": "官方文档说明",
    "search_page": "驱动搜索页",
    "installer": "官方安装包",
    "none": "无外部链接",
}

# 已维护并核验过的主板型号+版本精确支持页（社区可按 (厂商, 型号, 版本) 扩展，禁止猜测未核验产品 ID）
KNOWN_BOARD_SUPPORT_PAGES: Dict[Tuple[str, str, str], Dict[str, str]] = {}

# 已知 Intel 700 系列芯片组 / 平台 PCI 设备特征（用于分组提示，绝不瞎导向 DSA）
INTEL_CHIPSET_SMBUS_DEVS = {"7A23", "7AA3", "51A3", "43A3", "A323"}
INTEL_MEI_HECI_DEVS = {"7A28", "7A68", "7AE8", "51E0", "43E0", "A360"}
INTEL_PLATFORM_CHIPSET_DEVS = {
    "7A24": "SPI (Flash) 控制器（主板芯片组 INF / 平台驱动）",
    "7A2B": "Intel 芯片组 PCIe/平台设备（先装主板芯片组驱动后复扫）",
    "7A4C": "Intel Serial IO I2C 控制器（主板芯片组 / Serial IO 驱动）",
    "7A4D": "Intel Serial IO I2C 控制器（主板芯片组 / Serial IO 驱动）",
    "7A4E": "Intel Serial IO I2C 控制器（主板芯片组 / Serial IO 驱动）",
    "7A4F": "Intel Serial IO I2C 控制器（主板芯片组 / Serial IO 驱动）",
    "7A7C": "Intel Serial IO / 平台控制器（主板芯片组 / Serial IO 驱动）",
    "7A7D": "Intel Serial IO / 平台控制器（主板芯片组 / Serial IO 驱动）",
}

# 智能识别「吃显卡/开启独显可显著改善流畅度」的软件特征库
# key -> (中文名称, 类别, 推荐理由)
GPU_BENEFIT_APPS: Dict[str, Tuple[str, str, str]] = {
    "chrome": ("Google Chrome", "浏览器/网页渲染", "网页视频、WebGL 与多标签合成，锁定独显可减少滚动掉帧"),
    "msedge": ("Microsoft Edge", "浏览器/网页渲染", "硬件加速页面合成与高清视频解码，独显运行更顺滑"),
    "firefox": ("Firefox", "浏览器/网页渲染", "WebRender GPU 渲染引擎，强制独显可提升流畅度"),
    "brave": ("Brave 浏览器", "浏览器/网页渲染", "多标签硬件加速合成，建议锁定独显"),
    "code": ("VS Code", "开发工具", "Electron GPU 渲染界面，锁定独显减少编辑器卡顿"),
    "cursor": ("Cursor", "AI 开发工具", "GPU 加速代码编辑器，锁定独显体验更跟手"),
    "weixin": ("微信", "高频通讯/视频", "内置浏览器、视频号与小程序渲染，锁定独显减少卡顿"),
    "wechat": ("微信", "高频通讯/视频", "内置浏览器与视频号播放，建议使用独显"),
    "wechatappex": ("微信小程序引擎", "高频通讯/视频", "小程序图形与视频渲染组件，锁定独显更流畅"),
    "feishu": ("飞书", "办公协作", "多维表格与音视频会议渲染，独显运行更顺滑"),
    "dingtalk": ("钉钉", "办公协作", "视频会议与文档渲染，建议锁定独显"),
    "discord": ("Discord", "语音/直播", "硬件加速界面与屏幕共享编码，建议锁定独显"),
    "jianyingpro": ("剪映专业版", "视频剪辑/创作", "时间线预览与硬件编解码强依赖独显，必须锁定独显"),
    "veditor": ("剪映渲染进程", "视频剪辑/创作", "视频导出与特效渲染核心，锁定独显大幅提速"),
    "adobe premiere pro": ("Premiere Pro", "视频剪辑/创作", "CUDA/GPU 实时回放与导出，必须使用独显"),
    "afterfx": ("After Effects", "特效合成", "图形特效与 GPU 加速渲染，必须使用独显"),
    "photoshop": ("Photoshop", "图像设计", "画布缩放、滤镜与 AI 功能依赖独显"),
    "illustrator": ("Illustrator", "矢量设计", "GPU 性能画布渲染，锁定独显不卡顿"),
    "resolve": ("DaVinci Resolve", "调色/剪辑", "强依赖独立显卡与显存，必须锁定独显"),
    "blender": ("Blender", "3D 建模/渲染", "视口与 Cycles/Eevee 渲染强依赖独显"),
    "obs64": ("OBS Studio", "直播/录屏", "NVENC 硬件编码与场景合成，强烈建议锁定独显"),
    "acad": ("AutoCAD", "工程制图", "2D/3D 图纸硬件加速，锁定独显避免缩放卡顿"),
    "figma": ("Figma", "UI 设计", "WebGL 画布渲染，锁定独显大幅提升复杂画板流畅度"),
    "potplayer64": ("PotPlayer", "高清影音", "4K/HDR 视频硬件解码与渲染，锁定独显更顺畅"),
    "vlc": ("VLC 播放器", "高清影音", "高清视频硬解播放，建议使用独显"),
    "rustdesk": ("RustDesk", "远程渲染", "硬件视频编解码传输，建议锁定独显"),
    "todesk": ("ToDesk", "远程渲染", "远程高刷画面解码，建议锁定独显"),
    "parsecd": ("Parsec", "低延迟串流", "游戏级视频硬解串流，必须使用独显"),
    "steam": ("Steam", "游戏平台", "游戏库与大屏幕界面硬件加速，建议锁定独显"),
    "steamwebhelper": ("Steam 网页渲染", "游戏平台", "商店与覆盖层渲染，锁定独显减少切屏卡顿"),
    "wegame": ("WeGame", "游戏平台", "游戏启动与渲染覆盖层，建议锁定独显"),
    "yuanshen": ("原神", "3D 游戏", "大型 3D 游戏，必须强制使用独显"),
    "genshinimpact": ("Genshin Impact", "3D 游戏", "大型 3D 游戏，必须强制使用独显"),
    "b1-win64-shipping": ("黑神话：悟空", "3A 游戏", "高负载 3A 游戏，必须强制使用独显"),
    "cs2": ("CS2", "竞技游戏", "高帧率竞技游戏，必须强制使用独显"),
    "league of legends": ("英雄联盟", "竞技游戏", "必须强制使用独显保持高帧率"),
    "valorant-win64-shipping": ("无畏契约", "竞技游戏", "高帧率竞技游戏，必须强制使用独显"),
}


@dataclass
class GpuProcessInfo:
    pid: int
    name: str
    exe_path: str
    used_mem_mb: Optional[float] = None


@dataclass
class GpuAdapterInfo:
    name: str
    driver_version: str
    driver_date: str
    status: str
    error_code: int
    is_discrete: bool


@dataclass
class GpuSnapshot:
    available: bool = False
    name: str = "未检测到独立显卡"
    gpu_util: float = 0.0
    mem_util: float = 0.0
    mem_used_mb: float = 0.0
    mem_total_mb: float = 0.0
    temp_c: float = 0.0
    power_w: float = 0.0
    pstate: str = "--"
    active_state: str = "未检测到"
    hags_enabled: Optional[bool] = None
    processes: List[GpuProcessInfo] = field(default_factory=list)
    adapters: List[GpuAdapterInfo] = field(default_factory=list)
    error: str = ""


@dataclass
class GpuAppPreference:
    exe_path: str
    app_name: str
    mode: int  # 0=系统默认, 1=节能, 2=独立显卡高性能
    raw_value: str


@dataclass
class GpuCandidateApp:
    app_name: str
    category: str
    reason: str
    exe_path: str
    currently_on_gpu: bool
    pref_mode: int  # 0=系统默认, 1=节能, 2=已锁定独显高性能


@dataclass
class BoardInfo:
    manufacturer: str = "未知厂商"
    product: str = "未知主板"
    version: str = ""
    os_caption: str = ""
    os_build: str = ""
    os_arch: str = ""
    support_url: str = ""
    support_url_type: str = "none"  # "support_page" | "download_center" | "search_page" | "none"
    support_match_status: str = "fallback"  # "exact" | "candidate" | "fallback"
    support_note: str = ""
    fallback_url: str = ""


@dataclass
class DriverItem:
    device_name: str
    device_class: str
    status_label: str
    error_code: int
    driver_version: str
    driver_date: str
    manufacturer: str
    severity: str  # "error" | "warn" | "ok"
    hardware_id: str = ""  # 短 ID（仅用于展示和检索）
    download_label: str = ""
    download_url: str = ""
    instance_id: str = ""
    full_hardware_ids: List[str] = field(default_factory=list)
    compatible_ids: List[str] = field(default_factory=list)
    device_status_category: str = "ok"  # "missing_driver" | "device_error" | "ok"
    short_status: str = "正常"
    update_status: str = "not_checked"  # "not_checked" | "checking" | "update_available" | "up_to_date" | "check_failed"
    update_status_label: str = "未检查"
    update_source: str = ""
    update_checked_at: str = ""
    update_candidate: str = ""
    link_type: str = "none"  # "support_page" | "download_center" | "doc_page" | "search_page" | "installer" | "none"
    link_type_label: str = "无外部链接"
    secondary_links: List[Dict[str, str]] = field(default_factory=list)
    next_step: str = ""
    device_group_hint: str = ""
    target_vendor: str = ""


@dataclass
class VendorToolStatus:
    key: str  # "intel_dsa" | "nvidia_app"
    display_name: str
    installed: bool = False
    version: str = ""
    launch_target: str = ""
    launch_kind: str = ""  # "exe" | "url" | "shortcut" | ""
    service_running: bool = False
    winget_id: str = ""
    official_url: str = ""
    note: str = ""


def _decode_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    for enc in ("utf-8-sig", "utf-8", "gbk", "mbcs"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _run_silent_detailed(cmd: List[str], timeout: float = 8.0) -> Tuple[int, str, str, bool]:
    """执行子进程并返回 (exit_code, stdout, stderr, timed_out)。"""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return (
            int(proc.returncode),
            _decode_bytes(proc.stdout or b""),
            _decode_bytes(proc.stderr or b""),
            False,
        )
    except subprocess.TimeoutExpired as exc:
        out = _decode_bytes(exc.stdout) if isinstance(exc.stdout, bytes) else str(exc.stdout or "")
        err = _decode_bytes(exc.stderr) if isinstance(exc.stderr, bytes) else str(exc.stderr or "")
        return -2, out, (err or f"命令执行超时（超过 {timeout:.0f} 秒）"), True
    except FileNotFoundError as exc:
        return -3, "", f"找不到可执行程序：{exc}", False
    except Exception as exc:
        return -1, "", str(exc), False


def _run_silent(cmd: List[str], timeout: float = 8.0) -> Tuple[int, str]:
    code, out, err, _ = _run_silent_detailed(cmd, timeout=timeout)
    return code, (out if out.strip() else err)


def _format_cim_date(val) -> str:
    if not val:
        return "--"
    text = str(val).strip()
    if text.startswith("/Date("):
        try:
            ms = int(text.split("(")[1].split(")")[0].split("+")[0].split("-")[0])
            dt = datetime.fromtimestamp(ms / 1000.0)
            return dt.strftime("%Y-%m-%d")
        except Exception:
            return "--"
    for fmt in ("%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%Y%m%d"):
        try:
            return datetime.strptime(text[:19], fmt).strftime("%Y-%m-%d")
        except Exception:
            continue
    return text[:10]


def _driver_age_years(date_str: str) -> float:
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
        return max(0.0, (datetime.now() - dt).days / 365.25)
    except Exception:
        return 0.0


def get_hags_enabled() -> Optional[bool]:
    """读取 Windows 硬件加速 GPU 计划（HAGS）开关状态。"""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, HAGS_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "HwSchMode")
            return int(val) == 2
    except Exception:
        return None


def _norm_board_token(text: str) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip().lower())
    return s


def _norm_board_vendor(mfg: str) -> str:
    low = _norm_board_token(mfg)
    if "colorful" in low or "七彩虹" in low:
        return "colorful"
    if "asus" in low or "华硕" in low:
        return "asus"
    if "micro-star" in low or "msi" in low or "微星" in low:
        return "msi"
    if "gigabyte" in low or "技嘉" in low:
        return "gigabyte"
    if "asrock" in low or "华擎" in low:
        return "asrock"
    return low


def _norm_board_version(version: str) -> str:
    v = (version or "").strip().lower()
    if v in ("", "default string", "to be filled by o.e.m.", "none", "n/a", "null", "unknown"):
        return ""
    return re.sub(r"\s+", "", v)


def resolve_board_support(
    mfg: str,
    product: str,
    version: str = "",
    os_caption: str = "",
    os_build: str = "",
    os_arch: str = "",
) -> BoardInfo:
    """
    按规范化的主板厂商、完整型号与版本匹配已维护的官方支持页。
    禁止猜测未知型号/版本的产品 ID。
    """
    mfg_clean = (mfg or "未知厂商").strip()
    prod_clean = (product or "未知主板").strip()
    ver_clean = (version or "").strip()
    ver_norm = _norm_board_version(ver_clean)
    vendor_norm = _norm_board_vendor(mfg_clean)
    prod_norm = _norm_board_token(prod_clean)

    # 若型号字符串本身已携带版本（如 "... V20"），提取版本兜底
    if not ver_norm:
        m = re.search(r"\b(v\d+(?:\.\d+)?)\b", prod_norm)
        if m:
            ver_norm = m.group(1)
            ver_clean = ver_norm.upper()

    # 去掉型号末尾重复的版本号以便查表
    prod_base = re.sub(r"\s+v\d+(?:\.\d+)?$", "", prod_norm).strip()

    info = BoardInfo(
        manufacturer=mfg_clean,
        product=prod_clean,
        version=ver_clean if ver_norm else "",
        os_caption=(os_caption or "").strip(),
        os_build=(os_build or "").strip(),
        os_arch=(os_arch or "").strip(),
    )

    # 1) 精确匹配：厂商 + 型号 + 版本完全一致
    exact = KNOWN_BOARD_SUPPORT_PAGES.get((vendor_norm, prod_base, ver_norm))
    if exact:
        info.support_url = exact["url"]
        info.support_url_type = exact["url_type"]
        info.support_match_status = "exact"
        info.fallback_url = exact.get("download_center", "")
        os_hint = f"{info.os_caption} {info.os_arch}".strip() or "当前 Windows 系统"
        info.support_note = (
            f"已按主板型号与版本（{prod_clean} {info.version}）精确匹配官方支持页，"
            f"请在页面内核对适用于 {os_hint} 的驱动包与版本号。"
        )
        return info

    # 2) 同厂商+同型号但版本缺失或版本不在维护清单内：提供下载中心与候选确认，绝不猜产品 ID
    same_model_versions = [
        (k[2].upper(), v)
        for k, v in KNOWN_BOARD_SUPPORT_PAGES.items()
        if k[0] == vendor_norm and k[1] == prod_base
    ]
    if same_model_versions:
        known_vers = " / ".join(v[0] for v in same_model_versions)
        dc_url = same_model_versions[0][1].get("download_center") or URL_COLORFUL_DOWNLOAD_CENTER
        info.support_url = dc_url
        info.support_url_type = "download_center"
        info.support_match_status = "candidate"
        info.fallback_url = dc_url
        if not ver_norm:
            info.support_note = (
                f"未读取到 {prod_clean} 的主板版本号（已知维护版本：{known_vers}），"
                "为避免不同硬件版本驱动不兼容，请先在厂商下载中心核对主板 PCB/包装盒版本后再下载。"
            )
        else:
            info.support_note = (
                f"检测到主板版本为 {ver_clean}，与已维护版本（{known_vers}）不一致，"
                "禁止自动猜测产品 ID；请在厂商下载中心按实际型号与版本手动核对。"
            )
        return info

    # 3) 厂商下载中心 / 搜索页兜底（清晰标明链接类型）
    if vendor_norm == "colorful":
        info.support_url = URL_COLORFUL_DOWNLOAD_CENTER
        info.support_url_type = "download_center"
        info.support_match_status = "fallback"
        info.fallback_url = URL_COLORFUL_DOWNLOAD_CENTER
        info.support_note = f"未收录 {prod_clean} {ver_clean} 的精确产品页，已指向七彩虹官方下载中心，请按型号与 PCB 版本检索。"
    elif vendor_norm == "asus":
        info.support_url = "https://www.asus.com.cn/support/download-center/"
        info.support_url_type = "download_center"
        info.support_match_status = "fallback"
        info.support_note = f"已指向华硕官方下载中心，请输入完整型号 {prod_clean} 核对驱动。"
    elif vendor_norm == "msi":
        info.support_url = f"https://cn.msi.com/search/{urllib.parse.quote_plus(prod_clean)}"
        info.support_url_type = "search_page"
        info.support_match_status = "fallback"
        info.support_note = f"已指向微星官网搜索页，请选择对应型号 {prod_clean} 的支持页。"
    elif vendor_norm == "gigabyte":
        info.support_url = f"https://www.gigabyte.cn/Search?kw={urllib.parse.quote_plus(prod_clean)}"
        info.support_url_type = "search_page"
        info.support_match_status = "fallback"
        info.support_note = f"已指向技嘉官网搜索页，请注意核对主板 rev 版本号。"
    elif vendor_norm == "asrock":
        info.support_url = f"https://www.asrock.com/support/index.cn.asp?Model={urllib.parse.quote_plus(prod_clean)}"
        info.support_url_type = "search_page"
        info.support_match_status = "fallback"
        info.support_note = f"已指向华擎官网支持检索页，请核对具体型号。"
    else:
        q = urllib.parse.quote_plus(f"{prod_clean} {ver_clean}".strip() or mfg_clean)
        info.support_url = f"https://www.catalog.update.microsoft.com/Search.aspx?q={q}"
        info.support_url_type = "search_page"
        info.support_match_status = "fallback"
        info.support_note = "未匹配到专用主板支持页，已提供微软官方驱动目录搜索入口。"
    return info


def _build_board_support_url(mfg: str, product: str, version: str = "") -> str:
    return resolve_board_support(mfg, product, version).support_url


def _short_hw_id(hwid: str) -> str:
    """提取 PCI\\VEN_xxxx&DEV_xxxx 或 USB\\VID_xxxx&PID_xxxx 短 ID，仅供展示和搜索。"""
    if not hwid:
        return ""
    m = re.search(r"(PCI\\VEN_[0-9A-Fa-f]{4}&DEV_[0-9A-Fa-f]{4})", hwid, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    m2 = re.search(r"(USB\\VID_[0-9A-Fa-f]{4}&PID_[0-9A-Fa-f]{4})", hwid, re.IGNORECASE)
    if m2:
        return m2.group(1).upper()
    m3 = re.search(r"(ACPI\\VEN_[A-Za-z0-9_]+&DEV_[0-9A-Fa-f]{4}|ACPI\\[A-Za-z0-9_]+)", hwid, re.IGNORECASE)
    if m3:
        return m3.group(1).upper()
    return hwid.strip()


def _extract_pci_ven_dev(ids: List[str]) -> Tuple[str, str]:
    for raw in ids:
        m = re.search(r"PCI\\VEN_([0-9A-Fa-f]{4})&DEV_([0-9A-Fa-f]{4})", raw or "", re.IGNORECASE)
        if m:
            return m.group(1).upper(), m.group(2).upper()
    return "", ""


def _is_virtual_device(name: str, instance_id: str, hw_ids: List[str]) -> bool:
    joined = " ".join([name or "", instance_id or ""] + list(hw_ids or [])).lower()
    if instance_id.upper().startswith(("ROOT\\", "SWD\\", "STORAGE\\VOLUME")):
        return True
    virtual_kws = (
        "wan miniport",
        "hyper-v virtual",
        "ndis virtual",
        "virtual adapter",
        "virtual ethernet",
        "tap-windows",
        "wintun",
        "wireguard",
        "vmware",
        "virtualbox",
        "loopback",
        "redirector bus",
    )
    return any(k in joined for k in virtual_kws)


def _is_ps2_device(name: str, instance_id: str, hw_ids: List[str]) -> bool:
    joined = " ".join([name or "", instance_id or ""] + list(hw_ids or [])).upper()
    return "PS/2" in joined or "ACPI\\PNP0303" in joined or "ACPI\\PNP0F" in joined or "I8042PRT" in joined


def resolve_driver_support(
    device_name: str,
    device_class: str,
    manufacturer: str,
    hardware_ids: List[str],
    compatible_ids: Optional[List[str]] = None,
    board: Optional[BoardInfo] = None,
    error_code: int = 0,
    instance_id: str = "",
) -> Dict[str, Any]:
    """
    优先基于完整硬件 ID、兼容 ID、错误码与主板版本信息匹配官方支持入口。
    返回结构化匹配结果：label, url, link_type, secondary_links, next_step, group_hint, target_vendor。
    """
    hw_list = [str(x).strip() for x in (hardware_ids or []) if str(x).strip()]
    compat_list = [str(x).strip() for x in (compatible_ids or []) if str(x).strip()]
    all_ids_up = " ".join(hw_list + compat_list + [instance_id or ""]).upper()
    primary_full_id = hw_list[0] if hw_list else (instance_id or "")
    short_id = _short_hw_id(primary_full_id)
    ven, dev = _extract_pci_ven_dev(hw_list + [instance_id])

    mfg_low = (manufacturer or "").lower()
    name_low = (device_name or "").lower()
    cls_up = (device_class or "").upper()
    os_hint = ""
    if board:
        os_hint = f"{board.os_caption} {board.os_arch}".strip()
    os_hint = os_hint or "Windows 64 位"

    def _board_entry(purpose_label: str) -> Tuple[str, str, str]:
        if board and board.support_url:
            if board.support_match_status == "exact":
                ver_tag = f" {board.version}" if board.version else ""
                return (
                    f"主板支持页（{board.product}{ver_tag} · {purpose_label}）",
                    board.support_url,
                    board.support_url_type,
                )
            return (
                f"厂商下载中心（请先核对主板版本 · {purpose_label}）",
                board.support_url,
                board.support_url_type,
            )
        q = urllib.parse.quote_plus(short_id or device_name)
        return (
            f"微软驱动目录搜索（{purpose_label}）",
            f"https://www.catalog.update.microsoft.com/Search.aspx?q={q}",
            "search_page",
        )

    # 1) 错误码 24 或 PS/2 传统接口设备：单独排查物理连接与设备状态，不引导装芯片组/DSA
    if error_code == 24 or _is_ps2_device(device_name, instance_id, hw_list):
        if error_code == 24:
            return {
                "label": "微软代码 24 排查说明",
                "url": URL_MS_CODE_24,
                "link_type": "doc_page",
                "secondary_links": [],
                "next_step": (
                    "代码 24 表示设备不存在、未连接或驱动状态异常（并非缺少芯片组驱动）。"
                    "若是 PS/2 键盘且你实际使用 USB 键盘，请检查是否未接 PS/2 设备或在设备管理器/BIOS 中核查。"
                ),
                "group_hint": "PS/2 或设备连接异常（代码 24，需单独检查）",
                "target_vendor": manufacturer or "Microsoft / 系统设备",
            }
        return {
            "label": "系统内置 PS/2 驱动说明",
            "url": URL_MS_CODE_24,
            "link_type": "doc_page",
            "secondary_links": [],
            "next_step": "PS/2 键鼠通常由 Windows 内置驱动管理，无需第三方工具安装。",
            "group_hint": "PS/2 传统接口设备",
            "target_vendor": manufacturer or "Microsoft",
        }

    # 2) 虚拟设备单独处理
    if _is_virtual_device(device_name, instance_id, hw_list):
        return {
            "label": "所属软件/虚拟设备（无需主板驱动）",
            "url": "",
            "link_type": "none",
            "secondary_links": [],
            "next_step": "该设备为系统或第三方软件创建的虚拟适配器，请通过对应软件本身更新，无需从主板官网下载。",
            "group_hint": "虚拟设备",
            "target_vendor": manufacturer or "虚拟设备",
        }

    # 3) 外接 USB 设备单独处理
    if "USB\\VID_" in all_ids_up or cls_up == "USB":
        q = urllib.parse.quote_plus(short_id or device_name)
        return {
            "label": "微软驱动目录（按 USB 硬件 ID 搜索）",
            "url": f"https://www.catalog.update.microsoft.com/Search.aspx?q={q}",
            "link_type": "search_page",
            "secondary_links": [],
            "next_step": f"外接 USB 设备请核对硬件 ID {short_id or primary_full_id} 或前往外设品牌官网获取驱动。",
            "group_hint": "外接 USB 设备",
            "target_vendor": manufacturer or "USB 外设厂商",
        }

    # 4) NVIDIA 独立显卡
    if ven == "10DE" or "VEN_10DE" in all_ids_up or "nvidia" in mfg_low or "geforce" in name_low or "rtx" in name_low:
        return {
            "label": "NVIDIA 官方驱动支持页",
            "url": URL_NVIDIA_DRIVERS,
            "link_type": "support_page",
            "secondary_links": [
                {"label": "NVIDIA App 官网", "url": URL_NVIDIA_APP_PAGE, "type": "support_page"},
            ],
            "next_step": "可在 NVIDIA 官方驱动页按显卡型号检索，或直接打开已安装的 NVIDIA App 检查 Game Ready / Studio 驱动。",
            "group_hint": "独立显卡",
            "target_vendor": "NVIDIA",
        }

    # 5) AMD 显卡 / 芯片组
    if ven in ("1002", "1022") or "VEN_1002" in all_ids_up or "VEN_1022" in all_ids_up or "amd" in mfg_low or "radeon" in name_low:
        return {
            "label": "AMD 官方驱动支持页",
            "url": "https://www.amd.com/zh-cn/support/download/drivers.html",
            "link_type": "support_page",
            "secondary_links": [],
            "next_step": "在 AMD 官方支持页按显卡或芯片组型号核对驱动包。",
            "group_hint": "AMD 硬件",
            "target_vendor": "AMD",
        }

    # 6) Intel PCI / 芯片组 / MEI / 网卡等设备（严禁再统一导向 Intel DSA！）
    if ven == "8086" or "VEN_8086" in all_ids_up or "intel" in mfg_low:
        # 6a) SM 总线控制器
        if (
            dev in INTEL_CHIPSET_SMBUS_DEVS
            or "PCI\\CC_0C05" in all_ids_up
            or "sm 总线" in name_low
            or "smbus" in name_low
        ):
            lbl, url, ltype = _board_entry("芯片组驱动包")
            board_warn = (
                f" {board.support_note}" if (board and board.support_match_status != "exact") else ""
            )
            return {
                "label": lbl,
                "url": url,
                "link_type": ltype,
                "secondary_links": [
                    {"label": "Intel 芯片组驱动说明", "url": URL_INTEL_CHIPSET_DOC, "type": "doc_page"},
                    {"label": "Intel DSA 不支持芯片组说明", "url": URL_INTEL_DSA_LIMIT, "type": "doc_page"},
                ],
                "next_step": (
                    f"请前往主板支持页核对适用于 {os_hint} 的 Intel 芯片组驱动包（Chipset INF）并安装，"
                    f"安装完成后点击「安装后复查」核验 SM 总线控制器（DEV_{dev or '未知'}）错误码是否清零。"
                    "注意：Intel 驱动助手 (DSA) 不提供此类主板芯片组驱动。" + board_warn
                ),
                "group_hint": "主板芯片组 · SM 总线控制器",
                "target_vendor": board.manufacturer if board else "主板厂商 / Intel",
            }

        # 6b) PCI 简单通讯控制器 / MEI（按设备实例区分，如 DEV_7A28 vs DEV_7A68）
        if (
            dev in INTEL_MEI_HECI_DEVS
            or "PCI\\CC_0780" in all_ids_up
            or "简单通讯控制器" in name_low
            or "simple communications" in name_low
            or "management engine" in name_low
        ):
            lbl, url, ltype = _board_entry("MEI 管理引擎驱动")
            dev_hint = f"DEV_{dev}" if dev else (short_id or device_name)
            return {
                "label": lbl,
                "url": url,
                "link_type": ltype,
                "secondary_links": [
                    {"label": "Intel ME 驱动官方说明", "url": URL_INTEL_ME_DOC, "type": "doc_page"},
                    {"label": "Intel DSA 支持范围说明", "url": URL_INTEL_DSA_LIMIT, "type": "doc_page"},
                ],
                "next_step": (
                    f"请先在主板支持页核对适用于 {os_hint} 的 Intel Management Engine (MEI) 驱动包与 INF 是否包含完整硬件 ID"
                    f"（当前设备：{dev_hint}）。若本机已有其他正常工作的 MEI 实例，请务必按设备实例与硬件 ID 分开核对。"
                ),
                "group_hint": f"Intel MEI / 简单通讯控制器（{dev_hint}）",
                "target_vendor": board.manufacturer if board else "主板厂商 / Intel",
            }

        # 6c) 已知 700 系列平台芯片组 / Serial IO / SPI 设备
        if dev in INTEL_PLATFORM_CHIPSET_DEVS:
            lbl, url, ltype = _board_entry("芯片组 / Serial IO")
            q_cat = urllib.parse.quote_plus(short_id or device_name)
            return {
                "label": lbl,
                "url": url,
                "link_type": ltype,
                "secondary_links": [
                    {"label": "Intel 芯片组说明", "url": URL_INTEL_CHIPSET_DOC, "type": "doc_page"},
                    {"label": f"微软驱动目录搜索 ({short_id})", "url": f"https://www.catalog.update.microsoft.com/Search.aspx?q={q_cat}", "type": "search_page"},
                ],
                "next_step": (
                    f"该设备属于 {INTEL_PLATFORM_CHIPSET_DEVS[dev]}。"
                    f"建议先安装主板支持页中的 {os_hint} 芯片组驱动包，再点击「安装后复查」；"
                    "若复查仍报代码 28，再在主板支持页核对 Intel Serial IO 驱动或按完整硬件 ID 核实 INF。"
                ),
                "group_hint": f"主板芯片组 / Serial IO 候选（DEV_{dev}）",
                "target_vendor": board.manufacturer if board else "主板厂商 / Intel",
            }

        # 6d) 其他未知 Intel PCI 缺驱动/异常设备：保留待确认，提供主板支持页 + 精确硬件 ID 搜索
        if error_code != 0 or cls_up in ("SYSTEM", "UNKNOWN", "主板/PCI", "主板/系统设备"):
            lbl, url, ltype = _board_entry("待确认 · 按硬件ID核对")
            q_cat = urllib.parse.quote_plus(short_id or primary_full_id or device_name)
            return {
                "label": lbl,
                "url": url,
                "link_type": ltype,
                "secondary_links": [
                    {"label": f"微软驱动目录搜索 ({short_id or '硬件ID'})", "url": f"https://www.catalog.update.microsoft.com/Search.aspx?q={q_cat}", "type": "search_page"},
                    {"label": "Intel DSA 支持范围说明", "url": URL_INTEL_DSA_LIMIT, "type": "doc_page"},
                ],
                "next_step": (
                    f"该 Intel PCI 设备（{short_id or primary_full_id}）尚未精确映射单一驱动包，保留待确认。"
                    "请先安装主板芯片组驱动后复扫，若仍异常请复制下方完整硬件 ID 到主板支持页或微软驱动目录核对。"
                ),
                "group_hint": f"Intel PCI 待确认设备（{short_id or '未知ID'}）",
                "target_vendor": board.manufacturer if board else "Intel / 主板厂商",
            }

        # 6e) 普通正常运行的 Intel 网卡 / 蓝牙 / 核显
        return {
            "label": "Intel 官方下载中心",
            "url": "https://www.intel.cn/content/www/cn/zh/download-center/home.html",
            "link_type": "download_center",
            "secondary_links": [
                {"label": "Intel DSA 支持范围说明", "url": URL_INTEL_DSA_LIMIT, "type": "doc_page"},
            ],
            "next_step": "如需核对新版，请在 Intel 官方下载中心或主板支持页按型号查询（OEM 定制硬件优先主板支持页）。",
            "group_hint": "Intel 外设/控制器",
            "target_vendor": "Intel",
        }

    # 7) Realtek 声卡 / 网卡
    if ven == "10EC" or "VEN_10EC" in all_ids_up or "realtek" in mfg_low:
        q = urllib.parse.quote_plus(short_id or device_name)
        sec = [{"label": f"微软驱动目录搜索 ({short_id or 'Realtek'})", "url": f"https://www.catalog.update.microsoft.com/Search.aspx?q={q}", "type": "search_page"}]
        if board and board.support_url:
            lbl, url, ltype = _board_entry("板载声卡/网卡")
            return {
                "label": lbl,
                "url": url,
                "link_type": ltype,
                "secondary_links": sec,
                "next_step": "板载 Realtek 声卡/网卡优先在主板支持页核对匹配版本，亦可参考微软驱动目录。",
                "group_hint": "Realtek 板载设备",
                "target_vendor": board.manufacturer if board else "Realtek",
            }
        return {
            "label": "微软驱动目录搜索 (Realtek)",
            "url": f"https://www.catalog.update.microsoft.com/Search.aspx?q={q}",
            "link_type": "search_page",
            "secondary_links": [],
            "next_step": "请按硬件 ID 在微软官方驱动目录或主板官网核对适用版本。",
            "group_hint": "Realtek 设备",
            "target_vendor": "Realtek",
        }

    # 8) 兜底：有精确硬件 ID -> 微软驱动目录搜索页；否则主板支持页
    if short_id and ("PCI\\" in short_id or "USB\\" in short_id):
        q = urllib.parse.quote_plus(short_id)
        sec = []
        if board and board.support_url:
            sec.append({"label": f"主板入口 ({board.product})", "url": board.support_url, "type": board.support_url_type})
        return {
            "label": f"微软驱动目录搜索 ({short_id})",
            "url": f"https://www.catalog.update.microsoft.com/Search.aspx?q={q}",
            "link_type": "search_page",
            "secondary_links": sec,
            "next_step": f"请在搜索结果中核对完整硬件 ID（{primary_full_id}）与 {os_hint} 系统版本匹配后再下载。",
            "group_hint": "其他硬件设备",
            "target_vendor": manufacturer or "未知厂商",
        }

    if board and board.support_url:
        lbl, url, ltype = _board_entry("主板综合驱动")
        return {
            "label": lbl,
            "url": url,
            "link_type": ltype,
            "secondary_links": [],
            "next_step": "请按设备名称与硬件 ID 在主板官方页面核对驱动。",
            "group_hint": "系统设备",
            "target_vendor": board.manufacturer,
        }

    q = urllib.parse.quote_plus(device_name)
    return {
        "label": "微软官方驱动目录搜索",
        "url": f"https://www.catalog.update.microsoft.com/Search.aspx?q={q}",
        "link_type": "search_page",
        "secondary_links": [],
        "next_step": "在搜索页中核对设备型号与完整硬件 ID。",
        "group_hint": "常规设备",
        "target_vendor": manufacturer or "未知厂商",
    }


def resolve_driver_download(
    device_name: str,
    device_class: str,
    manufacturer: str,
    hardware_id: str,
    board: Optional[BoardInfo] = None,
) -> Tuple[str, str]:
    """向后兼容包装：返回 (download_label, download_url)。"""
    res = resolve_driver_support(
        device_name=device_name,
        device_class=device_class,
        manufacturer=manufacturer,
        hardware_ids=[hardware_id] if hardware_id else [],
        board=board,
    )
    return str(res["label"]), str(res["url"])


# ---------------- 统一外部入口打开与反馈 ---------------- #

def open_url_detailed(url: str, link_type_label: str = "") -> Tuple[bool, str]:
    """透传浏览器打开结果；禁止把打开网页标为已下载或已安装。"""
    clean_url = (url or "").strip()
    if not clean_url:
        return False, "目标链接为空，无法打开浏览器。"
    try:
        opened = bool(webbrowser.open(clean_url))
    except Exception as exc:
        return False, f"调用系统默认浏览器失败：{exc}。请点击「复制链接」手动在浏览器中打开。"
    if not opened:
        return False, "系统默认浏览器返回未成功响应（可能无默认浏览器关联或调用被拦截）。请点击「复制链接」手动打开。"
    type_tag = f"（{link_type_label}）" if link_type_label else ""
    return True, f"已请求默认浏览器打开目标网页{type_tag}，请在浏览器中确认页面是否成功加载（打开网页不等同于已下载或已安装）。"


def open_url(url: str) -> bool:
    ok, _ = open_url_detailed(url)
    return ok


def open_windows_graphics_settings_detailed() -> Tuple[bool, str]:
    try:
        os.startfile("ms-settings:display-advancedgraphics")
        return True, "已请求打开 Windows 图形设置。"
    except Exception as exc:
        return False, f"无法打开 Windows 图形设置：{exc}"


def open_windows_graphics_settings() -> None:
    open_windows_graphics_settings_detailed()


def open_device_manager_detailed() -> Tuple[bool, str]:
    try:
        subprocess.Popen(["mmc.exe", "devmgmt.msc"], creationflags=CREATE_NO_WINDOW)
        return True, "已请求打开 Windows 设备管理器。"
    except Exception as exc:
        return False, f"无法打开设备管理器：{exc}"


def open_device_manager() -> None:
    open_device_manager_detailed()


def open_windows_update_detailed() -> Tuple[bool, str]:
    try:
        os.startfile("ms-settings:windowsupdate")
        return True, "已请求打开 Windows 更新设置（如需检查驱动，请在页面中查看「查看可选更新 → 驱动程序更新」）。"
    except Exception as exc:
        return False, f"无法打开 Windows 更新：{exc}"


def open_windows_update() -> None:
    open_windows_update_detailed()


# ---------------- 官方驱动助手探测与 winget 严格校验 ---------------- #

def _find_uninstall_entry(keywords: Tuple[str, ...]) -> Tuple[bool, str, str]:
    """扫描 HKLM/HKCU Uninstall 注册表，返回 (found, display_version, install_location)。"""
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for root, sub in roots:
        try:
            with winreg.OpenKey(root, sub, 0, winreg.KEY_READ) as parent:
                idx = 0
                while True:
                    try:
                        name = winreg.EnumKey(parent, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(parent, name, 0, winreg.KEY_READ) as item:
                            dname, _ = winreg.QueryValueEx(item, "DisplayName")
                            low = str(dname or "").lower()
                            if any(kw in low for kw in keywords):
                                try:
                                    ver, _ = winreg.QueryValueEx(item, "DisplayVersion")
                                except OSError:
                                    ver = ""
                                try:
                                    loc, _ = winreg.QueryValueEx(item, "InstallLocation")
                                except OSError:
                                    loc = ""
                                return True, str(ver or "").strip(), str(loc or "").strip()
                    except OSError:
                        continue
        except OSError:
            continue
    return False, "", ""


def _is_service_running(service_names: Tuple[str, ...]) -> bool:
    for svc in service_names:
        try:
            s = psutil.win_service_get(svc)
            if s.status().lower() == "running":
                return True
        except Exception:
            continue
    return False


def detect_vendor_tool(tool_key: str) -> VendorToolStatus:
    """动态探测本机是否已安装 Intel 助手或 NVIDIA App，绝不写死本机状态。"""
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    localapp = os.environ.get("LOCALAPPDATA", "")

    if tool_key == "intel_dsa":
        found_reg, ver, loc = _find_uninstall_entry(("intel® driver & support assistant", "intel driver & support assistant", "intel(r) driver & support assistant"))
        svc_running = _is_service_running(("DSAService", "DSAUpdateService"))
        candidate_exes = [
            Path(loc) / "DSATray.exe" if loc else Path(),
            Path(pfx86) / "Intel" / "Driver and Support Assistant" / "DSATray.exe",
            Path(pf) / "Intel" / "Driver and Support Assistant" / "DSATray.exe",
        ]
        exe_found = next((str(p) for p in candidate_exes if str(p) and p.is_file()), "")
        installed = bool(found_reg or svc_running or exe_found)
        # Intel DSA 主入口通常是本地托盘程序或官方检测页（需要 DSAService 运行）
        launch_target = exe_found if exe_found else (URL_INTEL_DSA_DOWNLOAD if installed else "")
        launch_kind = "exe" if exe_found else ("url" if installed else "")
        note = (
            "注意：Intel 驱动与支持助手 (DSA) 主要用于部分 Intel 无线网卡/核显/通用组件，不提供主板芯片组 INF 驱动。"
        )
        return VendorToolStatus(
            key="intel_dsa",
            display_name="Intel 驱动助手",
            installed=installed,
            version=ver,
            launch_target=launch_target,
            launch_kind=launch_kind,
            service_running=svc_running,
            winget_id="Intel.IntelDriverAndSupportAssistant",
            official_url=URL_INTEL_DSA_DOWNLOAD,
            note=note,
        )

    if tool_key == "nvidia_app":
        found_reg, ver, loc = _find_uninstall_entry(("nvidia app",))
        candidate_exes = [
            Path(loc) / "CEF" / "NVIDIA App.exe" if loc else Path(),
            Path(pf) / "NVIDIA Corporation" / "NVIDIA App" / "CEF" / "NVIDIA App.exe",
            Path(pf) / "NVIDIA Corporation" / "NVIDIA app" / "CEF" / "NVIDIA App.exe",
            Path(localapp) / "NVIDIA Corporation" / "NVIDIA App" / "CEF" / "NVIDIA App.exe" if localapp else Path(),
        ]
        exe_found = next((str(p) for p in candidate_exes if str(p) and p.is_file()), "")
        installed = bool(found_reg or exe_found)
        return VendorToolStatus(
            key="nvidia_app",
            display_name="NVIDIA App",
            installed=installed,
            version=ver,
            launch_target=exe_found,
            launch_kind="exe" if exe_found else "",
            service_running=_is_service_running(("NVDisplay.ContainerLocalSystem", "NvContainerLocalSystem")),
            winget_id="Nvidia.NvidiaApp",
            official_url=URL_NVIDIA_APP_PAGE,
            note="用于管理 NVIDIA 独立显卡驱动（Game Ready / Studio）与图形设置。",
        )

    return VendorToolStatus(key=tool_key, display_name=tool_key)


def detect_all_vendor_tools() -> Dict[str, VendorToolStatus]:
    return {
        "intel_dsa": detect_vendor_tool("intel_dsa"),
        "nvidia_app": detect_vendor_tool("nvidia_app"),
    }


def launch_vendor_tool(tool: VendorToolStatus) -> Tuple[bool, str]:
    """优先直接打开已安装的官方应用，不再重复触发安装。"""
    if not tool.installed:
        return False, f"本机尚未安装 {tool.display_name}。"
    if tool.launch_kind == "exe" and tool.launch_target and Path(tool.launch_target).is_file():
        try:
            subprocess.Popen([tool.launch_target], creationflags=CREATE_NO_WINDOW)
            return True, f"已启动本机已安装的 {tool.display_name}（版本 {tool.version or '已检测'}）。"
        except Exception as exc:
            return False, f"启动 {tool.display_name} 失败：{exc}"
    if tool.key == "intel_dsa":
        ok, msg = open_url_detailed(URL_INTEL_DSA_DOWNLOAD, "Intel 助手检测页")
        if ok:
            return True, f"本机已安装 Intel 驱动助手（服务{'运行中' if tool.service_running else '未运行'}），{msg}"
        return False, msg
    if tool.official_url:
        return open_url_detailed(tool.official_url, f"{tool.display_name} 官网")
    return False, f"已检测到 {tool.display_name}，但未定位到可用启动程序路径，请在开始菜单手动打开。"


def install_official_driver_via_winget_detailed(
    pkg_id: str,
    label: str = "",
    official_url: str = "",
) -> Dict[str, Any]:
    """
    先校验 winget 软件源与精确包 ID，再执行安装。
    严格区分：already_installed / installed / cancelled / timeout / source_unavailable / package_not_found / failed。
    严禁仅凭输出包含“已安装”判定成功。
    """
    disp = label or pkg_id
    if not shutil.which("winget"):
        return {
            "status": "source_unavailable",
            "ok": False,
            "exit_code": -3,
            "message": f"当前系统未安装 winget 命令，无法自动获取 {disp}。",
            "detail": "请通过厂商官网直接下载。",
            "fallback_url": official_url,
        }

    # 1) 先用 winget show 精确校验包与源状态
    show_code, show_out, show_err, show_timeout = _run_silent_detailed(
        ["winget", "show", "--id", pkg_id, "--exact", "--source", "winget", "--accept-source-agreements"],
        timeout=35.0,
    )
    show_all = f"{show_out}\n{show_err}".strip()
    show_low = show_all.lower()
    if show_timeout:
        return {
            "status": "timeout",
            "ok": False,
            "exit_code": show_code,
            "message": f"查询 winget 软件源超时（{disp}），请检查网络或改用官网入口。",
            "detail": show_all[-320:],
            "fallback_url": official_url,
        }
    if show_code != 0:
        if (
            show_code == -1978335212
            or "no package found" in show_low
            or "找不到与输入条件匹配的程序包" in show_all
            or "no applicable" in show_low
        ):
            return {
                "status": "package_not_found",
                "ok": False,
                "exit_code": show_code,
                "message": f"当前本机 winget 软件源中未找到精确包 ID「{pkg_id}」，请改用官方网页获取 {disp}。",
                "detail": show_all[-320:],
                "fallback_url": official_url,
            }
        if (
            "source" in show_low
            or "源" in show_all
            or "network" in show_low
            or "internet" in show_low
            or "0x80072ee7" in show_low
            or "failed when searching source" in show_low
        ):
            return {
                "status": "source_unavailable",
                "ok": False,
                "exit_code": show_code,
                "message": f"winget 软件源当前不可用或更新失败（返回码 {show_code}），请改用官方入口。",
                "detail": show_all[-320:],
                "fallback_url": official_url,
            }
        return {
            "status": "failed",
            "ok": False,
            "exit_code": show_code,
            "message": f"校验软件包「{pkg_id}」失败（返回码 {show_code}）。",
            "detail": show_all[-320:],
            "fallback_url": official_url,
        }

    # 2) 校验通过后再调用 winget install
    cmd = [
        "winget",
        "install",
        "--id",
        pkg_id,
        "--exact",
        "--source",
        "winget",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]
    code, out, err, timed_out = _run_silent_detailed(cmd, timeout=180.0)
    combined = f"{out}\n{err}".strip()
    low = combined.lower()
    tail = "\n".join(line.strip() for line in combined.splitlines() if line.strip())[-360:]

    if timed_out:
        return {
            "status": "timeout",
            "ok": False,
            "exit_code": code,
            "message": f"{disp} 安装超时（超过 180 秒），若安装向导仍在运行请手动确认。",
            "detail": tail,
            "fallback_url": official_url,
        }

    # 精确区分 winget 官方 HRESULT 返回码
    # -1978335189 (0x8A15002B): APPINSTALLER_CLI_ERROR_UPDATE_NOT_APPLICABLE / 已安装最新版本
    # -1978335215 (0x8A150011) / 1223 / 1602: 用户取消安装或拒绝 UAC
    # -1978335212 (0x8A150014): 找不到包
    if code == 0:
        return {
            "status": "installed",
            "ok": True,
            "exit_code": 0,
            "message": f"{disp} 安装流程已完成（返回码 0）。",
            "detail": tail,
            "fallback_url": official_url,
        }
    if code == -1978335189:
        return {
            "status": "already_installed",
            "ok": True,
            "exit_code": code,
            "message": f"{disp} 在本机已安装且无可用更新（winget 返回码 {code}）。",
            "detail": tail,
            "fallback_url": official_url,
        }
    if code in (1223, 1602, -1978335215) or "cancelled" in low or "canceled" in low or "已取消" in combined:
        return {
            "status": "cancelled",
            "ok": False,
            "exit_code": code,
            "message": f"已取消安装 {disp}（返回码 {code}）。",
            "detail": tail,
            "fallback_url": official_url,
        }
    if code == -1978335212 or "no package found" in low or "找不到与输入条件匹配的程序包" in combined:
        return {
            "status": "package_not_found",
            "ok": False,
            "exit_code": code,
            "message": f"软件源中不存在包「{pkg_id}」（返回码 {code}），请改用官网下载。",
            "detail": tail,
            "fallback_url": official_url,
        }
    if "failed when searching source" in low or "源" in combined and "失败" in combined:
        return {
            "status": "source_unavailable",
            "ok": False,
            "exit_code": code,
            "message": f"winget 软件源访问失败（返回码 {code}），请改用官方网页获取。",
            "detail": tail,
            "fallback_url": official_url,
        }
    return {
        "status": "failed",
        "ok": False,
        "exit_code": code,
        "message": f"{disp} 安装未完成（返回码 {code}）。",
        "detail": tail,
        "fallback_url": official_url,
    }


def install_official_driver_via_winget(pkg_id: str, label: str = "") -> Tuple[bool, str]:
    res = install_official_driver_via_winget_detailed(pkg_id, label)
    msg = res["message"]
    if res.get("detail"):
        msg = f"{msg}\n{res['detail']}"
    return bool(res["ok"]), msg


# ---------------- 本地驱动安装包预检、受控安装与复查对比 ---------------- #

def inspect_local_driver_file(file_path: str) -> Dict[str, Any]:
    """
    安装前预检：读取文件信息、数字签名验证状态与发布者，用于向用户展示确认提示。
    """
    p = Path(file_path)
    if not p.exists() or not p.is_file():
        return {"exists": False, "error": f"找不到文件：{file_path}"}
    ext = p.suffix.lower()
    size_mb = p.stat().st_size / (1024 * 1024)
    info: Dict[str, Any] = {
        "exists": True,
        "path": str(p),
        "name": p.name,
        "ext": ext,
        "size_text": f"{size_mb:.2f} MB" if size_mb >= 1.0 else f"{p.stat().st_size / 1024.0:.1f} KB",
        "signature_status": "未验证",
        "publisher": "未知发布者",
        "is_signed_valid": False,
        "warning": "",
    }
    if ext == ".inf":
        info["signature_status"] = "INF 文本描述文件（导入时由 Windows 验证配套 .cat 数字签名）"
        info["publisher"] = "见配套 .cat 签名与 INF Provider 字段"
        return info

    # 使用 PowerShell Get-AuthenticodeSignature 校验 .exe / .msi 数字签名
    safe_path = str(p).replace("'", "''")
    ps = (
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        f"$s = Get-AuthenticodeSignature -LiteralPath '{safe_path}';"
        "[PSCustomObject]@{"
        "Status = [string]$s.Status;"
        "StatusMessage = [string]$s.StatusMessage;"
        "Subject = if ($s.SignerCertificate) { [string]$s.SignerCertificate.Subject } else { '' }"
        "} | ConvertTo-Json -Compress"
    )
    code, out, err, timed_out = _run_silent_detailed(["powershell", "-NoProfile", "-Command", ps], timeout=10.0)
    if code == 0 and out.strip():
        try:
            data = json.loads(out)
            st = str(data.get("Status") or "")
            subj = str(data.get("Subject") or "")
            cn_match = re.search(r"CN=([^,]+)", subj)
            info["publisher"] = cn_match.group(1).strip() if cn_match else (subj or "未签名 / 未知发布者")
            if st == "Valid":
                info["signature_status"] = "有效数字签名 (Valid)"
                info["is_signed_valid"] = True
            elif st == "NotSigned":
                info["signature_status"] = "无数字签名 (NotSigned)"
                info["warning"] = "该文件没有数字签名，请务必确认其来源为官方支持页！"
            else:
                info["signature_status"] = f"签名异常 ({st})"
                info["warning"] = str(data.get("StatusMessage") or "数字签名未通过验证，请谨慎运行。")
        except Exception:
            info["signature_status"] = "签名解析失败（仍可人工核对来源）"
    elif timed_out:
        info["signature_status"] = "签名检测超时"
    else:
        info["signature_status"] = f"无法验证签名（{err.strip()[:80] or '未知原因'}）"
    return info


def install_driver_file_detailed(file_path: str) -> Dict[str, Any]:
    """
    受控启动本地驱动安装：
    - .exe/.msi：仅返回 waiting_installer（绝不提前报修复成功）
    - .inf：通过 pnputil 导入并明确区分“INF 已导入存储区”与“目标设备实际绑定”，提示复查
    """
    p = Path(file_path)
    if not p.exists():
        return {"status": "failed", "ok": False, "message": f"找不到驱动文件：{file_path}", "needs_recheck": False}
    ext = p.suffix.lower()
    try:
        if ext in (".exe", ".msi"):
            os.startfile(str(p))
            return {
                "status": "waiting_installer",
                "ok": True,
                "message": (
                    f"已启动安装程序「{p.name}」，当前状态：等待安装完成。\n"
                    "请按官方安装向导完成操作；结束后请点击「安装后复查」核验设备错误码与驱动版本变化。"
                ),
                "needs_recheck": True,
            }
        if ext == ".inf":
            code, out, err, timed_out = _run_silent_detailed(
                ["pnputil.exe", "/add-driver", str(p), "/install"],
                timeout=45.0,
            )
            combined = f"{out}\n{err}".strip()
            if timed_out:
                return {
                    "status": "timeout",
                    "ok": False,
                    "message": f"pnputil 导入「{p.name}」超时，请在设备管理器或点击「安装后复查」核实。",
                    "needs_recheck": True,
                }
            if code == 3010:
                return {
                    "status": "reboot_required",
                    "ok": True,
                    "message": (
                        f"INF 驱动「{p.name}」已导入驱动存储区，系统返回代码 3010（需要重启电脑生效）。\n"
                        "重启后请点击「安装后复查」确认设备已实际绑定。"
                    ),
                    "needs_recheck": True,
                }
            if code == 0:
                return {
                    "status": "inf_imported",
                    "ok": True,
                    "message": (
                        f"INF 驱动「{p.name}」已导入 Windows 驱动存储区（pnputil 返回 0）。\n"
                        "注意：导入存储区不代表目标硬件一定完成绑定，请立即点击「安装后复查」核验设备错误码与版本。\n"
                        f"输出摘要：{combined[:240]}"
                    ),
                    "needs_recheck": True,
                }
            return {
                "status": "failed",
                "ok": False,
                "message": f"pnputil 导入失败（返回码 {code}，可能需要管理员权限）：\n{combined[:260]}",
                "needs_recheck": False,
            }
        return {"status": "failed", "ok": False, "message": "仅支持 .exe / .msi 安装包或 .inf 驱动描述文件。", "needs_recheck": False}
    except Exception as exc:
        return {"status": "failed", "ok": False, "message": f"启动驱动安装失败：{exc}", "needs_recheck": False}


def install_driver_file(file_path: str) -> Tuple[bool, str]:
    res = install_driver_file_detailed(file_path)
    return bool(res["ok"]), str(res["message"])


def compare_driver_recheck(
    before_items: List[DriverItem],
    after_items: List[DriverItem],
    after_scan_status: str = "ok",
    target_instance_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    按同一设备实例 ID（instance_id）对比安装前后的错误码和驱动版本，
    明确判定：fixed / reboot_required / still_error / version_updated / unchanged / unconfirmed。
    """
    checked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if after_scan_status in ("failed", "empty"):
        return {
            "checked_at": checked_at,
            "status": "unconfirmed",
            "summary": "本次复查扫描失败或结果为空，无法确认驱动是否安装成功，请重试扫描。",
            "changes": [],
            "fixed_count": 0,
            "still_error_count": 0,
            "reboot_required_count": 0,
            "version_updated_count": 0,
        }

    before_map = {(it.instance_id or f"{it.device_name}|{it.hardware_id}"): it for it in before_items}
    after_map = {(it.instance_id or f"{it.device_name}|{it.hardware_id}"): it for it in after_items}

    keys_to_check: List[str] = []
    if target_instance_id:
        keys_to_check = [target_instance_id]
    else:
        # 优先关注原本异常的设备 + 发生版本/状态变化的设备
        seen = set()
        for k, b in before_map.items():
            a = after_map.get(k)
            if b.error_code != 0 or (a and (a.error_code != b.error_code or a.driver_version != b.driver_version)):
                keys_to_check.append(k)
                seen.add(k)
        for k, a in after_map.items():
            if k not in seen and a.error_code != 0:
                keys_to_check.append(k)

    changes: List[Dict[str, Any]] = []
    fixed_cnt = 0
    still_err_cnt = 0
    reboot_cnt = 0
    ver_upd_cnt = 0

    for k in keys_to_check:
        b = before_map.get(k)
        a = after_map.get(k)
        if b and not a:
            changes.append({
                "instance_id": k,
                "device_name": b.device_name,
                "verdict": "unconfirmed",
                "verdict_label": "无法确认（复查中未出现该实例）",
                "before_code": b.error_code,
                "after_code": None,
                "before_version": b.driver_version,
                "after_version": "--",
            })
            continue
        if a and not b:
            verdict = "still_error" if a.error_code != 0 else "fixed"
            changes.append({
                "instance_id": k,
                "device_name": a.device_name,
                "verdict": verdict,
                "verdict_label": f"新检出异常（码 {a.error_code}）" if a.error_code != 0 else "新增正常设备",
                "before_code": None,
                "after_code": a.error_code,
                "before_version": "--",
                "after_version": a.driver_version,
            })
            if a.error_code != 0:
                still_err_cnt += 1
            continue
        assert b is not None and a is not None
        if a.error_code == 14:
            verdict = "reboot_required"
            v_lbl = f"待重启生效（码 {b.error_code} → 码 14）"
            reboot_cnt += 1
        elif b.error_code != 0 and a.error_code == 0:
            verdict = "fixed"
            v_lbl = f"已修复（码 {b.error_code} → 正常，版本 {a.driver_version}）"
            fixed_cnt += 1
        elif a.error_code != 0:
            verdict = "still_error"
            v_lbl = f"仍异常（码 {b.error_code} → 码 {a.error_code}，版本 {a.driver_version}）"
            still_err_cnt += 1
        elif a.driver_version != b.driver_version and a.driver_version != "--":
            verdict = "version_updated"
            v_lbl = f"版本已更新（{b.driver_version} → {a.driver_version}）"
            ver_upd_cnt += 1
        else:
            verdict = "unchanged"
            v_lbl = f"无变化（码 {a.error_code}，版本 {a.driver_version}）"
        changes.append({
            "instance_id": k,
            "device_name": a.device_name,
            "verdict": verdict,
            "verdict_label": v_lbl,
            "before_code": b.error_code,
            "after_code": a.error_code,
            "before_version": b.driver_version,
            "after_version": a.driver_version,
        })

    if not changes:
        summary = "复查完成：所检设备错误码与驱动版本均无变化。"
        overall = "unchanged"
    else:
        parts = []
        if fixed_cnt:
            parts.append(f"已修复 {fixed_cnt} 项")
        if reboot_cnt:
            parts.append(f"待重启 {reboot_cnt} 项")
        if ver_upd_cnt:
            parts.append(f"版本更新 {ver_upd_cnt} 项")
        if still_err_cnt:
            parts.append(f"仍异常 {still_err_cnt} 项")
        summary = "安装后复查完成：" + ("，".join(parts) if parts else "相关设备暂无变化") + "。"
        if reboot_cnt:
            overall = "reboot_required"
        elif fixed_cnt or ver_upd_cnt:
            overall = "fixed" if still_err_cnt == 0 else "partial_fixed"
        elif still_err_cnt:
            overall = "still_error"
        else:
            overall = "unchanged"

    return {
        "checked_at": checked_at,
        "status": overall,
        "summary": summary,
        "changes": changes,
        "fixed_count": fixed_cnt,
        "still_error_count": still_err_cnt,
        "reboot_required_count": reboot_cnt,
        "version_updated_count": ver_upd_cnt,
    }


# ---------------- 独立显卡实时遥测与 Windows 图形首选项 ---------------- #

class _NvmlUtilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _NvmlProcessInfoV2(ctypes.Structure):
    _fields_ = [
        ("pid", ctypes.c_uint),
        ("usedGpuMemory", ctypes.c_ulonglong),
        ("gpuInstanceId", ctypes.c_uint),
        ("computeInstanceId", ctypes.c_uint),
    ]


class _NvmlProcessInfoV1(ctypes.Structure):
    _fields_ = [
        ("pid", ctypes.c_uint),
        ("usedGpuMemory", ctypes.c_ulonglong),
    ]


class _NVMLDirectReader:
    """原生 ctypes 直连 nvml.dll：每次 GPU 遥测耗时 < 1 ms，彻底消除频繁拉起 nvidia-smi.exe 子进程。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._init_attempted = False
        self._lib: Any = None
        self._handle: Any = None
        self._name: str = ""
        self._exe_cache: Dict[int, str] = {}

    def _ensure_init(self) -> bool:
        if self._init_attempted:
            return self._lib is not None and self._handle is not None
        self._init_attempted = True
        for cand in (
            r"C:\Windows\System32\nvml.dll",
            r"C:\Program Files\NVIDIA Corporation\NVSMI\nvml.dll",
            "nvml.dll",
        ):
            try:
                lib = ctypes.WinDLL(cand)
                if lib.nvmlInit_v2() != 0:
                    continue
                handle = ctypes.c_void_p()
                if lib.nvmlDeviceGetHandleByIndex_v2(ctypes.c_uint(0), ctypes.byref(handle)) != 0:
                    try:
                        lib.nvmlShutdown()
                    except Exception:
                        pass
                    continue
                name_buf = ctypes.create_string_buffer(96)
                name = ""
                if lib.nvmlDeviceGetName(handle, name_buf, ctypes.c_uint(96)) == 0:
                    name = name_buf.value.decode("utf-8", errors="ignore").strip()
                self._lib = lib
                self._handle = handle
                self._name = name or "NVIDIA GPU"
                return True
            except Exception:
                continue
        return False

    def _collect_processes(self, fn_names: Tuple[str, ...]) -> Dict[int, Optional[float]]:
        out: Dict[int, Optional[float]] = {}
        lib = self._lib
        handle = self._handle
        for fn_name in fn_names:
            fn = getattr(lib, fn_name, None)
            if fn is None:
                continue
            use_v2 = fn_name.endswith("_v3") or fn_name.endswith("_v2")
            struct_cls = _NvmlProcessInfoV2 if use_v2 else _NvmlProcessInfoV1
            count = ctypes.c_uint(64)
            arr = (struct_cls * 64)()
            rc = fn(handle, ctypes.byref(count), arr)
            if rc == 7 and count.value > 0:  # NVML_ERROR_INSUFFICIENT_SIZE
                sz = min(int(count.value) + 8, 256)
                count = ctypes.c_uint(sz)
                arr = (struct_cls * sz)()
                rc = fn(handle, ctypes.byref(count), arr)
            if rc == 0:
                for i in range(min(int(count.value), len(arr))):
                    pid = int(arr[i].pid)
                    if pid <= 0:
                        continue
                    used_raw = int(arr[i].usedGpuMemory)
                    # NVML_VALUE_NOT_AVAILABLE = 0xFFFFFFFFFFFFFFFF
                    mem_mb = None if used_raw >= (1 << 62) else round(used_raw / (1024 ** 2), 1)
                    prev = out.get(pid)
                    if prev is None or (mem_mb is not None and mem_mb > prev):
                        out[pid] = mem_mb
                break
        return out

    def query(self, snap: GpuSnapshot, include_processes: bool = True) -> bool:
        with self._lock:
            if not self._ensure_init():
                return False
            lib = self._lib
            handle = self._handle
            try:
                snap.available = True
                snap.name = self._name

                util = _NvmlUtilization()
                if lib.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(util)) == 0:
                    snap.gpu_util = float(util.gpu)
                    snap.mem_util = float(util.memory)

                mem = _NvmlMemory()
                if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) == 0:
                    snap.mem_used_mb = round(mem.used / (1024 ** 2), 1)
                    snap.mem_total_mb = round(mem.total / (1024 ** 2), 1)

                temp = ctypes.c_uint(0)
                if lib.nvmlDeviceGetTemperature(handle, ctypes.c_uint(0), ctypes.byref(temp)) == 0:
                    snap.temp_c = float(temp.value)

                power_mw = ctypes.c_uint(0)
                if lib.nvmlDeviceGetPowerUsage(handle, ctypes.byref(power_mw)) == 0:
                    snap.power_w = round(power_mw.value / 1000.0, 1)

                pstate = ctypes.c_uint(0)
                if lib.nvmlDeviceGetPerformanceState(handle, ctypes.byref(pstate)) == 0:
                    snap.pstate = f"P{pstate.value}"

                if snap.gpu_util >= 25.0 or snap.power_w >= 65.0:
                    snap.active_state = "高性能运行中"
                elif snap.gpu_util >= 4.0 or snap.mem_used_mb >= 800.0 or snap.pstate in ("P0", "P2", "P3"):
                    snap.active_state = "活跃待命中"
                else:
                    snap.active_state = "低功耗节能"

                if include_processes:
                    pid_mem = self._collect_processes(
                        ("nvmlDeviceGetGraphicsRunningProcesses_v3", "nvmlDeviceGetGraphicsRunningProcesses_v2", "nvmlDeviceGetGraphicsRunningProcesses")
                    )
                    comp_mem = self._collect_processes(
                        ("nvmlDeviceGetComputeRunningProcesses_v3", "nvmlDeviceGetComputeRunningProcesses_v2", "nvmlDeviceGetComputeRunningProcesses")
                    )
                    for pid, mm in comp_mem.items():
                        prev = pid_mem.get(pid)
                        if prev is None or (mm is not None and mm > prev):
                            pid_mem[pid] = mm

                    live_cache: Dict[int, str] = {}
                    for pid, mem_mb in pid_mem.items():
                        real_path = self._exe_cache.get(pid, "")
                        if not real_path:
                            try:
                                real_path = psutil.Process(pid).exe() or ""
                            except Exception:
                                try:
                                    real_path = psutil.Process(pid).name() or ""
                                except Exception:
                                    real_path = ""
                        if real_path:
                            live_cache[pid] = real_path
                        snap.processes.append(
                            GpuProcessInfo(
                                pid=pid,
                                name=Path(real_path).name if real_path else f"PID {pid}",
                                exe_path=real_path,
                                used_mem_mb=mem_mb,
                            )
                        )
                    self._exe_cache = live_cache
                return True
            except Exception:
                return False


_NVML_READER = _NVMLDirectReader()
_HAGS_CACHE: Optional[bool] = None


def query_gpu_snapshot(include_adapters: bool = False) -> GpuSnapshot:
    """采集独立显卡实时状态（优先原生 nvml.dll 零子进程读取，不支持时自动回退 nvidia-smi）。"""
    global _HAGS_CACHE
    if _HAGS_CACHE is None:
        _HAGS_CACHE = get_hags_enabled()
    snap = GpuSnapshot(hags_enabled=_HAGS_CACHE)

    nvml_ok = _NVML_READER.query(snap, include_processes=True)
    if not nvml_ok:
        code, out = _run_silent(
            [
                "nvidia-smi",
                "--query-gpu=name,utilization.gpu,utilization.memory,memory.used,memory.total,temperature.gpu,power.draw,pstate",
                "--format=csv,noheader,nounits",
            ],
            timeout=4.0,
        )
        if code == 0 and out.strip():
            line = out.strip().splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 8:
                snap.available = True
                snap.name = parts[0]

                def _flt(s: str) -> float:
                    try:
                        return float(s)
                    except ValueError:
                        return 0.0

                snap.gpu_util = _flt(parts[1])
                snap.mem_util = _flt(parts[2])
                snap.mem_used_mb = _flt(parts[3])
                snap.mem_total_mb = _flt(parts[4])
                snap.temp_c = _flt(parts[5])
                snap.power_w = _flt(parts[6])
                snap.pstate = parts[7] or "--"

                if snap.gpu_util >= 25.0 or snap.power_w >= 65.0:
                    snap.active_state = "高性能运行中"
                elif snap.gpu_util >= 4.0 or snap.mem_used_mb >= 800.0 or snap.pstate in ("P0", "P2", "P3"):
                    snap.active_state = "活跃待命中"
                else:
                    snap.active_state = "低功耗节能"

            pcode, pout = _run_silent(
                [
                    "nvidia-smi",
                    "--query-compute-apps=pid,process_name,used_memory",
                    "--format=csv,noheader,nounits",
                ],
                timeout=4.0,
            )
            seen_pids = set()
            if pcode == 0 and pout.strip():
                for row in pout.strip().splitlines():
                    cols = [c.strip() for c in row.split(",")]
                    if len(cols) >= 2 and cols[0].isdigit():
                        pid = int(cols[0])
                        if pid in seen_pids:
                            continue
                        seen_pids.add(pid)
                        exe_path = cols[1]
                        mem_mb: Optional[float] = None
                        if len(cols) >= 3:
                            try:
                                mem_mb = float(cols[2])
                            except ValueError:
                                mem_mb = None
                        real_path = exe_path
                        try:
                            real_path = psutil.Process(pid).exe() or exe_path
                        except Exception:
                            pass
                        snap.processes.append(
                            GpuProcessInfo(
                                pid=pid,
                                name=Path(real_path).name if real_path else f"PID {pid}",
                                exe_path=real_path,
                                used_mem_mb=mem_mb,
                            )
                        )
        else:
            snap.error = "未检测到 nvidia-smi 或无 NVIDIA 独立显卡"

    if include_adapters:
        ps_cmd = (
            "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
            "Get-CimInstance Win32_VideoController | "
            "Select-Object Name,DriverVersion,DriverDate,Status,ConfigManagerErrorCode | "
            "ConvertTo-Json -Compress"
        )
        acode, aout = _run_silent(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            timeout=8.0,
        )
        if acode == 0 and aout.strip():
            try:
                data = json.loads(aout)
                if isinstance(data, dict):
                    data = [data]
                for item in data:
                    name = str(item.get("Name") or "未知显卡")
                    low = name.lower()
                    is_discrete = any(k in low for k in ("nvidia", "geforce", "rtx", "gtx", "radeon rx", "arc a"))
                    snap.adapters.append(
                        GpuAdapterInfo(
                            name=name,
                            driver_version=str(item.get("DriverVersion") or "--"),
                            driver_date=_format_cim_date(item.get("DriverDate")),
                            status=str(item.get("Status") or "未知"),
                            error_code=int(item.get("ConfigManagerErrorCode") or 0),
                            is_discrete=is_discrete,
                        )
                    )
            except Exception:
                pass

    return snap


def list_gpu_app_preferences() -> List[GpuAppPreference]:
    """读取 Windows 图形设置中已配置的应用 GPU 首选项。"""
    results: List[GpuAppPreference] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, GPU_PREF_REG_PATH, 0, winreg.KEY_READ) as key:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(key, idx)
                    idx += 1
                except OSError:
                    break
                if name == "DirectXUserGlobalSettings" or not isinstance(val, str):
                    continue
                mode = 0
                if "GpuPreference=2" in val:
                    mode = 2
                elif "GpuPreference=1" in val:
                    mode = 1
                results.append(
                    GpuAppPreference(
                        exe_path=name,
                        app_name=Path(name).name if name else name,
                        mode=mode,
                        raw_value=val,
                    )
                )
    except FileNotFoundError:
        pass
    except Exception:
        pass
    results.sort(key=lambda x: (-x.mode, x.app_name.lower()))
    return results


def set_gpu_app_preference(exe_path: str, mode: int) -> Tuple[bool, str]:
    """设置指定程序在 Windows 图形首选项中的 GPU 策略。"""
    norm_path = str(Path(exe_path))
    if mode in (1, 2) and not Path(norm_path).exists():
        return False, f"找不到可执行文件：{norm_path}"
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, GPU_PREF_REG_PATH) as key:
            if mode == 0:
                try:
                    winreg.DeleteValue(key, norm_path)
                except FileNotFoundError:
                    pass
                return True, f"已恢复「{Path(norm_path).name}」为系统自动选择 GPU"
            val = f"GpuPreference={int(mode)};"
            winreg.SetValueEx(key, norm_path, 0, winreg.REG_SZ, val)
            label = "独立显卡高性能" if mode == 2 else "节能模式"
            return True, f"已将「{Path(norm_path).name}」设为【{label}】，重启该软件后生效"
    except Exception as exc:
        return False, f"写入图形首选项失败：{exc}"


def discover_gpu_candidate_apps(gpu_snap: Optional[GpuSnapshot] = None) -> List[GpuCandidateApp]:
    """自动识别当前运行的「吃显卡/图形渲染受益软件」。"""
    prefs = {p.exe_path.lower(): p.mode for p in list_gpu_app_preferences()}
    gpu_paths = set()
    if gpu_snap and gpu_snap.processes:
        for gp in gpu_snap.processes:
            if gp.exe_path:
                gpu_paths.add(gp.exe_path.lower())

    candidates: Dict[str, GpuCandidateApp] = {}
    win_dir = os.environ.get("SystemRoot", r"C:\Windows").lower()

    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pname = (proc.info.get("name") or "").strip()
            if not pname:
                continue
            stem = Path(pname).stem.lower()
            exe = proc.exe()
            if not exe:
                continue
            exe_low = exe.lower()
            if exe_low.startswith(win_dir):
                continue
            if exe_low in candidates:
                continue

            if stem in GPU_BENEFIT_APPS:
                cn_name, cat, reason = GPU_BENEFIT_APPS[stem]
                candidates[exe_low] = GpuCandidateApp(
                    app_name=cn_name,
                    category=cat,
                    reason=reason,
                    exe_path=exe,
                    currently_on_gpu=(exe_low in gpu_paths),
                    pref_mode=prefs.get(exe_low, 0),
                )
            elif exe_low in gpu_paths:
                candidates[exe_low] = GpuCandidateApp(
                    app_name=Path(exe).stem,
                    category="当前活跃图形程序",
                    reason="该程序正在调用独立显卡，建议锁定高性能防止切屏降频卡顿",
                    exe_path=exe,
                    currently_on_gpu=True,
                    pref_mode=prefs.get(exe_low, 0),
                )
        except Exception:
            continue

    items = list(candidates.values())
    items.sort(key=lambda x: (x.pref_mode == 2, x.category, x.app_name.lower()))
    return items


def batch_set_gpu_high_performance(exe_paths: List[str]) -> Tuple[int, int]:
    ok_cnt = 0
    fail_cnt = 0
    seen = set()
    for p in exe_paths:
        low = p.lower()
        if low in seen:
            continue
        seen.add(low)
        ok, _ = set_gpu_app_preference(p, 2)
        if ok:
            ok_cnt += 1
        else:
            fail_cnt += 1
    return ok_cnt, fail_cnt


# ---------------- 设备驱动健康体检（按实例 ID 精确合并、不截断、显式状态） ---------------- #

def _normalize_id_list(val: Any) -> List[str]:
    if not val:
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    s = str(val).strip()
    return [s] if s else []


def build_driver_scan_result_from_payload(
    payload: Dict[str, Any],
    scan_time: Optional[str] = None,
    partial_warnings: Optional[List[str]] = None,
) -> Tuple[List[DriverItem], Dict[str, Any]]:
    """
    将 PowerShell CIM 采集的 JSON 负载解析为规范的 DriverItem 列表与摘要字典。
    独立成纯函数，便于实机运行与模拟数据单元测试。
    """
    now_str = scan_time or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    raw_board = payload.get("Board") or {}
    raw_os = payload.get("OS") or {}
    if not isinstance(raw_board, dict):
        raw_board = {}
    if not isinstance(raw_os, dict):
        raw_os = {}

    board = resolve_board_support(
        mfg=str(raw_board.get("Manufacturer") or "未知厂商"),
        product=str(raw_board.get("Product") or "未知主板"),
        version=str(raw_board.get("Version") or ""),
        os_caption=str(raw_os.get("Caption") or ""),
        os_build=str(raw_os.get("BuildNumber") or ""),
        os_arch=str(raw_os.get("OSArchitecture") or ""),
    )

    raw_errors = payload.get("Errors") or []
    if isinstance(raw_errors, dict):
        raw_errors = [raw_errors]
    raw_drivers = payload.get("Drivers") or []
    if isinstance(raw_drivers, dict):
        raw_drivers = [raw_drivers]

    # 按 InstanceId（DeviceID）建立签名驱动索引，用于补充版本/日期并防止重复计数
    driver_by_instance: Dict[str, Dict[str, Any]] = {}
    for d in raw_drivers:
        if not isinstance(d, dict):
            continue
        inst = str(d.get("InstanceId") or "").strip().upper()
        if inst and inst not in driver_by_instance:
            driver_by_instance[inst] = d

    class_cn = {
        "DISPLAY": "显卡显示",
        "NET": "网络适配器",
        "MEDIA": "音频设备",
        "BLUETOOTH": "蓝牙设备",
        "SCSIADAPTER": "存储控制器",
        "DISKDRIVE": "磁盘驱动器",
        "USB": "USB 控制器",
        "SYSTEM": "主板/系统设备",
        "KEYBOARD": "键盘",
        "MOUSE": "鼠标",
        "HIDCLASS": "人机接口",
        "PORTS": "端口",
        "UNKNOWN": "未知设备",
    }

    items: List[DriverItem] = []
    seen_instances: set = set()
    missing_cnt = 0
    other_err_cnt = 0
    ok_cnt = 0

    # 1) 先处理全部非 0 错误码设备（按 InstanceId 去重，不把同名不同实例合并！）
    for idx, e in enumerate(raw_errors):
        if not isinstance(e, dict):
            continue
        inst = str(e.get("InstanceId") or "").strip()
        inst_key = inst.upper() if inst else f"ERR_{idx}_{e.get('Name', '')}"
        if inst_key in seen_instances:
            continue
        seen_instances.add(inst_key)

        name = str(e.get("Name") or "未知设备").strip()
        ec = int(e.get("ErrorCode") or 0)
        cls_raw = str(e.get("Class") or "System").strip().upper()
        mfg = str(e.get("Manufacturer") or "未知").strip()
        hw_ids = _normalize_id_list(e.get("HardwareID") or e.get("HwId"))
        compat_ids = _normalize_id_list(e.get("CompatibleID"))

        # 如 Win32_PnPSignedDriver 里有同一实例，补齐版本/日期
        matched_drv = driver_by_instance.get(inst.upper()) if inst else None
        ver = str((matched_drv or {}).get("Version") or "--").strip() or "--"
        date_str = _format_cim_date((matched_drv or {}).get("Date")) if matched_drv else "--"
        if not hw_ids and matched_drv:
            hw_ids = _normalize_id_list(matched_drv.get("HwId"))

        reason = CM_ERROR_MAP.get(ec, f"错误码 {ec}")
        if ec == 28:
            dev_cat = "missing_driver"
            short_st = "缺驱动(码28)"
            full_st = f"缺少驱动程序：{reason}（代码 28）"
            sev = "error"
            missing_cnt += 1
        elif ec == 24:
            dev_cat = "device_error"
            short_st = "异常(码24)"
            full_st = f"设备异常：{reason}（代码 24，需单独检查连接/设备状态）"
            sev = "warn"
            other_err_cnt += 1
        elif ec == 14:
            dev_cat = "device_error"
            short_st = "待重启(码14)"
            full_st = f"待重启生效：{reason}（代码 14）"
            sev = "warn"
            other_err_cnt += 1
        elif ec == 22:
            dev_cat = "device_error"
            short_st = "已禁用(码22)"
            full_st = f"设备已禁用（代码 22）"
            sev = "warn"
            other_err_cnt += 1
        else:
            dev_cat = "device_error"
            short_st = f"异常(码{ec})"
            full_st = f"设备异常：{reason}（代码 {ec}）"
            sev = "error"
            other_err_cnt += 1

        sup = resolve_driver_support(
            device_name=name,
            device_class=cls_raw,
            manufacturer=mfg,
            hardware_ids=hw_ids,
            compatible_ids=compat_ids,
            board=board,
            error_code=ec,
            instance_id=inst,
        )
        short_id = _short_hw_id(hw_ids[0]) if hw_ids else (_short_hw_id(inst) if inst else "")
        items.append(
            DriverItem(
                device_name=name,
                device_class=class_cn.get(cls_raw, cls_raw),
                status_label=full_st,
                error_code=ec,
                driver_version=ver,
                driver_date=date_str,
                manufacturer=mfg,
                severity=sev,
                hardware_id=short_id,
                download_label=str(sup["label"]),
                download_url=str(sup["url"]),
                instance_id=inst,
                full_hardware_ids=hw_ids,
                compatible_ids=compat_ids,
                device_status_category=dev_cat,
                short_status=short_st,
                update_status="not_checked",
                update_status_label="未检查",
                link_type=str(sup["link_type"]),
                link_type_label=LINK_TYPE_LABELS.get(str(sup["link_type"]), "支持链接"),
                secondary_links=list(sup.get("secondary_links") or []),
                next_step=str(sup.get("next_step") or ""),
                device_group_hint=str(sup.get("group_hint") or ""),
                target_vendor=str(sup.get("target_vendor") or mfg),
            )
        )

    # 2) 处理正常运行的已签名驱动（不截断前 80 条，按 InstanceId 合并避免误合并同名设备）
    for idx, d in enumerate(raw_drivers):
        if not isinstance(d, dict):
            continue
        name = str(d.get("Name") or "").strip()
        if not name:
            continue
        inst = str(d.get("InstanceId") or "").strip()
        inst_key = inst.upper() if inst else f"DRV_{idx}_{name.lower()}"
        if inst_key in seen_instances:
            continue
        seen_instances.add(inst_key)

        cls_raw = str(d.get("Class") or "SYSTEM").strip().upper()
        date_str = _format_cim_date(d.get("Date"))
        ver = str(d.get("Version") or "--").strip() or "--"
        mfg = str(d.get("Manufacturer") or "未知").strip()
        hw_ids = _normalize_id_list(d.get("HardwareID") or d.get("HwId"))
        compat_ids = _normalize_id_list(d.get("CompatibleID"))

        # 设备状态与更新状态彻底解耦：日期只作参考，绝不凭日期直接标“建议更新”
        age = _driver_age_years(date_str)
        date_note = f"（驱动日期 {date_str}，仅供参考）" if date_str != "--" and age >= 2.0 else ""
        sup = resolve_driver_support(
            device_name=name,
            device_class=cls_raw,
            manufacturer=mfg,
            hardware_ids=hw_ids,
            compatible_ids=compat_ids,
            board=board,
            error_code=0,
            instance_id=inst,
        )
        short_id = _short_hw_id(hw_ids[0]) if hw_ids else (_short_hw_id(inst) if inst else "")
        items.append(
            DriverItem(
                device_name=name,
                device_class=class_cn.get(cls_raw, cls_raw),
                status_label=f"运行正常{date_note}",
                error_code=0,
                driver_version=ver,
                driver_date=date_str,
                manufacturer=mfg,
                severity="ok",
                hardware_id=short_id,
                download_label=str(sup["label"]),
                download_url=str(sup["url"]),
                instance_id=inst,
                full_hardware_ids=hw_ids,
                compatible_ids=compat_ids,
                device_status_category="ok",
                short_status="正常",
                update_status="not_checked",
                update_status_label="未检查",
                link_type=str(sup["link_type"]),
                link_type_label=LINK_TYPE_LABELS.get(str(sup["link_type"]), "支持链接"),
                secondary_links=list(sup.get("secondary_links") or []),
                next_step=str(sup.get("next_step") or ""),
                device_group_hint=str(sup.get("group_hint") or ""),
                target_vendor=str(sup.get("target_vendor") or mfg),
            )
        )
        ok_cnt += 1

    # 排序：缺驱动(码28) 最前 -> 其他异常(码24等) -> 正常运行（显卡/网卡/音频/蓝牙优先）
    cat_order = {"missing_driver": 0, "device_error": 1, "ok": 2}
    class_priority = {
        "显卡显示": 1,
        "网络适配器": 2,
        "音频设备": 3,
        "蓝牙设备": 4,
        "存储控制器": 5,
        "磁盘驱动器": 6,
    }
    items.sort(
        key=lambda x: (
            cat_order.get(x.device_status_category, 3),
            class_priority.get(x.device_class, 9),
            x.device_name.lower(),
            x.instance_id.lower(),
        )
    )

    warnings = list(partial_warnings or [])
    if not items:
        scan_status = "empty"
        scan_error = "扫描未返回任何有效设备记录（可能是权限受限或 WMI/CIM 服务异常），请重试或查看设备管理器。"
    elif warnings:
        scan_status = "partial"
        scan_error = "；".join(warnings)
    else:
        scan_status = "ok"
        scan_error = ""

    os_display = " ".join(x for x in (board.os_caption, board.os_arch, f"Build {board.os_build}" if board.os_build else "") if x).strip()
    summary: Dict[str, Any] = {
        "scan_status": scan_status,  # "ok" | "partial" | "empty" | "failed"
        "scan_error": scan_error,
        "scan_time": now_str,
        "total": len(items),
        "missing_driver_count": missing_cnt,
        "other_error_count": other_err_cnt,
        "errors": missing_cnt + other_err_cnt,  # 兼容旧键：总异常数
        "outdated": 0,  # 不再按日期伪造可更新数
        "update_available_count": 0,
        "update_checked": False,
        "update_source": "",
        "update_checked_at": "",
        "ok": ok_cnt,
        "board_mfg": board.manufacturer,
        "board_product": board.product,
        "board_version": board.version,
        "board_os": os_display,
        "board_url": board.support_url,
        "board_url_type": board.support_url_type,
        "board_url_type_label": LINK_TYPE_LABELS.get(board.support_url_type, "支持页"),
        "board_match_status": board.support_match_status,
        "board_note": board.support_note,
        "board_fallback_url": board.fallback_url,
    }
    return items, summary


def scan_device_drivers() -> Tuple[List[DriverItem], Dict[str, Any]]:
    """
    只读扫描本机主板（含版本与 OS，不读取序列号）、全部异常设备与核心驱动。
    去掉 80 条截断，按实例 ID 精确合并，显式区分扫描成功/部分成功/空结果/失败。
    """
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ps_script = r"""
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$warns = @()

$board = $null
try {
    $board = Get-CimInstance Win32_BaseBoard -ErrorAction Stop | Select-Object -First 1 Manufacturer, Product, Version
} catch {
    $warns += ("主板信息读取失败: " + $_.Exception.Message)
}

$osInfo = $null
try {
    $osInfo = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop | Select-Object -First 1 Caption, BuildNumber, OSArchitecture
} catch {
    $warns += ("系统版本读取失败: " + $_.Exception.Message)
}

$errDevs = @()
try {
    $errDevs = @(Get-CimInstance Win32_PnPEntity -ErrorAction Stop | Where-Object { $_.ConfigManagerErrorCode -ne 0 } | ForEach-Object {
        [PSCustomObject]@{
            InstanceId = if ($_.DeviceID) { [string]$_.DeviceID } else { '' }
            Name = $_.Name
            Class = if ($_.PNPClass) { $_.PNPClass } else { 'System' }
            ErrorCode = [int]$_.ConfigManagerErrorCode
            Manufacturer = if ($_.Manufacturer) { $_.Manufacturer } else { '未知' }
            HardwareID = if ($_.HardwareID) { @($_.HardwareID) } else { @() }
            CompatibleID = if ($_.CompatibleID) { @($_.CompatibleID) } else { @() }
        }
    })
} catch {
    $warns += ("异常设备读取失败: " + $_.Exception.Message)
}

$wantedClasses = @('DISPLAY','NET','MEDIA','Bluetooth','SCSIAdapter','DiskDrive','USB','System','Keyboard','HIDClass')
$drivers = @()
try {
    $drivers = @(Get-CimInstance Win32_PnPSignedDriver -ErrorAction Stop | Where-Object {
        $_.DeviceName -and ($_.DeviceClass -in $wantedClasses) -and
        ($_.DeviceName -notmatch 'WAN Miniport|Hyper-V Virtual|NDIS Virtual|Redirector Bus|Software Device Enumerator')
    } | ForEach-Object {
        [PSCustomObject]@{
            InstanceId = if ($_.DeviceID) { [string]$_.DeviceID } else { '' }
            Name = $_.DeviceName
            Class = $_.DeviceClass
            Version = if ($_.DriverVersion) { $_.DriverVersion } else { '--' }
            Date = $_.DriverDate
            Manufacturer = if ($_.Manufacturer) { $_.Manufacturer } else { '未知' }
            HwId = if ($_.HardWareID) { [string]$_.HardWareID } else { '' }
        }
    })
} catch {
    $warns += ("签名驱动读取失败: " + $_.Exception.Message)
}

[PSCustomObject]@{
    Board = $board
    OS = $osInfo
    Errors = $errDevs
    Drivers = $drivers
    Warnings = $warns
} | ConvertTo-Json -Depth 5 -Compress
"""
    code, out, err, timed_out = _run_silent_detailed(
        ["powershell", "-NoProfile", "-Command", ps_script],
        timeout=25.0,
    )

    def _fail_summary(err_msg: str) -> Dict[str, Any]:
        return {
            "scan_status": "failed",
            "scan_error": err_msg,
            "scan_time": now_str,
            "total": 0,
            "missing_driver_count": 0,
            "other_error_count": 0,
            "errors": 0,
            "outdated": 0,
            "update_available_count": 0,
            "update_checked": False,
            "update_source": "",
            "update_checked_at": "",
            "ok": 0,
            "board_mfg": "未知厂商",
            "board_product": "未知主板",
            "board_version": "",
            "board_os": "",
            "board_url": "",
            "board_url_type": "none",
            "board_url_type_label": "无外部链接",
            "board_match_status": "fallback",
            "board_note": "",
            "board_fallback_url": "",
        }

    if timed_out:
        return [], _fail_summary("设备驱动扫描超时（PowerShell CIM 查询超过 25 秒），请稍后重试。")
    if code != 0 and not out.strip():
        detail = err.strip()[:220] or f"退出码 {code}"
        return [], _fail_summary(f"设备驱动扫描失败（{detail}）。")
    if not out.strip():
        return [], _fail_summary("设备驱动扫描未返回数据，请检查 WMI/CIM 服务状态。")

    # 防止 PowerShell 偶发前置噪音行破坏 JSON 解析：截取首尾花括号
    json_text = out.strip()
    start_idx = json_text.find("{")
    end_idx = json_text.rfind("}")
    if start_idx >= 0 and end_idx > start_idx:
        json_text = json_text[start_idx : end_idx + 1]

    try:
        payload = json.loads(json_text)
    except Exception as exc:
        return [], _fail_summary(f"设备扫描返回无效 JSON：{exc}")

    if not isinstance(payload, dict):
        return [], _fail_summary("设备扫描返回结构异常。")

    raw_warns = payload.get("Warnings") or []
    if isinstance(raw_warns, str):
        raw_warns = [raw_warns]
    warns = [str(w).strip() for w in raw_warns if str(w).strip()]
    if err.strip():
        warns.append(f"PowerShell 警告：{err.strip()[:160]}")

    return build_driver_scan_result_from_payload(payload, scan_time=now_str, partial_warnings=warns)


# ---------------- Windows Update Agent 只读驱动更新核验 ---------------- #

def check_windows_update_drivers(items: List[DriverItem]) -> Dict[str, Any]:
    """
    通过 Windows Update Agent COM 接口只读查询未安装的驱动更新（IsInstalled=0 and Type='Driver'）。
    仅查询不安装；按硬件 ID 与设备名核对匹配，明确区分查询成功/无匹配/失败/超时。
    """
    checked_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ps_script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$session = New-Object -ComObject Microsoft.Update.Session
$searcher = $session.CreateUpdateSearcher()
$result = $searcher.Search("IsInstalled=0 and Type='Driver' and IsHidden=0")
$list = @()
foreach ($u in $result.Updates) {
    $list += [PSCustomObject]@{
        Title = [string]$u.Title
        DriverClass = [string]$u.DriverClass
        DriverHardwareID = [string]$u.DriverHardwareID
        DriverManufacturer = [string]$u.DriverManufacturer
        DriverModel = [string]$u.DriverModel
        DriverProvider = [string]$u.DriverProvider
        DriverVerDate = if ($u.DriverVerDate) { $u.DriverVerDate.ToString('yyyy-MM-dd') } else { '' }
    }
}
[PSCustomObject]@{
    Count = $list.Count
    Updates = $list
} | ConvertTo-Json -Depth 4 -Compress
"""
    code, out, err, timed_out = _run_silent_detailed(
        ["powershell", "-NoProfile", "-Command", ps_script],
        timeout=45.0,
    )
    if timed_out:
        return {
            "status": "check_failed",
            "source": "Windows Update",
            "checked_at": checked_at,
            "message": "Windows Update 驱动更新检查超时（可能网络受限或更新服务繁忙），可改用系统「Windows 更新 → 可选更新」手动核实。",
            "matched_instances": {},
            "raw_updates": [],
        }
    if code != 0 or not out.strip():
        reason = err.strip()[:220] or out.strip()[:160] or f"退出码 {code}"
        return {
            "status": "check_failed",
            "source": "Windows Update",
            "checked_at": checked_at,
            "message": f"Windows Update 驱动检查失败（{reason}）。常见原因为无网络或 Windows Update 服务未启用。",
            "matched_instances": {},
            "raw_updates": [],
        }

    json_text = out.strip()
    s_idx = json_text.find("{")
    e_idx = json_text.rfind("}")
    if s_idx >= 0 and e_idx > s_idx:
        json_text = json_text[s_idx : e_idx + 1]
    try:
        data = json.loads(json_text)
    except Exception as exc:
        return {
            "status": "check_failed",
            "source": "Windows Update",
            "checked_at": checked_at,
            "message": f"Windows Update 返回解析失败：{exc}",
            "matched_instances": {},
            "raw_updates": [],
        }

    updates = data.get("Updates") or []
    if isinstance(updates, dict):
        updates = [updates]

    matched_instances: Dict[str, Dict[str, str]] = {}
    for it in items:
        inst_key = it.instance_id or f"{it.device_name}|{it.hardware_id}"
        hw_set = {h.upper() for h in it.full_hardware_ids if h}
        if it.hardware_id:
            hw_set.add(it.hardware_id.upper())
        for u in updates:
            uhw = str(u.get("DriverHardwareID") or "").strip().upper()
            umodel = str(u.get("DriverModel") or "").strip().lower()
            utitle = str(u.get("Title") or "").strip()
            matched = False
            if uhw and (uhw in hw_set or any(uhw in h or h in uhw for h in hw_set if len(h) >= 12)):
                matched = True
            elif umodel and umodel == it.device_name.lower():
                matched = True
            if matched:
                matched_instances[inst_key] = {
                    "title": utitle,
                    "hardware_id": uhw,
                    "provider": str(u.get("DriverProvider") or u.get("DriverManufacturer") or ""),
                    "date": str(u.get("DriverVerDate") or ""),
                }
                break

    if matched_instances:
        msg = (
            f"Windows Update 检查完成（{checked_at}）：发现 {len(matched_instances)} 项匹配的可选驱动更新"
            "（仅检查不自动安装，请在 Windows 更新 → 可选更新中确认后安装）。"
        )
        st = "update_available"
    elif updates:
        msg = (
            f"Windows Update 检查完成（{checked_at}）：系统队列有 {len(updates)} 项待装驱动，但未精确匹配当前列表硬件 ID，"
            "建议打开 Windows 更新 → 可选更新人工核对。"
        )
        st = "up_to_date"
    else:
        msg = (
            f"Windows Update 检查完成（{checked_at}）：该来源未发现匹配的驱动更新"
            "（无结果仅代表 Windows Update 未推送，主板芯片组等请以主板官网为准）。"
        )
        st = "up_to_date"

    return {
        "status": st,
        "source": "Windows Update",
        "checked_at": checked_at,
        "message": msg,
        "matched_instances": matched_instances,
        "raw_updates": updates,
    }
