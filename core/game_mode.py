import hashlib
import json
import os
import re
import subprocess
import winreg
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import psutil

from config import is_protected_process, lookup_app_meta, normalize_proc_key
from core.monitor import request_graceful_close_pids, trim_all_safe_memory

HIGH_PERF_GUID = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
BALANCED_GUID = "381b4222-f694-41f0-9685-ff5bb260df2e"
ULTIMATE_GUID = "e9a42b02-d5df-448d-aa00-03f14749eb61"

RUN_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
BACKUP_RUN_PATH = r"Software\LiteGuard\DisabledRun"
BACKUP_RUN_V2_PATH = r"Software\LiteGuard\DisabledRunV2"


@dataclass
class StartupItem:
    name: str
    command: str
    scope: str  # "当前用户 (HKCU)" | "所有用户 (HKLM)" | "所有用户 (32位)" | "启动文件夹"
    enabled: bool
    impact: str  # "高耗" | "中" | "低"
    reg_root: Optional[int] = None
    reg_subkey: str = ""
    file_path: str = ""
    reg_type: int = winreg.REG_SZ
    backup_key: str = ""
    backup_subkey: str = ""


def _decode_win_bytes(data: bytes) -> str:
    if not data:
        return ""
    for enc in ("gbk", "utf-8", "mbcs"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", errors="replace")


def _run_powercfg(args: List[str]) -> Tuple[int, str]:
    try:
        res = subprocess.run(
            ["powercfg"] + args,
            capture_output=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        text = (_decode_win_bytes(res.stdout) + "\n" + _decode_win_bytes(res.stderr)).strip()
        return res.returncode, text
    except Exception as e:
        return -1, str(e)


def get_active_power_scheme() -> Tuple[str, str]:
    """返回 (guid, 中文/可读名称)"""
    _, out = _run_powercfg(["/getactivescheme"])
    m = re.search(r"([0-9a-fA-F-]{36})\s*\((.+?)\)", out)
    if m:
        return m.group(1).lower(), m.group(2).strip()
    return "", "未知电源计划"


def list_power_schemes() -> Dict[str, str]:
    _, out = _run_powercfg(["/list"])
    schemes: Dict[str, str] = {}
    for line in out.splitlines():
        m = re.search(r"([0-9a-fA-F-]{36})\s*\((.+?)\)", line)
        if m:
            schemes[m.group(1).lower()] = m.group(2).strip()
    return schemes


def set_power_scheme(guid: str) -> Tuple[bool, str]:
    if not guid:
        return False, "未指定目标电源计划 GUID"
    rc, out = _run_powercfg(["/setactive", guid])
    if rc == 0:
        cur_guid, _ = get_active_power_scheme()
        if cur_guid == guid.lower():
            return True, ""
        return False, "命令已返回但当前电源计划未变化（系统策略限制或该电源计划未启用）"
    return False, out or f"powercfg 返回错误码 {rc}"


def preview_game_mode_targets(close_targets: List[str], whitelist: List[str]) -> List[Dict[str, object]]:
    """预览开启游戏模式时将会请求退出的正在运行软件"""
    targets_set = {normalize_proc_key(x) for x in close_targets}
    wl_set = {normalize_proc_key(x) for x in whitelist}
    grouped: Dict[str, Dict[str, object]] = {}

    for proc in psutil.process_iter(attrs=["pid", "name", "memory_info"]):
        try:
            pid = proc.info["pid"]
            name = proc.info["name"] or ""
            key = normalize_proc_key(name)
            if key not in targets_set or key in wl_set or is_protected_process(name, pid):
                continue
            mem_info = proc.info.get("memory_info")
            mem_mb = round((mem_info.rss if mem_info else 0) / (1024 ** 2), 1)
            if key not in grouped:
                meta = lookup_app_meta(name)
                grouped[key] = {
                    "key": key,
                    "name": name,
                    "label": meta["label"],
                    "pids": [],
                    "mem_mb": 0.0,
                }
            grouped[key]["pids"].append(pid)
            grouped[key]["mem_mb"] = round(grouped[key]["mem_mb"] + mem_mb, 1)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    result = list(grouped.values())
    result.sort(key=lambda x: x["mem_mb"], reverse=True)
    return result


class GameModeManager:
    def __init__(self) -> None:
        self.active: bool = False
        self.prev_power_guid: str = ""
        self.prev_power_name: str = ""
        self.power_was_switched: bool = False

    def enable(self, pids_to_close: List[int], expected=None) -> Dict[str, object]:
        """
        安全开启游戏模式：
        1) 尝试切换高性能/卓越性能电源计划并如实返回成功与否
        2) 通过 WM_CLOSE 请求目标应用正常退出（不强杀，超时存活的返回给界面由用户决定）
        3) 温和整理剩余进程工作集，并记录操作前后可用内存变化
        """
        before_avail = psutil.virtual_memory().available
        self.prev_power_guid, self.prev_power_name = get_active_power_scheme()

        schemes = list_power_schemes()
        switched_power = False
        power_error = ""
        target_plan_name = self.prev_power_name

        if not self.prev_power_guid:
            power_error = "无法读取原电源计划，已跳过切换"
        elif self.prev_power_guid in (ULTIMATE_GUID, HIGH_PERF_GUID):
            switched_power = True
            target_plan_name = self.prev_power_name
        else:
            tried = False
            for candidate in (ULTIMATE_GUID, HIGH_PERF_GUID):
                if candidate in schemes:
                    tried = True
                    ok, err = set_power_scheme(candidate)
                    if ok:
                        switched_power = True
                        target_plan_name = schemes[candidate]
                        power_error = ""
                        break
                    power_error = err
            if not switched_power and not tried:
                ok, err = set_power_scheme(HIGH_PERF_GUID)
                if ok:
                    switched_power = True
                    _, target_plan_name = get_active_power_scheme()
                else:
                    power_error = "当前系统仅提供平衡电源计划或未启用高性能模式" + (f"（{err}）" if err else "")

        self.power_was_switched = switched_power and (self.prev_power_guid not in (ULTIMATE_GUID, HIGH_PERF_GUID))

        # 仅尝试优雅退出，不直接强杀
        graceful_closed = 0
        still_running: List[Tuple[int, str]] = []
        skipped_notes: List[str] = []
        if pids_to_close:
            graceful_closed, still_running, skipped_notes = request_graceful_close_pids(pids_to_close, timeout=3.5, expected=expected)

        trimmed, _ = trim_all_safe_memory()
        after_avail = psutil.virtual_memory().available
        avail_delta_mb = round((after_avail - before_avail) / (1024 ** 2), 1)

        _, cur_plan_name = get_active_power_scheme()
        self.active = True

        return {
            "switched_power": switched_power,
            "power_plan": cur_plan_name or target_plan_name,
            "power_error": power_error,
            "graceful_closed": graceful_closed,
            "still_running": still_running,
            "skipped_notes": skipped_notes,
            "trimmed_procs": trimmed,
            "avail_delta_mb": avail_delta_mb,
        }

    def disable(self) -> Dict[str, object]:
        restored = True
        restore_error = ""
        if self.power_was_switched and self.prev_power_guid:
            restored, restore_error = set_power_scheme(self.prev_power_guid)
        self.active = not restored
        self.power_was_switched = not restored
        _, cur_name = get_active_power_scheme()
        return {
            "restored_power": restored,
            "restore_error": restore_error,
            "power_plan": cur_name,
            "prev_power_name": self.prev_power_name,
        }

    @staticmethod
    def detect_running_game(watched_games: List[str]) -> Optional[str]:
        watch_set = {x.strip().lower() for x in watched_games if x.strip()}
        if not watch_set:
            return None
        for proc in psutil.process_iter(attrs=["name"]):
            try:
                name = (proc.info["name"] or "").lower()
                if name in watch_set:
                    return proc.info["name"]
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return None


# ---------------- 开机启动项管理 ---------------- #

HEAVY_STARTUP_KEYWORDS = [
    "docker", "doubao", "wechat", "weixin", "douyin", "steam",
    "baidunetdisk", "bilibili", "epicgames", "thunder", "chatgpt",
]


def _estimate_impact(name: str, cmd: str) -> str:
    low = (name + " " + cmd).lower()
    for kw in HEAVY_STARTUP_KEYWORDS:
        if kw in low:
            return "高耗"
    if any(k in low for k in ("ctfmon", "securityhealth", "realtek", "audio", "ime")):
        return "低"
    return "中"


def _backup_id(root: int, subkey: str, name: str) -> str:
    root_tag = "HKCU" if root == winreg.HKEY_CURRENT_USER else "HKLM"
    raw = f"{root_tag}|{subkey.lower()}|{name.lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _read_backup_v2(out: List[StartupItem]) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, BACKUP_RUN_V2_PATH, 0, winreg.KEY_READ) as key:
            i = 0
            while True:
                try:
                    bname, val, _ = winreg.EnumValue(key, i)
                    i += 1
                    data = json.loads(str(val))
                    root_tag = str(data.get("root") or "HKCU")
                    root = winreg.HKEY_CURRENT_USER if root_tag == "HKCU" else winreg.HKEY_LOCAL_MACHINE
                    subkey = str(data.get("subkey") or RUN_PATH)
                    name = str(data.get("name") or bname)
                    cmd = str(data.get("value") or "")
                    reg_type = int(data.get("type") or winreg.REG_SZ)
                    scope = str(data.get("scope") or ("当前用户 (HKCU)" if root_tag == "HKCU" else "所有用户 (HKLM)"))
                    out.append(
                        StartupItem(
                            name=name,
                            command=cmd,
                            scope=scope,
                            enabled=False,
                            impact=_estimate_impact(name, cmd),
                            reg_root=root,
                            reg_subkey=subkey,
                            reg_type=reg_type,
                            backup_key=bname,
                            backup_subkey=BACKUP_RUN_V2_PATH,
                        )
                    )
                except OSError:
                    break
                except Exception:
                    continue
    except OSError:
        pass


def list_startup_items() -> List[StartupItem]:
    items: List[StartupItem] = []

    _read_reg_run(winreg.HKEY_CURRENT_USER, RUN_PATH, "当前用户 (HKCU)", True, items)
    _read_reg_run(winreg.HKEY_LOCAL_MACHINE, RUN_PATH, "所有用户 (HKLM)", True, items)
    _read_reg_run(
        winreg.HKEY_LOCAL_MACHINE,
        r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run",
        "所有用户 (32位)",
        True,
        items,
    )
    # 新版复合唯一键备份（保留原根键、子键、值名与注册表类型）
    _read_backup_v2(items)
    # 兼容读取旧版简单备份
    _read_reg_run(winreg.HKEY_CURRENT_USER, BACKUP_RUN_PATH, "当前用户 (HKCU)", False, items, legacy_backup=True)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, BACKUP_RUN_PATH + "_HKLM", 0, winreg.KEY_READ) as key:
            i = 0
            while True:
                try:
                    name, val, vtype = winreg.EnumValue(key, i)
                    i += 1
                    raw = str(val)
                    subkey, cmd = raw.split("|||", 1) if "|||" in raw else (RUN_PATH, raw)
                    items.append(
                        StartupItem(
                            name=name,
                            command=cmd,
                            scope="所有用户 (HKLM)",
                            enabled=False,
                            impact=_estimate_impact(name, cmd),
                            reg_root=winreg.HKEY_LOCAL_MACHINE,
                            reg_subkey=subkey,
                            reg_type=vtype,
                            backup_key=name,
                            backup_subkey=BACKUP_RUN_PATH + "_HKLM",
                        )
                    )
                except OSError:
                    break
    except OSError:
        pass

    startup_dir = os.path.join(
        os.environ.get("APPDATA", ""),
        r"Microsoft\Windows\Start Menu\Programs\Startup",
    )
    if os.path.isdir(startup_dir):
        for fn in os.listdir(startup_dir):
            if fn.lower() == "desktop.ini":
                continue
            fp = os.path.join(startup_dir, fn)
            disabled = fn.lower().endswith(".disabled_lg")
            display_name = fn[:-12] if disabled else fn
            items.append(
                StartupItem(
                    name=display_name,
                    command=fp,
                    scope="启动文件夹",
                    enabled=not disabled,
                    impact=_estimate_impact(display_name, fp),
                    file_path=fp,
                )
            )

    items.sort(key=lambda x: (not x.enabled, x.impact != "高耗", x.name.lower()))
    return items


def _read_reg_run(
    root: int,
    subkey: str,
    scope: str,
    enabled: bool,
    out: List[StartupItem],
    legacy_backup: bool = False,
) -> None:
    try:
        with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as key:
            i = 0
            while True:
                try:
                    name, val, vtype = winreg.EnumValue(key, i)
                    i += 1
                    cmd = str(val)
                    out.append(
                        StartupItem(
                            name=name,
                            command=cmd,
                            scope=scope,
                            enabled=enabled,
                            impact=_estimate_impact(name, cmd),
                            reg_root=root,
                            reg_subkey=RUN_PATH if legacy_backup else subkey,
                            reg_type=vtype,
                            backup_key=name if legacy_backup else "",
                            backup_subkey=subkey if legacy_backup else "",
                        )
                    )
                except OSError:
                    break
    except OSError:
        pass


def toggle_startup_item(item: StartupItem) -> Tuple[bool, str]:
    """安全切换开机启动项（复合唯一键备份 + 保留原值类型 + 恢复前冲突检测）。"""
    if item.scope == "启动文件夹" and item.file_path:
        try:
            if item.enabled:
                new_path = item.file_path + ".disabled_lg"
                os.rename(item.file_path, new_path)
                return True, f"已禁用启动项：{item.name}"
            else:
                if item.file_path.endswith(".disabled_lg"):
                    new_path = item.file_path[:-12]
                    if os.path.exists(new_path):
                        return False, f"恢复取消：目标启动文件已存在（可能被程序重新创建）：{new_path}"
                    os.rename(item.file_path, new_path)
                    return True, f"已恢复启动项：{item.name}"
        except OSError as e:
            return False, f"操作失败：{e}"

    if item.reg_root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        root_tag = "HKCU" if item.reg_root == winreg.HKEY_CURRENT_USER else "HKLM"
        target_subkey = item.reg_subkey or RUN_PATH
        try:
            if item.enabled:
                # 禁用前实时读取原值与原始注册表类型，绝不丢类型信息
                with winreg.OpenKey(item.reg_root, target_subkey, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as rkey:
                    cur_val, cur_type = winreg.QueryValueEx(rkey, item.name)
                    bid = _backup_id(item.reg_root, target_subkey, item.name)
                    payload = json.dumps(
                        {
                            "root": root_tag,
                            "subkey": target_subkey,
                            "name": item.name,
                            "type": int(cur_type),
                            "value": cur_val,
                            "scope": item.scope,
                        },
                        ensure_ascii=False,
                    )
                    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, BACKUP_RUN_V2_PATH) as bkey:
                        winreg.SetValueEx(bkey, bid, 0, winreg.REG_SZ, payload)
                    winreg.DeleteValue(rkey, item.name)
                return True, f"已安全禁用开机自启：{item.name}（已保留原始注册表位置与类型，随时可恢复）"
            else:
                # 恢复前先检查目标键是否已被其他程序重新创建，防止静默覆盖
                with winreg.OpenKey(item.reg_root, target_subkey, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as rkey:
                    exists = False
                    try:
                        winreg.QueryValueEx(rkey, item.name)
                        exists = True
                    except FileNotFoundError:
                        exists = False
                    if exists:
                        return False, f"恢复取消：{item.scope} 中已存在同名启动项「{item.name}」（可能已被程序重新创建），已保留备份防止覆盖。"
                    winreg.SetValueEx(rkey, item.name, 0, int(item.reg_type or winreg.REG_SZ), item.command)

                b_subkey = item.backup_subkey or BACKUP_RUN_V2_PATH
                b_valname = item.backup_key or _backup_id(item.reg_root, target_subkey, item.name)
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, b_subkey, 0, winreg.KEY_SET_VALUE) as bkey:
                        winreg.DeleteValue(bkey, b_valname)
                except OSError:
                    pass
                return True, f"已按原始类型恢复开机自启：{item.name}"
        except PermissionError:
            return False, "修改「所有用户 (HKLM)」开机项需要以管理员身份运行本软件"
        except OSError as e:
            return False, f"注册表操作失败：{e}"

    return False, "不支持的启动项类型"
