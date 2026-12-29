import ctypes
import os
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Tuple

import psutil

from config import is_protected_process, lookup_app_meta, normalize_proc_key
from core.proc_net import ProcessNetworkTracker
from core.process_killer import ServiceRecord, scan_running_app_services

# Windows API constants
PROCESS_SET_QUOTA = 0x0100
PROCESS_QUERY_INFORMATION = 0x0400
WM_CLOSE = 0x0010

_kernel32 = ctypes.windll.kernel32
_psapi = ctypes.windll.psapi
_user32 = ctypes.windll.user32

_WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)


@dataclass
class DiskStat:
    device: str
    mountpoint: str
    total_gb: float
    used_gb: float
    free_gb: float
    percent: float


@dataclass
class ProcessEntry:
    pid: int
    name: str
    key: str
    label: str
    category: str
    advice: str
    desc: str
    mem_mb: float
    cpu_pct: float
    status: str
    exe_path: str
    protected: bool
    whitelisted: bool
    activity_tag: str = "后台运行中"
    service_names: List[str] = field(default_factory=list)
    io_mbs: float = 0.0
    net_up_kbps: float = 0.0
    net_down_kbps: float = 0.0
    net_conns: int = 0
    create_time: float = 0.0
    high_load_streak: int = 0


@dataclass
class AppGroup:
    key: str
    name: str
    label: str
    category: str
    advice: str
    desc: str
    count: int
    total_mem_mb: float
    total_cpu_pct: float
    pids: List[int] = field(default_factory=list)
    exe_path: str = ""
    protected: bool = False
    whitelisted: bool = False
    activity_tag: str = "后台运行中"
    activity_level: str = "normal"  # "active" | "io" | "watchdog" | "idle_heavy" | "suppressed" | "normal"
    service_names: List[str] = field(default_factory=list)
    io_mbs: float = 0.0
    net_up_kbps: float = 0.0
    net_down_kbps: float = 0.0
    net_conns: int = 0
    has_visible_window: bool = False
    suppressed: bool = False
    high_load_streak: int = 0


@dataclass
class TimelineAppPeak:
    key: str
    name: str
    label: str
    cpu_pct: float
    mem_mb: float
    io_mbs: float
    pids: List[int] = field(default_factory=list)
    count: int = 1
    gpu_mem_mb: Optional[float] = None
    service_names: List[str] = field(default_factory=list)


@dataclass
class TimelinePoint:
    timestamp: float
    time_str: str
    cpu_pct: float
    mem_pct: float
    mem_free_gb: float
    disk_read_mbs: float
    disk_write_mbs: float
    disk_total_mbs: float
    mem_used_gb: float = 0.0
    mem_total_gb: float = 0.0
    gpu_available: bool = False
    gpu_pct: Optional[float] = None
    gpu_temp_c: Optional[float] = None
    gpu_mem_used_mb: Optional[float] = None
    gpu_mem_total_mb: Optional[float] = None
    gpu_name: str = ""
    top_cpu: List[TimelineAppPeak] = field(default_factory=list)
    top_mem: List[TimelineAppPeak] = field(default_factory=list)
    top_io: List[TimelineAppPeak] = field(default_factory=list)
    top_gpu: List[TimelineAppPeak] = field(default_factory=list)
    has_process_detail: bool = False
    cpu_baseline_ready: bool = True
    process_sample_time_str: str = ""


@dataclass
class SystemSnapshot:
    cpu_pct: float
    cpu_count: int
    mem_total_gb: float
    mem_used_gb: float
    mem_free_gb: float
    mem_pct: float
    net_up_kbps: float
    net_down_kbps: float
    disk_read_mbs: float
    disk_write_mbs: float
    uptime_hours: float
    disks: List[DiskStat]
    health_score: int
    health_issues: List[str]
    heavy_apps_note: str
    process_count: int


def _get_visible_window_pids() -> set[int]:
    """快速获取当前拥有可见顶层窗口的 PID 集合（耗时 < 2ms）"""
    visible: set[int] = set()

    def _cb(hwnd, _lparam):
        if _user32.IsWindowVisible(hwnd):
            length = _user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                pid = ctypes.c_ulong(0)
                _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value:
                    visible.add(pid.value)
        return True

    cb = _WNDENUMPROC(_cb)
    try:
        _user32.EnumWindows(cb, 0)
    except Exception:
        pass
    return visible


