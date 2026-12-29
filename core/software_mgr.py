"""轻盾管家 · 轻量软件更新 / 卸载去残留 / 文件占用解锁 / 硬盘健康度引擎

借鉴开源项目精华（UniGetUI + BCUninstaller + System Informer），同时坚持零第三方重型依赖：
1. 软件更新检测与静默升级：复用系统内置 winget；
2. 软件卸载与残留清理：纯 winreg 读已装软件 + 安全扫描 AppData/ProgramData 残留并移入回收站；
3. 文件占用解锁器：ctypes 直连 Windows 原生 rstrtmgr.dll（Restart Manager API）精准定位锁文件进程；
4. 硬盘健康度与温度：原生 Storage WMI（Get-PhysicalDisk + Get-StorageReliabilityCounter），无需重型 .NET DLL。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import shutil
import subprocess
import winreg
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# ---------------- 数据模型 ---------------- #

@dataclass
class UpgradableApp:
    name: str
    app_id: str
    current_version: str
    available_version: str
    source: str = "winget"


@dataclass
class InstalledApp:
    name: str
    publisher: str
    version: str
    install_location: str
    uninstall_string: str
    size_mb: float
    install_date: str = ""
    quiet_uninstall: str = ""


@dataclass
class LeftoverItem:
    path: str
    size_mb: float
    location_tag: str
    reason: str


@dataclass
class DiskHealthInfo:
    friendly_name: str
    media_type: str
    health_status: str
    operational_status: str
    size_gb: float
    temperature_c: Optional[int] = None
    wear_pct: Optional[int] = None
    power_on_hours: Optional[int] = None
    read_errors: Optional[int] = None
    bus_type: str = ""


# 严禁触碰的系统/大厂共享根目录（避免卸载残留误扫）
_PROTECTED_DIR_NAMES = {
    "windows", "microsoft", "system32", "syswow64", "common files", "windowsapps",
    "program files", "program files (x86)", "programdata", "users", "temp", "tmp",
    "nvidia", "nvidia corporation", "intel", "amd", "realtek", "packages", "default",
    "public", "local", "locallow", "roaming", "cache", "caches", "logs", "python",
    "git", "nodejs", "npm", "pip", "google", "mozilla", "tencent", "alibaba", "bytedance",
    "liteguard",
}


def _run_hidden(cmd: List[str], timeout: float = 45.0) -> Tuple[int, str, str, bool]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=creationflags)
        out = ""
        for enc in ("utf-8", "gbk", "mbcs"):
            try:
                out = p.stdout.decode(enc)
                break
            except Exception:
                continue
        else:
            out = p.stdout.decode("utf-8", errors="ignore")
        err = p.stderr.decode("utf-8", errors="ignore")
        return p.returncode, out, err, False
    except subprocess.TimeoutExpired:
        return -1, "", "执行超时", True
    except Exception as exc:
        return -2, "", str(exc), False


def _dir_size_mb(path: Path, max_files: int = 8000) -> float:
    total = 0
    cnt = 0
    try:
        for root, _dirs, files in os.walk(path):
            for fn in files:
                cnt += 1
                if cnt > max_files:
                    return round(total / (1024 * 1024), 2)
                try:
                    total += (Path(root) / fn).stat().st_size
                except OSError:
                    pass
    except OSError:
        return 0.0
    return round(total / (1024 * 1024), 2)


# ---------------- 1. 软件更新检测与静默升级（UniGetUI 思路） ---------------- #

def _parse_winget_upgrade_output(raw_text: str) -> List[UpgradableApp]:
    """兼容中英文表头及 Unicode 宽字符列偏移的 winget upgrade 输出解析。"""
    apps: List[UpgradableApp] = []
    lines = [l.rstrip("\r\n") for l in (raw_text or "").splitlines()]
    sep_idx = -1
    for i, line in enumerate(lines):
        if re.match(r"^-{20,}\s*$", line.strip()):
            sep_idx = i
            break
    if sep_idx < 0:
        return apps

    for line in lines[sep_idx + 1 :]:
        s = line.strip()
        if not s:
            continue
        # 跳过底部汇总行（例如 "12 个升级可用" / "upgrades available"）
        if re.search(r"(升级可用|upgrades available|软件包具有无法确定|package\(s\) have version)", s, re.I):
            break
        # winget 行通常末尾三~四列为：<ID> <当前版本> <可用版本> [源(winget)]
        # 用 2 个及以上空格切分，避免软件名中的单空格干扰
        cols = re.split(r"\s{2,}", s)
        if len(cols) >= 5:
            name, app_id, cur_v, avail_v, src = cols[0], cols[1], cols[2], cols[3], cols[4]
        elif len(cols) == 4:
            name, app_id, cur_v, avail_v = cols[0], cols[1], cols[2], cols[3]
            src = "winget"
        else:
            # 兜底：部分宽名挤掉了列间双空格，从右往左正则提取
            m = re.match(r"^(.+?)\s+([A-Za-z0-9][A-Za-z0-9._-]+\.[A-Za-z0-9._-]+)\s+(\S+)\s+(\S+)(?:\s+(winget|msstore))?$", s)
            if not m:
                continue
            name, app_id, cur_v, avail_v, src = m.group(1), m.group(2), m.group(3), m.group(4), (m.group(5) or "winget")

        if not app_id or " " in app_id or len(app_id) < 3:
            continue
        apps.append(
            UpgradableApp(
                name=name.strip(),
                app_id=app_id.strip(),
                current_version=cur_v.strip(),
                available_version=avail_v.strip(),
                source=(src or "winget").strip(),
            )
        )
    return apps


def list_upgradable_apps(timeout: float = 40.0) -> Dict[str, Any]:
    """检测本机可通过 winget 一键静默升级的软件列表。"""
    if not shutil.which("winget"):
        return {
            "ok": False,
            "apps": [],
            "message": "系统未安装 winget（Windows 应用安装程序），无法自动检测软件更新。",
        }
    code, out, err, timed_out = _run_hidden(
        ["winget", "upgrade", "--accept-source-agreements", "--disable-interactivity"],
        timeout=timeout,
    )
    if timed_out:
        return {"ok": False, "apps": [], "message": "检测软件更新超时，请检查网络连接后重试。"}
    apps = _parse_winget_upgrade_output(out)
    if apps:
        return {
            "ok": True,
            "apps": apps,
            "message": f"检测到 {len(apps)} 款可静默升级的软件（来源：微软 winget 官方源）。",
        }
    combined = f"{out}\n{err}"
    if code == 0 or "未找到" in combined or "No installed package" in combined or "No applicable upgrade" in combined:
        return {"ok": True, "apps": [], "message": "当前已安装软件均已是最新版本，无需升级。"}
    return {
        "ok": False,
        "apps": [],
        "message": f"检测软件更新失败（返回码 {code}）：{combined.strip()[-180:]}",
    }


def upgrade_app_via_winget(app_id: str, name: str = "", timeout: float = 240.0) -> Dict[str, Any]:
    """通过 winget 静默升级指定软件。"""
    if not shutil.which("winget"):
        return {"ok": False, "message": "系统未安装 winget。"}
    disp = name or app_id
    cmd = [
        "winget", "upgrade",
        "--id", app_id,
        "--exact",
        "--silent",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]
    code, out, err, timed_out = _run_hidden(cmd, timeout=timeout)
    if timed_out:
        return {"ok": False, "message": f"升级「{disp}」超时（超过 {int(timeout)} 秒）。"}
    if code == 0:
        return {"ok": True, "message": f"「{disp}」已静默升级完成。"}
    if code == -1978335189:
        return {"ok": True, "message": f"「{disp}」当前已是最新版本。"}
    tail = (err or out).strip().splitlines()[-1] if (err or out).strip() else f"返回码 {code}"
    return {"ok": False, "message": f"升级「{disp}」失败（{tail[:140]}）。"}


# ---------------- 2. 已安装软件列表与卸载后残留清理（BCUninstaller 思路） ---------------- #

def list_installed_apps() -> List[InstalledApp]:
    """纯 winreg 极速读取本机已安装软件列表（去重并过滤系统补丁组件）。"""
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    seen = set()
    apps: List[InstalledApp] = []

    def _get_val(key, name: str, default: Any = "") -> Any:
        try:
            v, _ = winreg.QueryValueEx(key, name)
            return v
        except OSError:
            return default

    for hive, sub in roots:
        try:
            root_key = winreg.OpenKey(hive, sub)
        except OSError:
            continue
        with root_key:
            idx = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root_key, idx)
                    idx += 1
                except OSError:
                    break
                try:
                    with winreg.OpenKey(root_key, sub_name) as sk:
                        if _get_val(sk, "SystemComponent", 0) == 1:
                            continue
                        if _get_val(sk, "ParentKeyName", ""):
                            continue
                        disp = str(_get_val(sk, "DisplayName", "") or "").strip()
                        uninst = str(_get_val(sk, "UninstallString", "") or "").strip()
                        if not disp or not uninst:
                            continue
                        dedup_key = disp.lower()
                        if dedup_key in seen:
                            continue
                        seen.add(dedup_key)
                        pub = str(_get_val(sk, "Publisher", "") or "").strip()
                        ver = str(_get_val(sk, "DisplayVersion", "") or "").strip()
                        loc = str(_get_val(sk, "InstallLocation", "") or "").strip().strip('"')
                        quiet = str(_get_val(sk, "QuietUninstallString", "") or "").strip()
                        dt = str(_get_val(sk, "InstallDate", "") or "").strip()
                        est_kb = _get_val(sk, "EstimatedSize", 0)
                        size_mb = round(float(est_kb) / 1024.0, 1) if isinstance(est_kb, (int, float)) and est_kb > 0 else 0.0
                        apps.append(
                            InstalledApp(
                                name=disp,
                                publisher=pub,
                                version=ver,
                                install_location=loc,
                                uninstall_string=uninst,
                                size_mb=size_mb,
                                install_date=dt,
                                quiet_uninstall=quiet,
                            )
                        )
                except OSError:
                    continue

    apps.sort(key=lambda a: (a.size_mb, a.name.lower()), reverse=True)
    return apps


def launch_app_uninstaller(app: InstalledApp) -> Tuple[bool, str]:
    """启动软件自带卸载向导（Windows 下使用 shell=False 直接走 CreateProcessW，杜绝 cmd.exe shell 注入）。"""
    cmd_str = os.path.expandvars((app.uninstall_string or "").strip())
    if not cmd_str:
        return False, "该软件未提供卸载命令。"
    # 拒绝包含明显命令串联元字符的异常卸载字符串
    if any(tok in cmd_str for tok in ("&&", "||", "|", "\n", "\r")):
        return False, "检测到卸载命令包含异常连接符，为安全起见已阻止执行，请在系统「设置 → 应用」中卸载。"
    try:
        subprocess.Popen(cmd_str, shell=False)
        return True, f"已启动「{app.name}」的卸载程序。卸载完成后，请点击「扫描卸载残留」清理遗留文件。"
    except Exception as exc:
        return False, f"启动卸载程序失败：{exc}"


def _build_match_tokens(app_name: str, publisher: str = "") -> List[str]:
    """提取安全、高区分度的软件名匹配词（避免过短词误匹配）。"""
    raw = re.sub(r"\(.*?\)|\[.*?\]|v?\d+(?:\.\d+)+|x64|x86|64-bit|32-bit", " ", app_name or "", flags=re.I)
    clean_full = re.sub(r"\s+", " ", raw).strip().lower()
    tokens: List[str] = []
    if len(clean_full) >= 4 and clean_full not in _PROTECTED_DIR_NAMES:
        tokens.append(clean_full)
        no_space = clean_full.replace(" ", "")
        if len(no_space) >= 4 and no_space != clean_full and no_space not in _PROTECTED_DIR_NAMES:
            tokens.append(no_space)
    # 首个长词（>=5 字符且非通用词）
    for w in re.split(r"[\s_\-]+", clean_full):
        if len(w) >= 5 and w not in _PROTECTED_DIR_NAMES and w not in {"setup", "client", "desktop", "studio", "player", "helper", "service", "update", "driver", "tools", "manager", "office"}:
            if w not in tokens:
                tokens.append(w)
            break
    return tokens


def scan_app_leftovers(app_name: str, publisher: str = "", install_location: str = "") -> List[LeftoverItem]:
    """扫描软件卸载后的安全残留目录（仅匹配 AppData/ProgramData 及原安装目录，带严格系统保护白名单）。"""
    tokens = _build_match_tokens(app_name, publisher)
    found: List[LeftoverItem] = []
    seen_paths = set()

    def _add_if_valid(p: Path, tag: str, reason: str) -> None:
        try:
            rp = str(p.resolve())
        except Exception:
            rp = str(p)
        low_p = rp.lower()
        if low_p in seen_paths or not p.exists() or not p.is_dir():
            return
        if p.name.lower() in _PROTECTED_DIR_NAMES:
            return
        # 绝不允许扫描根目录或系统核心目录
        if len(p.parts) <= 2 or any(seg.lower() in ("windows", "system32") for seg in p.parts[:3]):
            return
        seen_paths.add(low_p)
        sz = _dir_size_mb(p)
        found.append(LeftoverItem(path=rp, size_mb=sz, location_tag=tag, reason=reason))

    # 1) 检查原安装目录是否残留
    if install_location:
        loc_p = Path(install_location)
        if loc_p.exists() and loc_p.is_dir() and len(loc_p.parts) >= 3:
            _add_if_valid(loc_p, "原安装目录", "软件卸载后残留的原始安装文件夹")

    # 2) 扫描用户配置与缓存目录
    scan_roots = [
        (Path(os.environ.get("LOCALAPPDATA", "")), "LocalAppData 缓存"),
        (Path(os.environ.get("APPDATA", "")), "Roaming 配置"),
        (Path(os.environ.get("ProgramData", "")), "ProgramData 数据"),
    ]
    for base, tag in scan_roots:
        if not str(base) or not base.exists():
            continue
        try:
            for child in base.iterdir():
                if not child.is_dir():
                    continue
                cname = child.name.lower()
                if cname in _PROTECTED_DIR_NAMES:
                    continue
                if any(tok == cname or (len(tok) >= 6 and tok in cname) for tok in tokens):
                    _add_if_valid(child, tag, f"与「{app_name}」名称精确匹配的残留数据目录")
        except OSError:
            continue

    found.sort(key=lambda x: x.size_mb, reverse=True)
    return found


def recycle_leftover_paths(paths: List[str]) -> Dict[str, Any]:
    """将选中的软件残留安全移入 Windows 回收站（可随时从回收站反悔恢复，不直接永久删除）。"""
    if not paths:
        return {"ok": False, "moved": [], "failed": [], "message": "未选择任何残留目录。"}

    # 使用 Windows 原生 SHFileOperationW(FO_DELETE + FOF_ALLOWUNDO) 移入回收站，零额外依赖
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wt.HWND),
            ("wFunc", wt.UINT),
            ("pFrom", wt.LPCWSTR),
            ("pTo", wt.LPCWSTR),
            ("fFlags", wt.WORD),
            ("fAnyOperationsAborted", wt.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wt.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    moved: List[str] = []
    failed: List[Dict[str, str]] = []
    for raw in paths:
        p = Path(raw)
        if not p.exists():
            continue
        if p.name.lower() in _PROTECTED_DIR_NAMES or len(p.parts) <= 2:
            failed.append({"path": raw, "reason": "命中系统保护目录，拒绝删除"})
            continue
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = str(p) + "\0\0"
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc == 0 and not op.fAnyOperationsAborted:
            moved.append(str(p))
        else:
            failed.append({"path": str(p), "reason": f"移入回收站失败（错误码 {rc}，可能仍被进程占用）"})

    msg = f"已安全将 {len(moved)} 个残留目录移入回收站（误删可随时还原）"
    if failed:
        msg += f"，{len(failed)} 个失败。"
    else:
        msg += "。"
    return {"ok": len(moved) > 0, "moved": moved, "failed": failed, "message": msg}


# ---------------- 3. 文件占用解锁器（Windows 原生 Restart Manager API，零依赖） ---------------- #

class _RM_UNIQUE_PROCESS(ctypes.Structure):
    _fields_ = [
        ("dwProcessId", wt.DWORD),
        ("ProcessStartTime", wt.FILETIME),
    ]


class _RM_PROCESS_INFO(ctypes.Structure):
    _fields_ = [
        ("Process", _RM_UNIQUE_PROCESS),
        ("strAppName", wt.WCHAR * 256),
        ("strServiceShortName", wt.WCHAR * 64),
        ("ApplicationType", wt.DWORD),
        ("AppStatus", wt.ULONG),
        ("TSSessionId", wt.DWORD),
        ("bRestartable", wt.BOOL),
    ]


def find_file_locking_processes(target_path: str, max_folder_files: int = 80) -> Dict[str, Any]:
    """
    通过 Windows 原生 rstrtmgr.dll（Restart Manager API）精准查出锁定指定文件或文件夹的所有进程。
    """
    p = Path(target_path)
    if not p.exists():
        return {"ok": False, "path": target_path, "lockers": [], "message": f"路径不存在：{target_path}"}

    files_to_check: List[str] = []
    if p.is_file():
        files_to_check.append(str(p.resolve()))
    else:
        try:
            for root, _dirs, files in os.walk(p):
                for fn in files:
                    files_to_check.append(str((Path(root) / fn).resolve()))
                    if len(files_to_check) >= max_folder_files:
                        break
                if len(files_to_check) >= max_folder_files:
                    break
        except OSError:
            pass
        if not files_to_check:
            return {"ok": True, "path": str(p), "lockers": [], "message": "该目录内暂无可检测的锁定文件。"}

    try:
        rm = ctypes.WinDLL("rstrtmgr.dll")
    except Exception as exc:
        return {"ok": False, "path": str(p), "lockers": [], "message": f"加载 rstrtmgr.dll 失败：{exc}"}

    session = wt.DWORD(0)
    session_key = ctypes.create_unicode_buffer(64)
    rc = rm.RmStartSession(ctypes.byref(session), 0, session_key)
    if rc != 0:
        return {"ok": False, "path": str(p), "lockers": [], "message": f"启动文件占用检测会话失败（错误码 {rc}）。"}

    try:
        arr_type = wt.LPCWSTR * len(files_to_check)
        arr = arr_type(*files_to_check)
        rc = rm.RmRegisterResources(session, len(files_to_check), arr, 0, None, 0, None)
        if rc != 0:
            return {"ok": False, "path": str(p), "lockers": [], "message": f"注册目标路径失败（错误码 {rc}）。"}

        needed = wt.UINT(0)
        count = wt.UINT(0)
        reboot_reasons = wt.DWORD(0)
        ERROR_MORE_DATA = 234

        rc = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(reboot_reasons))
        if rc == 0 and needed.value == 0:
            return {
                "ok": True,
                "path": str(p),
                "lockers": [],
                "message": "当前没有检测到任何进程锁定该文件/目录，可以直接删除或移动。",
            }
        if rc not in (0, ERROR_MORE_DATA):
            return {"ok": False, "path": str(p), "lockers": [], "message": f"查询占用进程失败（错误码 {rc}）。"}

        buf_len = max(1, needed.value + 4)
        buf = (_RM_PROCESS_INFO * buf_len)()
        count = wt.UINT(buf_len)
        rc = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), buf, ctypes.byref(reboot_reasons))
        if rc != 0:
            return {"ok": False, "path": str(p), "lockers": [], "message": f"读取占用进程列表失败（错误码 {rc}）。"}

        import psutil

        lockers: List[Dict[str, Any]] = []
        seen_pids = set()
        for i in range(count.value):
            info = buf[i]
            pid = int(info.Process.dwProcessId)
            if pid <= 0 or pid in seen_pids:
                continue
            seen_pids.add(pid)
            proc_name = info.strAppName or ""
            exe_path = ""
            try:
                pr = psutil.Process(pid)
                if not proc_name:
                    proc_name = pr.name()
                exe_path = pr.exe()
            except Exception:
                pass
            lockers.append(
                {
                    "pid": pid,
                    "name": proc_name or f"PID {pid}",
                    "service_name": info.strServiceShortName or "",
                    "exe_path": exe_path,
                    "is_explorer": (Path(exe_path).name.lower() == "explorer.exe") if exe_path else False,
                }
            )

        msg = (
            f"发现 {len(lockers)} 个进程正在占用该目标：" + "、".join(f"{x['name']} (PID {x['pid']})" for x in lockers[:5])
            if lockers
            else "当前没有检测到进程占用该目标。"
        )
        return {"ok": True, "path": str(p), "lockers": lockers, "message": msg}
    finally:
        rm.RmEndSession(session)


# ---------------- 4. 物理硬盘 / SSD 健康度与温度检测（原生 Storage WMI，零额外 DLL） ---------------- #

def query_disk_health() -> Dict[str, Any]:
    """通过 Windows 原生 Get-PhysicalDisk + Get-StorageReliabilityCounter 读取硬盘健康状态、温度与寿命磨损。"""
    ps = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$disks = @(Get-PhysicalDisk | ForEach-Object {
    $rel = $_ | Get-StorageReliabilityCounter
    [PSCustomObject]@{
        FriendlyName = [string]$_.FriendlyName
        MediaType = [string]$_.MediaType
        BusType = [string]$_.BusType
        HealthStatus = [string]$_.HealthStatus
        OperationalStatus = [string]$_.OperationalStatus
        Size = [double]$_.Size
        Temperature = if ($rel -and $null -ne $rel.Temperature -and $rel.Temperature -gt 0) { [int]$rel.Temperature } else { $null }
        Wear = if ($rel -and $null -ne $rel.Wear) { [int]$rel.Wear } else { $null }
        PowerOnHours = if ($rel -and $null -ne $rel.PowerOnHours -and $rel.PowerOnHours -gt 0) { [int]$rel.PowerOnHours } else { $null }
        ReadErrors = if ($rel -and $null -ne $rel.ReadErrorsUncorrected) { [int]$rel.ReadErrorsUncorrected } else { $null }
    }
})
$disks | ConvertTo-Json -Depth 3 -Compress
"""
    code, out, err, timed_out = _run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=12.0)
    if timed_out or code != 0 or not out.strip():
        return {
            "ok": False,
            "disks": [],
            "message": f"读取硬盘健康信息失败：{(err or '超时或权限受限')[:120]}",
        }
    try:
        raw = json.loads(out.strip())
        if isinstance(raw, dict):
            raw = [raw]
    except Exception as exc:
        return {"ok": False, "disks": [], "message": f"解析硬盘健康数据失败：{exc}"}

    disks: List[DiskHealthInfo] = []
    warnings: List[str] = []
    for d in raw:
        name = str(d.get("FriendlyName") or "未知硬盘")
        health = str(d.get("HealthStatus") or "Unknown")
        temp = d.get("Temperature")
        wear = d.get("Wear")
        size_gb = round(float(d.get("Size") or 0) / (1024 ** 3), 1)
        info = DiskHealthInfo(
            friendly_name=name,
            media_type=str(d.get("MediaType") or "Disk"),
            health_status=health,
            operational_status=str(d.get("OperationalStatus") or ""),
            size_gb=size_gb,
            temperature_c=int(temp) if temp is not None else None,
            wear_pct=int(wear) if wear is not None else None,
            power_on_hours=int(d["PowerOnHours"]) if d.get("PowerOnHours") is not None else None,
            read_errors=int(d["ReadErrors"]) if d.get("ReadErrors") is not None else None,
            bus_type=str(d.get("BusType") or ""),
        )
        disks.append(info)
        if health.lower() not in ("healthy", ""):
            warnings.append(f"{name} 健康状态异常（{health}）")
        if info.temperature_c is not None and info.temperature_c >= 65:
            warnings.append(f"{name} 温度偏高（{info.temperature_c}°C）")
        if info.wear_pct is not None and info.wear_pct >= 80:
            warnings.append(f"{name} SSD 磨损已达 {info.wear_pct}%")

    msg = (
        "硬盘异常提醒：" + "；".join(warnings)
        if warnings
        else f"已检测 {len(disks)} 块物理硬盘，全部处于健康（Healthy）状态。"
    )
    return {"ok": True, "disks": disks, "warnings": warnings, "message": msg}
