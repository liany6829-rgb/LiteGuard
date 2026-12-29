import ctypes
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import psutil

from config import (
    PROTECTED_SYSTEM_SERVICES,
    is_protected_process,
    lookup_app_meta,
    normalize_proc_key,
)


@dataclass
class ServiceRecord:
    service_name: str
    display_name: str
    status: str          # running / stopped / ...
    start_type: str      # automatic / manual / disabled
    pid: int
    proc_name: str
    proc_key: str
    app_label: str
    protected: bool
    binpath: str = ""


@dataclass
class DeepKillResult:
    killed_count: int = 0
    stopped_services: List[str] = field(default_factory=list)
    failed_services: List[str] = field(default_factory=list)
    failed_access_denied: int = 0
    still_alive: List[Tuple[int, str]] = field(default_factory=list)
    need_admin: bool = False
    messages: List[str] = field(default_factory=list)


def is_admin() -> bool:
    """判断当前轻盾管家是否已拥有管理员（舰长）权限"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(script_path: Optional[str] = None) -> Tuple[bool, str]:
    """通过 Windows UAC 以管理员身份重新启动当前程序（同时兼容 PyInstaller 免安装 exe 与源码运行）"""
    try:
        exe = sys.executable
        if getattr(sys, "frozen", False):
            params = "--elevated"
            workdir = str(Path(exe).resolve().parent)
        else:
            target = script_path or str(Path(__file__).resolve().parent.parent / "main.py")
            if exe.lower().endswith("python.exe"):
                pw = Path(exe).with_name("pythonw.exe")
                if pw.exists():
                    exe = str(pw)
            params = f'"{target}" --elevated'
            workdir = str(Path(target).parent)
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, workdir, 1)
        if int(rc) > 32:
            return True, "已触发管理员提权启动"
        return False, f"提权请求被取消或失败（返回码 {rc}）"
    except Exception as e:
        return False, f"无法启动提权请求：{e}"


def _decode_bytes(data: bytes) -> str:
    if not data:
        return ""
    for enc in ("gbk", "utf-8", "mbcs"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", errors="replace")


def _run_cmd(cmd: List[str], timeout: float = 8.0) -> Tuple[int, str]:
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        out = (_decode_bytes(res.stdout) + "\n" + _decode_bytes(res.stderr)).strip()
        return res.returncode, out
    except subprocess.TimeoutExpired:
        return -2, "命令执行超时"
    except Exception as e:
        return -1, str(e)


def _service_executable(path: str) -> str:
    import ntpath
    import re

    match = re.match(r'^\s*(?:"([^"]+)"|(.+?\.exe)(?=\s|$))', path or "", re.I)
    return ntpath.basename(match.group(1) or match.group(2)) if match else ""


def is_protected_service(service_name: str, binpath: str = "", proc_name: str = "") -> bool:
    low = (service_name or "").strip().lower()
    if low in PROTECTED_SYSTEM_SERVICES or any(token in low for token in (
            'vpn', 'defender', 'antivirus', 'nvidia', 'hyper-v')):
        return True
    if is_protected_process(proc_name) or is_protected_process(_service_executable(binpath)):
        return True
    bp = os.path.expandvars(binpath or "").lower().replace("/", "\\")
    if not bp or os.environ.get('SystemRoot', r'C:\Windows').lower() + '\\' in bp:
        return True
    if "\\windows defender\\" in bp or "\\microsoft\\windows\\security" in bp:
        return True
    return False


def scan_running_app_services(include_stopped_third_party: bool = False) -> Tuple[List[ServiceRecord], Dict[str, List[ServiceRecord]], Dict[int, ServiceRecord]]:
    """
    扫描与应用程序关联的 Windows 服务（定位杀不死/自动复活的幕后推手）。
    返回: (服务列表, proc_key -> [ServiceRecord], pid -> ServiceRecord)
    """
    records: List[ServiceRecord] = []
    by_proc_key: Dict[str, List[ServiceRecord]] = {}
    by_pid: Dict[int, ServiceRecord] = {}

    for svc in psutil.win_service_iter():
        try:
            info = svc.as_dict()
            status = (info.get("status") or "").lower()
            pid = int(info.get("pid") or 0)
            if status != "running" and not include_stopped_third_party:
                continue

            svc_name = info.get("name") or ""
            disp_name = info.get("display_name") or svc_name
            start_type = (info.get("start_type") or "unknown").lower()
            binpath = info.get("binpath") or ""

            proc_name = ""
            if pid > 4:
                try:
                    proc_name = psutil.Process(pid).name()
                except Exception:
                    proc_name = ""
            if not proc_name and binpath:
                proc_name = _service_executable(binpath)

            if not proc_name:
                continue

            prot = is_protected_service(svc_name, binpath, proc_name)
            # 过滤纯 Windows svchost 宿主服务，避免列表被上百个系统服务淹没
            if proc_name.lower() in ("svchost.exe", "services.exe", "lsass.exe", "spoolsv.exe", "msmpeng.exe", "searchindexer.exe"):
                continue

            proc_key = normalize_proc_key(proc_name)
            meta = lookup_app_meta(proc_name)
            rec = ServiceRecord(
                service_name=svc_name,
                display_name=disp_name,
                status=status,
                start_type=start_type,
                pid=pid,
                proc_name=proc_name,
                proc_key=proc_key,
                app_label=meta["label"],
                protected=prot,
                binpath=binpath,
            )
            records.append(rec)
            by_proc_key.setdefault(proc_key, []).append(rec)
            if pid > 4:
                by_pid[pid] = rec
        except Exception:
            continue

    records.sort(key=lambda r: (r.protected, r.status != "running", r.start_type != "automatic", r.app_label.lower()))
    return records, by_proc_key, by_pid


def _service_info(name: str, expected: Optional[ServiceRecord]) -> dict:
    if not name or name != name.strip() or any(c in name for c in "\\/\0"):
        raise ValueError("服务名称无效")
    if name.casefold() in PROTECTED_SYSTEM_SERVICES or (expected and expected.protected):
        raise ValueError("服务受保护")
    info = psutil.win_service_get(name).as_dict()
    path = info.get("binpath") or ""
    exe = _service_executable(path)
    pid = int(info.get("pid") or 0)
    if not exe or info.get("name", "").casefold() != name.casefold() or (info["status"] == "running" and pid <= 4):
        raise ValueError("无法核实服务身份")
    proc = psutil.Process(pid).name() if pid else exe
    if (proc.casefold() != exe.casefold() or is_protected_service(name, path, proc)
            or (pid and is_protected_process(proc, pid))):
        raise ValueError("服务受保护")
    if expected and (expected.service_name.casefold() != name.casefold()
                     or expected.binpath.casefold() != path.casefold()
                     or expected.status != info["status"] or expected.start_type != info["start_type"]
                     or expected.pid != pid or expected.proc_name.casefold() != proc.casefold()):
        raise ValueError("服务信息已变化，请刷新列表")
    return info


def _startup_mode(name: str) -> str:
    import winreg

    location = "SYSTEM\\CurrentControlSet\\Services\\" + name
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, location) as key:
        start = winreg.QueryValueEx(key, "Start")[0]
        if start == 2:
            try:
                delayed = winreg.QueryValueEx(key, "DelayedAutoStart")[0]
            except FileNotFoundError:
                delayed = 0
            return "delayed-auto" if delayed else "auto"
        if start == 3:
            return "demand"
        if start == 4:
            return "disabled"
        raise ValueError("不支持此启动类型")


def _service_command(action: str, name: str, *args: str) -> None:
    rc, out = _run_cmd(["sc.exe", action, name, *args], timeout=10.0)
    if rc == 5 or "拒绝访问" in out or "access is denied" in out.lower():
        raise PermissionError("服务操作被拒绝，需要管理员权限")
    if rc and not (action == "stop" and rc == 1062):
        raise ValueError(out or f"错误码 {rc}")


def _change_startup(name: str, path: str, restore: bool) -> str:
    import sqlite3
    from contextlib import closing

    directory = Path(os.environ["LOCALAPPDATA"]) / "LiteGuard"
    directory.mkdir(parents=True, exist_ok=True)
    key = name.casefold()
    with closing(sqlite3.connect(directory / "service-startup.sqlite3")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS startup (name TEXT PRIMARY KEY, path TEXT, mode TEXT)")
        db.execute("BEGIN IMMEDIATE")
        saved = db.execute("SELECT path, mode FROM startup WHERE name=?", (key,)).fetchone()
        current = _startup_mode(name)
        if saved and (saved[0] != path or saved[1] not in ("auto", "delayed-auto", "disabled")):
            raise ValueError("服务路径或原始启动记录不匹配")
        if restore:
            if not saved:
                raise ValueError("没有原始启动设置记录")
            target = saved[1]
            if current not in (target, "demand"):
                raise ValueError("启动类型已被其他操作修改")
        else:
            target = "demand"
            if current != target and not saved:
                db.execute("INSERT INTO startup VALUES (?, ?, ?)", (key, path, current))
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT path, mode FROM startup WHERE name=?", (key,)).fetchone() != (path, current):
                    raise ValueError("原始启动记录已变化")
        if current != target:
            if _service_info(name, None)["binpath"] != path or _startup_mode(name) != current:
                raise ValueError("服务配置已变化")
            _service_command("config", name, "start=", target)
        if _startup_mode(name) != target:
            raise ValueError("启动类型核实失败")
        if restore:
            db.execute("DELETE FROM startup WHERE name=?", (key,))
        db.commit()
    return {"auto": "自动", "delayed-auto": "自动（延迟启动）", "disabled": "禁用", "demand": "手动"}[target]


def stop_windows_service(service_name: str, set_manual: bool = False,
                         expected: Optional[ServiceRecord] = None) -> Tuple[bool, str, bool]:
    """核实服务身份和停止状态，修改启动类型前保存原设置。"""
    message = ""
    try:
        info = _service_info(service_name, expected)
        if info["status"] not in ("running", "paused", "stopped", "stop_pending"):
            raise ValueError("服务状态暂时无法停止")
        if set_manual:
            _change_startup(service_name, info["binpath"], False)
            message = "启动类型已确认是手动。"
        if info["status"] in ("running", "paused"):
            _service_command("stop", service_name)
        for attempt in range(13):
            if attempt:
                time.sleep(0.25)
            if psutil.win_service_get(service_name).status().lower() == "stopped":
                if set_manual and _startup_mode(service_name) != "demand":
                    raise ValueError("启动类型再次变化")
                return True, f"服务 {service_name} 已停止。{message}", False
        raise ValueError("等待停止超时")
    except Exception as exc:
        return False, f"{message}服务 {service_name} 停止失败：{exc}", isinstance(exc, (PermissionError, psutil.AccessDenied))


def restore_windows_service_auto(service_name: str, expected: Optional[ServiceRecord] = None) -> Tuple[bool, str, bool]:
    """按持久记录恢复服务原始启动类型。"""
    try:
        info = _service_info(service_name, expected)
        mode = _change_startup(service_name, info["binpath"], True)
        return True, f"服务 {service_name} 已恢复原始启动类型（{mode}）", False
    except Exception as exc:
        return False, f"恢复失败：{exc}", isinstance(exc, (PermissionError, psutil.AccessDenied))


def deep_kill_pids(
    seed_pids: List[int],
    service_names: Optional[List[str]] = None,
    set_service_manual: bool = False,
    *,
    expected: Optional[dict] = None,
    whitelist: Optional[List[str]] = None,
) -> DeepKillResult:
    """只结束逐项确认的进程，按创建时间和路径复核身份。"""
    result = DeepKillResult()
    if not expected or service_names or set_service_manual:
        result.messages.append("缺少进程身份确认或请求包含服务操作，已取消")
        return result
    protected = {normalize_proc_key(x) for x in whitelist or []}
    try:
        services = set()
        for service in psutil.win_service_iter():
            pid = service.pid()
            if pid:
                services.add(pid)
    except (OSError, psutil.Error) as exc:
        result.messages.append(f"无法核实服务归属，已取消：{exc}")
        return result
    for pid in dict.fromkeys(seed_pids):
        try:
            proc = psutil.Process(pid)
            name = proc.name()
            path = proc.exe()
            key = normalize_proc_key(name)
            if (not path or expected.get(pid) != (name, proc.create_time(), path)
                    or not proc.is_running() or is_protected_process(name, pid)
                    or key in protected or pid in services or proc.username() != psutil.Process().username()
                    or any(x in key for x in ('vpn', 'defender', 'antivirus'))
                    or path.lower().startswith(os.environ.get('SystemRoot', r'C:\Windows').lower() + '\\')):
                result.messages.append(f"跳过 {name} ({pid})，受保护或身份已变化")
                continue
            proc.kill()
            proc.wait(timeout=2)
            result.killed_count += 1
        except psutil.NoSuchProcess:
            result.messages.append(f"PID {pid} 已退出")
        except psutil.TimeoutExpired:
            result.still_alive.append((pid, name))
        except (psutil.AccessDenied, PermissionError):
            result.failed_access_denied += 1
            result.need_admin = True
            result.messages.append(f"PID {pid} 权限不足")
        except (psutil.Error, OSError) as exc:
            result.messages.append(f"PID {pid} 操作失败：{exc}")
    return result


class SuppressionGuard:
    """记录已观察过的程序再次出现，按路径区分同名程序。"""
    def __init__(self) -> None:
        self.total_intercepted = 0
        self.per_app_hits = {}
        self.recent_events = []
        self._seen = {}

    def sweep(self, suppressed_keys, whitelist, entries=()):
        keys = {normalize_proc_key(x) for x in suppressed_keys}
        current = {}
        logs = []
        for entry in entries:
            if entry.key not in keys or not entry.exe_path or not entry.create_time:
                continue
            path = os.path.normcase(entry.exe_path)
            identity = (entry.pid, entry.create_time)
            current.setdefault(path, set()).add(identity)
            if path not in self._seen or identity in self._seen[path]:
                continue
            previous = sorted(pid for pid, _ in self._seen[path])
            try:
                proc = psutil.Process(entry.pid)
                parent = proc.parent() if proc.create_time() == entry.create_time else None
                source = f"{parent.name()} ({parent.pid})" if parent else "未知"
            except (psutil.Error, OSError):
                source = "未知"
            event = "新增实例" if self._seen[path] else "重新出现"
            services = ', '.join(entry.service_names) or '未发现'
            logs.append(f"{time.strftime('%H:%M:%S')} {entry.name} {event} PID {entry.pid}，上次 {previous or '已退出'}，父进程 {source}，服务 {services}")
            self.per_app_hits[entry.key] = self.per_app_hits.get(entry.key, 0) + 1
        for path in self._seen:
            current.setdefault(path, set())
        self._seen = current
        self.total_intercepted += len(logs)
        self.recent_events = (logs + self.recent_events)[:40]
        return logs


# ---------------- 彻底封停与按需启动（禁止软件偷跑自启） ---------------- #

def _normalize_exec_path(raw: str) -> str:
    """将计划任务 Execute 字符串展开环境变量并规范化为完整路径，无法解析返回空串。"""
    if not raw:
        return ""
    cleaned = os.path.expandvars(raw.strip().strip('"').strip("'"))
    if not cleaned:
        return ""
    try:
        return os.path.normcase(os.path.abspath(cleaned))
    except Exception:
        return os.path.normcase(cleaned)


def find_related_scheduled_tasks(exe_path: str) -> List[Dict[str, str]]:
    """
    严格按完整可执行文件路径匹配根路径下的第三方活跃计划任务。
    不会误匹配同目录下的其他程序，返回 [{"name": ..., "state": ...}]。
    """
    if not exe_path:
        return []
    target_norm = _normalize_exec_path(exe_path)
    if not target_norm:
        return []
    ps = (
        "Get-ScheduledTask | Where-Object { $_.TaskPath -eq '\\' -and $_.State -ne 'Disabled' } | "
        "ForEach-Object { $a = ($_.Actions | Select-Object -First 1).Execute; "
        "if ($a) { \"$($_.TaskName)|||$($_.State)|||$a\" } }"
    )
    rc, out = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=8.0)
    if rc != 0 or not out:
        return []
    win_dir = os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows")) + "\\"
    matched: List[Dict[str, str]] = []
    for line in out.splitlines():
        parts = line.split("|||", 2)
        if len(parts) != 3:
            continue
        tname, tstate, action = parts[0].strip(), parts[1].strip(), parts[2].strip()
        act_norm = _normalize_exec_path(action)
        if not act_norm or act_norm.startswith(win_dir):
            continue
        # 严格完整路径匹配，避免误伤同目录其他可执行文件
        if act_norm == target_norm:
            matched.append({"name": tname, "state": tstate or "Ready"})
    return matched


def _set_scheduled_task_enabled(task_name: str, enabled: bool) -> Tuple[bool, str]:
    flag = "/ENABLE" if enabled else "/DISABLE"
    rc, out = _run_cmd(["schtasks.exe", "/Change", "/TN", f"\\{task_name}", flag], timeout=6.0)
    if rc == 0:
        return True, ""
    return False, (out.strip() or f"schtasks 返回码 {rc}")


def restore_disabled_tasks(record: Dict[str, object]) -> Tuple[List[str], List[Tuple[str, str]]]:
    """
    恢复封停记录中已禁用的计划任务。
    恢复成功的移出记录，恢复失败的保留在 record["disabled_tasks"] 中并返回错误原因。
    """
    raw_tasks = record.get("disabled_tasks") or []
    restored: List[str] = []
    failed: List[Tuple[str, str]] = []
    remaining: List[Dict[str, str]] = []

    for item in raw_tasks:
        if isinstance(item, dict):
            tname = str(item.get("name") or "").strip()
            entry = {"name": tname, "prev_state": str(item.get("prev_state") or "Ready")}
        else:
            tname = str(item).strip()
            entry = {"name": tname, "prev_state": "Ready"}
        if not tname:
            continue
        ok, err = _set_scheduled_task_enabled(tname, True)
        if ok:
            restored.append(tname)
        else:
            failed.append((tname, err))
            remaining.append(entry)

    record["disabled_tasks"] = remaining
    return restored, failed


def is_safe_to_lockdown(exe_path: str, whitelist: Optional[List[str]] = None) -> Tuple[bool, str]:
    """校验该软件是否允许加入「彻底封停」名单（仅按程序名与路径校验，不传假 PID 0）。"""
    if not exe_path:
        return False, "无法获取该软件的可执行文件路径，不能加入封停名单。"
    p = Path(exe_path)
    name = p.name
    key = normalize_proc_key(name)
    win_dir = os.environ.get("SystemRoot", r"C:\Windows").lower()
    if str(p).lower().startswith(win_dir + "\\"):
        return False, f"拒绝封停 Windows 系统目录程序：{name}"
    if is_protected_process(name, pid=None):
        return False, f"拒绝封停系统关键进程：{name}"
    if whitelist and key in {normalize_proc_key(x) for x in whitelist}:
        return False, f"「{name}」当前在白名单中，请先移出白名单再封停。"
    try:
        self_exe = os.path.normcase(psutil.Process(os.getpid()).exe())
        if os.path.normcase(str(p)) == self_exe:
            return False, "不能封停轻盾管家自身。"
    except Exception:
        pass
    return True, ""


def lockdown_app_by_path(
    exe_path: str,
    label: str = "",
    whitelist: Optional[List[str]] = None,
    tasks_to_disable: Optional[List[Dict[str, str]]] = None,
) -> Tuple[bool, str, Dict[str, object]]:
    """
    彻底封停指定软件：
    1) 仅禁用经用户确认的关联计划任务（保存原始状态以便恢复）
    2) 结束该精确路径当前运行的所有进程实例
    3) 返回持久化封停条目，交由后台看门狗持续拦截偷跑，直到用户点击「启动并放行」
    """
    ok, err = is_safe_to_lockdown(exe_path, whitelist)
    if not ok:
        return False, err, {}

    norm_path = os.path.normcase(str(Path(exe_path)))
    killed = 0
    denied = 0
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pe = proc.exe()
            if pe and os.path.normcase(pe) == norm_path:
                proc.kill()
                try:
                    proc.wait(timeout=1.5)
                except psutil.TimeoutExpired:
                    pass
                killed += 1
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, PermissionError):
            denied += 1
        except Exception:
            continue

    disabled_tasks: List[Dict[str, str]] = []
    task_errors: List[str] = []
    for t in (tasks_to_disable or []):
        tname = str(t.get("name") or "").strip() if isinstance(t, dict) else str(t).strip()
        pstate = str(t.get("state") or t.get("prev_state") or "Ready") if isinstance(t, dict) else "Ready"
        if not tname:
            continue
        t_ok, t_err = _set_scheduled_task_enabled(tname, False)
        if t_ok:
            disabled_tasks.append({"name": tname, "prev_state": pstate})
        else:
            task_errors.append(f"{tname}（{t_err}）")

    record: Dict[str, object] = {
        "key": normalize_proc_key(Path(exe_path).name),
        "label": label or Path(exe_path).stem,
        "exe_path": str(Path(exe_path)),
        "locked": True,
        "disabled_tasks": disabled_tasks,
        "hits": 0,
    }
    msg = f"已彻底封停「{record['label']}」：结束 {killed} 个实例"
    if disabled_tasks:
        msg += f"，禁用 {len(disabled_tasks)} 个已确认的计划任务"
    if task_errors:
        msg += f"（{len(task_errors)} 个任务禁用失败：{'；'.join(task_errors[:3])}）"
    if denied:
        msg += f"（另有 {denied} 个高权限实例需管理员提权拦截）"
    msg += "。此后该程序将禁止偷跑自启，点击「一键启动并放行」即可随时打开。"
    return True, msg, record


def launch_and_unlock_app(record: Dict[str, object], restore_tasks: bool = False) -> Tuple[bool, str]:
    """按需启动：解除封停拦截，可选恢复已禁用的计划任务，并立即启动该软件。"""
    exe_path = str(record.get("exe_path") or "")
    if not exe_path or not Path(exe_path).exists():
        return False, f"找不到程序文件：{exe_path}"
    record["locked"] = False

    task_note = ""
    if restore_tasks and record.get("disabled_tasks"):
        restored, failed = restore_disabled_tasks(record)
        if restored:
            task_note += f"\n已恢复计划任务：{', '.join(restored)}"
        if failed:
            detail = "；".join(f"{n}({e})" for n, e in failed)
            task_note += f"\n以下计划任务恢复失败（已保留记录，可提权后重试）：{detail}"

    try:
        os.startfile(exe_path)
        return True, f"已放行并启动「{record.get('label') or Path(exe_path).name}」{task_note}"
    except Exception as exc:
        return False, f"启动失败：{exc}{task_note}"


def enforce_locked_apps(locked_apps: Dict[str, Dict[str, object]], failed_pids: set) -> List[str]:
    """
    后台看门狗巡检：仅针对用户明确开启「彻底封停 (locked=True)」的精确路径软件，
    一旦发现其试图偷偷自启，立即自动终止并记录拦截日志。
    """
    active_map: Dict[str, Dict[str, object]] = {}
    for k, rec in (locked_apps or {}).items():
        if rec and rec.get("locked") and rec.get("exe_path"):
            active_map[os.path.normcase(str(rec["exe_path"]))] = rec
    if not active_map:
        return []

    logs: List[str] = []
    for proc in psutil.process_iter(["pid", "name"]):
        pid = proc.info.get("pid")
        if not pid or pid == os.getpid():
            continue
        try:
            pe = proc.exe()
            if not pe:
                continue
            norm = os.path.normcase(pe)
            rec = active_map.get(norm)
            if not rec:
                continue
            if (norm, pid) in failed_pids:
                continue
            proc.kill()
            rec["hits"] = int(rec.get("hits", 0) or 0) + 1
            logs.append(f"{time.strftime('%H:%M:%S')} 已拦截偷跑：{rec.get('label')} (PID {pid})")
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, PermissionError):
            if pe:
                norm = os.path.normcase(pe)
                if (norm, pid) not in failed_pids:
                    failed_pids.add((norm, pid))
                    logs.append(f"{time.strftime('%H:%M:%S')} 拦截 {proc.info.get('name')} (PID {pid}) 权限不足，请提权")
        except Exception:
            continue
    return logs