class SystemMonitor:
    def __init__(self) -> None:
        self._last_net = psutil.net_io_counters()
        self._last_disk = psutil.disk_io_counters()
        self._last_time = time.monotonic()
        self._cpu_logical = psutil.cpu_count(logical=True) or 1
        self._cpu_history: Deque[float] = deque(maxlen=5)
        self._mem_history: Deque[float] = deque(maxlen=5)

        # 缓存服务映射（每 12 秒刷新一次，避免每次采样都遍历系统 SCM）
        self._last_svc_scan_time = 0.0
        self._cached_svc_list: List[ServiceRecord] = []
        self._cached_svc_by_key: Dict[str, List[ServiceRecord]] = {}
        self._cached_svc_by_pid: Dict[int, ServiceRecord] = {}

        # 按进程实例计算读写速率、CPU 差值与路径缓存（含失败路径负缓存，避免反复触发权限异常）
        self._paths: Dict[Tuple[int, float], str] = {}
        self._failed_paths: set[Tuple[int, float]] = set()
        self._last_proc_cpu: Dict[Tuple[int, float], Tuple[float, float]] = {}
        self._last_proc_io: Dict[Tuple[int, float], Tuple[int, float]] = {}
        self._proc_sample_count: int = 0
        self._last_process_sample_time_str: str = ""

        # 最近 15 分钟卡顿回溯时间轴（按 2 秒刷新最多保留 480 个点，且按 900 秒时间窗裁剪）
        self._timeline: Deque[TimelinePoint] = deque(maxlen=480)
        # 持续高负载轮次统计（用于任务管理器“持续高负载”筛选）
        self._group_high_load_streak: Dict[str, int] = {}
        self._pid_high_load_streak: Dict[Tuple[int, float], int] = {}
        self._proc_net_tracker = ProcessNetworkTracker()

        self._cpu_times = psutil.cpu_times()

    @property
    def proc_net_speed_supported(self) -> bool:
        return self._proc_net_tracker.speed_supported

    @property
    def cpu_baseline_ready(self) -> bool:
        """首次进程采样仅用于建立 psutil CPU 基线，第二次采样后才输出有效差值排行"""
        return self._proc_sample_count >= 2

    @property
    def last_process_sample_time_str(self) -> str:
        return self._last_process_sample_time_str

    def get_timeline_history(self, window_sec: float = 900.0) -> List[TimelinePoint]:
        cutoff = time.time() - window_sec
        return [pt for pt in self._timeline if pt.timestamp >= cutoff]

    def get_app_history(self, app_key: str, window_sec: float = 90.0) -> List[Tuple[str, float, float, float]]:
        """返回指定应用最近 window_sec 秒的 (time_str, cpu_pct, mem_mb, io_mbs) 轨迹"""
        target = (app_key or "").strip().lower()
        if not target:
            return []
        out: List[Tuple[str, float, float, float]] = []
        for pt in self.get_timeline_history(window_sec):
            found: Optional[TimelineAppPeak] = None
            for lst in (pt.top_cpu, pt.top_mem, pt.top_io, pt.top_gpu):
                for item in lst:
                    if item.key.lower() == target:
                        found = item
                        break
                if found is not None:
                    break
            if found is not None:
                out.append((pt.time_str, found.cpu_pct, found.mem_mb, found.io_mbs))
            elif pt.has_process_detail:
                out.append((pt.time_str, 0.0, 0.0, 0.0))
        return out

    def record_timeline_point(
        self,
        snap: SystemSnapshot,
        groups: Optional[List[AppGroup]] = None,
        has_process_detail: bool = False,
        gpu_snap: Optional[object] = None,
    ) -> TimelinePoint:
        now_wall = time.time()
        src = list(groups or [])

        # 汇总每个应用的 GPU 显存占用（若 nvidia-smi 提供进程级数据）
        gpu_by_key: Dict[str, float] = {}
        gpu_pid_map: Dict[str, List[int]] = {}
        gpu_name_map: Dict[str, str] = {}
        gpu_avail = bool(gpu_snap and getattr(gpu_snap, "available", False))
        if gpu_avail:
            for gp in getattr(gpu_snap, "processes", []) or []:
                g_key = normalize_proc_key(getattr(gp, "name", "") or "")
                if not g_key:
                    continue
                g_mem = getattr(gp, "used_mem_mb", None)
                if g_mem is not None:
                    gpu_by_key[g_key] = gpu_by_key.get(g_key, 0.0) + float(g_mem)
                else:
                    gpu_by_key.setdefault(g_key, 0.0)
                gpu_pid_map.setdefault(g_key, []).append(int(getattr(gp, "pid", 0) or 0))
                gpu_name_map.setdefault(g_key, str(getattr(gp, "name", g_key)))

        def _to_peak(g: AppGroup) -> TimelineAppPeak:
            g_mem = gpu_by_key.get(g.key)
            return TimelineAppPeak(
                key=g.key,
                name=g.name,
                label=g.label,
                cpu_pct=round(g.total_cpu_pct, 1),
                mem_mb=round(g.total_mem_mb, 1),
                io_mbs=round(g.io_mbs, 2),
                pids=list(g.pids[:8]),
                count=g.count,
                gpu_mem_mb=round(g_mem, 1) if g_mem is not None else None,
                service_names=list(g.service_names[:4]),
            )

        top_cpu = [_to_peak(g) for g in sorted(src, key=lambda x: x.total_cpu_pct, reverse=True)[:8]] if src else []
        top_mem = [_to_peak(g) for g in sorted(src, key=lambda x: x.total_mem_mb, reverse=True)[:8]] if src else []
        top_io = [_to_peak(g) for g in sorted(src, key=lambda x: x.io_mbs, reverse=True)[:8]] if src else []

        top_gpu: List[TimelineAppPeak] = []
        if gpu_avail and gpu_by_key:
            group_by_key = {g.key: g for g in src}
            for g_key, g_mem in sorted(gpu_by_key.items(), key=lambda kv: kv[1], reverse=True)[:8]:
                g = group_by_key.get(g_key)
                if g is not None:
                    top_gpu.append(_to_peak(g))
                else:
                    meta = lookup_app_meta(gpu_name_map.get(g_key, g_key))
                    top_gpu.append(
                        TimelineAppPeak(
                            key=g_key,
                            name=gpu_name_map.get(g_key, f"{g_key}.exe"),
                            label=meta.get("label", g_key),
                            cpu_pct=0.0,
                            mem_mb=0.0,
                            io_mbs=0.0,
                            pids=gpu_pid_map.get(g_key, [])[:8],
                            count=len(gpu_pid_map.get(g_key, [])),
                            gpu_mem_mb=round(g_mem, 1),
                        )
                    )

        now_str = time.strftime("%H:%M:%S", time.localtime(now_wall))
        has_detail = has_process_detail and bool(src)
        proc_ts_str = now_str if has_detail else self._last_process_sample_time_str

        pt = TimelinePoint(
            timestamp=now_wall,
            time_str=now_str,
            cpu_pct=round(snap.cpu_pct, 1),
            mem_pct=round(snap.mem_pct, 1),
            mem_free_gb=round(snap.mem_free_gb, 2),
            mem_used_gb=round(snap.mem_used_gb, 2),
            mem_total_gb=round(snap.mem_total_gb, 2),
            disk_read_mbs=round(snap.disk_read_mbs, 2),
            disk_write_mbs=round(snap.disk_write_mbs, 2),
            disk_total_mbs=round(snap.disk_read_mbs + snap.disk_write_mbs, 2),
            gpu_available=gpu_avail,
            gpu_pct=round(float(getattr(gpu_snap, "gpu_util", 0.0)), 1) if gpu_avail else None,
            gpu_temp_c=round(float(getattr(gpu_snap, "temp_c", 0.0)), 1) if gpu_avail else None,
            gpu_mem_used_mb=round(float(getattr(gpu_snap, "mem_used_mb", 0.0)), 1) if gpu_avail else None,
            gpu_mem_total_mb=round(float(getattr(gpu_snap, "mem_total_mb", 0.0)), 1) if gpu_avail else None,
            gpu_name=str(getattr(gpu_snap, "name", "") or "") if gpu_avail else "",
            top_cpu=top_cpu if self.cpu_baseline_ready else [],
            top_mem=top_mem,
            top_io=top_io,
            top_gpu=top_gpu,
            has_process_detail=has_detail,
            cpu_baseline_ready=self.cpu_baseline_ready,
            process_sample_time_str=proc_ts_str,
        )
        self._timeline.append(pt)
        cutoff = now_wall - 900.0
        while len(self._timeline) > 1 and self._timeline[0].timestamp < cutoff:
            self._timeline.popleft()
        return pt

    def get_cached_services(self, force_refresh: bool = False) -> Tuple[List[ServiceRecord], Dict[str, List[ServiceRecord]]]:
        now = time.monotonic()
        if force_refresh or (now - self._last_svc_scan_time) > 25.0 or not self._last_svc_scan_time:
            records, by_key, by_pid = scan_running_app_services(include_stopped_third_party=False)
            self._cached_svc_list = records
            self._cached_svc_by_key = by_key
            self._cached_svc_by_pid = by_pid
            self._last_svc_scan_time = now
        return self._cached_svc_list, self._cached_svc_by_key

    def get_system_snapshot(self, groups: Optional[List[AppGroup]] = None) -> SystemSnapshot:
        """轻量级硬件与健康评分采样（约 15ms，不枚举进程详情）"""
        now = time.monotonic()
        dt = max(now - self._last_time, 1e-6)

        times = psutil.cpu_times()
        elapsed = sum(times) - sum(self._cpu_times)
        idle = times.idle - self._cpu_times.idle
        self._cpu_times = times
        cpu_pct = round(100 * max(0, min(1, 1 - idle / elapsed)), 1) if elapsed > 0 else 0.0
        vm = psutil.virtual_memory()
        mem_total_gb = round(vm.total / (1024 ** 3), 2)
        mem_used_gb = round(vm.used / (1024 ** 3), 2)
        mem_free_gb = round(vm.available / (1024 ** 3), 2)
        mem_pct = round(vm.percent, 1)

        self._cpu_history.append(cpu_pct)
        self._mem_history.append(mem_pct)
        avg_cpu = sum(self._cpu_history) / len(self._cpu_history)
        avg_mem = sum(self._mem_history) / len(self._mem_history)

        net_now = psutil.net_io_counters()
        net_up_kbps = net_down_kbps = 0.0
        if net_now and self._last_net:
            net_up_kbps = max(0.0, (net_now.bytes_sent - self._last_net.bytes_sent) / dt / 1024.0)
            net_down_kbps = max(0.0, (net_now.bytes_recv - self._last_net.bytes_recv) / dt / 1024.0)
        self._last_net = net_now

        disk_now = psutil.disk_io_counters()
        if disk_now and self._last_disk:
            disk_read_mbs = max(0.0, (disk_now.read_bytes - self._last_disk.read_bytes) / dt / (1024 ** 2))
            disk_write_mbs = max(0.0, (disk_now.write_bytes - self._last_disk.write_bytes) / dt / (1024 ** 2))
        else:
            disk_read_mbs = 0.0
            disk_write_mbs = 0.0
        self._last_disk = disk_now
        self._last_time = now

        uptime_hours = round((time.time() - psutil.boot_time()) / 3600.0, 1)

        disks: List[DiskStat] = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts.lower() or not part.fstype:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
                disks.append(
                    DiskStat(
                        device=part.device.rstrip("\\"),
                        mountpoint=part.mountpoint,
                        total_gb=round(usage.total / (1024 ** 3), 1),
                        used_gb=round(usage.used / (1024 ** 3), 1),
                        free_gb=round(usage.free / (1024 ** 3), 1),
                        percent=round(usage.percent, 1),
                    )
                )
            except Exception:
                continue

        # ---------------- 贴近真实卡顿的健康分计算 ---------------- #
        score = 100
        issues: List[str] = []

        if mem_free_gb < 2.0 or avg_mem >= 92:
            score -= 36
            issues.append(f"可用物理内存告急（仅剩 {mem_free_gb} GB，持续占用 {avg_mem:.0f}%）")
        elif mem_free_gb < 4.0 or avg_mem >= 85:
            score -= 22
            issues.append(f"物理内存压力较大（剩余 {mem_free_gb} GB，持续占用 {avg_mem:.0f}%）")
        elif mem_free_gb < 6.5 or avg_mem >= 78:
            score -= 10
            issues.append(f"物理内存占用偏高（剩余 {mem_free_gb} GB，占用 {mem_pct:.0f}%）")

        if avg_cpu >= 80:
            score -= 24
            issues.append(f"CPU 持续高负载（近期均值 {avg_cpu:.0f}%，当前 {cpu_pct:.0f}%）")
        elif avg_cpu >= 55:
            score -= 12
            issues.append(f"CPU 负载偏高（近期均值 {avg_cpu:.0f}%）")

        c_disk = next((d for d in disks if d.device.upper().startswith("C:")), None)
        if c_disk:
            if c_disk.free_gb < 20 or c_disk.percent >= 92:
                score -= 20
                issues.append(f"C 盘空间告急（仅剩 {c_disk.free_gb} GB，已用 {c_disk.percent}%）")
            elif c_disk.free_gb < 40 or c_disk.percent >= 84:
                score -= 10
                issues.append(f"C 盘占用较高（剩余 {c_disk.free_gb} GB，已用 {c_disk.percent}%）")

        if uptime_hours >= 72:
            score -= 8
            issues.append(f"系统已连续运行 {uptime_hours} 小时，建议择机重启释放系统缓存")
        elif uptime_hours >= 48:
            score -= 4
            issues.append(f"系统已连续运行 {uptime_hours} 小时")

        heavy_apps_note = ""
        if groups:
            top_heavy = [
                g for g in groups
                if not g.protected and g.total_mem_mb >= 600
            ][:3]
            if top_heavy:
                parts = [
                    f"{g.label} ({g.total_mem_mb / 1024:.1f} GB)" if g.total_mem_mb >= 1024 else f"{g.label} ({g.total_mem_mb:.0f} MB)"
                    for g in top_heavy
                ]
                heavy_apps_note = "当前主要内存大户（参考）：" + "、".join(parts)

        score = max(15, min(100, score))
        if not issues:
            issues.append("曲速核心、可用内存与存储阵列均处于流畅战备状态")

        return SystemSnapshot(
            cpu_pct=cpu_pct,
            cpu_count=self._cpu_logical,
            mem_total_gb=mem_total_gb,
            mem_used_gb=mem_used_gb,
            mem_free_gb=mem_free_gb,
            mem_pct=mem_pct,
            net_up_kbps=round(net_up_kbps, 1),
            net_down_kbps=round(net_down_kbps, 1),
            disk_read_mbs=round(disk_read_mbs, 2),
            disk_write_mbs=round(disk_write_mbs, 2),
            uptime_hours=uptime_hours,
            disks=disks,
            health_score=score,
            health_issues=issues,
            heavy_apps_note=heavy_apps_note,
            process_count=len(psutil.pids()),
        )

    def _diagnose_group_activity(self, g: AppGroup) -> Tuple[str, str]:
        """根据 CPU、进程读写速率、服务守护、窗口可见性与内存占量，翻译“该软件正在后台干嘛”"""
        if g.total_cpu_pct >= 12.0:
            return f"⚡ 密集算力运算中 (CPU {g.total_cpu_pct:.0f}%)", "active"
        if (g.net_up_kbps + g.net_down_kbps) >= 256.0:
            up_m = g.net_up_kbps / 1024.0
            dn_m = g.net_down_kbps / 1024.0
            if up_m >= 0.5 and up_m >= dn_m:
                return f"📤 高速上传中 ({up_m:.1f} MB/s)", "io"
            if dn_m >= 0.5:
                return f"📥 高速下载中 ({dn_m:.1f} MB/s)", "io"
            return f"🌐 正在联网传输 (↓{g.net_down_kbps:.0f} ↑{g.net_up_kbps:.0f} KB/s)", "io"
        if g.io_mbs >= 1.2:
            return f"💾 进程读写活动 ({g.io_mbs:.1f} MB/s)", "io"
        if g.service_names:
            svc_tag = g.service_names[0]
            return f"🛡️ 关联运行中服务 [{svc_tag}]", "watchdog"
        if g.total_cpu_pct >= 2.5:
            if g.has_visible_window:
                return f"🖥️ 有可见窗口且活跃 (CPU {g.total_cpu_pct:.1f}%)", "active"
            return f"🔄 后台活动中 (CPU {g.total_cpu_pct:.1f}%)", "active"
        if not g.has_visible_window and g.total_mem_mb >= 350 and not g.protected:
            mem_s = f"{g.total_mem_mb / 1024:.1f}GB" if g.total_mem_mb >= 1024 else f"{g.total_mem_mb:.0f}MB"
            return f"💤 后台低负载（占用 {mem_s} 内存）", "idle_heavy"
        if g.has_visible_window:
            return "🌐 窗口运行中（低负载）", "normal"
        if g.count >= 6 and g.total_mem_mb >= 200:
            return f"🧩 多进程后台驻留（{g.count} 个进程）", "idle_heavy"
        return "📡 后台低负载", "normal"

    def get_processes_and_groups(
        self,
        whitelist: List[str],
        suppressed_apps: Optional[List[str]] = None,
    ) -> Tuple[List[ProcessEntry], List[AppGroup]]:
        """在后台线程中采样进程列表，并结合服务与进程读写速率生成实时“正在干嘛”行为画像"""
        wl = {normalize_proc_key(x) for x in whitelist}
        sup = {normalize_proc_key(x) for x in (suppressed_apps or [])}
        _, svc_by_key = self.get_cached_services(force_refresh=False)
        visible_pids = _get_visible_window_pids()
        proc_net_map = self._proc_net_tracker.sample()

        entries: List[ProcessEntry] = []
        group_map: Dict[str, AppGroup] = {}

        paths: Dict[Tuple[int, float], str] = {}
        next_failed_paths: set[Tuple[int, float]] = set()
        current_cpu: Dict[Tuple[int, float], Tuple[float, float]] = {}
        current_io: Dict[Tuple[int, float], Tuple[int, float]] = {}
        now_mono = time.monotonic()

        # 关键性能优化：严禁传入 "status"（Windows 下 psutil 拉取 status 会逐进程枚举全部线程，单次耗时 1.8 秒）；
        # 一次性批量读取 mem/cpu_times/io_counters/create_time，整机 350+ 进程仅耗时约 25 ms（提速 ~70 倍）。
        attrs = ["pid", "name", "memory_info", "create_time", "cpu_times", "io_counters"]
        for proc in psutil.process_iter(attrs=attrs):
            try:
                info = proc.info
                pid = info["pid"]
                name = info["name"] or f"PID-{pid}"
                key = normalize_proc_key(name)
                mem_info = info.get("memory_info")
                mem_mb = round((mem_info.rss if mem_info else 0) / (1024 ** 2), 1)
                created = info.get("create_time") or 0.0
                identity = (pid, created)

                # 使用批读的 cpu_times 做差值，无需二次逐进程调用 proc.cpu_percent()
                cpu_pct = 0.0
                ct = info.get("cpu_times")
                if ct is not None and created > 0.0:
                    total_c = float(getattr(ct, "user", 0.0)) + float(getattr(ct, "system", 0.0))
                    current_cpu[identity] = (total_c, now_mono)
                    prev_c = self._last_proc_cpu.get(identity)
                    if prev_c is not None and now_mono > prev_c[1]:
                        dt_c = now_mono - prev_c[1]
                        delta_c = max(0.0, total_c - prev_c[0])
                        raw_pct = (delta_c / dt_c) * 100.0
                        cpu_pct = round(min(100.0, raw_pct / self._cpu_logical), 1)

                # 使用批读的 io_counters 直接计算读写吞吐 MB/s，无需二次系统调用
                io_mbs = 0.0
                io = info.get("io_counters")
                if io is not None and created > 0.0:
                    total_io = int(getattr(io, "read_bytes", 0)) + int(getattr(io, "write_bytes", 0))
                    current_io[identity] = (total_io, now_mono)
                    prev_io = self._last_proc_io.get(identity)
                    if prev_io is not None and now_mono > prev_io[1]:
                        io_mbs = round(
                            max(0, total_io - prev_io[0]) / (now_mono - prev_io[1]) / (1024 ** 2),
                            2,
                        )

                meta = lookup_app_meta(name)
                protected = is_protected_process(name, pid)
                whitelisted = key in wl
                svcs = [
                    s.service_name for s in svc_by_key.get(key, [])
                    if s.pid == pid and s.status == "running"
                ]

                path = ""
                if created > 0.0 and (key in sup or (not protected and not whitelisted and not svcs)):
                    cached = self._paths.get(identity)
                    if cached:
                        path = cached
                        paths[identity] = path
                    elif identity not in self._failed_paths:
                        try:
                            path = proc.exe() or ""
                            if path:
                                paths[identity] = path
                            else:
                                next_failed_paths.add(identity)
                        except psutil.Error:
                            next_failed_paths.add(identity)
                    else:
                        next_failed_paths.add(identity)

                net_up, net_down, net_conns = proc_net_map.get(pid, (0.0, 0.0, 0))
                entry = ProcessEntry(
                    pid=pid,
                    name=name,
                    key=key,
                    label=meta["label"],
                    category=meta["category"],
                    advice=meta["advice"],
                    desc=meta["desc"],
                    mem_mb=mem_mb,
                    cpu_pct=cpu_pct,
                    status="running",
                    exe_path=path,
                    protected=protected,
                    whitelisted=whitelisted,
                    service_names=svcs,
                    io_mbs=io_mbs,
                    net_up_kbps=net_up,
                    net_down_kbps=net_down,
                    net_conns=net_conns,
                    create_time=created,
                )
                entries.append(entry)

                if key not in group_map:
                    group_map[key] = AppGroup(
                        key=key,
                        name=name,
                        label=meta["label"],
                        category=meta["category"],
                        advice=meta["advice"],
                        desc=meta["desc"],
                        count=0,
                        total_mem_mb=0.0,
                        total_cpu_pct=0.0,
                        pids=[],
                        exe_path=path,
                        protected=protected,
                        whitelisted=whitelisted,
                        service_names=[],
                        suppressed=(key in sup),
                    )
                grp = group_map[key]
                grp.service_names.extend(svcs)
                grp.count += 1
                grp.total_mem_mb = round(grp.total_mem_mb + mem_mb, 1)
                grp.total_cpu_pct = round(grp.total_cpu_pct + cpu_pct, 1)
                grp.io_mbs += io_mbs
                grp.net_up_kbps = round(grp.net_up_kbps + net_up, 1)
                grp.net_down_kbps = round(grp.net_down_kbps + net_down, 1)
                grp.net_conns += net_conns
                if not grp.exe_path and path:
                    grp.exe_path = path
                grp.pids.append(pid)
                if pid in visible_pids:
                    grp.has_visible_window = True
                if protected:
                    grp.protected = True
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        entries.sort(key=lambda x: x.mem_mb, reverse=True)
        groups = sorted(group_map.values(), key=lambda g: g.total_mem_mb, reverse=True)

        self._paths = paths
        self._failed_paths = next_failed_paths
        self._last_proc_cpu = current_cpu
        self._last_proc_io = current_io
        for grp in groups:
            grp.io_mbs = round(grp.io_mbs, 2)

        # 生成每个软件组的“正在干嘛”中文实时动态，并统计持续高负载轮次
        next_grp_streak: Dict[str, int] = {}
        key_activity: Dict[str, str] = {}
        for grp in groups:
            is_high = (grp.total_cpu_pct >= 10.0) or (grp.io_mbs >= 2.0) or (grp.total_mem_mb >= 1200.0 and not grp.protected)
            streak = (self._group_high_load_streak.get(grp.key, 0) + 1) if is_high else 0
            grp.high_load_streak = streak
            if streak > 0:
                next_grp_streak[grp.key] = streak
            tag, level = self._diagnose_group_activity(grp)
            grp.activity_tag = tag
            grp.activity_level = level
            key_activity[grp.key] = tag
        self._group_high_load_streak = next_grp_streak

        next_pid_streak: Dict[Tuple[int, float], int] = {}
        for entry in entries:
            entry.activity_tag = key_activity.get(entry.key, "📡 后台待命")
            ident = (entry.pid, entry.create_time)
            is_high_p = (entry.cpu_pct >= 8.0) or (entry.io_mbs >= 1.5) or (entry.mem_mb >= 800.0 and not entry.protected)
            p_streak = (self._pid_high_load_streak.get(ident, 0) + 1) if is_high_p else 0
            entry.high_load_streak = p_streak
            if p_streak > 0:
                next_pid_streak[ident] = p_streak
        self._pid_high_load_streak = next_pid_streak
        self._proc_sample_count += 1
        self._last_process_sample_time_str = time.strftime("%H:%M:%S", time.localtime())

        return entries, groups


def get_process_exe_path(pids: List[int]) -> str:
    """按需查询单个软件组的可执行文件路径（仅在用户右键「打开文件位置」时调用）"""
    for pid in pids:
        try:
            exe = psutil.Process(pid).exe()
            if exe and os.path.exists(exe):
                return exe
        except Exception:
            continue
    return ""


def trim_process_memory(pid: int) -> bool:
    """安全调用 Windows EmptyWorkingSet 整理进程工作集中的闲置内存页"""
    if pid in (0, 4):
        return False
    handle = _kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_QUERY_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        res = _psapi.EmptyWorkingSet(handle)
        return bool(res)
    finally:
        _kernel32.CloseHandle(handle)


def trim_all_safe_memory() -> Tuple[int, float]:
    """
    调用 EmptyWorkingSet 整理全系统可访问进程工作集。
    返回 (成功整理进程数, 操作前后可用物理内存变化 MB，可能为正/零/负)。
    """
    before_avail = psutil.virtual_memory().available
    trimmed = 0
    for proc in psutil.process_iter(attrs=["pid"]):
        pid = proc.info["pid"]
        if pid in (0, 4, os.getpid()):
            continue
        try:
            if trim_process_memory(pid):
                trimmed += 1
        except Exception:
            continue
    time.sleep(0.35)
    after_avail = psutil.virtual_memory().available
    delta_mb = round((after_avail - before_avail) / (1024 ** 2), 1)
    return trimmed, delta_mb


def _post_wm_close_to_pids(target_pids: Dict[int, psutil.Process]) -> int:
    """向属于 target_pids 的顶层窗口发送 WM_CLOSE，请求应用正常保存并退出"""
    sent = 0

    def _callback(hwnd, _lparam):
        nonlocal sent
        pid = ctypes.c_ulong(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in target_pids and _user32.IsWindowVisible(hwnd):
            try:
                if target_pids[pid.value].is_running() and _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0):
                    sent += 1
            except psutil.Error:
                pass
        return True

    cb = _WNDENUMPROC(_callback)
    _user32.EnumWindows(cb, 0)
    return sent


def request_graceful_close_pids(
    pids: List[int],
    timeout: float = 3.5,
    expected: Optional[Dict[int, float]] = None,
) -> Tuple[int, List[Tuple[int, str]], List[str]]:
    """
    优先通过 WM_CLOSE 请求目标进程正常退出（不强杀，避免丢失未保存内容）。
    返回: (已正常退出进程数, 超时仍存活的 [(pid, name)], 被保护跳过的提示列表)
    """
    safe_procs: List[psutil.Process] = []
    skipped_notes: List[str] = []
    target_pid_set: Dict[int, psutil.Process] = {}

    for pid in dict.fromkeys(pids):
        try:
            p = psutil.Process(pid)
            if expected is not None and expected.get(pid) != p.create_time():
                skipped_notes.append(f"PID {pid} 身份已变化，已跳过")
                continue
            name = p.name()
            if is_protected_process(name, pid):
                skipped_notes.append(f"受保护系统进程已跳过: {name} ({pid})")
                continue
            safe_procs.append(p)
            target_pid_set[pid] = p
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            skipped_notes.append(f"权限不足，无法访问 PID {pid}")
            continue

    if not safe_procs:
        return 0, [], skipped_notes

    sent_windows = _post_wm_close_to_pids(target_pid_set)
    wait_sec = timeout if sent_windows > 0 else 0.5
    gone, alive = psutil.wait_procs(safe_procs, timeout=wait_sec)

    still_running: List[Tuple[int, str]] = []
    for p in alive:
        try:
            if p.is_running():
                still_running.append((p.pid, p.name()))
            else:
                gone.append(p)
        except psutil.NoSuchProcess:
            gone.append(p)
        except Exception:
            still_running.append((p.pid, f"PID-{p.pid}"))

    return len(gone), still_running, skipped_notes


def force_kill_pids(pids: List[int]) -> Tuple[int, int, List[str]]:
    """兼容旧接口：调用深度强杀进程树"""
    from core.process_killer import deep_kill_pids

    res = deep_kill_pids(pids)
    failed = len(set(pids)) - res.killed_count
    errs = list(res.messages)
    if res.need_admin:
        errs.append("部分进程权限不足，请点击顶部「以管理员身份重启」获得完整查杀权限")
    return res.killed_count, failed, errs


def open_in_explorer(path: str) -> bool:
    if not path or not os.path.exists(path):
        return False
    try:
        if os.path.isfile(path):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            subprocess.Popen(["explorer", os.path.normpath(path)])
        return True
    except Exception:
        return False
