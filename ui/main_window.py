import ctypes
import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import psutil
from PySide6.QtCore import QEvent, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from config import (
    APP_NAME,
    APP_VERSION,
    KNOWN_APPS,
    load_config,
    normalize_proc_key,
    save_config,
)
from core.ai_agent import AIAgentEngine, ProposedAction
from core.cleaner import (
    CleanCategory,
    LargeFileEntry,
    clean_selected_categories,
    clean_selected_categories_detailed,
    format_size,
    move_to_recycle_bin,
    scan_c_drive_junk,
    scan_c_large_files,
)
from core.game_mode import (
    GameModeManager,
    StartupItem,
    get_active_power_scheme,
    list_startup_items,
    preview_game_mode_targets,
    toggle_startup_item,
)
from core.monitor import (
    AppGroup,
    ProcessEntry,
    SystemMonitor,
    SystemSnapshot,
    TimelineAppPeak,
    TimelinePoint,
    get_process_exe_path,
    open_in_explorer,
    request_graceful_close_pids,
    trim_all_safe_memory,
    trim_process_memory,
)
from core.hardware import (
    DriverItem,
    GpuAppPreference,
    GpuCandidateApp,
    GpuSnapshot,
    LINK_TYPE_LABELS,
    VendorToolStatus,
    batch_set_gpu_high_performance,
    check_windows_update_drivers,
    compare_driver_recheck,
    detect_all_vendor_tools,
    discover_gpu_candidate_apps,
    inspect_local_driver_file,
    install_driver_file,
    install_driver_file_detailed,
    install_official_driver_via_winget,
    install_official_driver_via_winget_detailed,
    launch_vendor_tool,
    list_gpu_app_preferences,
    open_device_manager,
    open_device_manager_detailed,
    open_url,
    open_url_detailed,
    open_windows_graphics_settings,
    open_windows_update,
    open_windows_update_detailed,
    query_gpu_snapshot,
    scan_device_drivers,
    set_gpu_app_preference,
)
from core.process_killer import (
    DeepKillResult,
    ServiceRecord,
    SuppressionGuard,
    deep_kill_pids,
    enforce_locked_apps,
    find_related_scheduled_tasks,
    is_admin,
    launch_and_unlock_app,
    lockdown_app_by_path,
    relaunch_as_admin,
    restore_disabled_tasks,
    restore_windows_service_auto,
    scan_running_app_services,
    stop_windows_service,
)
from core.proc_net import format_net_speed
from core.software_mgr import query_disk_health
from ui.ai_copilot_page import AICopilotPage
from ui.anomaly_toast import AnomalyAlertToast
from ui.app_detail_dialog import AppDetailDialog
from ui.disk_space_dialog import DiskSpaceDialog
from ui.driver_auto_dialog import (
    DriverCatalogInstallDialog,
    DriverStoreCleanDialog,
    FileLockUnlockDialog,
)
from ui.eclipse_charts import EclipseMetricPanel, EclipseTimelineBar
from ui.eclipse_planet import EclipsePlanetWidget, SatelliteApp
from ui.eclipse_tokens import format_mem_mb
from ui.floating_ball import FloatingSpeedBall
from ui.icons import ToggleSwitch, make_vector_icon
from ui.quick_clean_dialog import QuickCleanDialog
from ui.software_page import SoftwareManagerPage
from ui.starship_wallpaper import LOCKSCREEN_STYLES, WALLPAPER_THEMES
from ui.stutter_dialog import StutterBacktrackDialog
from ui.theme import build_eclipse_stylesheet
from ui.widgets import DiskBarWidget, HealthGaugeWidget, ProcessVisualizerWidget, SparklineChart, create_app_icon


class TitleBarFrame(QFrame):
    """一体化无边框顶栏：支持 Windows 原生拖拽贴边与双击最大化。"""

    double_clicked = Signal()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            win = self.window()
            if win is not None:
                try:
                    hwnd = int(win.winId())
                    ctypes.windll.user32.ReleaseCapture()
                    ctypes.windll.user32.SendMessageW(hwnd, 0x00A1, 2, 0)  # WM_NCLBUTTONDOWN, HTCAPTION
                    event.accept()
                    return
                except Exception:
                    pass
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def _format_delta_mb(delta_mb: float) -> str:
    if abs(delta_mb) < 1.0:
        return "基本持平 (0 MB)"
    sign = "+" if delta_mb > 0 else "-"
    val = abs(delta_mb)
    if val >= 1024:
        return f"{sign}{val / 1024:.2f} GB"
    return f"{sign}{val:.0f} MB"


# ---------------- 后台异步线程 ---------------- #

class MonitorSampleWorker(QThread):
    """后台异步监控采样 + 观察名单巡检线程（彻底零阻塞主界面）"""

    sampled = Signal(object, object, object, object, object)
    fast_snapshot = Signal(object)
    # (snap, entries_or_None, groups_or_None, running_games_list, suppress_logs)
    _last_spike_capture_ts: float = 0.0

    def __init__(
        self,
        monitor: SystemMonitor,
        whitelist: List[str],
        need_processes: bool,
        last_groups: List[AppGroup],
        watched_games: Optional[List[str]] = None,
        suppressed_apps: Optional[List[str]] = None,
        suppression_guard: Optional[SuppressionGuard] = None,
        run_suppress: bool = False,
        locked_apps: Optional[Dict[str, Dict[str, object]]] = None,
        failed_lock_pids: Optional[set] = None,
        gpu_snap: Optional[GpuSnapshot] = None,
    ) -> None:
        super().__init__()
        self.monitor = monitor
        self.whitelist = list(whitelist)
        self.need_processes = need_processes
        self.last_groups = list(last_groups)
        self.watched_games = list(watched_games) if watched_games else []
        self.suppressed_apps = list(suppressed_apps) if suppressed_apps else []
        self.suppression_guard = suppression_guard
        self.run_suppress = run_suppress
        self.locked_apps = locked_apps or {}
        self.failed_lock_pids = failed_lock_pids if failed_lock_pids is not None else set()
        self.gpu_snap = gpu_snap

    def _detect_running_games(self, entries: Optional[List[ProcessEntry]]) -> List[str]:
        if not self.watched_games:
            return []
        watch_set = {x.strip().lower() for x in self.watched_games if x.strip()}
        if not watch_set:
            return []
        found: Dict[str, str] = {}
        if entries is not None:
            for e in entries:
                low = (e.name or "").lower()
                if low in watch_set and low not in found:
                    found[low] = e.name
            return list(found.values())
        # 托盘轻量采样时独立进行极轻量进程名枚举，避免漏检运行中的游戏
        for proc in psutil.process_iter(attrs=["name"]):
            try:
                name = proc.info.get("name") or ""
                low = name.lower()
                if low in watch_set and low not in found:
                    found[low] = name
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        return list(found.values())

    def run(self) -> None:
        suppress_logs: List[str] = []
        # 优先执行用户明确开启的「彻底封停」偷跑拦截（精准按路径匹配）
        if self.locked_apps:
            lock_logs = enforce_locked_apps(self.locked_apps, self.failed_lock_pids)
            if lock_logs:
                suppress_logs.extend(lock_logs)

        entries = None
        groups = None
        if self.need_processes:
            # 系统总指标独立快速刷新，不被耗时的完整进程枚举阻塞
            try:
                fast_snap = self.monitor.get_system_snapshot(self.last_groups)
                self.fast_snapshot.emit(fast_snap)
            except Exception:
                pass
            entries, groups = self.monitor.get_processes_and_groups(self.whitelist, self.suppressed_apps)
            if self.suppression_guard:
                sw_logs = self.suppression_guard.sweep(self.suppressed_apps if self.run_suppress else [], self.whitelist, entries)
                if sw_logs:
                    suppress_logs.extend(sw_logs)
            snap = self.monitor.get_system_snapshot(groups)
            self.monitor.record_timeline_point(snap, groups, has_process_detail=True, gpu_snap=self.gpu_snap)
        else:
            snap = self.monitor.get_system_snapshot(self.last_groups)
            # 托盘轻量采样若检测到明显负载峰值，节流补采一次进程详情，确保“刚才卡在哪”能抓到元凶
            is_spike = (
                snap.cpu_pct >= 55.0
                or (snap.disk_read_mbs + snap.disk_write_mbs) >= 30.0
                or snap.mem_free_gb <= 3.0
            )
            now_mono = time.monotonic()
            if is_spike and (now_mono - MonitorSampleWorker._last_spike_capture_ts) >= 10.0:
                MonitorSampleWorker._last_spike_capture_ts = now_mono
                entries, groups = self.monitor.get_processes_and_groups(self.whitelist, self.suppressed_apps)
                self.monitor.record_timeline_point(snap, groups, has_process_detail=True, gpu_snap=self.gpu_snap)
            else:
                self.monitor.record_timeline_point(snap, self.last_groups, has_process_detail=False, gpu_snap=self.gpu_snap)

        running_games = self._detect_running_games(entries)
        self.sampled.emit(snap, entries, groups, running_games, suppress_logs)


class MemoryTrimWorker(QThread):
    finished_result = Signal(int, float)

    def run(self) -> None:
        trimmed, delta_mb = trim_all_safe_memory()
        self.finished_result.emit(trimmed, delta_mb)


class GracefulCloseWorker(QThread):
    finished_close = Signal(int, list, list, bool, list)
    # (closed_cnt, still_running, skipped, do_trim, related_services)

    def __init__(
        self,
        pids: List[int],
        do_trim: bool = False,
        related_services: Optional[List[str]] = None,
        expected: Optional[Dict[int, float]] = None,
    ) -> None:
        super().__init__()
        self.pids = list(pids)
        self.do_trim = do_trim
        self.related_services = list(related_services or [])
        self.expected = expected

    def run(self) -> None:
        closed_cnt, still_running, skipped = request_graceful_close_pids(self.pids, timeout=3.2, expected=self.expected)
        self.finished_close.emit(closed_cnt, still_running, skipped, self.do_trim, self.related_services)


class DeepKillWorker(QThread):
    finished_deep_kill = Signal(object, bool, str)  # (DeepKillResult, do_trim, title)

    def __init__(
        self,
        pids: List[int],
        service_names: Optional[List[str]] = None,
        set_service_manual: bool = False,
        do_trim: bool = False,
        title: str = "深度查杀战报",
        expected: Optional[Dict[int, Tuple[str, float, str]]] = None,
        whitelist: Optional[List[str]] = None,
    ) -> None:
        super().__init__()
        self.pids = list(pids)
        self.service_names = list(service_names or [])
        self.set_service_manual = set_service_manual
        self.do_trim = do_trim
        self.title = title
        self.expected = expected
        self.whitelist = list(whitelist) if whitelist is not None else []

    def run(self) -> None:
        res = deep_kill_pids(
            self.pids,
            expected=self.expected, whitelist=self.whitelist,
        )
        self.finished_deep_kill.emit(res, self.do_trim, self.title)


class ServiceScanWorker(QThread):
    finished_services = Signal(list)

    def run(self) -> None:
        records, _, _ = scan_running_app_services(include_stopped_third_party=True)
        self.finished_services.emit(records)


class ServiceActionWorker(QThread):
    finished_action = Signal(bool, str, bool)  # (ok, msg, need_admin)

    def __init__(self, service: ServiceRecord, mode: str) -> None:
        super().__init__()
        self.service = service
        self.service_name = service.service_name
        self.mode = mode  # "stop" | "stop_manual" | "restore_auto"

    def run(self) -> None:
        if self.mode == "stop":
            ok, msg, need_adm = stop_windows_service(self.service_name, set_manual=False, expected=self.service)
        elif self.mode == "stop_manual":
            ok, msg, need_adm = stop_windows_service(self.service_name, set_manual=True, expected=self.service)
        else:
            ok, msg, need_adm = restore_windows_service_auto(self.service_name, expected=self.service)
        self.finished_action.emit(ok, msg, need_adm)


class GameEnableWorker(QThread):
    finished_enable = Signal(dict)

    def __init__(
        self,
        game_mgr: GameModeManager,
        pids_to_close: List[int],
        expected: Optional[Dict[int, float]] = None,
    ) -> None:
        super().__init__()
        self.game_mgr = game_mgr
        self.pids_to_close = list(pids_to_close)
        self.expected = expected

    def run(self) -> None:
        res = self.game_mgr.enable(self.pids_to_close, expected=self.expected)
        self.finished_enable.emit(res)


class JunkScanWorker(QThread):
    progress = Signal(str, int)
    finished_scan = Signal(list)

    def __init__(self) -> None:
        super().__init__()
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        cats = scan_c_drive_junk(
            progress_cb=lambda msg, pct: self.progress.emit(msg, pct),
            cancel_check=lambda: self._cancel,
        )
        self.finished_scan.emit(cats)


class JunkCleanWorker(QThread):
    progress = Signal(str, int)
    finished_clean = Signal(object)

    def __init__(self, categories: List[CleanCategory]) -> None:
        super().__init__()
        self.categories = categories

    def run(self) -> None:
        report = clean_selected_categories_detailed(
            self.categories,
            progress_cb=lambda msg, pct: self.progress.emit(msg, pct),
        )
        self.finished_clean.emit(report)


class LargeFileScanWorker(QThread):
    progress = Signal(str)
    finished_scan = Signal(list)

    def __init__(self, min_mb: float = 100.0) -> None:
        super().__init__()
        self.min_mb = min_mb

    def run(self) -> None:
        items = scan_c_large_files(
            min_mb=self.min_mb,
            cancel_check=self.isInterruptionRequested,
            progress_cb=lambda msg: self.progress.emit(msg),
        )
        self.finished_scan.emit(items)


class GpuQueryWorker(QThread):
    finished_gpu = Signal(object)

    def __init__(self, include_adapters: bool = False) -> None:
        super().__init__()
        self.include_adapters = include_adapters

    def run(self) -> None:
        snap = query_gpu_snapshot(include_adapters=self.include_adapters)
        self.finished_gpu.emit(snap)


class DriverScanWorker(QThread):
    finished_drivers = Signal(list, dict, bool)

    def __init__(self, is_recheck: bool = False) -> None:
        super().__init__()
        self.is_recheck = is_recheck

    def run(self) -> None:
        try:
            items, summary = scan_device_drivers()
        except Exception as exc:
            items = []
            summary = {
                "scan_status": "failed",
                "scan_error": f"后台扫描线程异常：{exc}",
                "scan_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "total": 0,
                "missing_driver_count": 0,
                "other_error_count": 0,
                "errors": 0,
                "ok": 0,
                "update_checked": False,
                "update_available_count": 0,
            }
        self.finished_drivers.emit(items, summary, self.is_recheck)


class WuaCheckWorker(QThread):
    finished_wua = Signal(dict)

    def __init__(self, items: List[DriverItem]) -> None:
        super().__init__()
        self.items = list(items)

    def run(self) -> None:
        try:
            res = check_windows_update_drivers(self.items)
        except Exception as exc:
            res = {
                "status": "check_failed",
                "source": "Windows Update",
                "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "message": f"Windows Update 驱动检查线程异常：{exc}",
                "matched_instances": {},
                "raw_updates": [],
            }
        self.finished_wua.emit(res)


class VendorToolProbeWorker(QThread):
    finished_tools = Signal(dict)

    def run(self) -> None:
        try:
            tools = detect_all_vendor_tools()
        except Exception:
            tools = {}
        self.finished_tools.emit(tools)


class WingetInstallWorker(QThread):
    finished_install = Signal(dict)

    def __init__(self, pkg_id: str, label: str, official_url: str = "") -> None:
        super().__init__()
        self.pkg_id = pkg_id
        self.label = label
        self.official_url = official_url

    def run(self) -> None:
        try:
            res = install_official_driver_via_winget_detailed(self.pkg_id, self.label, self.official_url)
        except Exception as exc:
            res = {
                "status": "failed",
                "ok": False,
                "exit_code": -1,
                "message": f"{self.label} 安装线程异常：{exc}",
                "detail": "",
                "fallback_url": self.official_url,
            }
        self.finished_install.emit(res)


class LocalDriverInstallWorker(QThread):
    finished_local = Signal(dict)

    def __init__(self, file_path: str) -> None:
        super().__init__()
        self.file_path = file_path

    def run(self) -> None:
        try:
            res = install_driver_file_detailed(self.file_path)
        except Exception as exc:
            res = {"status": "failed", "ok": False, "message": f"本地安装异常：{exc}", "needs_recheck": False}
        self.finished_local.emit(res)


# ---------------- 主窗口（星舰舰桥指挥台） ---------------- #

class MainWindow(QMainWindow):
    def __init__(self, release_lock_cb: Optional[Callable[[], None]] = None) -> None:
        super().__init__()
        self._release_lock_cb = release_lock_cb
        self.cfg = load_config()
        self.monitor = SystemMonitor()
        self.game_mgr = GameModeManager()
        self.suppression_guard = SuppressionGuard()
        # 星舰锁屏壁纸彻底按需加载：未打开时不实例化画布、不启动定时器、零后台开销
        self.wallpaper_host: Optional[Any] = None
        self.wallpaper_preview: Optional[Any] = None
        self._fullscreen_preview: Optional[Any] = None
        self._is_admin = is_admin()
        self._app_icon = create_app_icon()

        # 轻盾自身资源监控与 30 分钟无操作自动极致省电状态
        self._self_proc = psutil.Process(os.getpid())
        self._self_last_cpu = self._self_proc.cpu_times()
        self._self_last_ts = time.monotonic()
        self._last_user_activity_ts = time.monotonic()
        self._auto_eco_active = False
        self._perf_mode = str(self.cfg.get("performance_mode", "balanced") or "balanced")
        if self._perf_mode not in ("eco", "balanced", "visual"):
            self._perf_mode = "balanced"
        if bool(self.cfg.get("low_power_mode", False)) and self._perf_mode == "visual":
            self._perf_mode = "balanced"

        # 后台高负载异常防抖与冷却（连续 2 轮超阈值触发，每类冷却 10 分钟不刷屏）
        self._anomaly_streaks: Dict[str, int] = {}
        self._anomaly_last_toast_ts: Dict[str, float] = {}
        self._anomaly_muted_categories: set[str] = set()
        self._anomaly_toast = AnomalyAlertToast()
        self._anomaly_toast.quick_action_requested.connect(self._on_anomaly_quick_action)
        self._anomaly_toast.ask_ai_requested.connect(self._on_anomaly_ask_ai)
        self._anomaly_toast.mute_category_requested.connect(self._on_anomaly_mute_category)

        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowSystemMenuHint
        )
        self.setWindowIcon(self._app_icon)
        self.resize(1240, 790)
        self.setMinimumSize(1020, 660)

        self._latest_entries: List[ProcessEntry] = []
        self._latest_groups: List[AppGroup] = []
        self._latest_snapshot: Optional[SystemSnapshot] = None
        self._latest_services: List[ServiceRecord] = []
        self._latest_gpu: Optional[GpuSnapshot] = None
        self._latest_gpu_prefs: List[GpuAppPreference] = []
        self._latest_gpu_candidates: List[GpuCandidateApp] = []
        self._latest_drivers: List[DriverItem] = []
        self._latest_driver_summary: Dict[str, Any] = {}
        self._driver_recheck_baseline: List[DriverItem] = []
        self._last_driver_open_action: Dict[str, Any] = {}
        self._last_driver_recheck: Dict[str, Any] = {}
        self._vendor_tools: Dict[str, VendorToolStatus] = {}
        self._selected_driver_item: Optional[DriverItem] = None
        self._board_support_url: str = ""
        self._last_feedback_url: str = ""
        self._failed_lock_pids: set = set()
        if not isinstance(self.cfg.get("locked_apps"), dict):
            self.cfg["locked_apps"] = {}
        self._disk_widgets: Dict[str, DiskBarWidget] = {}
        self._junk_categories: List[CleanCategory] = []
        self._large_files: List[LargeFileEntry] = []
        self._startup_items: List[StartupItem] = []
        self._active_watched_games: set[str] = set()
        self._had_game_during_mode: bool = False
        self._game_auto_restore_timer = QTimer(self)
        self._game_auto_restore_timer.setSingleShot(True)
        self._game_auto_restore_timer.timeout.connect(self._on_game_auto_restore_timeout)
        self._stutter_dialog: Optional[StutterBacktrackDialog] = None
        self._quick_clean_dialog: Optional[QuickCleanDialog] = None
        self._disk_space_dialogs: List[DiskSpaceDialog] = []
        self._dash_metric: str = "cpu"
        self._replay_points: List[TimelinePoint] = []
        self._replay_frozen_points: Optional[List[TimelinePoint]] = None
        self._replay_anchor_ts: Optional[float] = None
        self._replay_index: int = -1
        self._rank_row_keys: List[str] = []
        self._animation_paused: bool = bool(self.cfg.get("animation_paused", False))
        self._low_power_mode: bool = bool(self.cfg.get("low_power_mode", False))
        self._current_power_plan: str = get_active_power_scheme()[1] or "平衡"
        self._game_restore_failed: bool = False
        self._baseline_followup_scheduled: bool = False
        self._compact_mode: bool = False
        self._is_quitting = False
        self._pending_refresh = False
        self._tick_counter = 0

        # 后台线程句柄（防 GC）
        self._sample_worker: Optional[MonitorSampleWorker] = None
        self._trim_worker: Optional[MemoryTrimWorker] = None
        self._close_worker: Optional[GracefulCloseWorker] = None
        self._deep_kill_worker: Optional[DeepKillWorker] = None
        self._service_scan_worker: Optional[ServiceScanWorker] = None
        self._service_action_worker: Optional[ServiceActionWorker] = None
        self._game_worker: Optional[GameEnableWorker] = None
        self._junk_scan_worker: Optional[JunkScanWorker] = None
        self._junk_clean_worker: Optional[JunkCleanWorker] = None
        self._large_scan_worker: Optional[LargeFileScanWorker] = None
        self._gpu_worker: Optional[GpuQueryWorker] = None
        self._driver_worker: Optional[DriverScanWorker] = None
        self._wua_worker: Optional[WuaCheckWorker] = None
        self._tool_probe_worker: Optional[VendorToolProbeWorker] = None
        self._winget_worker: Optional[WingetInstallWorker] = None
        self._local_drv_worker: Optional[LocalDriverInstallWorker] = None

        self._build_ui()
        self._setup_tray()
        self._setup_floating_ball()
        self.installEventFilter(self)

        # 定时监控调度（实际采样全在后台线程，上一轮未结束直接跳过）
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._timer.timeout.connect(self._schedule_sample)
        self._apply_performance_mode(self._perf_mode, save=False, auto_triggered=False)

        # 轻量首屏启动：只触发核心系统快照 + 进程基线 + 原生 NVML 显卡查询（总耗时 < 200ms），
        # 启动项 / 服务 / 厂商工具均改为进入对应页面时按需懒加载，避免启动卡顿
        QTimer.singleShot(60, lambda: self._schedule_sample(force_processes=False))
        QTimer.singleShot(260, lambda: self._schedule_sample(force_processes=True))
        QTimer.singleShot(340, lambda: self._start_gpu_query(include_adapters=False))

        # 锁屏壁纸由 Windows 原生托管或手动触发全屏动态锁屏，启动时不再自动挂载桌面壁纸

    # ================= UI 总体搭建 ================= #

    def _build_ui(self) -> None:
        shell = QFrame()
        shell.setObjectName("WindowShell")
        self.setCentralWidget(shell)
        root = QHBoxLayout(shell)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)

        # 左侧精密导航菜单栏
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(224)
        self._sidebar = sidebar
        side_lay = QVBoxLayout(sidebar)
        side_lay.setContentsMargins(14, 16, 14, 14)
        side_lay.setSpacing(4)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(4, 2, 4, 6)
        brand_row.setSpacing(10)
        icon_lbl = QLabel()
        icon_lbl.setPixmap(self._app_icon.pixmap(30, 30))
        icon_lbl.setStyleSheet("background: transparent;")
        brand_col = QVBoxLayout()
        brand_col.setSpacing(2)
        title_line = QHBoxLayout()
        title_line.setSpacing(6)
        lbl_title = QLabel("轻盾管家")
        lbl_title.setObjectName("BrandTitle")
        lbl_ver = QLabel(f"v{APP_VERSION}")
        lbl_ver.setObjectName("BrandBadge")
        title_line.addWidget(lbl_title)
        title_line.addWidget(lbl_ver)
        title_line.addStretch()
        lbl_sub = QLabel("LITEGUARD TELEMETRY")
        lbl_sub.setObjectName("BrandSubtitle")
        brand_col.addLayout(title_line)
        brand_col.addWidget(lbl_sub)
        brand_row.addWidget(icon_lbl)
        brand_row.addLayout(brand_col)
        side_lay.addLayout(brand_row)
        side_lay.addSpacing(8)

        self._nav_buttons: Dict[int, Tuple[QPushButton, str]] = {}
        self._page_meta: Dict[int, Tuple[str, str]] = {
            0: ("总览仪表盘", "实时监控系统健康与资源态势"),
            1: ("进程管理", "查看后台活动并安全处理高占用程序"),
            2: ("服务与重启观察", "排查自动拉起来源与管理第三方服务"),
            3: ("日常后台清理", "批量释放闲置后台与整理工作集"),
            4: ("游戏模式", "一键聚焦性能并管理电源计划"),
            5: ("C 盘清理", "安全清理缓存与定位超大文件"),
            6: ("星舰锁屏壁纸", "一键设为 Windows 原生锁屏壁纸与全屏动态锁屏屏保"),
            7: ("开机启动管理", "精简自启项并缩短系统启动时间"),
            8: ("显卡与驱动", "独立显卡运行监测、应用独显开关、硬盘健康与驱动自动补齐"),
            9: ("AI 领航员", "电脑专家级智能体检、程序深度剖析与全功能受控调度"),
            10: ("软件升级与卸载", "基于 winget 一键静默升级软件与卸载后残留清理"),
        }

        # 精简左侧导航为 6 个清晰主入口（内部通过顶部分段子标签无缝切换全部子页）
        self._nav_group_map: Dict[int, int] = {
            0: 0,  # 总览仪表盘
            9: 9,  # AI 领航员
            1: 1, 3: 1,  # 进程与后台 -> 进程管理 / 日常后台清理
            7: 7, 2: 7,  # 自启与防偷跑 -> 开机启动 / 服务与封停观察
            5: 5, 10: 5,  # C 盘深度清理 -> C 盘深度清理 / 软件升级与卸载
            8: 8, 4: 8, 6: 8,  # 显卡·游戏·锁屏 -> 显卡与驱动 / 游戏模式 / 星舰锁屏壁纸
        }
        self._subtab_groups: Dict[int, List[Tuple[str, int]]] = {
            1: [("进程管理", 1), ("日常后台清理", 3)],
            5: [("C 盘深度清理", 5), ("软件升级与卸载", 10)],
            7: [("开机启动管理", 7), ("服务与封停观察", 2)],
            8: [("显卡与驱动", 8), ("游戏模式", 4), ("星舰锁屏壁纸", 6)],
        }

        nav_groups = [
            ("核心指挥", [
                ("总览仪表盘", "dashboard", 0),
                ("AI 领航员", "ai_copilot", 9),
            ]),
            ("清理与管控", [
                ("进程与后台", "processes", 1),
                ("自启与防偷跑", "shield", 7),
                ("C 盘深度清理", "drive", 5),
            ]),
            ("硬件与场景", [
                ("显卡·游戏·锁屏", "gpu", 8),
            ]),
        ]

        for group_title, items in nav_groups:
            g_lbl = QLabel(group_title)
            g_lbl.setObjectName("NavGroupLabel")
            side_lay.addWidget(g_lbl)
            for text, icon_name, idx in items:
                btn = QPushButton(f"  {text}")
                btn.setObjectName("NavBtn")
                btn.setIcon(make_vector_icon(icon_name, "#7E8B9E", 16))
                btn.setIconSize(QSize(16, 16))
                btn.setFixedHeight(36)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda checked=False, i=idx: self._switch_page(i))
                side_lay.addWidget(btn)
                self._nav_buttons[idx] = (btn, icon_name)
            side_lay.addSpacing(4)

        side_lay.addStretch()

        # 底部极简控制舱（现代滑动开关）
        footer = QFrame()
        footer.setObjectName("SidebarFooter")
        f_lay = QVBoxLayout(footer)
        f_lay.setContentsMargins(12, 11, 12, 11)
        f_lay.setSpacing(10)

        row_ball = QHBoxLayout()
        lbl_ball = QLabel("桌面悬浮球")
        lbl_ball.setObjectName("FooterSwitchLabel")
        self.chk_ball = ToggleSwitch(bool(self.cfg.get("show_floating_ball", True)))
        self.chk_ball.toggled.connect(self._on_toggle_ball)
        row_ball.addWidget(lbl_ball)
        row_ball.addStretch()
        row_ball.addWidget(self.chk_ball)
        f_lay.addLayout(row_ball)

        row_tray = QHBoxLayout()
        lbl_tray = QLabel("关闭时最小化到托盘")
        lbl_tray.setObjectName("FooterSwitchLabel")
        self.chk_tray = ToggleSwitch(bool(self.cfg.get("minimize_to_tray", True)))
        self.chk_tray.toggled.connect(self._on_toggle_tray_close)
        row_tray.addWidget(lbl_tray)
        row_tray.addStretch()
        row_tray.addWidget(self.chk_tray)
        f_lay.addLayout(row_tray)

        row_eco = QHBoxLayout()
        lbl_eco = QLabel("闲置30分自动省电")
        lbl_eco.setObjectName("FooterSwitchLabel")
        lbl_eco.setToolTip("超过 30 分钟未使用轻盾管家时，自动进入极致省电模式（零动画、低频后台巡检）")
        self.chk_auto_eco = ToggleSwitch(bool(self.cfg.get("auto_eco_enabled", True)))
        self.chk_auto_eco.toggled.connect(self._on_toggle_auto_eco)
        row_eco.addWidget(lbl_eco)
        row_eco.addStretch()
        row_eco.addWidget(self.chk_auto_eco)
        f_lay.addLayout(row_eco)

        row_alert = QHBoxLayout()
        lbl_alert = QLabel("高负载侧边提醒")
        lbl_alert.setObjectName("FooterSwitchLabel")
        lbl_alert.setToolTip("后台检测到 CPU/内存/显卡持续飙高或 C 盘告急时，在屏幕右下角弹出醒目提醒")
        self.chk_anomaly_alert = ToggleSwitch(bool(self.cfg.get("anomaly_alert_enabled", True)))
        self.chk_anomaly_alert.toggled.connect(self._on_toggle_anomaly_alert)
        row_alert.addWidget(lbl_alert)
        row_alert.addStretch()
        row_alert.addWidget(self.chk_anomaly_alert)
        f_lay.addLayout(row_alert)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background-color: #1A2130; border: none;")
        f_lay.addWidget(sep)

        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self._guard_dot = QLabel("●")
        self._guard_dot.setStyleSheet("color: #34D399; font-size: 9px; background: transparent;")
        self.lbl_guard_status = QLabel("实时传感在线")
        self.lbl_guard_status.setObjectName("GuardOnlineLabel")
        status_row.addWidget(self._guard_dot)
        status_row.addWidget(self.lbl_guard_status)
        status_row.addStretch()
        f_lay.addLayout(status_row)

        self.lbl_self_usage = QLabel("轻盾自身：CPU --% · -- MB")
        self.lbl_self_usage.setStyleSheet("color: #64748B; font-size: 10.5px; background: transparent;")
        f_lay.addWidget(self.lbl_self_usage)

        side_lay.addWidget(footer)
        root.addWidget(sidebar)

        # 右侧主控区（一体化自定义标题栏 + 页面栈）
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)

        top_bar = TitleBarFrame()
        top_bar.setObjectName("TopBridgeBar")
        top_bar.setFixedHeight(50)
        top_bar.double_clicked.connect(self._toggle_maximize)
        tb_lay = QHBoxLayout(top_bar)
        tb_lay.setContentsMargins(20, 0, 12, 0)
        tb_lay.setSpacing(10)
        self._top_bar_layout = tb_lay

        self.lbl_top_title = QLabel("总览仪表盘")
        self.lbl_top_title.setObjectName("TopPageTitle")
        self.lbl_top_sub = QLabel("实时监控系统健康与资源态势")
        self.lbl_top_sub.setObjectName("TopPageSub")
        tb_lay.addWidget(self.lbl_top_title)
        tb_lay.addWidget(self.lbl_top_sub)
        tb_lay.addStretch()

        self.lbl_top_telemetry = QLabel("CPU --% · RAM --%")
        self.lbl_top_telemetry.setObjectName("TelemetryPill")
        self.lbl_top_telemetry.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        tb_lay.addWidget(self.lbl_top_telemetry)

        if self._is_admin:
            self.btn_admin_status = QPushButton(" 管理员权限")
            self.btn_admin_status.setIcon(make_vector_icon("shield", "#6EE7B7", 14))
            self.btn_admin_status.setObjectName("HoloBtn")
            self.btn_admin_status.setProperty("active", True)
            self.btn_admin_status.setEnabled(False)
        else:
            self.btn_admin_status = QPushButton(" 管理员提权")
            self.btn_admin_status.setIcon(make_vector_icon("key", "#FCD34D", 14))
            self.btn_admin_status.setObjectName("AmberBtn")
            self.btn_admin_status.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_admin_status.setToolTip("以管理员权限重启，以管理受权限保护的进程与服务")
            self.btn_admin_status.clicked.connect(self._request_admin_elevation)
        tb_lay.addWidget(self.btn_admin_status)

        self.btn_top_ask_ai = QPushButton(" 问 AI")
        self.btn_top_ask_ai.setIcon(make_vector_icon("ai_copilot", "#56CCF2", 14))
        self.btn_top_ask_ai.setObjectName("HoloBtn")
        self.btn_top_ask_ai.setStyleSheet("padding: 4px 10px; font-size: 11.5px;")
        self.btn_top_ask_ai.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_top_ask_ai.setToolTip("随时唤出 AI 领航员分析问题或执行一键优化")
        self.btn_top_ask_ai.clicked.connect(lambda: self._switch_page(9))
        tb_lay.addWidget(self.btn_top_ask_ai)

        self.btn_anim_pause = QPushButton()
        self.btn_anim_pause.setObjectName("WinCtrlBtn")
        self.btn_anim_pause.setCheckable(True)
        self.btn_anim_pause.setChecked(self._animation_paused)
        self.btn_anim_pause.setIcon(make_vector_icon("play" if self._animation_paused else "pause", "#94A3B8", 14))
        self.btn_anim_pause.setToolTip("暂停 / 恢复首页星球动效（节能）")
        self.btn_anim_pause.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_anim_pause.toggled.connect(self._on_toggle_anim_pause)
        tb_lay.addWidget(self.btn_anim_pause)

        self.btn_low_power = QPushButton()
        self.btn_low_power.setObjectName("WinCtrlBtn")
        self.btn_low_power.setCheckable(True)
        self.btn_low_power.setChecked(self._perf_mode == "eco" or self._low_power_mode)
        self.btn_low_power.setIcon(make_vector_icon("leaf", "#2DD4BF" if (self._perf_mode == "eco" or self._low_power_mode) else "#94A3B8", 14))
        self.btn_low_power.setToolTip("一键切换「极致省电模式」（零动画 + 低频后台无感守护）")
        self.btn_low_power.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_low_power.toggled.connect(self._on_toggle_low_power)
        tb_lay.addWidget(self.btn_low_power)

        self.btn_top_wallpaper = QPushButton(" 锁屏壁纸")
        self.btn_top_wallpaper.setIcon(make_vector_icon("wallpaper", "#94A3B8", 14))
        self.btn_top_wallpaper.setObjectName("SecondaryBtn")
        self.btn_top_wallpaper.setStyleSheet("padding: 4px 9px; font-size: 11.5px;")
        self.btn_top_wallpaper.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_top_wallpaper.setToolTip("打开星舰锁屏壁纸：一键设为 Windows 锁屏壁纸或启动全屏动态锁屏")
        self.btn_top_wallpaper.clicked.connect(lambda: self._switch_page(6))
        tb_lay.addWidget(self.btn_top_wallpaper)

        vsep = QFrame()
        vsep.setFixedSize(1, 18)
        vsep.setStyleSheet("background-color: #1F2737; border: none;")
        tb_lay.addSpacing(2)
        tb_lay.addWidget(vsep)
        tb_lay.addSpacing(2)

        btn_min = QPushButton()
        btn_min.setObjectName("WinCtrlBtn")
        btn_min.setIcon(make_vector_icon("win_min", "#8B98AB", 14))
        btn_min.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_min.setToolTip("最小化")
        btn_min.clicked.connect(self.showMinimized)

        self._btn_max = QPushButton()
        self._btn_max.setObjectName("WinCtrlBtn")
        self._btn_max.setIcon(make_vector_icon("win_max", "#8B98AB", 14))
        self._btn_max.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_max.setToolTip("最大化 / 还原")
        self._btn_max.clicked.connect(self._toggle_maximize)

        btn_close = QPushButton()
        btn_close.setObjectName("WinCloseBtn")
        btn_close.setIcon(make_vector_icon("win_close", "#94A3B8", 14))
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setToolTip("关闭窗口")
        btn_close.clicked.connect(self.close)

        tb_lay.addWidget(btn_min)
        tb_lay.addWidget(self._btn_max)
        tb_lay.addWidget(btn_close)

        right_col.addWidget(top_bar)

        # 合并导航分组的极简顶部子标签条（仅在多子页分组内显示）
        self._subtab_bar = QFrame()
        self._subtab_bar.setStyleSheet(
            "QFrame { background: rgba(8, 13, 24, 0.92); border-bottom: 1px solid #151E2E; }"
        )
        self._subtab_layout = QHBoxLayout(self._subtab_bar)
        self._subtab_layout.setContentsMargins(20, 6, 20, 6)
        self._subtab_layout.setSpacing(8)
        self._subtab_bar.setVisible(False)
        right_col.addWidget(self._subtab_bar)

        self.stack = QStackedWidget()
        self._add_page(self._build_dashboard_page())
        self._add_page(self._build_taskmgr_page())
        self._add_page(self._build_anti_respawn_page())
        self._add_page(self._build_daily_clean_page())
        self._add_page(self._build_game_mode_page())
        self._add_page(self._build_c_drive_page())
        self._add_page(self._build_wallpaper_page())
        self._add_page(self._build_startup_page())
        self._add_page(self._build_hardware_page())
        self._add_page(self._build_ai_copilot_page())
        self.software_page = SoftwareManagerPage(self)
        self._add_page(self.software_page)
        right_col.addWidget(self.stack, 1)

        # 右下角极简缩放柄（无边框窗口拖拽调整尺寸）
        grip_bar = QHBoxLayout()
        grip_bar.setContentsMargins(0, 0, 2, 2)
        grip_bar.addStretch()
        size_grip = QSizeGrip(shell)
        size_grip.setFixedSize(14, 14)
        size_grip.setStyleSheet("background: transparent;")
        grip_bar.addWidget(size_grip)
        right_col.addLayout(grip_bar)

        root.addLayout(right_col, 1)
        self._switch_page(0)

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
            self._btn_max.setIcon(make_vector_icon("win_max", "#8B98AB", 14))
        else:
            self.showMaximized()
            self._btn_max.setIcon(make_vector_icon("win_restore", "#8B98AB", 14))

    def _add_page(self, page):
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        self.stack.addWidget(scroll)

    def _rebuild_subtab_bar(self, page_index: int) -> None:
        nav_key = self._nav_group_map.get(page_index, page_index)
        items = self._subtab_groups.get(nav_key)
        while self._subtab_layout.count():
            it = self._subtab_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if not items:
            self._subtab_bar.setVisible(False)
            return
        for label, target_idx in items:
            active = target_idx == page_index
            btn = QPushButton(label)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if active:
                btn.setStyleSheet(
                    "QPushButton { background: rgba(86, 204, 242, 0.16); color: #F8FAFC; "
                    "border: 1px solid rgba(86, 204, 242, 0.45); border-radius: 7px; padding: 4px 13px; font-size: 12px; font-weight: 700; }"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton { background: transparent; color: #94A3B8; "
                    "border: 1px solid transparent; border-radius: 7px; padding: 4px 13px; font-size: 12px; }"
                    "QPushButton:hover { color: #E2E8F0; background: rgba(30, 41, 59, 0.55); }"
                )
            btn.clicked.connect(lambda _=False, i=target_idx: self._switch_page(i))
            self._subtab_layout.addWidget(btn)
        self._subtab_layout.addStretch()
        self._subtab_bar.setVisible(True)

    def _switch_page(self, index: int) -> None:
        self._record_user_activity()
        previous = self.stack.currentIndex()
        if index == 9 and previous != index:
            selected = self._get_selected_proc_meta() if previous == 1 else None
            self.ai_engine.selected_app = selected[1] if selected else ""
            self.ai_copilot_page.show_selected_app(self.ai_engine.selected_app)
        # 离开锁屏壁纸页且未启动动态锁屏时，立刻释放预览画布与定时器，保持零开销
        if previous == 6 and index != 6 and not self._is_wallpaper_attached():
            self._release_wallpaper_preview()

        self.stack.setCurrentIndex(index)
        active_nav = self._nav_group_map.get(index, index)
        active_col = "#FF6B35" if self.game_mgr.active else "#56CCF2"
        for idx, (btn, icon_name) in self._nav_buttons.items():
            active = (idx == active_nav)
            btn.setProperty("active", active)
            btn.setIcon(make_vector_icon(icon_name, active_col if active else "#7E8B9E", 16))
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._rebuild_subtab_bar(index)
        title, sub = self._page_meta.get(index, ("轻盾管家", ""))
        self.lbl_top_title.setText(title)
        self.lbl_top_sub.setText(sub)
        if hasattr(self, "planet_widget"):
            self.planet_widget.set_active_rendering(index == 0 and self.isVisible() and not self.isMinimized())
        if index == 1:
            self._render_taskmgr_table()
            self._schedule_sample(force_processes=True)
        elif index == 2:
            self._start_service_scan()
            self._reload_suppressed_list()
            self._refresh_locked_apps_table()
        elif index == 3:
            self._refresh_daily_clean_table()
            self._schedule_sample(force_processes=True)
        elif index == 4:
            self._refresh_game_mode_gpu_banner()
        elif index == 6:
            if self._is_wallpaper_attached() or self.wallpaper_preview is not None:
                self._sync_wallpaper_preview()
        elif index == 7:
            self._refresh_startup_table()
        elif index == 8:
            self._start_gpu_query(include_adapters=True)
            self._refresh_gpu_prefs_table()
            self._refresh_gpu_candidates_table()
            self._start_vendor_tool_probe()
            self._start_disk_health_probe()
            if not self._latest_drivers:
                self._start_driver_scan(is_recheck=False)
        elif index == 10:
            if hasattr(self, "software_page"):
                self.software_page.ensure_loaded()

    # ================= Page 0: Eclipse 深空星舰控制台 ================= #

    def _build_dashboard_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)

        # 上部主体：左 55% 动态星球与 4 应用卫星 + 右 45% 三指标切换与趋势图
        upper_row = QHBoxLayout()
        upper_row.setSpacing(12)

        self.planet_widget = EclipsePlanetWidget()
        self.planet_widget.set_paused(self._animation_paused)
        self.planet_widget.set_low_power(self._low_power_mode)
        self.planet_widget.app_hovered.connect(self._on_planet_app_hovered)
        self.planet_widget.app_clicked.connect(self._open_app_detail_by_key)
        upper_row.addWidget(self.planet_widget, 11)

        self.metric_panel = EclipseMetricPanel()
        self.metric_panel.metric_changed.connect(self._on_dash_metric_changed)
        self.metric_panel.chart_point_clicked.connect(self._on_replay_index_changed)
        self.metric_panel.quick_clean_clicked.connect(self._open_quick_clean_dialog)
        self.metric_panel.boost_clicked.connect(self._do_quick_memory_trim)
        self.metric_panel.game_mode_clicked.connect(self._toggle_game_mode)
        self.metric_panel.set_game_mode(False, self._current_power_plan)
        self.btn_quick_clean = self.metric_panel.btn_quick_clean
        self.btn_quick_boost = self.metric_panel.btn_trim
        upper_row.addWidget(self.metric_panel, 9)

        lay.addLayout(upper_row, 5)

        # 中部：90 秒负载回放控制条
        self.timeline_bar = EclipseTimelineBar()
        self.timeline_bar.index_changed.connect(self._on_replay_index_changed)
        self.timeline_bar.locate_peak_clicked.connect(self._locate_replay_peak)
        self.timeline_bar.open_15m_clicked.connect(self._open_stutter_backtrack)
        lay.addWidget(self.timeline_bar)

        # 下部双区：宽窗左排行+右磁盘，窄窗磁盘自动移到排行榜下方
        self._home_bottom_grid = QGridLayout()
        self._home_bottom_grid.setSpacing(12)

        top_card = QFrame()
        top_card.setObjectName("Card")
        self._home_top_card = top_card
        top_lay = QVBoxLayout(top_card)
        top_lay.setContentsMargins(14, 10, 14, 10)
        top_lay.setSpacing(8)

        top_hdr = QHBoxLayout()
        self.lbl_rank_title = QLabel("CPU 占用排行")
        self.lbl_rank_title.setObjectName("SectionTitle")
        self.lbl_rank_title.setMinimumWidth(0)
        btn_more_proc = QPushButton("进程管理 →")
        btn_more_proc.setObjectName("SecondaryBtn")
        btn_more_proc.setStyleSheet("padding: 3px 10px; font-size: 11.5px;")
        btn_more_proc.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_more_proc.clicked.connect(lambda: self._switch_page(1))
        top_hdr.addWidget(self.lbl_rank_title, 1)
        top_hdr.addWidget(btn_more_proc)
        top_lay.addLayout(top_hdr)

        self.tbl_top_mem = QTableWidget(0, 4)
        self.tbl_top_mem.setHorizontalHeaderLabels(["应用名称", "当前占用", "进程 / 读写", "状态"])
        self.tbl_top_mem.verticalHeader().setVisible(False)
        self.tbl_top_mem.setShowGrid(False)
        self.tbl_top_mem.verticalHeader().setDefaultSectionSize(30)
        self.tbl_top_mem.setMinimumHeight(140)
        self.tbl_top_mem.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_top_mem.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_top_mem.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_top_mem.setAlternatingRowColors(True)
        self.tbl_top_mem.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tbl_top_mem.setMouseTracking(True)
        self.tbl_top_mem.cellEntered.connect(self._on_rank_row_hovered)
        self.tbl_top_mem.cellClicked.connect(self._on_rank_row_clicked)
        hdr = self.tbl_top_mem.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.tbl_top_mem.setColumnWidth(1, 82)
        self.tbl_top_mem.setColumnWidth(2, 128)
        self.tbl_top_mem.setColumnWidth(3, 108)
        top_lay.addWidget(self.tbl_top_mem, 1)

        disk_card = QFrame()
        disk_card.setObjectName("Card")
        self._home_disk_card = disk_card
        disk_lay = QVBoxLayout(disk_card)
        disk_lay.setContentsMargins(14, 10, 14, 10)
        disk_lay.setSpacing(8)
        lbl_disk = QLabel("磁盘空间（点击查看去向）")
        lbl_disk.setObjectName("SectionTitle")
        disk_lay.addWidget(lbl_disk)
        self.disk_container = QVBoxLayout()
        self.disk_container.setSpacing(7)
        disk_lay.addLayout(self.disk_container)
        self.lbl_disk_io = QLabel("磁盘吞吐：读取 0.0 MB/s · 写入 0.0 MB/s")
        self.lbl_disk_io.setObjectName("MutedText")
        self.lbl_disk_io.setWordWrap(True)
        disk_lay.addWidget(self.lbl_disk_io)
        disk_lay.addStretch()

        self._home_bottom_grid.addWidget(top_card, 0, 0)
        self._home_bottom_grid.addWidget(disk_card, 0, 1)
        self._home_bottom_grid.setColumnStretch(0, 8)
        self._home_bottom_grid.setColumnStretch(1, 4)
        lay.addLayout(self._home_bottom_grid, 3)
        return page

    # ================= Page 1: 进程管理 ================= #

    def _build_taskmgr_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.inp_proc_search = QLineEdit()
        self.inp_proc_search.setPlaceholderText("搜索软件名、进程名、服务名或 PID...")
        self.inp_proc_search.textChanged.connect(self._render_taskmgr_table)

        self.cmb_view_mode = QComboBox()
        self.cmb_view_mode.addItems(["按软件分组视图", "单进程 PID 视图"])
        self.cmb_view_mode.currentIndexChanged.connect(self._render_taskmgr_table)

        self.cmb_proc_filter = QComboBox()
        self.cmb_proc_filter.addItems(["全部进程", "仅用户软件", "有关联服务", "建议可清理", "白名单保护", "持续高负载", "正在联网"])
        self.cmb_proc_filter.currentIndexChanged.connect(self._render_taskmgr_table)

        self.cmb_proc_sort = QComboBox()
        self.cmb_proc_sort.addItems(["按内存降序", "按 CPU 降序", "按网速降序", "按读写量降序", "按名称排序"])
        self.cmb_proc_sort.currentIndexChanged.connect(self._render_taskmgr_table)

        self.btn_toggle_proc_viz = QPushButton("展开排行")
        self.btn_toggle_proc_viz.setObjectName("SecondaryBtn")
        self.btn_toggle_proc_viz.setCheckable(True)
        self.btn_toggle_proc_viz.setChecked(False)
        self.btn_toggle_proc_viz.setIcon(make_vector_icon("chevron_right", "#94A3B8", 13))
        self.btn_toggle_proc_viz.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_proc_viz.toggled.connect(self._toggle_proc_visualizer)

        btn_file_unlock = QPushButton("文件占用解锁")
        btn_file_unlock.setObjectName("SecondaryBtn")
        btn_file_unlock.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_file_unlock.setToolTip("删文件提示“正被占用”时，快速查出锁定进程并一键结束解锁")
        btn_file_unlock.clicked.connect(self._open_file_lock_unlocker)

        btn_refresh = QPushButton("刷新")
        btn_refresh.setObjectName("SecondaryBtn")
        btn_refresh.setIcon(make_vector_icon("refresh", "#94A3B8", 13))
        btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_refresh.clicked.connect(lambda: self._schedule_sample(force_processes=True))

        bar.addWidget(self.inp_proc_search, 2)
        bar.addWidget(self.cmb_view_mode)
        bar.addWidget(self.cmb_proc_filter)
        bar.addWidget(self.cmb_proc_sort)
        bar.addWidget(self.btn_toggle_proc_viz)
        bar.addWidget(btn_file_unlock)
        bar.addWidget(btn_refresh)
        lay.addLayout(bar)

        # 可折叠的资源占比排行榜（默认收起，保持表格为核心视野）
        self.proc_visualizer = ProcessVisualizerWidget()
        self.proc_visualizer.app_selected.connect(self._locate_proc_by_key)
        self.proc_visualizer.setVisible(False)
        lay.addWidget(self.proc_visualizer)

        self.tbl_procs = QTableWidget(0, 8)
        self.tbl_procs.setHorizontalHeaderLabels(["软件名称", "进程名", "数量/PID", "内存占用", "CPU%", "实时网速", "后台活动与读写", "标签/服务"])
        self.tbl_procs.verticalHeader().setVisible(False)
        self.tbl_procs.setShowGrid(False)
        self.tbl_procs.verticalHeader().setDefaultSectionSize(34)
        self.tbl_procs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_procs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_procs.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_procs.setAlternatingRowColors(True)
        self.tbl_procs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_procs.customContextMenuRequested.connect(self._show_proc_context_menu)
        self.tbl_procs.itemSelectionChanged.connect(self._update_selected_proc_detail)
        ph = self.tbl_procs.horizontalHeader()
        ph.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        ph.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        ph.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        ph.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        ph.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        ph.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        ph.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        ph.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
        lay.addWidget(self.tbl_procs, 1)

        # 选中应用紧凑详情条
        self.proc_detail_card = QFrame()
        self.proc_detail_card.setObjectName("Card")
        pd_lay = QHBoxLayout(self.proc_detail_card)
        pd_lay.setContentsMargins(12, 8, 12, 8)
        pd_lay.setSpacing(12)
        self.lbl_proc_detail = QLabel("选中任意应用或进程后，在此查看实时详情、读写速率与关联服务")
        self.lbl_proc_detail.setObjectName("MutedText")
        self.lbl_proc_detail.setWordWrap(True)
        pd_lay.addWidget(self.lbl_proc_detail, 1)

        btn_proc_detail = QPushButton("查看趋势详情")
        btn_proc_detail.setObjectName("SecondaryBtn")
        btn_proc_detail.setStyleSheet("padding: 4px 10px; font-size: 11.5px;")
        btn_proc_detail.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_proc_detail.clicked.connect(self._open_selected_proc_detail)
        pd_lay.addWidget(btn_proc_detail)
        lay.addWidget(self.proc_detail_card)

        # 精简操作栏：高风险与进阶操作统一收进「更多」
        act_bar = QHBoxLayout()
        act_bar.setSpacing(8)
        self.lbl_proc_summary = QLabel("共 0 项")
        self.lbl_proc_summary.setObjectName("MutedText")

        btn_trim = QPushButton("整理内存")
        btn_trim.setObjectName("SecondaryBtn")
        btn_trim.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_trim.clicked.connect(self._trim_selected_proc)

        btn_graceful = QPushButton("温和关闭")
        btn_graceful.setObjectName("HoloBtn")
        btn_graceful.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_graceful.clicked.connect(self._close_selected_proc)

        self.btn_proc_more = QPushButton("更多 ▾")
        self.btn_proc_more.setObjectName("SecondaryBtn")
        self.btn_proc_more.setIcon(make_vector_icon("more", "#CBD5E1", 14))
        self.btn_proc_more.setCursor(Qt.CursorShape.PointingHandCursor)
        more_menu = QMenu(self)
        more_menu.addAction("加入 / 移出白名单", self._toggle_selected_whitelist)
        more_menu.addAction("加入重启观察名单", self._suppress_selected_proc)
        more_menu.addAction("打开文件所在位置", self._open_selected_location)
        more_menu.addSeparator()
        more_menu.addAction("强制结束进程（高风险，需确认）", self._deep_kill_selected_proc)
        more_menu.addAction("彻底封停并禁止自启（高风险，需确认）", self._lockdown_selected_proc)
        self.btn_proc_more.setMenu(more_menu)

        act_bar.addWidget(self.lbl_proc_summary)
        act_bar.addStretch()
        act_bar.addWidget(btn_trim)
        act_bar.addWidget(btn_graceful)
        act_bar.addWidget(self.btn_proc_more)
        lay.addLayout(act_bar)
        return page

    # ================= Page 2: 服务与重启观察中心 ================= #

    def _build_anti_respawn_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(14)

        hdr = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel("服务与重启观察")
        t.setObjectName("PageTitle")
        d = QLabel(
            "观察新实例、父进程和关联服务，判断软件是否重新启动。"
            "服务关联仅供排查。手动启动仍可能被其他程序触发。"
        )
        d.setWordWrap(True)
        d.setObjectName("PageDesc")
        col.addWidget(t)
        col.addWidget(d)
        hdr.addLayout(col, 1)

        if not self._is_admin:
            btn_adm = QPushButton("提权为管理员（解锁服务启停）")
            btn_adm.setObjectName("AmberBtn")
            btn_adm.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_adm.clicked.connect(self._request_admin_elevation)
            hdr.addWidget(btn_adm)
        lay.addLayout(hdr)

        # 顶层卡片：彻底封停与按需启动舱（杀死后绝不偷跑，点击开启才运行）
        lock_card = QFrame()
        lock_card.setObjectName("HeroCard")
        lk_lay = QVBoxLayout(lock_card)
        lk_lay.setContentsMargins(16, 14, 16, 14)
        lk_lay.setSpacing(10)

        lk_hdr = QHBoxLayout()
        lk_col = QVBoxLayout()
        lk_col.setSpacing(2)
        lk_title = QLabel("彻底封停与按需启动舱（禁止偷跑自启）")
        lk_title.setObjectName("SectionTitle")
        self.lbl_lockdown_stat = QLabel("已封停软件不会在后台偷偷重启；需要用时点击「一键启动并放行」即可打开")
        self.lbl_lockdown_stat.setObjectName("MutedText")
        lk_col.addWidget(lk_title)
        lk_col.addWidget(self.lbl_lockdown_stat)

        btn_lk_launch = QPushButton("一键启动并放行")
        btn_lk_launch.setObjectName("PrimaryBtn")
        btn_lk_launch.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_lk_launch.clicked.connect(self._launch_selected_locked_app)

        btn_lk_relock = QPushButton("重新封停（禁止自启）")
        btn_lk_relock.setObjectName("AmberBtn")
        btn_lk_relock.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_lk_relock.clicked.connect(self._relock_selected_app)

        btn_lk_remove = QPushButton("移除封停记录")
        btn_lk_remove.setObjectName("SecondaryBtn")
        btn_lk_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_lk_remove.clicked.connect(self._remove_selected_locked_app)

        lk_hdr.addLayout(lk_col, 1)
        lk_hdr.addWidget(btn_lk_launch)
        lk_hdr.addWidget(btn_lk_relock)
        lk_hdr.addWidget(btn_lk_remove)
        lk_lay.addLayout(lk_hdr)

        self.tbl_locked_apps = QTableWidget(0, 5)
        self.tbl_locked_apps.setHorizontalHeaderLabels(["软件名称", "当前状态", "已拦截偷跑", "已禁用计划任务", "可执行文件路径"])
        self.tbl_locked_apps.verticalHeader().setVisible(False)
        self.tbl_locked_apps.setShowGrid(False)
        self.tbl_locked_apps.verticalHeader().setDefaultSectionSize(36)
        self.tbl_locked_apps.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_locked_apps.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_locked_apps.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_locked_apps.setAlternatingRowColors(True)
        self.tbl_locked_apps.setMinimumHeight(145)
        self.tbl_locked_apps.setMaximumHeight(210)
        lkh = self.tbl_locked_apps.horizontalHeader()
        lkh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        lkh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        lkh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        lkh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        lkh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        lk_lay.addWidget(self.tbl_locked_apps)
        lay.addWidget(lock_card)
        self._refresh_locked_apps_table()

        # 上半部分：关联 Windows 后台服务表
        svc_card = QFrame()
        svc_card.setObjectName("Card")
        sv_lay = QVBoxLayout(svc_card)
        sv_lay.setContentsMargins(16, 14, 16, 14)
        sv_lay.setSpacing(10)

        sv_bar = QHBoxLayout()
        lbl_sv = QLabel("第三方常驻 Windows 服务（杀进程后自动拉起软件的幕后守护）")
        lbl_sv.setObjectName("SectionTitle")
        self.lbl_svc_stat = QLabel("扫描中...")
        self.lbl_svc_stat.setObjectName("MutedText")
        btn_sv_rescan = QPushButton("重新扫描服务")
        btn_sv_rescan.setObjectName("SecondaryBtn")
        btn_sv_rescan.clicked.connect(self._start_service_scan)
        sv_bar.addWidget(lbl_sv)
        sv_bar.addSpacing(8)
        sv_bar.addWidget(self.lbl_svc_stat)
        sv_bar.addStretch()
        sv_bar.addWidget(btn_sv_rescan)
        sv_lay.addLayout(sv_bar)

        self.tbl_services = QTableWidget(0, 6)
        self.tbl_services.setHorizontalHeaderLabels(["对应软件", "服务名称", "运行状态", "启动策略", "绑定进程 / PID", "保护级别"])
        self.tbl_services.verticalHeader().setVisible(False)
        self.tbl_services.setShowGrid(False)
        self.tbl_services.verticalHeader().setDefaultSectionSize(36)
        self.tbl_services.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_services.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_services.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_services.setAlternatingRowColors(True)
        sh = self.tbl_services.horizontalHeader()
        sh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        sh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        sv_lay.addWidget(self.tbl_services, 1)

        sv_acts = QHBoxLayout()
        btn_sv_stop = QPushButton("⏹️ 仅停止服务")
        btn_sv_stop.setObjectName("SecondaryBtn")
        btn_sv_stop.clicked.connect(lambda: self._run_service_action("stop"))

        btn_sv_manual = QPushButton("🔒 停止并改为手动")
        btn_sv_manual.setObjectName("DangerBtn")
        btn_sv_manual.clicked.connect(lambda: self._run_service_action("stop_manual"))

        btn_sv_restore = QPushButton("恢复原启动策略")
        btn_sv_restore.setObjectName("HoloBtn")
        btn_sv_restore.clicked.connect(lambda: self._run_service_action("restore_auto"))

        sv_acts.addStretch()
        sv_acts.addWidget(btn_sv_restore)
        sv_acts.addWidget(btn_sv_stop)
        sv_acts.addWidget(btn_sv_manual)
        sv_lay.addLayout(sv_acts)
        lay.addWidget(svc_card, 3)

        # 下半部分：防复活主动观察名单
        sup_row = QHBoxLayout()
        sup_row.setSpacing(14)

        sup_card = QFrame()
        sup_card.setObjectName("Card")
        sp_lay = QVBoxLayout(sup_card)
        sp_lay.setContentsMargins(16, 12, 16, 12)
        sp_lay.setSpacing(8)

        sp_hdr = QHBoxLayout()
        lbl_sp = QLabel("重启观察名单")
        lbl_sp.setObjectName("SectionTitle")
        self.chk_suppress_enable = QCheckBox("启用重启观察")
        self.chk_suppress_enable.setChecked(bool(self.cfg.get("suppression_enabled", True)))
        self.chk_suppress_enable.toggled.connect(self._on_toggle_suppression)
        sp_hdr.addWidget(lbl_sp)
        sp_hdr.addStretch()
        sp_hdr.addWidget(self.chk_suppress_enable)
        sp_lay.addLayout(sp_hdr)

        add_sp_row = QHBoxLayout()
        self.inp_suppress_add = QLineEdit()
        self.inp_suppress_add.setPlaceholderText("输入要观察的进程名，如 baidunetdisk、douyin、nvidia overlay")
        btn_sp_add = QPushButton("+ 加入观察")
        btn_sp_add.setObjectName("AmberBtn")
        btn_sp_add.clicked.connect(self._add_suppressed_from_input)
        btn_sp_del = QPushButton("解除观察")
        btn_sp_del.setObjectName("SecondaryBtn")
        btn_sp_del.clicked.connect(self._remove_selected_suppressed)
        add_sp_row.addWidget(self.inp_suppress_add, 1)
        add_sp_row.addWidget(btn_sp_add)
        add_sp_row.addWidget(btn_sp_del)
        sp_lay.addLayout(add_sp_row)

        self.list_suppressed = QListWidget()
        self.list_suppressed.setFlow(QListWidget.Flow.LeftToRight)
        self.list_suppressed.setWrapping(True)
        self._reload_suppressed_list()
        sp_lay.addWidget(self.list_suppressed, 1)

        log_card = QFrame()
        log_card.setObjectName("Card")
        lg_lay = QVBoxLayout(log_card)
        lg_lay.setContentsMargins(16, 12, 16, 12)
        lg_lay.setSpacing(8)
        self.lbl_intercept_stat = QLabel("📜 重启观察记录（累计记录：0 次）")
        self.lbl_intercept_stat.setObjectName("SectionTitle")
        lg_lay.addWidget(self.lbl_intercept_stat)
        self.list_intercept_logs = QListWidget()
        self.list_intercept_logs.addItem("正在等待观察名单中的软件出现新实例。")
        lg_lay.addWidget(self.list_intercept_logs, 1)

        sup_row.addWidget(sup_card, 3)
        sup_row.addWidget(log_card, 2)
        lay.addLayout(sup_row, 2)
        return page

    # ================= Page 3: 日常后台清理 ================= #

    def _build_daily_clean_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(14)

        t = QLabel("日常后台清理与白名单保护")
        t.setObjectName("PageTitle")
        d = QLabel("勾选需要关闭的后台软件，优先请求正常退出。")
        d.setObjectName("PageDesc")
        lay.addWidget(t)
        lay.addWidget(d)

        self.tbl_daily = QTableWidget(0, 6)
        self.tbl_daily.setHorizontalHeaderLabels(["清理", "软件名称", "进程数", "占用内存", "后台正在干嘛", "清理建议"])
        self.tbl_daily.verticalHeader().setVisible(False)
        self.tbl_daily.setShowGrid(False)
        self.tbl_daily.verticalHeader().setDefaultSectionSize(36)
        self.tbl_daily.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_daily.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_daily.setAlternatingRowColors(True)
        dh = self.tbl_daily.horizontalHeader()
        dh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        dh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        dh.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_daily.itemChanged.connect(self._update_daily_estimate)
        lay.addWidget(self.tbl_daily, 3)

        exec_card = QFrame()
        exec_card.setObjectName("Card")
        ex_lay = QHBoxLayout(exec_card)
        ex_lay.setContentsMargins(16, 12, 16, 12)
        self.lbl_daily_est = QLabel("已勾选 0 个后台软件，当前合计占用 0 MB 内存")
        self.lbl_daily_est.setStyleSheet("font-weight: 700; color: #34D399; font-size: 13.5px; background: transparent;")


        btn_trim_only = QPushButton("仅整理闲置内存")
        btn_trim_only.setObjectName("SecondaryBtn")
        btn_trim_only.clicked.connect(self._do_quick_memory_trim)

        btn_clean_now = QPushButton("清理勾选后台")
        btn_clean_now.setObjectName("PrimaryBtn")
        btn_clean_now.clicked.connect(self._execute_daily_clean)

        ex_lay.addWidget(self.lbl_daily_est)
        ex_lay.addStretch()
        ex_lay.addWidget(btn_trim_only)
        ex_lay.addWidget(btn_clean_now)
        lay.addWidget(exec_card)

        wl_card = QFrame()
        wl_card.setObjectName("Card")
        wl_lay = QVBoxLayout(wl_card)
        wl_lay.setContentsMargins(16, 12, 16, 12)
        wl_lay.setSpacing(8)
        wl_hdr = QHBoxLayout()
        wl_title = QLabel("受保护白名单（一键清理、观察名单与游戏模式均跳过）")
        wl_title.setObjectName("SectionTitle")
        self.inp_wl_add = QLineEdit()
        self.inp_wl_add.setPlaceholderText("输入进程名（如 weixin、obsidian）")
        self.inp_wl_add.setMaximumWidth(230)
        btn_wl_add = QPushButton("+ 添加白名单")
        btn_wl_add.setObjectName("SecondaryBtn")
        btn_wl_add.clicked.connect(self._add_whitelist_from_input)
        btn_wl_del = QPushButton("移除选中")
        btn_wl_del.setObjectName("DangerBtn")
        btn_wl_del.clicked.connect(self._remove_selected_whitelist_item)
        wl_hdr.addWidget(wl_title)
        wl_hdr.addStretch()
        wl_hdr.addWidget(self.inp_wl_add)
        wl_hdr.addWidget(btn_wl_add)
        wl_hdr.addWidget(btn_wl_del)
        wl_lay.addLayout(wl_hdr)

        self.list_whitelist = QListWidget()
        self.list_whitelist.setFlow(QListWidget.Flow.LeftToRight)
        self.list_whitelist.setWrapping(True)
        self.list_whitelist.setMaximumHeight(82)
        self._reload_whitelist_widget()
        wl_lay.addWidget(self.list_whitelist)
        lay.addWidget(wl_card, 1)
        return page

    # ================= Page 4: 游戏曲速模式 ================= #

    def _build_game_mode_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(14)

        self.game_hero = QFrame()
        self.game_hero.setObjectName("HeroCard")
        gh_lay = QHBoxLayout(self.game_hero)
        gh_lay.setContentsMargins(22, 20, 22, 20)
        gh_lay.setSpacing(20)

        left_col = QVBoxLayout()
        left_col.setSpacing(6)
        self.lbl_game_status = QLabel("游戏曲速模式：未开启")
        self.lbl_game_status.setObjectName("PageTitle")
        _, plan_name = get_active_power_scheme()
        self.lbl_power_plan = QLabel(f"当前 Windows 电源计划：{plan_name}")
        self.lbl_power_plan.setStyleSheet("color: #56CCF2; font-weight: 700; background: transparent;")
        self.lbl_game_gpu_banner = QLabel("GPU 占用：检测中 · 温度：-- · 显存：--")
        self.lbl_game_gpu_banner.setStyleSheet(
            "color: #2DD4BF; font-family: 'Consolas', 'Microsoft YaHei UI', monospace; font-size: 12.5px; font-weight: 700; background: transparent;"
        )
        self.lbl_game_desc = QLabel(
            "开启前会预览即将退出的后台软件（默认保留浏览器与开发工具）；"
            "仅在实际切换成功后显示开启状态，退出时平滑恢复常规主题与原电源计划。"
        )
        self.lbl_game_desc.setWordWrap(True)
        self.lbl_game_desc.setObjectName("PageDesc")
        self.lbl_game_report = QLabel("")
        self.lbl_game_report.setWordWrap(True)
        self.lbl_game_report.setStyleSheet("color: #34D399; font-weight: 600; background: transparent;")

        left_col.addWidget(self.lbl_game_status)
        left_col.addWidget(self.lbl_game_gpu_banner)
        left_col.addWidget(self.lbl_power_plan)
        left_col.addWidget(self.lbl_game_desc)
        left_col.addWidget(self.lbl_game_report)
        gh_lay.addLayout(left_col, 1)

        self.btn_toggle_game = QPushButton("开启游戏模式")
        self.btn_toggle_game.setObjectName("GameBtn")
        self.btn_toggle_game.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_game.setMinimumSize(205, 52)
        self.btn_toggle_game.clicked.connect(self._toggle_game_mode)
        gh_lay.addWidget(self.btn_toggle_game)
        lay.addWidget(self.game_hero)

        cols = QHBoxLayout()
        cols.setSpacing(14)

        c1 = QFrame()
        c1.setObjectName("Card")
        c1_lay = QVBoxLayout(c1)
        c1_lay.setContentsMargins(16, 14, 16, 14)
        c1_lay.setSpacing(10)
        l1 = QLabel("游戏模式请求退出的后台清单（默认保留浏览器与开发工具）")
        l1.setObjectName("SectionTitle")
        c1_lay.addWidget(l1)

        add_t_row = QHBoxLayout()
        self.inp_game_target = QLineEdit()
        self.inp_game_target.setPlaceholderText("按需添加进程名，如 chrome、douyin、baidunetdisk")
        btn_add_t = QPushButton("+ 添加")
        btn_add_t.setObjectName("SecondaryBtn")
        btn_add_t.clicked.connect(self._add_game_close_target)
        btn_del_t = QPushButton("移除选中")
        btn_del_t.setObjectName("DangerBtn")
        btn_del_t.clicked.connect(self._del_game_close_target)
        add_t_row.addWidget(self.inp_game_target, 1)
        add_t_row.addWidget(btn_add_t)
        add_t_row.addWidget(btn_del_t)
        c1_lay.addLayout(add_t_row)

        self.list_game_targets = QListWidget()
        self._reload_game_targets_widget()
        c1_lay.addWidget(self.list_game_targets, 1)
        cols.addWidget(c1, 1)

        c2 = QFrame()
        c2.setObjectName("Card")
        c2_lay = QVBoxLayout(c2)
        c2_lay.setContentsMargins(16, 14, 16, 14)
        c2_lay.setSpacing(10)

        l2 = QLabel("🎯 游戏启动自动侦测列表")
        l2.setObjectName("SectionTitle")
        c2_lay.addWidget(l2)

        self.chk_auto_game = QCheckBox("后台监测到下方游戏启动时，自动弹窗提醒进入游戏模式")
        self.chk_auto_game.setChecked(bool(self.cfg.get("auto_game_detect", True)))
        self.chk_auto_game.toggled.connect(self._on_toggle_auto_game)
        c2_lay.addWidget(self.chk_auto_game)

        self.chk_game_auto_restore = QCheckBox("最后一个受监控的游戏退出 30 秒后自动恢复原电源计划")
        self.chk_game_auto_restore.setChecked(bool(self.cfg.get("game_auto_restore_after_exit", True)))
        self.chk_game_auto_restore.toggled.connect(self._on_toggle_game_auto_restore)
        c2_lay.addWidget(self.chk_game_auto_restore)

        add_g_row = QHBoxLayout()
        self.inp_watched_game = QLineEdit()
        self.inp_watched_game.setPlaceholderText("添加游戏主程序，如 cs2.exe")
        btn_add_g = QPushButton("+ 添加游戏")
        btn_add_g.setObjectName("SecondaryBtn")
        btn_add_g.clicked.connect(self._add_watched_game)
        btn_del_g = QPushButton("移除选中")
        btn_del_g.setObjectName("DangerBtn")
        btn_del_g.clicked.connect(self._del_watched_game)
        add_g_row.addWidget(self.inp_watched_game, 1)
        add_g_row.addWidget(btn_add_g)
        add_g_row.addWidget(btn_del_g)
        c2_lay.addLayout(add_g_row)

        self.list_watched_games = QListWidget()
        self._reload_watched_games_widget()
        c2_lay.addWidget(self.list_watched_games, 1)
        cols.addWidget(c2, 1)

        lay.addLayout(cols, 1)
        return page

    # ================= Page 5: C盘深度清理 ================= #

    def _build_c_drive_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)

        t = QLabel("C 盘深度清理与大文件雷达")
        t.setObjectName("PageTitle")
        d = QLabel("回收站扫描与清空均严格限定为 C:\\ 盘且默认不勾选；大文件采用「安全移入回收站」防止误删。")
        d.setObjectName("PageDesc")
        d.setWordWrap(True)
        d.setMinimumWidth(0)
        lay.addWidget(t)
        lay.addWidget(d)

        tabs = QTabWidget()

        tab_junk = QWidget()
        tj_lay = QVBoxLayout(tab_junk)
        tj_lay.setContentsMargins(14, 12, 14, 12)
        tj_lay.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.lbl_junk_phase = QLabel("未扫描")
        self.lbl_junk_phase.setStyleSheet(
            "color: #94A3B8; background-color: rgba(148, 163, 184, 0.12); border: 1px solid rgba(148, 163, 184, 0.28); "
            "border-radius: 10px; padding: 2px 10px; font-size: 11.5px; font-weight: 600;"
        )
        self.btn_scan_junk = QPushButton("开始扫描")
        self.btn_scan_junk.setObjectName("PrimaryBtn")
        self.btn_scan_junk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_scan_junk.clicked.connect(self._start_junk_scan)

        self.btn_cancel_junk = QPushButton("取消扫描")
        self.btn_cancel_junk.setObjectName("SecondaryBtn")
        self.btn_cancel_junk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel_junk.setVisible(False)
        self.btn_cancel_junk.clicked.connect(self._cancel_junk_scan)

        self.lbl_junk_status = QLabel("点击「开始扫描」检查 C 盘临时文件、缓存与 C:\\ 回收站")
        self.lbl_junk_status.setObjectName("MutedText")
        self.lbl_junk_status.setWordWrap(True)
        self.lbl_junk_status.setMinimumWidth(0)

        bar.addWidget(self.lbl_junk_phase)
        bar.addWidget(self.btn_scan_junk)
        bar.addWidget(self.btn_cancel_junk)
        bar.addWidget(self.lbl_junk_status, 1)
        tj_lay.addLayout(bar)

        self.prog_junk = QProgressBar()
        self.prog_junk.setRange(0, 100)
        self.prog_junk.setValue(0)
        self.prog_junk.setVisible(False)
        tj_lay.addWidget(self.prog_junk)

        self.junk_result_banner = QFrame()
        self.junk_result_banner.setObjectName("Card")
        self.junk_result_banner.setVisible(False)
        rb_lay = QHBoxLayout(self.junk_result_banner)
        rb_lay.setContentsMargins(14, 10, 14, 10)
        self.lbl_junk_result = QLabel("")
        self.lbl_junk_result.setWordWrap(True)
        self.lbl_junk_result.setStyleSheet("color: #E2E8F0; font-size: 12.5px; background: transparent;")
        rb_lay.addWidget(self.lbl_junk_result, 1)
        tj_lay.addWidget(self.junk_result_banner)

        self.tbl_junk = QTableWidget(0, 6)
        self.tbl_junk.setHorizontalHeaderLabels(["清理", "垃圾分类", "安全级别", "文件数", "占用空间", "说明"])
        self.tbl_junk.verticalHeader().setVisible(False)
        self.tbl_junk.setShowGrid(False)
        self.tbl_junk.verticalHeader().setDefaultSectionSize(34)
        self.tbl_junk.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_junk.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_junk.setAlternatingRowColors(True)
        self.tbl_junk.itemChanged.connect(self._update_junk_selection_summary)
        jh = self.tbl_junk.horizontalHeader()
        jh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        jh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        jh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        jh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        jh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        jh.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.tbl_junk.setColumnWidth(0, 44)
        self.tbl_junk.setColumnWidth(1, 130)
        self.tbl_junk.setColumnWidth(2, 72)
        self.tbl_junk.setColumnWidth(3, 66)
        self.tbl_junk.setColumnWidth(4, 82)
        tj_lay.addWidget(self.tbl_junk, 1)

        # 底部固定清理汇总栏（扫描完成后显示已选分类、预计释放空间和清理按钮）
        self.junk_bottom_bar = QFrame()
        self.junk_bottom_bar.setObjectName("CleanBottomBar")
        self.junk_bottom_bar.setVisible(False)
        jb_lay = QHBoxLayout(self.junk_bottom_bar)
        jb_lay.setContentsMargins(14, 10, 14, 10)
        jb_lay.setSpacing(12)
        self.lbl_junk_selected = QLabel("已选 0 类 · 预计释放 0 B")
        self.lbl_junk_selected.setStyleSheet("color: #F8FAFC; font-weight: 600; font-size: 12.5px; background: transparent;")
        self.lbl_junk_risk_note = QLabel("")
        self.lbl_junk_risk_note.setWordWrap(True)
        self.lbl_junk_risk_note.setMinimumWidth(0)
        self.lbl_junk_risk_note.setStyleSheet("color: #FBBF24; font-size: 11.5px; background: transparent;")
        self.btn_clean_junk = QPushButton("清理已选项目")
        self.btn_clean_junk.setObjectName("PrimaryBtn")
        self.btn_clean_junk.setEnabled(False)
        self.btn_clean_junk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clean_junk.clicked.connect(self._start_junk_clean)
        jb_lay.addWidget(self.lbl_junk_selected)
        jb_lay.addWidget(self.lbl_junk_risk_note, 1)
        jb_lay.addWidget(self.btn_clean_junk)
        tj_lay.addWidget(self.junk_bottom_bar)
        tabs.addTab(tab_junk, "C盘垃圾扫描清理")

        tab_large = QWidget()
        tl_lay = QVBoxLayout(tab_large)
        tl_lay.setContentsMargins(16, 14, 16, 14)
        tl_lay.setSpacing(12)

        lbar = QHBoxLayout()
        lbar.addWidget(QLabel("最小体积阈值 (MB)："))
        self.spin_large_mb = QSpinBox()
        self.spin_large_mb.setRange(20, 5000)
        self.spin_large_mb.setValue(100)
        self.spin_large_mb.setSuffix(" MB")
        lbar.addWidget(self.spin_large_mb)

        self.btn_scan_large = QPushButton("扫描 C 盘用户目录大文件")
        self.btn_scan_large.setObjectName("PrimaryBtn")
        self.btn_scan_large.clicked.connect(self._start_large_scan)
        lbar.addWidget(self.btn_scan_large)

        self.lbl_large_status = QLabel("安全扫描桌面、下载、文档、视频、音乐目录（跳过系统目录）")
        self.lbl_large_status.setObjectName("MutedText")
        self.lbl_large_status.setWordWrap(True)
        self.lbl_large_status.setMinimumWidth(0)
        lbar.addSpacing(8)
        lbar.addWidget(self.lbl_large_status, 1)
        tl_lay.addLayout(lbar)

        self.tbl_large = QTableWidget(0, 5)
        self.tbl_large.setHorizontalHeaderLabels(["文件名", "所属目录", "大小", "修改时间", "完整路径"])
        self.tbl_large.verticalHeader().setVisible(False)
        self.tbl_large.setShowGrid(False)
        self.tbl_large.verticalHeader().setDefaultSectionSize(36)
        self.tbl_large.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_large.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_large.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_large.setAlternatingRowColors(True)
        lh = self.tbl_large.horizontalHeader()
        lh.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        lh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        lh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        lh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        lh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.tbl_large.setColumnWidth(0, 165)
        self.tbl_large.setColumnWidth(1, 80)
        self.tbl_large.setColumnWidth(2, 78)
        self.tbl_large.setColumnWidth(3, 114)
        tl_lay.addWidget(self.tbl_large, 1)

        lact = QHBoxLayout()
        btn_open_lf = QPushButton("打开所在文件夹")
        btn_open_lf.setObjectName("SecondaryBtn")
        btn_open_lf.clicked.connect(self._open_selected_large_file)

        btn_trash_lf = QPushButton("移入回收站")
        btn_trash_lf.setObjectName("DangerBtn")
        btn_trash_lf.clicked.connect(self._trash_selected_large_file)

        lact.addStretch()
        lact.addWidget(btn_open_lf)
        lact.addWidget(btn_trash_lf)
        tl_lay.addLayout(lact)
        tabs.addTab(tab_large, "C盘大文件雷达")

        lay.addWidget(tabs, 1)
        return page

    # ================= Page 6: 星舰锁屏壁纸控制中心 ================= #

    def _build_wallpaper_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(14)

        hdr = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel("星际迷航 · 星舰锁屏壁纸")
        t.setObjectName("PageTitle")
        d = QLabel(
            "一键生成高清星舰主题设为 Windows 系统锁屏壁纸（按 Win+L 即刻可见），或按需启动全屏动态星舰锁屏屏保（按 ESC / 双击退出）。"
            "平时完全休眠，零 CPU / 显存开销。"
        )
        d.setWordWrap(True)
        d.setObjectName("PageDesc")
        col.addWidget(t)
        col.addWidget(d)
        hdr.addLayout(col, 1)

        btn_sys_lock = QPushButton("系统锁屏设置")
        btn_sys_lock.setObjectName("SecondaryBtn")
        btn_sys_lock.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_sys_lock.clicked.connect(self._open_system_lockscreen_settings)

        self.btn_wall_preview = QPushButton("启动全屏动态锁屏")
        self.btn_wall_preview.setObjectName("HoloBtn")
        self.btn_wall_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_wall_preview.clicked.connect(self._open_fullscreen_preview)

        self.btn_wall_toggle = QPushButton("设为 Windows 锁屏壁纸")
        self.btn_wall_toggle.setObjectName("PrimaryBtn")
        self.btn_wall_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_wall_toggle.setMinimumWidth(185)
        self.btn_wall_toggle.clicked.connect(self._apply_windows_lockscreen_wallpaper)

        hdr.addWidget(btn_sys_lock)
        hdr.addWidget(self.btn_wall_preview)
        hdr.addWidget(self.btn_wall_toggle)
        lay.addLayout(hdr)

        # 中央按需加载预览区（默认不创建画布，零后台帧渲染和内存开销）
        preview_card = QFrame()
        preview_card.setObjectName("HeroCard")
        self._wall_preview_layout = QVBoxLayout(preview_card)
        self._wall_preview_layout.setContentsMargins(10, 10, 10, 10)

        self._wall_placeholder = QFrame()
        self._wall_placeholder.setMinimumHeight(340)
        self._wall_placeholder.setStyleSheet(
            "QFrame { background: rgba(7, 13, 24, 0.78); border: 1px dashed rgba(86, 204, 242, 0.28); border-radius: 12px; }"
        )
        ph_lay = QVBoxLayout(self._wall_placeholder)
        ph_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ph_lay.setSpacing(10)
        ph_title = QLabel("星舰锁屏壁纸当前处于「按需休眠」状态")
        ph_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ph_title.setStyleSheet("color: #E2E8F0; font-size: 14.5px; font-weight: 700; border: none; background: transparent;")
        ph_desc = QLabel(
            "未预览时不会加载渲染画布，也不占用任何 CPU / 显存。\n"
            "点击右上角「设为 Windows 锁屏壁纸」可直接应用到 Win+L 锁屏界面，或点击下方按钮预览效果。"
        )
        ph_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ph_desc.setStyleSheet("color: #94A3B8; font-size: 12px; border: none; background: transparent;")
        btn_load_preview = QPushButton("加载锁屏效果预览")
        btn_load_preview.setObjectName("HoloBtn")
        btn_load_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_load_preview.clicked.connect(self._on_load_wallpaper_preview_clicked)
        ph_lay.addWidget(ph_title)
        ph_lay.addWidget(ph_desc)
        ph_lay.addWidget(btn_load_preview, 0, Qt.AlignmentFlag.AlignCenter)

        self._wall_preview_layout.addWidget(self._wall_placeholder, 1)
        lay.addWidget(preview_card, 1)

        # 底部参数控制台（全系居中对称构图：5 种款式风格 × 5 套高级配色自由组合）
        ctrl_card = QFrame()
        ctrl_card.setObjectName("Card")
        cl = QHBoxLayout(ctrl_card)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.setSpacing(8)

        cl.addWidget(QLabel("锁屏款式："))
        self.cmb_wall_style = QComboBox()
        self._style_keys = list(LOCKSCREEN_STYLES.keys())
        for sk in self._style_keys:
            self.cmb_wall_style.addItem(LOCKSCREEN_STYLES[sk]["name"], sk)
        saved_style = self.cfg.get("wallpaper_style", "minimal_horizon")
        if saved_style in self._style_keys:
            self.cmb_wall_style.setCurrentIndex(self._style_keys.index(saved_style))
        self.cmb_wall_style.currentIndexChanged.connect(self._on_wallpaper_settings_changed)
        cl.addWidget(self.cmb_wall_style)

        cl.addWidget(QLabel("配色方案："))
        self.cmb_wall_theme = QComboBox()
        self._theme_keys = list(WALLPAPER_THEMES.keys())
        for k in self._theme_keys:
            self.cmb_wall_theme.addItem(WALLPAPER_THEMES[k]["name"], k)
        saved_theme = self.cfg.get("wallpaper_theme", "starfleet_cyan")
        if saved_theme in self._theme_keys:
            self.cmb_wall_theme.setCurrentIndex(self._theme_keys.index(saved_theme))
        self.cmb_wall_theme.currentIndexChanged.connect(self._on_wallpaper_settings_changed)
        cl.addWidget(self.cmb_wall_theme)

        cl.addWidget(QLabel("动态帧率："))
        self.cmb_wall_fps = QComboBox()
        self.cmb_wall_fps.addItem("省电 12 FPS", 12)
        self.cmb_wall_fps.addItem("均衡 20 FPS（推荐）", 20)
        self.cmb_wall_fps.addItem("丝滑 30 FPS", 30)
        saved_fps = int(self.cfg.get("wallpaper_fps", 20))
        self.cmb_wall_fps.setCurrentIndex(0 if saved_fps <= 14 else (2 if saved_fps >= 26 else 1))
        self.cmb_wall_fps.currentIndexChanged.connect(self._on_wallpaper_settings_changed)
        cl.addWidget(self.cmb_wall_fps)

        self.chk_wall_pause = QCheckBox("全屏/游戏时自动休眠动态锁屏 (0% CPU)")
        self.chk_wall_pause.setChecked(bool(self.cfg.get("wallpaper_pause_fullscreen", True)))
        self.chk_wall_pause.toggled.connect(self._on_wallpaper_settings_changed)
        lay.addWidget(self.chk_wall_pause)
        cl.addStretch()

        lay.addWidget(ctrl_card)
        return page

    # ================= Page 7: 开机启动项管理 ================= #

    def _build_startup_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel("开机启动项管理（完全可逆）")
        t.setObjectName("PageTitle")
        d = QLabel("禁用开机自启项会安全备份原路径，随时可一键恢复；修改「所有用户 (HKLM)」项需要管理员权限。")
        d.setObjectName("PageDesc")
        col.addWidget(t)
        col.addWidget(d)
        hdr.addLayout(col, 1)

        btn_ref = QPushButton("刷新启动项")
        btn_ref.setObjectName("SecondaryBtn")
        btn_ref.clicked.connect(self._refresh_startup_table)
        hdr.addWidget(btn_ref)
        lay.addLayout(hdr)

        self.tbl_startup = QTableWidget(0, 5)
        self.tbl_startup.setHorizontalHeaderLabels(["启动项名称", "状态", "资源影响", "来源位置", "启动命令 / 路径"])
        self.tbl_startup.verticalHeader().setVisible(False)
        self.tbl_startup.setShowGrid(False)
        self.tbl_startup.verticalHeader().setDefaultSectionSize(36)
        self.tbl_startup.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_startup.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_startup.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_startup.setAlternatingRowColors(True)
        sh = self.tbl_startup.horizontalHeader()
        sh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.tbl_startup, 1)

        sbar = QHBoxLayout()
        self.lbl_startup_stat = QLabel("共 0 项开机启动项")
        self.lbl_startup_stat.setObjectName("MutedText")
        btn_toggle_st = QPushButton("切换启用状态")
        btn_toggle_st.setObjectName("PrimaryBtn")
        btn_toggle_st.clicked.connect(self._toggle_selected_startup)
        sbar.addWidget(self.lbl_startup_stat)
        sbar.addStretch()
        sbar.addWidget(btn_toggle_st)
        lay.addLayout(sbar)
        return page

    # ================= Page 8: 独立显卡控制与设备驱动体检 ================= #

    def _build_hardware_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(14)

        # 1) 独立显卡状态 Hero 卡
        gpu_card = QFrame()
        gpu_card.setObjectName("HeroCard")
        g_lay = QVBoxLayout(gpu_card)
        g_lay.setContentsMargins(20, 16, 20, 16)
        g_lay.setSpacing(12)

        top_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        self.lbl_gpu_name = QLabel("正在检测独立显卡...")
        self.lbl_gpu_name.setObjectName("PageTitle")
        self.lbl_gpu_sub = QLabel("实时监测独显是否运行、显存占用、温度与当前使用独显的程序")
        self.lbl_gpu_sub.setObjectName("PageDesc")
        self.lbl_gpu_sub.setWordWrap(True)
        self.lbl_gpu_sub.setMinimumWidth(0)
        title_col.addWidget(self.lbl_gpu_name)
        title_col.addWidget(self.lbl_gpu_sub)

        self.lbl_gpu_badge = QLabel("检测中")
        self.lbl_gpu_badge.setStyleSheet(
            "color: #38BDF8; background-color: rgba(56, 189, 248, 0.12); "
            "border: 1px solid rgba(56, 189, 248, 0.30); border-radius: 12px; "
            "padding: 5px 14px; font-weight: 700; font-size: 12px;"
        )
        top_row.addLayout(title_col, 1)
        top_row.addWidget(self.lbl_gpu_badge)
        g_lay.addLayout(top_row)

        # 四个关键 GPU 实时指标
        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(12)
        self._gpu_metric_labels: Dict[str, QLabel] = {}
        for key, label_text in (
            ("util", "独显核心负载"),
            ("vram", "显存占用"),
            ("temp", "温度 / 功耗"),
            ("pstate", "性能状态 (P-State)"),
        ):
            box = QFrame()
            box.setStyleSheet(
                "background-color: #0D1119; border: 1px solid #1C2434; border-radius: 10px;"
            )
            bl = QVBoxLayout(box)
            bl.setContentsMargins(14, 10, 14, 10)
            bl.setSpacing(3)
            k_lbl = QLabel(label_text)
            k_lbl.setObjectName("MutedText")
            v_lbl = QLabel("--")
            v_lbl.setStyleSheet(
                "color: #F8FAFC; font-family: 'Consolas', 'Microsoft YaHei UI'; "
                "font-size: 16px; font-weight: 700; background: transparent;"
            )
            bl.addWidget(k_lbl)
            bl.addWidget(v_lbl)
            metrics_row.addWidget(box, 1)
            self._gpu_metric_labels[key] = v_lbl
        g_lay.addLayout(metrics_row)

        # 独显控制按钮栏
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(10)
        btn_boost_all_gpu = QPushButton("一键全员独显加速（体验优先）")
        btn_boost_all_gpu.setObjectName("PrimaryBtn")
        btn_boost_all_gpu.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_boost_all_gpu.setToolTip("自动把已识别的浏览器、视频、设计与游戏软件全部设为强制独立显卡高性能")
        btn_boost_all_gpu.clicked.connect(self._boost_all_candidate_apps)

        btn_add_gpu_app = QPushButton("+ 手动指定软件用独显")
        btn_add_gpu_app.setObjectName("HoloBtn")
        btn_add_gpu_app.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_add_gpu_app.clicked.connect(self._pick_app_force_gpu)

        btn_win_gfx = QPushButton("Windows 图形设置")
        btn_win_gfx.setObjectName("SecondaryBtn")
        btn_win_gfx.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_win_gfx.clicked.connect(open_windows_graphics_settings)

        btn_ref_gpu = QPushButton("刷新状态")
        btn_ref_gpu.setObjectName("SecondaryBtn")
        btn_ref_gpu.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ref_gpu.clicked.connect(self._refresh_gpu_all)

        ctrl_row.addWidget(btn_boost_all_gpu)
        ctrl_row.addWidget(btn_add_gpu_app)
        ctrl_row.addWidget(btn_win_gfx)
        ctrl_row.addStretch()
        ctrl_row.addWidget(btn_ref_gpu)
        g_lay.addLayout(ctrl_row)
        lay.addWidget(gpu_card)

        # 2) 智能推荐独显 & 正在使用独显 & 应用独显开关规则 Tabs
        gpu_tabs = QTabWidget()

        # Tab 0: 智能识别吃显卡软件（体验优先）
        tab_cand = QWidget()
        cd_lay = QVBoxLayout(tab_cand)
        cd_lay.setContentsMargins(12, 12, 12, 12)
        cd_lay.setSpacing(10)

        self.tbl_gpu_candidates = QTableWidget(0, 5)
        self.tbl_gpu_candidates.setHorizontalHeaderLabels(["软件名称", "类别", "当前策略", "推荐开启独显原因", "程序路径"])
        self.tbl_gpu_candidates.verticalHeader().setVisible(False)
        self.tbl_gpu_candidates.setShowGrid(False)
        self.tbl_gpu_candidates.verticalHeader().setDefaultSectionSize(36)
        self.tbl_gpu_candidates.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_gpu_candidates.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_gpu_candidates.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_gpu_candidates.setAlternatingRowColors(True)
        self.tbl_gpu_candidates.setMinimumHeight(190)
        cdh = self.tbl_gpu_candidates.horizontalHeader()
        cdh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        cdh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        cdh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        cdh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        cdh.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.tbl_gpu_candidates.setColumnWidth(0, 120)
        self.tbl_gpu_candidates.setColumnWidth(1, 70)
        self.tbl_gpu_candidates.setColumnWidth(2, 92)
        self.tbl_gpu_candidates.setColumnWidth(4, 135)
        cd_lay.addWidget(self.tbl_gpu_candidates, 1)

        cd_bar = QHBoxLayout()
        self.lbl_gpu_cand_stat = QLabel("自动识别运行中的吃显卡软件，优先使用独显减少卡顿")
        self.lbl_gpu_cand_stat.setObjectName("MutedText")
        self.lbl_gpu_cand_stat.setWordWrap(True)
        self.lbl_gpu_cand_stat.setMinimumWidth(0)
        btn_lock_cand = QPushButton("为选中软件开启独显高性能")
        btn_lock_cand.setObjectName("HoloBtn")
        btn_lock_cand.clicked.connect(self._lock_selected_candidate_app)
        btn_rescan_cand = QPushButton("重新识别")
        btn_rescan_cand.setObjectName("SecondaryBtn")
        btn_rescan_cand.clicked.connect(self._refresh_gpu_candidates_table)
        cd_bar.addWidget(self.lbl_gpu_cand_stat, 1)
        cd_bar.addWidget(btn_rescan_cand)
        cd_bar.addWidget(btn_lock_cand)
        cd_lay.addLayout(cd_bar)
        gpu_tabs.addTab(tab_cand, "智能识别吃显卡软件（体验优先）")

        # Tab A: 正在使用独立显卡的进程
        tab_gp = QWidget()
        gp_lay = QVBoxLayout(tab_gp)
        gp_lay.setContentsMargins(12, 12, 12, 12)
        gp_lay.setSpacing(10)

        self.tbl_gpu_procs = QTableWidget(0, 4)
        self.tbl_gpu_procs.setHorizontalHeaderLabels(["进程名称", "PID", "显存占用", "可执行文件路径"])
        self.tbl_gpu_procs.verticalHeader().setVisible(False)
        self.tbl_gpu_procs.setShowGrid(False)
        self.tbl_gpu_procs.verticalHeader().setDefaultSectionSize(36)
        self.tbl_gpu_procs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_gpu_procs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_gpu_procs.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_gpu_procs.setAlternatingRowColors(True)
        self.tbl_gpu_procs.setMinimumHeight(180)
        gph = self.tbl_gpu_procs.horizontalHeader()
        gph.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        gph.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        gph.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        gph.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tbl_gpu_procs.setColumnWidth(0, 130)
        self.tbl_gpu_procs.setColumnWidth(1, 66)
        self.tbl_gpu_procs.setColumnWidth(2, 82)
        gp_lay.addWidget(self.tbl_gpu_procs, 1)

        gp_bar = QHBoxLayout()
        self.lbl_gpu_proc_count = QLabel("当前调用独显的进程：0 个")
        self.lbl_gpu_proc_count.setObjectName("MutedText")
        btn_lock_gpu = QPushButton("将选中程序锁定为独显高性能")
        btn_lock_gpu.setObjectName("HoloBtn")
        btn_lock_gpu.clicked.connect(self._lock_selected_gpu_proc)
        gp_bar.addWidget(self.lbl_gpu_proc_count)
        gp_bar.addStretch()
        gp_bar.addWidget(btn_lock_gpu)
        gp_lay.addLayout(gp_bar)
        gpu_tabs.addTab(tab_gp, "正在运行独显的进程")

        # Tab B: Windows 图形首选项（应用独显开关清单）
        tab_pref = QWidget()
        pf_lay = QVBoxLayout(tab_pref)
        pf_lay.setContentsMargins(12, 12, 12, 12)
        pf_lay.setSpacing(10)

        self.tbl_gpu_prefs = QTableWidget(0, 3)
        self.tbl_gpu_prefs.setHorizontalHeaderLabels(["程序名称", "当前 GPU 策略", "程序路径"])
        self.tbl_gpu_prefs.verticalHeader().setVisible(False)
        self.tbl_gpu_prefs.setShowGrid(False)
        self.tbl_gpu_prefs.verticalHeader().setDefaultSectionSize(36)
        self.tbl_gpu_prefs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_gpu_prefs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_gpu_prefs.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_gpu_prefs.setAlternatingRowColors(True)
        self.tbl_gpu_prefs.setMinimumHeight(180)
        pfh = self.tbl_gpu_prefs.horizontalHeader()
        pfh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        pfh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        pfh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl_gpu_prefs.setColumnWidth(0, 136)
        self.tbl_gpu_prefs.setColumnWidth(1, 112)
        pf_lay.addWidget(self.tbl_gpu_prefs, 1)

        pf_bar = QHBoxLayout()
        btn_set_high = QPushButton("设为独显高性能")
        btn_set_high.setObjectName("HoloBtn")
        btn_set_high.clicked.connect(lambda: self._change_selected_gpu_pref(2))
        btn_set_save = QPushButton("设为节能模式")
        btn_set_save.setObjectName("SecondaryBtn")
        btn_set_save.clicked.connect(lambda: self._change_selected_gpu_pref(1))
        btn_set_auto = QPushButton("恢复系统默认")
        btn_set_auto.setObjectName("DangerBtn")
        btn_set_auto.clicked.connect(lambda: self._change_selected_gpu_pref(0))
        pf_bar.addStretch()
        pf_bar.addWidget(btn_set_high)
        pf_bar.addWidget(btn_set_save)
        pf_bar.addWidget(btn_set_auto)
        pf_lay.addLayout(pf_bar)
        gpu_tabs.addTab(tab_pref, "应用独显开关规则")

        lay.addWidget(gpu_tabs)

        # 3) 设备驱动健康体检卡片
        drv_card = QFrame()
        drv_card.setObjectName("Card")
        d_lay = QVBoxLayout(drv_card)
        d_lay.setContentsMargins(16, 14, 16, 14)
        d_lay.setSpacing(10)

        drv_hdr = QHBoxLayout()
        drv_hdr.setSpacing(8)
        drv_col = QVBoxLayout()
        drv_col.setSpacing(2)
        drv_t = QLabel("设备驱动健康体检")
        drv_t.setObjectName("SectionTitle")
        self.lbl_driver_summary = QLabel("点击「扫描设备驱动」检查缺失驱动（码28）、设备异常（码24等）与主板支持页")
        self.lbl_driver_summary.setObjectName("MutedText")
        self.lbl_driver_summary.setWordWrap(True)
        self.lbl_driver_summary.setMinimumWidth(0)
        drv_col.addWidget(drv_t)
        drv_col.addWidget(self.lbl_driver_summary)

        self.btn_auto_install_drivers = QPushButton("自动匹配安装缺失驱动")
        self.btn_auto_install_drivers.setObjectName("PrimaryBtn")
        self.btn_auto_install_drivers.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_auto_install_drivers.setToolTip("按硬件 ID 自动检索微软官方更新目录 WHQL 驱动包，建还原点验签后一键安装")
        self.btn_auto_install_drivers.setEnabled(False)
        self.btn_auto_install_drivers.clicked.connect(self._open_auto_driver_installer)

        self.btn_scan_drivers = QPushButton("扫描设备驱动")
        self.btn_scan_drivers.setObjectName("HoloBtn")
        self.btn_scan_drivers.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_scan_drivers.clicked.connect(lambda: self._start_driver_scan(is_recheck=False))

        self.btn_recheck_drivers = QPushButton("安装后复查")
        self.btn_recheck_drivers.setObjectName("SecondaryBtn")
        self.btn_recheck_drivers.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_recheck_drivers.setToolTip("重新扫描并按同一设备实例对比安装前后的错误码与驱动版本变化")
        self.btn_recheck_drivers.setEnabled(False)
        self.btn_recheck_drivers.clicked.connect(lambda: self._start_driver_scan(is_recheck=True))

        self.btn_check_wua = QPushButton("检查可选更新")
        self.btn_check_wua.setObjectName("SecondaryBtn")
        self.btn_check_wua.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_wua.setToolTip("通过 Windows Update Agent 只读查询待安装的驱动更新，不自动安装")
        self.btn_check_wua.setEnabled(False)
        self.btn_check_wua.clicked.connect(self._start_wua_driver_check)

        drv_hdr.addLayout(drv_col, 1)
        drv_hdr.addWidget(self.btn_auto_install_drivers)
        drv_hdr.addWidget(self.btn_check_wua)
        drv_hdr.addWidget(self.btn_recheck_drivers)
        drv_hdr.addWidget(self.btn_scan_drivers)
        d_lay.addLayout(drv_hdr)

        # 筛选 + 主板精确信息与硬盘健康/快捷入口条
        self.lbl_board_info = QLabel("本机主板：点击「扫描设备驱动」后按型号与 PCB 版本核对官方支持页")
        self.lbl_board_info.setObjectName("MutedText")
        self.lbl_board_info.setWordWrap(True)
        self.lbl_board_info.setMinimumWidth(0)
        d_lay.addWidget(self.lbl_board_info)

        self.lbl_disk_health_bar = QLabel("物理硬盘健康：检测中...")
        self.lbl_disk_health_bar.setObjectName("MutedText")
        self.lbl_disk_health_bar.setWordWrap(True)
        self.lbl_disk_health_bar.setMinimumWidth(0)
        d_lay.addWidget(self.lbl_disk_health_bar)

        drv_sub_row = QHBoxLayout()
        drv_sub_row.setSpacing(8)
        self.cmb_driver_filter = QComboBox()
        self.cmb_driver_filter.addItem("默认（缺驱动优先）", "default")
        self.cmb_driver_filter.addItem("仅缺驱动 (代码 28)", "missing_driver")
        self.cmb_driver_filter.addItem("其他异常 (代码 24 等)", "device_error")
        self.cmb_driver_filter.addItem("有匹配更新", "update_available")
        self.cmb_driver_filter.addItem("全部设备", "all")
        self.cmb_driver_filter.setMinimumWidth(148)
        self.cmb_driver_filter.currentIndexChanged.connect(self._render_drivers_table)

        self.btn_board_site = QPushButton("主板支持页")
        self.btn_board_site.setObjectName("HoloBtn")
        self.btn_board_site.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_board_site.setEnabled(False)
        self.btn_board_site.clicked.connect(self._open_board_support_page)

        btn_devmgmt = QPushButton("设备管理器")
        btn_devmgmt.setObjectName("SecondaryBtn")
        btn_devmgmt.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_devmgmt.clicked.connect(self._open_device_manager_with_feedback)

        btn_winupd = QPushButton("Windows 更新")
        btn_winupd.setObjectName("SecondaryBtn")
        btn_winupd.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_winupd.setToolTip("打开系统「Windows 更新」，在「查看可选更新 → 驱动程序更新」中核实微软推送驱动")
        btn_winupd.clicked.connect(self._open_windows_update_with_feedback)

        btn_clean_old_drv = QPushButton("清理旧驱动残留")
        btn_clean_old_drv.setObjectName("SecondaryBtn")
        btn_clean_old_drv.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_clean_old_drv.setToolTip("扫描 DriverStore 中无设备占用的历代旧驱动包，安全释放 C 盘空间")
        btn_clean_old_drv.clicked.connect(self._open_driver_store_cleaner)

        drv_sub_row.addWidget(self.cmb_driver_filter)
        drv_sub_row.addStretch()
        drv_sub_row.addWidget(btn_clean_old_drv)
        drv_sub_row.addWidget(self.btn_board_site)
        drv_sub_row.addWidget(btn_devmgmt)
        drv_sub_row.addWidget(btn_winupd)
        d_lay.addLayout(drv_sub_row)

        # 精简 5 列高可读表格（彻底消除状态/来源/硬件ID截断，完整内容在下方详情舱展示与复制）
        self.tbl_drivers = QTableWidget(0, 5)
        self.tbl_drivers.setHorizontalHeaderLabels(["设备名称", "设备状态", "更新状态", "推荐来源", "版本 / 日期"])
        self.tbl_drivers.verticalHeader().setVisible(False)
        self.tbl_drivers.setShowGrid(False)
        self.tbl_drivers.verticalHeader().setDefaultSectionSize(34)
        self.tbl_drivers.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_drivers.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_drivers.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_drivers.setAlternatingRowColors(True)
        self.tbl_drivers.setMinimumHeight(230)
        dh = self.tbl_drivers.horizontalHeader()
        dh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        dh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        dh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        dh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        dh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tbl_drivers.setColumnWidth(1, 102)
        self.tbl_drivers.setColumnWidth(2, 92)
        self.tbl_drivers.setColumnWidth(3, 120)
        self.tbl_drivers.setColumnWidth(4, 128)
        self.tbl_drivers.itemSelectionChanged.connect(self._on_driver_selection_changed)
        self.tbl_drivers.cellDoubleClicked.connect(self._on_driver_cell_double_clicked)
        d_lay.addWidget(self.tbl_drivers, 1)

        # 所选设备可展开/完整详情舱（完整状态、硬件ID、目标链接类型与下一步，绝不截断）
        self._drv_detail_box = QFrame()
        self._drv_detail_box.setStyleSheet(
            "QFrame { background: rgba(11, 19, 34, 0.78); border: 1px solid #1E293B; border-radius: 9px; }"
        )
        dd_lay = QVBoxLayout(self._drv_detail_box)
        dd_lay.setContentsMargins(12, 10, 12, 10)
        dd_lay.setSpacing(6)

        self.lbl_drv_detail_title = QLabel("未选中设备 · 请在上方列表中点击任意设备查看完整硬件 ID、链接类型与下一步操作")
        self.lbl_drv_detail_title.setWordWrap(True)
        self.lbl_drv_detail_title.setStyleSheet("color: #E2E8F0; font-size: 12.5px; font-weight: 600; border: none; background: transparent;")
        dd_lay.addWidget(self.lbl_drv_detail_title)

        self.lbl_drv_detail_body = QLabel("")
        self.lbl_drv_detail_body.setWordWrap(True)
        self.lbl_drv_detail_body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_drv_detail_body.setStyleSheet("color: #94A3B8; font-size: 11.5px; border: none; background: transparent;")
        self.lbl_drv_detail_body.setVisible(False)
        dd_lay.addWidget(self.lbl_drv_detail_body)

        dd_btns = QHBoxLayout()
        dd_btns.setSpacing(8)
        self.btn_open_selected_support = QPushButton("打开所选设备支持页")
        self.btn_open_selected_support.setObjectName("PrimaryBtn")
        self.btn_open_selected_support.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_selected_support.setEnabled(False)
        self.btn_open_selected_support.setToolTip("请先在上方列表中选中设备")
        self.btn_open_selected_support.clicked.connect(self._open_selected_driver_download)

        self.btn_copy_drv_url = QPushButton("复制链接")
        self.btn_copy_drv_url.setObjectName("SecondaryBtn")
        self.btn_copy_drv_url.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_drv_url.setEnabled(False)
        self.btn_copy_drv_url.clicked.connect(self._copy_selected_driver_url)

        self.btn_copy_drv_hwid = QPushButton("复制完整硬件 ID")
        self.btn_copy_drv_hwid.setObjectName("SecondaryBtn")
        self.btn_copy_drv_hwid.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_drv_hwid.setEnabled(False)
        self.btn_copy_drv_hwid.clicked.connect(self._copy_selected_driver_hwid)

        self.btn_open_drv_ref = QPushButton("官方参考说明")
        self.btn_open_drv_ref.setObjectName("SecondaryBtn")
        self.btn_open_drv_ref.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_drv_ref.setEnabled(False)
        self.btn_open_drv_ref.clicked.connect(self._open_selected_driver_secondary_ref)

        dd_btns.addWidget(self.btn_open_selected_support)
        dd_btns.addWidget(self.btn_copy_drv_url)
        dd_btns.addWidget(self.btn_copy_drv_hwid)
        dd_btns.addWidget(self.btn_open_drv_ref)
        dd_btns.addStretch()
        dd_lay.addLayout(dd_btns)
        d_lay.addWidget(self._drv_detail_box)

        # 独立的操作/工具反馈条（与驱动扫描摘要彻底分离，不覆盖上方缺失统计）
        fb_row = QHBoxLayout()
        fb_row.setSpacing(8)
        self.lbl_driver_action_feedback = QLabel("工具与操作反馈：就绪（正在后台探测本机已安装的官方驱动助手）")
        self.lbl_driver_action_feedback.setWordWrap(True)
        self.lbl_driver_action_feedback.setMinimumWidth(0)
        self.lbl_driver_action_feedback.setStyleSheet("color: #94A3B8; font-size: 11.5px; background: transparent;")
        self.btn_copy_last_url = QPushButton("复制最近链接")
        self.btn_copy_last_url.setObjectName("SecondaryBtn")
        self.btn_copy_last_url.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_last_url.setVisible(False)
        self.btn_copy_last_url.clicked.connect(self._copy_last_feedback_url)
        fb_row.addWidget(self.lbl_driver_action_feedback, 1)
        fb_row.addWidget(self.btn_copy_last_url)
        d_lay.addLayout(fb_row)

        drv_act = QHBoxLayout()
        drv_act.setSpacing(8)

        self.btn_winget_intel = QPushButton("检测 Intel 助手...")
        self.btn_winget_intel.setObjectName("SecondaryBtn")
        self.btn_winget_intel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_winget_intel.setToolTip("Intel 驱动与支持助手（注意：DSA 不提供主板芯片组 INF 驱动）")
        self.btn_winget_intel.clicked.connect(lambda: self._handle_vendor_tool_button("intel_dsa"))

        self.btn_winget_nv = QPushButton("检测 NVIDIA App...")
        self.btn_winget_nv.setObjectName("HoloBtn")
        self.btn_winget_nv.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_winget_nv.setToolTip("打开已安装的 NVIDIA App 或在未安装时从官方来源获取")
        self.btn_winget_nv.clicked.connect(lambda: self._handle_vendor_tool_button("nvidia_app"))

        self.btn_inst_drv = QPushButton("安装本地驱动 (.exe/.inf)")
        self.btn_inst_drv.setObjectName("SecondaryBtn")
        self.btn_inst_drv.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_inst_drv.clicked.connect(self._install_local_driver_pkg)

        drv_act.addWidget(self.btn_winget_intel)
        drv_act.addWidget(self.btn_winget_nv)
        drv_act.addStretch()
        drv_act.addWidget(self.btn_inst_drv)
        d_lay.addLayout(drv_act)

        lay.addWidget(drv_card, 1)
        return page

    # ================= 系统托盘与悬浮球 ================= #

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self._app_icon, self)
        self.tray.setToolTip(f"{APP_NAME} v{APP_VERSION}")

        menu = QMenu()
        act_show = QAction("打开星舰舰桥主界面", self)
        act_show.triggered.connect(self._restore_from_tray)
        act_quick_clean = QAction("一键清理（内存 + 安全缓存）", self)
        act_quick_clean.triggered.connect(self._open_quick_clean_from_tray)
        act_boost = QAction("整理闲置内存", self)
        act_boost.triggered.connect(self._do_quick_memory_trim)
        act_ai = QAction("AI 智能体检", self)
        act_ai.triggered.connect(self._open_ai_checkup_from_tray)
        self.act_tray_game = QAction("开启游戏曲速模式", self)
        self.act_tray_game.triggered.connect(self._toggle_game_mode)
        self.act_tray_wall = QAction("启动星舰动态锁屏", self)
        self.act_tray_wall.triggered.connect(self._toggle_wallpaper)
        act_ball = QAction("🎯 显示/隐藏悬浮曲速球", self)
        act_ball.triggered.connect(lambda: self.chk_ball.setChecked(not self.chk_ball.isChecked()))
        act_quit = QAction("退出轻盾管家", self)
        act_quit.triggered.connect(self._quit_app)

        menu.addAction(act_show)
        menu.addAction(act_quick_clean)
        menu.addAction(act_boost)
        menu.addAction(act_ai)
        menu.addAction(self.act_tray_game)
        menu.addAction(self.act_tray_wall)
        menu.addAction(act_ball)
        menu.addSeparator()
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _setup_floating_ball(self) -> None:
        self.ball = FloatingSpeedBall()
        self.ball.boost_requested.connect(self._do_quick_memory_trim)
        self.ball.quick_clean_requested.connect(self._open_quick_clean_from_tray)
        self.ball.ai_checkup_requested.connect(self._open_ai_checkup_from_tray)
        self.ball.open_main_requested.connect(self._restore_from_tray)
        self.ball.toggle_game_requested.connect(self._toggle_game_mode)
        self.ball.toggle_wallpaper_requested.connect(self._toggle_wallpaper)
        self.ball.hide_requested.connect(lambda: self.chk_ball.setChecked(False))
        self.ball.position_changed.connect(self._save_ball_position)

        saved_pos = self.cfg.get("ball_pos")
        if isinstance(saved_pos, list) and len(saved_pos) == 2:
            self.ball.move(int(saved_pos[0]), int(saved_pos[1]))
        else:
            screen = QApplication.primaryScreen()
            if screen:
                geo = screen.availableGeometry()
                self.ball.move(geo.right() - 120, geo.top() + 140)

        if self.cfg.get("show_floating_ball", True):
            self.ball.show()

    def _open_quick_clean_from_tray(self) -> None:
        self._restore_from_tray()
        self._switch_page(0)
        self._open_quick_clean_dialog()

    def _open_ai_checkup_from_tray(self) -> None:
        self._restore_from_tray()
        self._switch_page(9)
        self.ai_copilot_page.run_quick_prompt(
            "请快速体检我的电脑当前状态，一句话给结论，列出最需要关注的 1~2 个问题和建议。"
        )

    def _save_ball_position(self, x: int, y: int) -> None:
        self.cfg["ball_pos"] = [x, y]
        save_config(self.cfg)

    def _on_toggle_ball(self, checked: bool) -> None:
        self.cfg["show_floating_ball"] = checked
        save_config(self.cfg)
        if checked:
            self.ball.show()
        else:
            self.ball.hide()

    def _on_toggle_tray_close(self, checked: bool) -> None:
        self.cfg["minimize_to_tray"] = checked
        save_config(self.cfg)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.DoubleClick, QSystemTrayIcon.ActivationReason.Trigger):
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self._record_user_activity()
        self.showNormal()
        self.activateWindow()
        self.raise_()
        self._sync_sampling_interval()
        if hasattr(self, "planet_widget"):
            self.planet_widget.set_active_rendering(self.stack.currentIndex() == 0)
        self._schedule_sample(force_processes=True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._apply_responsive_layout(force=True)
        self._sync_sampling_interval()
        if hasattr(self, "planet_widget"):
            self.planet_widget.set_active_rendering(self.stack.currentIndex() == 0 and not self.isMinimized())

    def eventFilter(self, obj, event) -> bool:
        if obj is self and event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress):
            self._record_user_activity()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_responsive_layout()

    def _apply_responsive_layout(self, force: bool = False) -> None:
        compact = self.width() < 1160
        if not force and compact == self._compact_mode:
            return
        self._compact_mode = compact
        if hasattr(self, "_sidebar"):
            self._sidebar.setFixedWidth(188 if compact else 224)
        if hasattr(self, "lbl_top_sub"):
            self.lbl_top_sub.setVisible(not compact)
        if hasattr(self, "_top_bar_layout"):
            self._top_bar_layout.setContentsMargins(12 if compact else 20, 0, 8 if compact else 12, 0)
            self._top_bar_layout.setSpacing(6 if compact else 10)
        if hasattr(self, "_home_bottom_grid") and hasattr(self, "_home_top_card") and hasattr(self, "_home_disk_card"):
            self._home_bottom_grid.removeWidget(self._home_top_card)
            self._home_bottom_grid.removeWidget(self._home_disk_card)
            if compact:
                self._home_bottom_grid.addWidget(self._home_top_card, 0, 0)
                self._home_bottom_grid.addWidget(self._home_disk_card, 1, 0)
                self._home_bottom_grid.setColumnStretch(0, 1)
                self._home_bottom_grid.setColumnStretch(1, 0)
            else:
                self._home_bottom_grid.addWidget(self._home_top_card, 0, 0)
                self._home_bottom_grid.addWidget(self._home_disk_card, 0, 1)
                self._home_bottom_grid.setColumnStretch(0, 8)
                self._home_bottom_grid.setColumnStretch(1, 4)
        if hasattr(self, "ai_copilot_page"):
            self.ai_copilot_page.apply_compact_mode(compact)
        if self._latest_snapshot is not None:
            self._update_top_telemetry_text(self._latest_snapshot)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_sampling_interval()
        if hasattr(self, "planet_widget"):
            self.planet_widget.set_active_rendering(False)
        if not self._is_wallpaper_attached():
            self._release_wallpaper_preview()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.WindowStateChange, QEvent.Type.ActivationChange):
            self._sync_sampling_interval()
            if hasattr(self, "planet_widget"):
                # 窗口最小化或切到后台被遮挡时自动停止星球重绘，避免抢占前台项目资源
                active_render = (
                    self.stack.currentIndex() == 0
                    and self.isVisible()
                    and not self.isMinimized()
                    and (self.isActiveWindow() or self._perf_mode == "visual")
                )
                self.planet_widget.set_active_rendering(active_render)

    def closeEvent(self, event) -> None:
        if not self._is_quitting and self.cfg.get("minimize_to_tray", True):
            event.ignore()
            self.hide()
            self.tray.showMessage(
                APP_NAME,
                "星舰舰桥已转入后台托盘守护，双击桌面悬浮曲速球或托盘图标随时唤出。",
                QSystemTrayIcon.MessageIcon.Information,
                2200,
            )
        else:
            running_long = self._get_running_long_tasks()
            if running_long:
                task_names = "、".join(running_long)
                ans = QMessageBox.question(
                    self,
                    "仍有后台任务正在运行",
                    f"以下任务尚未完成：{task_names}。\n\n"
                    "选择「否」可留在界面继续等待完成；\n"
                    "选择「是」将尝试停止可取消的任务并退出（外部官方安装器可能仍在后台继续）。",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    self._is_quitting = False
                    event.ignore()
                    return
            self._is_quitting = True
            self._cleanup_before_exit()
            event.accept()
            QApplication.quit()

    def _get_running_long_tasks(self) -> List[str]:
        names: List[str] = []
        mapping = (
            ("_winget_worker", "官方驱动下载安装"),
            ("_junk_clean_worker", "C 盘清理"),
            ("_deep_kill_worker", "进程结束操作"),
            ("_service_action_worker", "Windows 服务操作"),
            ("_game_worker", "游戏模式切换"),
        )
        for attr, label in mapping:
            w = getattr(self, attr, None)
            if isinstance(w, QThread) and w.isRunning():
                names.append(label)
        if self._quick_clean_dialog is not None and self._quick_clean_dialog.is_cleaning_running():
            names.append("首页一键清理")
        return names

    def _cleanup_before_exit(self) -> None:
        self._timer.stop()
        self._game_auto_restore_timer.stop()
        if self._junk_scan_worker:
            self._junk_scan_worker.cancel()

        # 先关闭已打开的附属分析窗口（其内部线程会在 closeEvent 中停止）
        if self._quick_clean_dialog is not None:
            try:
                self._quick_clean_dialog.close()
            except Exception:
                pass
        if self._stutter_dialog is not None:
            try:
                self._stutter_dialog.close()
            except Exception:
                pass
        for dlg in list(self._disk_space_dialogs):
            try:
                dlg.close()
            except Exception:
                pass
        self._disk_space_dialogs.clear()

        # 关键保护：如果游戏模式切换（电源计划变更）正在运行，必须等待其完成再退出，
        # 防止 4 秒强退导致错过后续的原电源计划恢复。
        if self._game_worker and self._game_worker.isRunning():
            wait_msg = "正在等待电源计划切换任务完成，随后恢复原电源计划再退出..."
            if hasattr(self, "lbl_guard_status"):
                self.lbl_guard_status.setText(wait_msg)
            if hasattr(self, "lbl_game_report"):
                self.lbl_game_report.setText(wait_msg)
            while self._game_worker.isRunning():
                self._game_worker.wait(40)
                QApplication.processEvents()

        if hasattr(self, "lbl_guard_status"):
            self.lbl_guard_status.setText("正在安全结束后台任务...")
        workers = [
            w for w in vars(self).values()
            if isinstance(w, QThread) and w.isRunning() and w is not self._game_worker
        ]
        for worker in workers:
            worker.requestInterruption()
        # 普通后台任务分片非阻塞等待（最多 4 秒），避免驱动安装长任务卡死界面
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            still = [w for w in workers if w.isRunning()]
            if not still:
                break
            still[0].wait(40)
            QApplication.processEvents()
        if self._fullscreen_preview is not None:
            try:
                self._fullscreen_preview.close()
            except Exception:
                pass
        if self._is_wallpaper_attached() and self.wallpaper_host is not None:
            self.wallpaper_host.stop()
        self._release_wallpaper_preview()
        try:
            self._anomaly_toast.close()
        except Exception:
            pass
        if self.game_mgr.active:
            if hasattr(self, "lbl_guard_status"):
                self.lbl_guard_status.setText("正在恢复原 Windows 电源计划...")
            QApplication.processEvents()
            result = self.game_mgr.disable()
            if not result["restored_power"]:
                QMessageBox.warning(self, "电源恢复失败", result["restore_error"] + "\n原计划为 " + self.game_mgr.prev_power_name)
        self.ball.close()
        self.tray.hide()

    def _quit_app(self) -> None:
        self._is_quitting = True
        self.close()

    # ================= 一键管理员提权重启 ================= #

    def _request_admin_elevation(self) -> None:
        if self._is_admin:
            QMessageBox.information(self, APP_NAME, "当前已拥有管理员权限，可直接停止第三方服务与强制清理高权限进程。")
            return
        ans = QMessageBox.question(
            self,
            "请求管理员（舰长）权限",
            "部分顽固软件（如向日葵、RustDesk、NVIDIA 容器、后台守护服务）以 SYSTEM/管理员权限运行，\n"
            "普通权限下 Windows 会拒绝停止它们。\n\n"
            "点击「是」将弹出 Windows UAC 授权框，以管理员身份平滑重启轻盾管家。是否继续？",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        ok, msg = relaunch_as_admin()
        if ok:
            self._quit_app()
        else:
            QMessageBox.warning(self, "提权未完成", msg)

    # ================= 后台异步监控调度 ================= #

    def _schedule_sample(self, force_processes: bool = False) -> None:
        if self._is_quitting:
            return
        if self._sample_worker and self._sample_worker.isRunning():
            self._pending_refresh |= force_processes
            return

        self._pending_refresh = False
        self._tick_counter += 1
        self._check_auto_eco_idle()
        main_visible = self.isVisible() and not self.isMinimized()
        wall_active = self._is_wallpaper_attached() or (
            self._fullscreen_preview is not None and self._fullscreen_preview.isVisible()
        )
        cur_idx = self.stack.currentIndex()
        is_eco = (self._perf_mode == "eco") or self._auto_eco_active

        need_processes = force_processes
        if not need_processes and main_visible:
            if cur_idx in (0, 1, 3, 6):
                proc_stride = 4 if is_eco else 3
                need_processes = (self._tick_counter % proc_stride == 0) or (not self._latest_groups)
        elif not need_processes and wall_active:
            need_processes = (self._tick_counter % 3 == 0) or (not self._latest_groups)

        # 原生 NVML 显卡遥测耗时 < 1ms：前台/壁纸在线每 2 轮刷新；后台开启高负载提醒时每 3 轮极轻量巡检一次 GPU
        gpu_alert_watch = bool(self.cfg.get("anomaly_alert_enabled", True))
        if (self._tick_counter % 2 == 0) and (main_visible or wall_active):
            self._start_gpu_query(include_adapters=False)
        elif gpu_alert_watch and (self._tick_counter % 3 == 0):
            self._start_gpu_query(include_adapters=False)

        need_game_watch = bool(self.cfg.get("auto_game_detect", True)) or (
            self.game_mgr.active and bool(self.cfg.get("game_auto_restore_after_exit", True))
        )
        watched = self.cfg.get("watched_games", []) if need_game_watch else []
        sup_enabled = bool(self.cfg.get("suppression_enabled", True))
        sup_apps = list(self.cfg.get("suppressed_apps", []))

        need_processes |= bool(sup_enabled and sup_apps and self._tick_counter % 3 == 0)
        self._sample_worker = MonitorSampleWorker(
            monitor=self.monitor,
            whitelist=self.cfg.get("whitelist", []),
            need_processes=need_processes,
            last_groups=self._latest_groups,
            watched_games=watched,
            suppressed_apps=sup_apps if sup_enabled else [],
            suppression_guard=self.suppression_guard,
            run_suppress=(sup_enabled and bool(sup_apps)),
            locked_apps=self.cfg.get("locked_apps", {}),
            failed_lock_pids=self._failed_lock_pids,
            gpu_snap=self._latest_gpu,
        )
        self._sample_worker.finished.connect(self._resume_refresh)
        self._sample_worker.fast_snapshot.connect(self._on_fast_snapshot)
        self._sample_worker.sampled.connect(self._on_sample_ready)
        self._sample_worker.start()

    def _on_fast_snapshot(self, snap: SystemSnapshot) -> None:
        """在完整进程扫描完成前，独立先行刷新系统 CPU/内存/磁盘指标"""
        if self._is_quitting:
            return
        self._latest_snapshot = snap
        self._update_top_telemetry_text(snap)
        if self.isVisible() and not self.isMinimized():
            self._update_dashboard(snap, self._latest_groups)

    def _update_top_telemetry_text(self, snap: SystemSnapshot) -> None:
        gpu_tag = ""
        if self._latest_gpu and self._latest_gpu.available:
            gpu_tag = f" · GPU {self._latest_gpu.gpu_util:.0f}%" if self._compact_mode else f" · GPU {self._latest_gpu.gpu_util:.0f}% {self._latest_gpu.temp_c:.0f}°C"
        if self._compact_mode:
            self.lbl_top_telemetry.setText(f"CPU {snap.cpu_pct:.0f}% · RAM {snap.mem_pct:.0f}%{gpu_tag}")
        else:
            self.lbl_top_telemetry.setText(
                f"CPU {snap.cpu_pct:.0f}% · RAM {snap.mem_pct:.0f}% ({snap.mem_used_gb:.1f}/{snap.mem_total_gb:.0f}G){gpu_tag}"
            )

    def _resume_refresh(self):
        if self._pending_refresh:
            self._schedule_sample(True)

    def _on_sample_ready(
        self,
        snap: SystemSnapshot,
        entries: Optional[List[ProcessEntry]],
        groups: Optional[List[AppGroup]],
        detected_game: Optional[str],
        suppress_logs: List[str],
    ) -> None:
        if self._is_quitting:
            return
        self._latest_snapshot = snap
        if entries is not None and groups is not None:
            self._latest_entries = entries
            self._latest_groups = groups
            self.ai_engine.update_process_snapshot(entries, groups)
            # 首次进程采样仅用于建立 CPU 差值基线，1.1 秒后自动触发第二次采样取得准确 CPU 排行
            if not self.monitor.cpu_baseline_ready and not self._baseline_followup_scheduled:
                self._baseline_followup_scheduled = True
                QTimer.singleShot(1100, self._trigger_baseline_followup)

        # 处理新实例战报
        if suppress_logs:
            self.lbl_intercept_stat.setText(
                f"📜 重启观察记录（累计记录：{self.suppression_guard.total_intercepted} 次）"
            )
            self.list_intercept_logs.clear()
            for line in self.suppression_guard.recent_events[:25]:
                self.list_intercept_logs.addItem(line)

        # 1) 更新顶部指挥条 & 悬浮球 & 托盘提示 & 自身占用显示
        self._update_top_telemetry_text(snap)
        if self._tick_counter % 2 == 0:
            self._update_self_usage_label()
        self.ball.update_metrics(
            snap.mem_pct,
            snap.cpu_pct,
            self.game_mgr.active,
            self._is_wallpaper_attached(),
        )
        self.tray.setToolTip(
            f"{APP_NAME} v{APP_VERSION} | 内存 {snap.mem_pct:.0f}% ({snap.mem_used_gb}/{snap.mem_total_gb}GB) | CPU {snap.cpu_pct:.0f}%"
        )

        # 2) 按需推送遥测数据到已激活的星舰动态锁屏、全屏锁屏窗或已加载的小预览窗（未开启时零开销）
        if self._is_wallpaper_attached() and self.wallpaper_host is not None:
            self.wallpaper_host.update_telemetry(
                snap, self._latest_groups, self.suppression_guard.total_intercepted, self.game_mgr.active, suppress_logs
            )
        if self._fullscreen_preview is not None and self._fullscreen_preview.isVisible():
            self._fullscreen_preview.canvas.update_telemetry(
                snap, self._latest_groups, self.suppression_guard.total_intercepted, self.game_mgr.active, suppress_logs
            )
        if self.wallpaper_preview is not None and self.isVisible() and self.stack.currentIndex() == 6:
            self.wallpaper_preview.update_telemetry(
                snap, self._latest_groups, self.suppression_guard.total_intercepted, self.game_mgr.active, suppress_logs
            )

        # 2.5) 后台持续高负载检测 + 自动记录问题日志 + 右下角侧边提醒
        self._evaluate_anomalies(snap, self._latest_groups, self._latest_gpu)

        # 3) 仅主窗可见时更新对应页面表格
        if self.isVisible() and not self.isMinimized():
            self._update_dashboard(snap, self._latest_groups)
            cur = self.stack.currentIndex()
            if cur == 1 and entries is not None:
                self._render_taskmgr_table()
            elif cur == 2 and suppress_logs:
                self._refresh_locked_apps_table()
            elif cur == 3 and groups is not None:
                self._refresh_daily_clean_table()

        # 4) 自动游戏侦测提醒（退出后再次启动可重新提醒）+ 退出后 30 秒自动恢复原电源计划
        running_games: List[str] = []
        if isinstance(detected_game, list):
            running_games = [str(g) for g in detected_game if g]
        elif isinstance(detected_game, str) and detected_game:
            running_games = [detected_game]

        cur_game_map = {g.lower(): g for g in running_games}
        cur_game_keys = set(cur_game_map.keys())
        newly_started = cur_game_keys - self._active_watched_games
        self._active_watched_games = cur_game_keys

        if newly_started and bool(self.cfg.get("auto_game_detect", True)) and not self.game_mgr.active:
            first_name = cur_game_map[sorted(newly_started)[0]]
            self.tray.showMessage(
                "检测到游戏启动",
                f"侦测到 {first_name} 正在运行，可在轻盾管家一键开启「游戏曲速模式」释放后台内存！",
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )

        if self.game_mgr.active and bool(self.cfg.get("game_auto_restore_after_exit", True)):
            if cur_game_keys:
                self._had_game_during_mode = True
                if self._game_auto_restore_timer.isActive():
                    self._game_auto_restore_timer.stop()
                    self.lbl_guard_status.setText("游戏模式运行中")
            elif self._had_game_during_mode and not self._game_auto_restore_timer.isActive():
                delay_sec = max(5, int(self.cfg.get("game_auto_restore_delay_sec", 30)))
                self._game_auto_restore_timer.start(delay_sec * 1000)
                self.lbl_guard_status.setText(f"受监控游戏已退出，{delay_sec} 秒后自动恢复原电源计划")
                self.lbl_game_report.setText(f"检测到最后一个受监控的游戏已退出，将在 {delay_sec} 秒后自动恢复原电源计划…")

    def _on_toggle_anim_pause(self, checked: bool) -> None:
        self._animation_paused = bool(checked)
        self.cfg["animation_paused"] = self._animation_paused
        save_config(self.cfg)
        self.btn_anim_pause.setIcon(
            make_vector_icon("play" if self._animation_paused else "pause", "#FBBF24" if self._animation_paused else "#94A3B8", 14)
        )
        if hasattr(self, "planet_widget"):
            self.planet_widget.set_paused(self._animation_paused)

    def _on_toggle_low_power(self, checked: bool) -> None:
        self._record_user_activity()
        target = "eco" if checked else "balanced"
        self._apply_performance_mode(target, save=True, auto_triggered=False)

    def _on_toggle_auto_eco(self, checked: bool) -> None:
        self._record_user_activity()
        self.cfg["auto_eco_enabled"] = bool(checked)
        save_config(self.cfg)
        if not checked and self._auto_eco_active:
            self._apply_performance_mode(self._perf_mode, save=False, auto_triggered=False)

    def _on_toggle_anomaly_alert(self, checked: bool) -> None:
        self._record_user_activity()
        self.cfg["anomaly_alert_enabled"] = bool(checked)
        save_config(self.cfg)
        if not checked:
            self._anomaly_toast.hide()

    def _record_user_activity(self) -> None:
        self._last_user_activity_ts = time.monotonic()
        if self._auto_eco_active and self._perf_mode != "eco":
            self._apply_performance_mode(self._perf_mode, save=False, auto_triggered=False)

    def _check_auto_eco_idle(self) -> None:
        if not bool(self.cfg.get("auto_eco_enabled", True)):
            return
        if self._auto_eco_active or self._perf_mode == "eco":
            return
        idle_min = max(1, int(self.cfg.get("auto_eco_idle_minutes", 30)))
        if (time.monotonic() - self._last_user_activity_ts) >= idle_min * 60.0:
            self._apply_performance_mode("eco", save=False, auto_triggered=True)

    def _sync_sampling_interval(self) -> None:
        if not hasattr(self, "_timer"):
            return
        main_visible = self.isVisible() and not self.isMinimized()
        effective_eco = (self._perf_mode == "eco") or self._auto_eco_active
        if effective_eco or not main_visible:
            interval = 5000
        elif self._perf_mode == "balanced":
            interval = 2500
        else:
            interval = int(self.cfg.get("refresh_interval_ms", 2000))
        if self._timer.interval() != interval or not self._timer.isActive():
            self._timer.start(interval)

    def _apply_performance_mode(self, mode: str, save: bool = True, auto_triggered: bool = False) -> None:
        if auto_triggered:
            self._auto_eco_active = True
        else:
            self._auto_eco_active = False
            self._perf_mode = mode if mode in ("eco", "balanced", "visual") else "balanced"
            self._low_power_mode = self._perf_mode in ("eco", "balanced")
            if save:
                self.cfg["performance_mode"] = self._perf_mode
                self.cfg["low_power_mode"] = (self._perf_mode == "eco")
                save_config(self.cfg)

        effective_eco = (self._perf_mode == "eco") or self._auto_eco_active
        if hasattr(self, "btn_low_power"):
            self.btn_low_power.blockSignals(True)
            self.btn_low_power.setChecked(effective_eco)
            self.btn_low_power.setIcon(
                make_vector_icon("leaf", "#2DD4BF" if effective_eco else "#94A3B8", 14)
            )
            self.btn_low_power.blockSignals(False)

        if hasattr(self, "planet_widget"):
            if effective_eco:
                self.planet_widget.set_low_power(True)
                self.planet_widget.set_paused(True)
            else:
                self.planet_widget.set_low_power(self._perf_mode == "balanced")
                self.planet_widget.set_paused(self._animation_paused)

        if hasattr(self, "ball"):
            self.ball.set_low_power(effective_eco)

        if hasattr(self, "lbl_guard_status") and not self.game_mgr.active:
            if self._auto_eco_active:
                self.lbl_guard_status.setText("已自动省电守护")
            elif effective_eco:
                self.lbl_guard_status.setText("极致省电守护中")
            else:
                self.lbl_guard_status.setText("实时传感在线")

        self._sync_sampling_interval()

    def _update_self_usage_label(self) -> None:
        if not hasattr(self, "lbl_self_usage") or not (self.isVisible() and not self.isMinimized()):
            return
        try:
            now_ts = time.monotonic()
            now_cpu = self._self_proc.cpu_times()
            dt = max(0.2, now_ts - self._self_last_ts)
            cpu_delta = (now_cpu.user - self._self_last_cpu.user) + (now_cpu.system - self._self_last_cpu.system)
            cores = psutil.cpu_count(logical=True) or 1
            cpu_pct = min(100.0, max(0.0, (cpu_delta / dt) * 100.0 / cores))
            mem_mb = self._self_proc.memory_info().rss / (1024 ** 2)
            self._self_last_cpu = now_cpu
            self._self_last_ts = now_ts
            mode_tag = "省电" if (self._perf_mode == "eco" or self._auto_eco_active) else "流畅"
            self.lbl_self_usage.setText(f"轻盾自身：CPU {cpu_pct:.1f}% · {mem_mb:.0f} MB ({mode_tag})")
        except Exception:
            pass

    # ================= 后台高负载持续异常检测 + 侧边提醒 + 记忆闭环 ================= #

    def _evaluate_anomalies(
        self,
        snap: SystemSnapshot,
        groups: List[AppGroup],
        gpu: Optional[GpuSnapshot],
    ) -> None:
        if self._is_quitting or not bool(self.cfg.get("anomaly_alert_enabled", True)):
            return

        now = time.monotonic()
        non_prot = [g for g in (groups or []) if not g.protected and not g.whitelisted]
        top_mem_app = max(non_prot, key=lambda g: g.total_mem_mb, default=None)
        top_cpu_app = max(non_prot, key=lambda g: g.total_cpu_pct, default=None)
        c_disk = next((d for d in snap.disks if d.device.upper().startswith("C:")), None)

        candidates: List[Dict[str, Any]] = []
        # 1) 内存持续飙高
        mem_high = (snap.mem_pct >= 85.0) or (snap.mem_free_gb <= 3.0)
        self._anomaly_streaks["high_mem"] = (self._anomaly_streaks.get("high_mem", 0) + 1) if mem_high else 0
        if self._anomaly_streaks["high_mem"] >= 2:
            culprit = f"当前内存大户：{top_mem_app.label}（{format_mem_mb(top_mem_app.total_mem_mb)}）。" if top_mem_app else ""
            tapp = top_mem_app.key if top_mem_app else ""
            candidates.append(
                {
                    "category": "high_mem",
                    "issue_key": f"high_mem:{tapp or 'general'}",
                    "level": "danger" if snap.mem_pct >= 91.0 else "warn",
                    "badge": "内存飙高",
                    "title": f"内存占用已达 {snap.mem_pct:.0f}%（仅余 {snap.mem_free_gb:.1f} GB）",
                    "detail": f"{culprit}建议一键释放闲置内存或清理闲置后台，防止切窗/办公卡顿。",
                    "metric_value": snap.mem_pct,
                    "target_app": tapp,
                    "action_label": "一键整理与清理",
                }
            )

        # 2) CPU 持续飙高
        cpu_high = snap.cpu_pct >= 85.0
        self._anomaly_streaks["high_cpu"] = (self._anomaly_streaks.get("high_cpu", 0) + 1) if cpu_high else 0
        if self._anomaly_streaks["high_cpu"] >= 2:
            culprit = f"主要占用：{top_cpu_app.label}（CPU {top_cpu_app.total_cpu_pct:.0f}%）。" if top_cpu_app else ""
            tapp = top_cpu_app.key if top_cpu_app else ""
            candidates.append(
                {
                    "category": "high_cpu",
                    "issue_key": f"high_cpu:{tapp or 'general'}",
                    "level": "danger" if snap.cpu_pct >= 93.0 else "warn",
                    "badge": "CPU 过载",
                    "title": f"CPU 持续满载 {snap.cpu_pct:.0f}%",
                    "detail": f"{culprit}可能正在引起机器卡顿，可让 AI 诊断或查看高占用进程。",
                    "metric_value": snap.cpu_pct,
                    "target_app": tapp,
                    "action_label": "查看高占进程",
                }
            )

        # 3) 独立显卡持续满载或高温
        gpu_high = bool(gpu and gpu.available and (gpu.gpu_util >= 90.0 or gpu.temp_c >= 85.0))
        self._anomaly_streaks["high_gpu"] = (self._anomaly_streaks.get("high_gpu", 0) + 1) if gpu_high else 0
        if self._anomaly_streaks["high_gpu"] >= 2 and gpu is not None:
            top_g = gpu.processes[0].name if gpu.processes else ""
            culprit = f"活跃显存程序：{top_g}。" if top_g else ""
            candidates.append(
                {
                    "category": "high_gpu",
                    "issue_key": f"high_gpu:{normalize_proc_key(top_g) or 'general'}",
                    "level": "danger" if gpu.temp_c >= 88.0 else "warn",
                    "badge": "独显高负载",
                    "title": f"独显负载 {gpu.gpu_util:.0f}% · 温度 {gpu.temp_c:.0f}°C",
                    "detail": f"{culprit}如当前未玩游戏或渲染，建议检查是否有后台程序偷吃显卡。",
                    "metric_value": max(gpu.gpu_util, gpu.temp_c),
                    "target_app": normalize_proc_key(top_g),
                    "action_label": "查看显卡进程",
                }
            )

        # 4) C 盘空间告急
        c_low = bool(c_disk and (c_disk.free_gb <= 15.0 or c_disk.percent >= 94.0))
        self._anomaly_streaks["low_cdrive"] = (self._anomaly_streaks.get("low_cdrive", 0) + 1) if c_low else 0
        if self._anomaly_streaks["low_cdrive"] >= 2 and c_disk is not None:
            candidates.append(
                {
                    "category": "low_cdrive",
                    "issue_key": "low_cdrive:junk",
                    "level": "danger" if c_disk.free_gb <= 8.0 else "warn",
                    "badge": "C 盘告急",
                    "title": f"C 盘仅剩 {c_disk.free_gb:.1f} GB（已用 {c_disk.percent:.0f}%）",
                    "detail": "系统盘空间过低会显著拖慢软件响应，建议立即运行安全级缓存一键清理。",
                    "metric_value": c_disk.percent,
                    "target_app": "",
                    "action_label": "打开一键清理",
                }
            )

        for cand in candidates:
            cat = cand["category"]
            # 无论是否弹出提示，先记录到后台问题日志（带 60 秒自动去重聚合）
            self.ai_engine.memory.record_issue(
                issue_key=cand["issue_key"],
                category=cat,
                title=cand["title"],
                detail=cand["detail"],
                metric_value=float(cand.get("metric_value", 0.0)),
                target_app=str(cand.get("target_app", "")),
                source="monitor",
            )
            if cat in self._anomaly_muted_categories:
                continue
            last_ts = self._anomaly_last_toast_ts.get(cat)
            if last_ts is not None and (now - last_ts) < 600.0:  # 同类异常 10 分钟内不重复弹窗打扰
                continue
            # 匹配用户已记住的有效方案
            pb = self.ai_engine.memory.find_playbook(
                issue_key=cand["issue_key"],
                category=cat,
                target_app=str(cand.get("target_app", "")),
            )
            if pb:
                cand["playbook"] = pb
            self._anomaly_last_toast_ts[cat] = now
            self._anomaly_toast.show_alert(cand)
            break

    def _on_anomaly_quick_action(self, payload: Dict[str, Any]) -> None:
        self._restore_from_tray()
        pb = payload.get("playbook")
        if isinstance(pb, dict) and pb.get("tool_name"):
            self._switch_page(9)
            self.ai_copilot_page.open_playbook_confirm(pb)
            return
        cat = str(payload.get("category", ""))
        if cat in ("high_mem", "low_cdrive"):
            self._switch_page(0)
            self._open_quick_clean_dialog()
        elif cat == "high_cpu":
            self._switch_page(1)
        elif cat == "high_gpu":
            self._switch_page(8)
        else:
            self._switch_page(0)

    def _on_anomaly_ask_ai(self, payload: Dict[str, Any]) -> None:
        self._restore_from_tray()
        self._switch_page(9)
        title = str(payload.get("title", "电脑变卡"))
        detail = str(payload.get("detail", ""))
        prompt = f"系统刚刚触发提醒「{title}」（{detail}）。请查一下原因并给我最直接有效的 1 个可执行方案。"
        self.ai_copilot_page.run_quick_prompt(prompt)

    def _on_anomaly_mute_category(self, category: str) -> None:
        if category:
            self._anomaly_muted_categories.add(category)

    def _trigger_baseline_followup(self) -> None:
        self._baseline_followup_scheduled = False
        if not self._is_quitting and not self.monitor.cpu_baseline_ready:
            self._schedule_sample(force_processes=True)

    def _apply_eclipse_theme(self, game_mode: bool, power_plan: str = "", restore_failed: bool = False) -> None:
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_eclipse_stylesheet(game_mode))
        if power_plan:
            self._current_power_plan = power_plan
        self._game_restore_failed = bool(game_mode and restore_failed)
        if hasattr(self, "planet_widget"):
            self.planet_widget.set_game_mode(game_mode)
        if hasattr(self, "metric_panel"):
            self.metric_panel.set_game_mode(
                game_mode,
                self._current_power_plan,
                restore_failed=self._game_restore_failed,
                prev_power_plan=self.game_mgr.prev_power_name or "",
            )
        if hasattr(self, "_nav_buttons"):
            cur = self.stack.currentIndex()
            active_col = "#FF6B35" if game_mode else "#56CCF2"
            for idx, (btn, icon_name) in self._nav_buttons.items():
                btn.setIcon(make_vector_icon(icon_name, active_col if idx == cur else "#7E8B9E", 16))
        if game_mode and not restore_failed:
            self._on_dash_metric_changed("gpu")
        else:
            self._render_dashboard_view()

    def _on_dash_metric_changed(self, metric_key: str) -> None:
        if metric_key not in ("cpu", "mem", "gpu"):
            return
        self._dash_metric = metric_key
        if hasattr(self, "metric_panel"):
            self.metric_panel.set_metric(metric_key)
        if hasattr(self, "planet_widget"):
            self.planet_widget.set_metric(metric_key)
        self._render_dashboard_view()

    def _on_replay_index_changed(self, idx: int) -> None:
        if idx < 0:
            # 返回实时：解除快照冻结与时间戳锚定，立刻拉取最新 90 秒时间线
            self._replay_frozen_points = None
            self._replay_anchor_ts = None
            self._replay_index = -1
            self._replay_points = self.monitor.get_timeline_history(window_sec=90.0)
            self.timeline_bar.sync_points(self._replay_points)
            self._render_dashboard_view()
            return

        if not self._replay_points:
            self._replay_points = self.monitor.get_timeline_history(window_sec=90.0)
        if not self._replay_points:
            self._replay_index = -1
            return

        # 首次进入回放时冻结当前 90 秒时间线快照，防止后台采样滑出窗口导致选中时刻漂移
        if self._replay_frozen_points is None:
            self._replay_frozen_points = list(self._replay_points)
        self._replay_points = self._replay_frozen_points
        clamped = max(0, min(len(self._replay_points) - 1, idx))
        self._replay_index = clamped
        self._replay_anchor_ts = self._replay_points[clamped].timestamp
        self.timeline_bar.sync_points(self._replay_points)
        self._render_dashboard_view()

    def _locate_replay_peak(self) -> None:
        if not self._replay_points:
            return
        best_i = -1
        best_v = -1.0
        for i, pt in enumerate(self._replay_points):
            if self._dash_metric == "cpu":
                v: Optional[float] = pt.cpu_pct
            elif self._dash_metric == "mem":
                v = pt.mem_pct
            else:
                v = pt.gpu_pct if pt.gpu_available else None
            if v is not None and v > best_v:
                best_v = v
                best_i = i
        if best_i >= 0:
            self.timeline_bar.select_index(best_i)

    def _on_planet_app_hovered(self, app_key: str) -> None:
        if not app_key:
            self.tbl_top_mem.clearSelection()
            return
        for row, key in enumerate(self._rank_row_keys):
            if key == app_key:
                self.tbl_top_mem.selectRow(row)
                return

    def _on_rank_row_hovered(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._rank_row_keys):
            self.planet_widget.set_external_hover(self._rank_row_keys[row])
        else:
            self.planet_widget.set_external_hover("")

    def _on_rank_row_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._rank_row_keys):
            key = self._rank_row_keys[row]
            if key:
                self._open_app_detail_by_key(key)

    def _open_app_detail_by_key(self, app_key: str) -> None:
        if not app_key:
            return
        replay_time = ""
        peak_item: Optional[TimelineAppPeak] = None
        if 0 <= self._replay_index < len(self._replay_points):
            pt = self._replay_points[self._replay_index]
            replay_time = pt.time_str
            for lst in (pt.top_cpu, pt.top_mem, pt.top_gpu, pt.top_io):
                for item in lst:
                    if item.key == app_key:
                        peak_item = item
                        break
                if peak_item:
                    break

        grp = next((g for g in self._latest_groups if g.key == app_key), None)
        if peak_item is not None:
            label = peak_item.label
            proc_name = peak_item.name
            count = peak_item.count
            cpu_pct = peak_item.cpu_pct
            mem_mb = peak_item.mem_mb
            io_mbs = peak_item.io_mbs
            gpu_mem_mb = peak_item.gpu_mem_mb
            svcs = peak_item.service_names or (grp.service_names if grp else [])
        elif grp is not None:
            label = grp.label
            proc_name = grp.name
            count = grp.count
            cpu_pct = grp.total_cpu_pct
            mem_mb = grp.total_mem_mb
            io_mbs = grp.io_mbs
            gpu_mem_mb = self._lookup_live_gpu_mem_mb(app_key)
            svcs = list(grp.service_names)
        else:
            return

        history = self.monitor.get_app_history(app_key, window_sec=90.0)
        dlg = AppDetailDialog(
            app_key=app_key,
            label=label,
            proc_name=proc_name,
            count=count,
            cpu_pct=cpu_pct,
            mem_mb=mem_mb,
            io_mbs=io_mbs,
            gpu_mem_mb=gpu_mem_mb,
            service_names=svcs,
            history=history,
            replay_time=replay_time,
            parent=self,
        )
        dlg.locate_in_taskmgr.connect(self._locate_proc_by_key)
        dlg.exec()

    def _lookup_live_gpu_mem_mb(self, app_key: str) -> Optional[float]:
        gpu = self._latest_gpu
        if not gpu or not gpu.available:
            return None
        total = 0.0
        matched = False
        for gp in gpu.processes:
            if normalize_proc_key(gp.name) == app_key:
                matched = True
                if gp.used_mem_mb is not None:
                    total += float(gp.used_mem_mb)
        return round(total, 1) if matched else None

    def _update_dashboard(self, snap: SystemSnapshot, groups: List[AppGroup]) -> None:
        if self._replay_index >= 0 and self._replay_frozen_points:
            # 回放期间保持冻结快照并按时间戳锚定，防止旧点滑出 90 秒窗口后漂移
            self._replay_points = self._replay_frozen_points
            if self._replay_anchor_ts is not None:
                matched_idx = next(
                    (i for i, p in enumerate(self._replay_points) if p.timestamp == self._replay_anchor_ts),
                    self._replay_index,
                )
                self._replay_index = max(0, min(len(self._replay_points) - 1, matched_idx))
        else:
            self._replay_points = self.monitor.get_timeline_history(window_sec=90.0)
            self._replay_index = -1
        self.timeline_bar.sync_points(self._replay_points)

        self.lbl_disk_io.setText(f"磁盘吞吐：读取 {snap.disk_read_mbs:.2f} MB/s · 写入 {snap.disk_write_mbs:.2f} MB/s")
        for d in snap.disks:
            if d.device not in self._disk_widgets:
                w = DiskBarWidget(d.device)
                w.clicked.connect(self._open_disk_space_dialog)
                self._disk_widgets[d.device] = w
                self.disk_container.addWidget(w)
            self._disk_widgets[d.device].update_stat(d.used_gb, d.total_gb, d.free_gb, d.percent)

        self._render_dashboard_view()

    def _render_dashboard_view(self) -> None:
        in_replay = 0 <= self._replay_index < len(self._replay_points)
        pt: Optional[TimelinePoint] = self._replay_points[self._replay_index] if in_replay else None
        snap = self._latest_snapshot
        gpu = self._latest_gpu

        if pt is not None:
            cpu_val: Optional[float] = pt.cpu_pct
            cpu_sub = f"回看时刻 {pt.time_str}"
            mem_val: Optional[float] = pt.mem_pct
            mem_sub = f"余 {pt.mem_free_gb:.1f} GB" if pt.mem_total_gb <= 0 else f"{pt.mem_used_gb:.1f}/{pt.mem_total_gb:.0f}G · 余 {pt.mem_free_gb:.1f}G"
            if pt.gpu_available and pt.gpu_pct is not None:
                gpu_val: Optional[float] = pt.gpu_pct
                vram = f"{pt.gpu_mem_used_mb / 1024:.1f}/{pt.gpu_mem_total_mb / 1024:.0f}G" if (pt.gpu_mem_used_mb is not None and pt.gpu_mem_total_mb) else "显存未知"
                temp = f"{pt.gpu_temp_c:.0f}°C" if pt.gpu_temp_c is not None else "--"
                gpu_sub = f"{temp} · 显存 {vram}"
            else:
                gpu_val = None
                gpu_sub = "暂无显卡数据"
            replay_badge = f"回看 {pt.time_str}"
        elif snap is not None:
            cpu_val = snap.cpu_pct
            cpu_sub = f"{snap.cpu_count} 逻辑核心 · {snap.process_count} 进程"
            mem_val = snap.mem_pct
            mem_sub = f"{snap.mem_used_gb:.1f}/{snap.mem_total_gb:.0f} GB · 余 {snap.mem_free_gb:.1f}G"
            if gpu and gpu.available:
                gpu_val = gpu.gpu_util
                gpu_sub = f"{gpu.temp_c:.0f}°C · 显存 {gpu.mem_used_mb / 1024:.1f}/{gpu.mem_total_mb / 1024:.0f}G"
            else:
                gpu_val = None
                gpu_sub = "暂无独立显卡数据"
            replay_badge = ""
        else:
            cpu_val = mem_val = gpu_val = None
            cpu_sub = mem_sub = gpu_sub = "等待采样..."
            replay_badge = ""

        self.metric_panel.update_readings(cpu_val, cpu_sub, mem_val, mem_sub, gpu_val, gpu_sub)
        self.metric_panel.update_chart(self._dash_metric, self._replay_points, selected_idx=self._replay_index)

        rows_data: List[Tuple[str, str, str, str, str, bool]] = []
        cpu_baseline_pending = False
        reused_sample_note = ""

        if pt is not None:
            if not pt.has_process_detail and pt.process_sample_time_str and pt.process_sample_time_str != pt.time_str:
                reused_sample_note = f"沿用 {pt.process_sample_time_str} 采样"
            snap_status = reused_sample_note or "回看快照"
            if self._dash_metric == "cpu":
                if not pt.cpu_baseline_ready:
                    cpu_baseline_pending = True
                else:
                    for a in pt.top_cpu[:6]:
                        rows_data.append((a.key, a.label, f"{a.cpu_pct:.1f}%", f"{a.count} 进程 · {a.io_mbs:.1f} MB/s", snap_status, True))
            elif self._dash_metric == "mem":
                for a in pt.top_mem[:6]:
                    rows_data.append((a.key, a.label, format_mem_mb(a.mem_mb), f"{a.count} 进程 · CPU {a.cpu_pct:.1f}%", snap_status, True))
            else:
                for a in pt.top_gpu[:6]:
                    vtxt = format_mem_mb(a.gpu_mem_mb) if a.gpu_mem_mb is not None else "暂无数据"
                    rows_data.append((a.key, a.label, vtxt, f"{a.count} 进程 · CPU {a.cpu_pct:.1f}%", reused_sample_note or "GPU 进程", a.gpu_mem_mb is not None))
        else:
            groups = self._latest_groups
            if self._dash_metric == "cpu":
                if not self.monitor.cpu_baseline_ready:
                    cpu_baseline_pending = True
                else:
                    for g in sorted(groups, key=lambda x: x.total_cpu_pct, reverse=True)[:6]:
                        rows_data.append((g.key, g.label, f"{g.total_cpu_pct:.1f}%", f"{g.count} 进程 · {g.io_mbs:.1f} MB/s", g.activity_tag, True))
            elif self._dash_metric == "mem":
                for g in sorted(groups, key=lambda x: x.total_mem_mb, reverse=True)[:6]:
                    rows_data.append((g.key, g.label, format_mem_mb(g.total_mem_mb), f"{g.count} 进程 · CPU {g.total_cpu_pct:.1f}%", g.activity_tag, True))
            else:
                if gpu and gpu.available and gpu.processes:
                    gpu_agg: Dict[str, Tuple[str, float, int]] = {}
                    for gp in gpu.processes:
                        k = normalize_proc_key(gp.name)
                        if not k:
                            continue
                        grp = next((x for x in groups if x.key == k), None)
                        lbl = grp.label if grp else gp.name
                        prev = gpu_agg.get(k, (lbl, 0.0, 0))
                        gpu_agg[k] = (lbl, prev[1] + float(gp.used_mem_mb or 0.0), prev[2] + 1)
                    for k, (lbl, vmb, cnt) in sorted(gpu_agg.items(), key=lambda kv: kv[1][1], reverse=True)[:6]:
                        rows_data.append((k, lbl, format_mem_mb(vmb) if vmb > 0 else "活跃中", f"{cnt} 独显进程", "独显运行中", True))

        sats = [
            SatelliteApp(key=r[0], label=r[1], value_text=r[2], sub_text=r[3], available=r[5])
            for r in rows_data[:4]
        ]
        if self._dash_metric == "cpu":
            center_val, center_sub = cpu_val, cpu_sub
            rank_prefix = "CPU 占用排行"
        elif self._dash_metric == "mem":
            center_val, center_sub = mem_val, mem_sub
            rank_prefix = "内存占用排行"
        else:
            center_val, center_sub = gpu_val, gpu_sub
            rank_prefix = "显卡显存占用排行"

        empty_sat_text = "正在建立基线" if cpu_baseline_pending else "暂无数据"
        self.planet_widget.update_data(
            self._dash_metric,
            center_val,
            center_sub,
            sats,
            replay_badge=replay_badge,
            empty_sat_text=empty_sat_text,
        )
        if replay_badge and reused_sample_note:
            self.lbl_rank_title.setText(f"{rank_prefix} · {replay_badge}（{reused_sample_note}）")
        elif replay_badge:
            self.lbl_rank_title.setText(f"{rank_prefix} · {replay_badge}")
        else:
            self.lbl_rank_title.setText(rank_prefix)

        self._rank_row_keys = []
        if not rows_data:
            self.tbl_top_mem.setRowCount(1)
            if cpu_baseline_pending:
                empty_msg = "正在建立 CPU 采样基线，稍后自动显示准确排行..."
            elif self._dash_metric == "gpu":
                empty_msg = "当前时刻暂无独立显卡应用数据"
            else:
                empty_msg = "暂无数据"
            it = QTableWidgetItem(empty_msg)
            it.setForeground(QColor("#94A3B8" if cpu_baseline_pending else "#64748B"))
            self.tbl_top_mem.setItem(0, 0, it)
            for c in (1, 2, 3):
                self.tbl_top_mem.setItem(0, c, QTableWidgetItem("--"))
            self._rank_row_keys.append("")
            return

        self.tbl_top_mem.setRowCount(len(rows_data))
        val_color = {"cpu": "#56CCF2", "mem": "#A78BFA", "gpu": "#2DD4BF"}.get(self._dash_metric, "#56CCF2")
        if self.game_mgr.active:
            val_color = "#FF6B35"
        for r, (key, label, vtxt, pio, stxt, avail) in enumerate(rows_data):
            self._rank_row_keys.append(key)
            self.tbl_top_mem.setItem(r, 0, QTableWidgetItem(label))
            vi = QTableWidgetItem(vtxt if avail else "暂无数据")
            vi.setForeground(QColor(val_color if avail else "#64748B"))
            self.tbl_top_mem.setItem(r, 1, vi)
            self.tbl_top_mem.setItem(r, 2, QTableWidgetItem(pio))
            si = QTableWidgetItem(stxt)
            si.setForeground(QColor("#94A3B8"))
            self.tbl_top_mem.setItem(r, 3, si)

    # ================= 强制结束 + 优雅退出流程 ================= #

    def _run_deep_kill(
        self,
        pids: List[int],
        service_names: Optional[List[str]] = None,
        set_service_manual: bool = False,
        do_trim: bool = False,
        title: str = "深度查杀战报",
    ) -> None:
        if self._is_quitting:
            return
        if self._deep_kill_worker and self._deep_kill_worker.isRunning():
            QMessageBox.information(self, APP_NAME, "上一项查杀操作正在执行中，请稍候。")
            return
        targets = [e for e in self._latest_entries if e.pid in pids and not e.protected
                   and not e.whitelisted and not e.service_names and e.exe_path and e.create_time]
        if not targets:
            QMessageBox.warning(self, APP_NAME, "没有可结束的目标。请刷新列表并检查保护状态、服务归属和路径。")
            return
        preview = '\n'.join(f'{e.name}  PID {e.pid}  {e.exe_path}' for e in targets)
        if QMessageBox.question(self, "确认强制结束", "未保存的内容可能丢失。仅结束以下进程，服务和其他子进程将保留。\n\n" + preview,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._deep_kill_worker = DeepKillWorker([e.pid for e in targets], do_trim=do_trim, title=title)
        self._deep_kill_worker.expected = {e.pid: (e.name, e.create_time, e.exe_path) for e in targets}
        self._deep_kill_worker.whitelist = list(self.cfg.get('whitelist', []))
        self._deep_kill_worker.finished_deep_kill.connect(self._on_deep_kill_done)
        self._deep_kill_worker.start()

    def _on_deep_kill_done(self, res: DeepKillResult, do_trim: bool, title: str) -> None:
        extra = ""
        if do_trim:
            self._do_quick_memory_trim()
            extra = "\n正在后台整理工作集"

        lines = [f"已结束进程：{res.killed_count} 个"]
        if res.stopped_services:
            lines.append(f"已停止关联守护服务：{', '.join(res.stopped_services)}")
        if res.failed_services:
            lines.append(f"未能停止的服务：{', '.join(res.failed_services)}")
        if res.still_alive:
            alive_names = sorted({nm for _, nm in res.still_alive})
            lines.append(f"仍存活进程（{len(res.still_alive)} 个）：{', '.join(alive_names[:5])}")
        if res.messages:
            lines.append("详情：" + "；".join(res.messages[:4]))
        if extra:
            lines.append(extra.strip())

        self._wallpaper_push_log(f"{title}：终结 {res.killed_count} 进程" + (f"，停服务 {len(res.stopped_services)} 个" if res.stopped_services else ""))

        if res.need_admin and not self._is_admin:
            lines.append("\n检测到部分顽固进程/服务受 SYSTEM/管理员权限保护，是否立刻以管理员身份重启轻盾管家以获得完整权限？")
            ans = QMessageBox.question(self, title + "（需要管理员提权）", "\n".join(lines))
            if ans == QMessageBox.StandardButton.Yes:
                self._request_admin_elevation()
                return
        else:
            QMessageBox.information(self, title, "\n".join(lines))

        self._schedule_sample(force_processes=True)
        self._start_service_scan()

    def _close_targets(self, pids):
        return {e.pid: e.create_time for e in self._latest_entries if e.pid in pids
                and e.create_time and not e.protected and not e.whitelisted and not e.service_names
                and e.key not in self.cfg.get("whitelist", [])}

    def _run_graceful_close(
        self,
        pids: List[int],
        title: str,
        do_trim: bool = False,
        related_services: Optional[List[str]] = None,
    ) -> None:
        if self._close_worker and self._close_worker.isRunning():
            QMessageBox.information(self, APP_NAME, "上一项关闭操作正在进行中，请稍候。")
            return
        self._close_title = title
        targets = self._close_targets(pids)
        if not targets:
            QMessageBox.warning(self, APP_NAME, "没有可关闭的目标，请检查白名单和服务归属。")
            return
        self._close_worker = GracefulCloseWorker(list(targets), do_trim=do_trim, related_services=related_services)
        self._close_worker.expected = targets
        self._close_worker.finished_close.connect(self._on_graceful_close_done)
        self._close_worker.start()

    def _on_graceful_close_done(
        self,
        closed_cnt: int,
        still_running: List[Tuple[int, str]],
        skipped: List[str],
        do_trim: bool,
        related_services: List[str],
    ) -> None:
        if still_running:
            self._run_deep_kill([pid for pid, _ in still_running], do_trim=do_trim, title=self._close_title)
            return

        extra = ""
        if do_trim:
            self._do_quick_memory_trim()
            extra = "\n正在后台整理工作集"

        msg = f"正常退出：{closed_cnt} 个进程"
        if skipped:
            msg += "\n提示：" + "；".join(skipped[:3])
        msg += extra
        QMessageBox.information(self, getattr(self, "_close_title", "操作结果"), msg)
        self._schedule_sample(force_processes=True)

    def _open_stutter_backtrack(self) -> None:
        if self._stutter_dialog is None:
            self._stutter_dialog = StutterBacktrackDialog(self.monitor, self)
            self._stutter_dialog.locate_app.connect(self._locate_proc_by_key)
        else:
            self._stutter_dialog.refresh_timeline()
        self._stutter_dialog.show()
        self._stutter_dialog.raise_()
        self._stutter_dialog.activateWindow()

    def _open_disk_space_dialog(self, device: str) -> None:
        dlg = DiskSpaceDialog(device, self)
        self._disk_space_dialogs.append(dlg)
        dlg.finished.connect(lambda _res, d=dlg: self._disk_space_dialogs.remove(d) if d in self._disk_space_dialogs else None)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    # ================= 任务管理器逻辑 ================= #

    def _toggle_proc_visualizer(self, checked: bool) -> None:
        self.proc_visualizer.setVisible(checked)
        self.btn_toggle_proc_viz.setText("收起排行" if checked else "展开排行")
        self.btn_toggle_proc_viz.setIcon(
            make_vector_icon("chevron_down" if checked else "chevron_right", "#56CCF2" if checked else "#94A3B8", 13)
        )

    def _update_selected_proc_detail(self) -> None:
        row = self.tbl_procs.currentRow()
        if row < 0:
            self.lbl_proc_detail.setText("选中任意应用或进程后，在此查看实时详情、读写速率与关联服务")
            return
        it0 = self.tbl_procs.item(row, 0)
        if not it0:
            return
        data = it0.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        mode, key, pids, protected, label, svcs = data
        svc_txt = "、".join(svcs[:3]) if svcs else "无"
        if mode == "group":
            grp = next((g for g in self._latest_groups if g.key == key), None)
            if grp:
                net_s = format_net_speed(grp.net_up_kbps, grp.net_down_kbps, grp.net_conns, self.monitor.proc_net_speed_supported)
                self.lbl_proc_detail.setText(
                    f"{grp.label} ({grp.name}) · {grp.count} 进程 · CPU {grp.total_cpu_pct:.1f}% · "
                    f"内存 {format_mem_mb(grp.total_mem_mb)} · 网速 {net_s} · 读写 {grp.io_mbs:.2f} MB/s · 关联服务: {svc_txt}"
                )
                return
        else:
            pid = pids[0] if pids else -1
            ent = next((e for e in self._latest_entries if e.pid == pid), None)
            if ent:
                net_s = format_net_speed(ent.net_up_kbps, ent.net_down_kbps, ent.net_conns, self.monitor.proc_net_speed_supported)
                self.lbl_proc_detail.setText(
                    f"{ent.label} (PID {ent.pid}) · CPU {ent.cpu_pct:.1f}% · "
                    f"内存 {format_mem_mb(ent.mem_mb)} · 网速 {net_s} · 读写 {ent.io_mbs:.2f} MB/s · 关联服务: {svc_txt}"
                )
                return
        self.lbl_proc_detail.setText(f"{label} · 关联服务: {svc_txt}")

    def _open_selected_proc_detail(self) -> None:
        row = self.tbl_procs.currentRow()
        if row < 0:
            QMessageBox.information(self, APP_NAME, "请先在表格中选中一个应用或进程。")
            return
        it0 = self.tbl_procs.item(row, 0)
        if not it0:
            return
        data = it0.data(Qt.ItemDataRole.UserRole)
        if data and len(data) >= 2:
            self._open_app_detail_by_key(str(data[1]))

    def _render_taskmgr_table(self) -> None:
        total_gb = self._latest_snapshot.mem_total_gb if self._latest_snapshot else 16.0
        locked_keys = {
            rec.get("key")
            for rec in (self.cfg.get("locked_apps") or {}).values()
            if isinstance(rec, dict) and rec.get("locked")
        }
        self.proc_visualizer.update_groups(self._latest_groups, total_gb, locked_keys)

        grouped_mode = self.cmb_view_mode.currentIndex() == 0
        flt = self.cmb_proc_filter.currentIndex()
        sort_idx = self.cmb_proc_sort.currentIndex()
        kw = self.inp_proc_search.text().strip().lower()
        exact_pid = int(kw) if kw.isdigit() else None

        selected_id = self._get_selected_proc_id()
        locate_row = -1

        self.tbl_procs.setUpdatesEnabled(False)
        try:
            if grouped_mode:
                rows = list(self._latest_groups)
                if flt == 1:
                    rows = [g for g in rows if not g.protected]
                elif flt == 2:
                    rows = [g for g in rows if bool(g.service_names)]
                elif flt == 3:
                    rows = [g for g in rows if not g.protected and not g.whitelisted and (g.advice in ("clean_daily", "clean_game") or g.total_mem_mb >= 400)]
                elif flt == 4:
                    rows = [g for g in rows if g.whitelisted]
                elif flt == 5:
                    rows = [
                        g for g in rows
                        if g.high_load_streak >= 2 or g.total_cpu_pct >= 15.0 or g.io_mbs >= 3.0
                    ]
                elif flt == 6:
                    rows = [g for g in rows if (g.net_up_kbps + g.net_down_kbps) >= 0.2 or g.net_conns > 0]
                if kw:
                    rows = [
                        g for g in rows
                        if kw in g.label.lower()
                        or kw in g.name.lower()
                        or kw in g.activity_tag.lower()
                        or any(kw in s.lower() for s in g.service_names)
                        or any(kw in str(pid) for pid in g.pids)
                    ]

                if sort_idx == 0:
                    rows.sort(key=lambda g: g.total_mem_mb, reverse=True)
                elif sort_idx == 1:
                    rows.sort(key=lambda g: g.total_cpu_pct, reverse=True)
                elif sort_idx == 2:
                    rows.sort(key=lambda g: (g.net_up_kbps + g.net_down_kbps, g.net_conns), reverse=True)
                elif sort_idx == 3:
                    rows.sort(key=lambda g: g.io_mbs, reverse=True)
                else:
                    rows.sort(key=lambda g: g.label.lower())

                net_ok = self.monitor.proc_net_speed_supported
                self.tbl_procs.setRowCount(len(rows))
                for r, g in enumerate(rows):
                    it0 = QTableWidgetItem(g.label)
                    it0.setData(Qt.ItemDataRole.UserRole, ("group", g.key, g.pids, g.protected, g.label, g.service_names))
                    self.tbl_procs.setItem(r, 0, it0)
                    self.tbl_procs.setItem(r, 1, QTableWidgetItem(g.name))
                    self.tbl_procs.setItem(r, 2, QTableWidgetItem(f"{g.count} 进程"))

                    mem_str = f"{g.total_mem_mb / 1024:.2f} GB" if g.total_mem_mb >= 1024 else f"{g.total_mem_mb:.1f} MB"
                    m_item = QTableWidgetItem(mem_str)
                    if g.total_mem_mb >= 1500:
                        m_item.setForeground(QColor("#F87171"))
                    elif g.total_mem_mb >= 500:
                        m_item.setForeground(QColor("#FBBF24"))
                    self.tbl_procs.setItem(r, 3, m_item)
                    self.tbl_procs.setItem(r, 4, QTableWidgetItem(f"{g.total_cpu_pct:.1f}%"))

                    net_txt = format_net_speed(g.net_up_kbps, g.net_down_kbps, g.net_conns, net_ok)
                    net_it = QTableWidgetItem(net_txt)
                    if (g.net_up_kbps + g.net_down_kbps) >= 512.0:
                        net_it.setForeground(QColor("#38BDF8"))
                    elif (g.net_up_kbps + g.net_down_kbps) >= 20.0:
                        net_it.setForeground(QColor("#2DD4BF"))
                    self.tbl_procs.setItem(r, 5, net_it)

                    act_txt = g.activity_tag
                    if g.io_mbs >= 0.1 and "MB/s" not in act_txt:
                        act_txt = f"{act_txt} · 读写 {g.io_mbs:.2f} MB/s"
                    if g.high_load_streak >= 2:
                        act_txt = f"🔥 持续高负载({g.high_load_streak}轮) · {act_txt}"
                    act_it = QTableWidgetItem(act_txt)
                    if g.high_load_streak >= 2:
                        act_it.setForeground(QColor("#F87171"))
                    elif g.activity_level == "watchdog":
                        act_it.setForeground(QColor("#FBBF24"))
                    elif g.activity_level in ("active", "io"):
                        act_it.setForeground(QColor("#38BDF8"))
                    elif g.activity_level == "suppressed":
                        act_it.setForeground(QColor("#F87171"))
                    elif g.activity_level == "idle_heavy":
                        act_it.setForeground(QColor("#C084FC"))
                    self.tbl_procs.setItem(r, 6, act_it)

                    tags = []
                    if g.service_names:
                        tags.append(f"服务:{g.service_names[0]}")
                    if g.protected:
                        tags.append("受保护")
                    elif g.suppressed:
                        tags.append("已观察")
                    elif g.whitelisted:
                        tags.append("白名单")
                    else:
                        tags.append(g.category)
                    self.tbl_procs.setItem(r, 7, QTableWidgetItem(" · ".join(tags)))

                    if exact_pid is not None and exact_pid in g.pids and locate_row < 0:
                        locate_row = r
                    elif selected_id and selected_id == ("group", g.key):
                        self.tbl_procs.selectRow(r)

                if locate_row >= 0:
                    self.tbl_procs.selectRow(locate_row)
                    self.tbl_procs.scrollToItem(self.tbl_procs.item(locate_row, 0))
                    self.lbl_proc_summary.setText(f"已定位 PID {exact_pid} 所属软件组（共显示 {len(rows)} 个软件组）")
                else:
                    self.lbl_proc_summary.setText(f"共显示 {len(rows)} 个软件组（合计 {len(self._latest_entries)} 个进程）")
            else:
                rows = list(self._latest_entries)
                if flt == 1:
                    rows = [e for e in rows if not e.protected]
                elif flt == 2:
                    rows = [e for e in rows if bool(e.service_names)]
                elif flt == 3:
                    rows = [e for e in rows if not e.protected and not e.whitelisted and (e.advice in ("clean_daily", "clean_game") or e.mem_mb >= 300)]
                elif flt == 4:
                    rows = [e for e in rows if e.whitelisted]
                elif flt == 5:
                    rows = [
                        e for e in rows
                        if e.high_load_streak >= 2 or e.cpu_pct >= 10.0 or e.io_mbs >= 2.0
                    ]
                elif flt == 6:
                    rows = [e for e in rows if (e.net_up_kbps + e.net_down_kbps) >= 0.2 or e.net_conns > 0]
                if kw:
                    rows = [
                        e for e in rows
                        if kw in e.label.lower()
                        or kw in e.name.lower()
                        or kw in e.activity_tag.lower()
                        or kw in str(e.pid)
                        or any(kw in s.lower() for s in e.service_names)
                    ]

                if sort_idx == 0:
                    rows.sort(key=lambda e: e.mem_mb, reverse=True)
                elif sort_idx == 1:
                    rows.sort(key=lambda e: e.cpu_pct, reverse=True)
                elif sort_idx == 2:
                    rows.sort(key=lambda e: (e.net_up_kbps + e.net_down_kbps, e.net_conns), reverse=True)
                elif sort_idx == 3:
                    rows.sort(key=lambda e: e.io_mbs, reverse=True)
                else:
                    rows.sort(key=lambda e: e.name.lower())

                net_ok = self.monitor.proc_net_speed_supported
                self.tbl_procs.setRowCount(len(rows))
                for r, e in enumerate(rows):
                    it0 = QTableWidgetItem(e.label)
                    it0.setData(Qt.ItemDataRole.UserRole, ("pid", e.key, [e.pid], e.protected, f"{e.label} (PID {e.pid})", e.service_names))
                    self.tbl_procs.setItem(r, 0, it0)
                    self.tbl_procs.setItem(r, 1, QTableWidgetItem(e.name))
                    self.tbl_procs.setItem(r, 2, QTableWidgetItem(f"PID {e.pid}"))

                    m_item = QTableWidgetItem(f"{e.mem_mb:.1f} MB")
                    if e.mem_mb >= 800:
                        m_item.setForeground(QColor("#F87171"))
                    elif e.mem_mb >= 300:
                        m_item.setForeground(QColor("#FBBF24"))
                    self.tbl_procs.setItem(r, 3, m_item)
                    self.tbl_procs.setItem(r, 4, QTableWidgetItem(f"{e.cpu_pct:.1f}%"))

                    net_txt = format_net_speed(e.net_up_kbps, e.net_down_kbps, e.net_conns, net_ok)
                    net_it = QTableWidgetItem(net_txt)
                    if (e.net_up_kbps + e.net_down_kbps) >= 512.0:
                        net_it.setForeground(QColor("#38BDF8"))
                    elif (e.net_up_kbps + e.net_down_kbps) >= 20.0:
                        net_it.setForeground(QColor("#2DD4BF"))
                    self.tbl_procs.setItem(r, 5, net_it)

                    act_txt = e.activity_tag
                    if e.io_mbs >= 0.1 and "MB/s" not in act_txt:
                        act_txt = f"{act_txt} · 读写 {e.io_mbs:.2f} MB/s"
                    if e.high_load_streak >= 2:
                        act_txt = f"🔥 持续高负载({e.high_load_streak}轮) · {act_txt}"
                    act_it = QTableWidgetItem(act_txt)
                    if e.high_load_streak >= 2:
                        act_it.setForeground(QColor("#F87171"))
                    self.tbl_procs.setItem(r, 6, act_it)
                    tag = f"服务:{e.service_names[0]}" if e.service_names else ("受保护" if e.protected else ("白名单" if e.whitelisted else e.category))
                    self.tbl_procs.setItem(r, 7, QTableWidgetItem(tag))

                    if exact_pid is not None and e.pid == exact_pid and locate_row < 0:
                        locate_row = r
                    elif selected_id and selected_id == ("pid", e.pid):
                        self.tbl_procs.selectRow(r)

                if locate_row >= 0:
                    self.tbl_procs.selectRow(locate_row)
                    self.tbl_procs.scrollToItem(self.tbl_procs.item(locate_row, 0))
                    self.lbl_proc_summary.setText(f"已精准定位 PID {exact_pid}（共显示 {len(rows)} 个独立进程）")
                else:
                    self.lbl_proc_summary.setText(f"共显示 {len(rows)} 个独立进程")
        finally:
            self.tbl_procs.setUpdatesEnabled(True)

    def _get_selected_proc_meta(self):
        row = self.tbl_procs.currentRow()
        if row < 0:
            return None
        item = self.tbl_procs.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _get_selected_proc_id(self):
        meta = self._get_selected_proc_meta()
        if not meta:
            return None
        mode, key, pids, _, _, _ = meta
        return ("group", key) if mode == "group" else ("pid", pids[0])

    def _show_proc_context_menu(self, pos) -> None:
        if not self._get_selected_proc_meta():
            return
        menu = QMenu(self)
        a_grace = menu.addAction("温和关闭（优先正常退出）")
        a_deep = menu.addAction("强制结束")
        a_sup = menu.addAction("加入观察名单")
        menu.addSeparator()
        a_trim = menu.addAction("整理闲置内存")
        a_wl = menu.addAction("加入/移出白名单")
        a_loc = menu.addAction("打开所在文件位置")

        chosen = menu.exec(self.tbl_procs.viewport().mapToGlobal(pos))
        if chosen == a_grace:
            self._close_selected_proc()
        elif chosen == a_deep:
            self._deep_kill_selected_proc()
        elif chosen == a_sup:
            self._suppress_selected_proc()
        elif chosen == a_trim:
            self._trim_selected_proc()
        elif chosen == a_wl:
            self._toggle_selected_whitelist()
        elif chosen == a_loc:
            self._open_selected_location()

    def _close_selected_proc(self) -> None:
        meta = self._get_selected_proc_meta()
        if not meta:
            QMessageBox.information(self, APP_NAME, "请先在列表中选中一个软件或进程。")
            return
        _, _, pids, protected, title, svcs = meta
        if protected:
            QMessageBox.warning(self, "系统核心保护", f"「{title}」属于 Windows 核心进程，为防止系统异常已锁定禁止关闭。")
            return
        ans = QMessageBox.question(
            self,
            "确认关闭软件",
            f"确定要请求关闭「{title}」（共 {len(pids)} 个进程）吗？\n软件将优先尝试正常保存退出。",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._run_graceful_close(pids, title=f"关闭「{title}」结果", do_trim=False, related_services=svcs)

    def _deep_kill_selected_proc(self) -> None:
        meta = self._get_selected_proc_meta()
        if not meta:
            QMessageBox.information(self, APP_NAME, "请先在列表中选中要强制结束的软件或进程。")
            return
        _, _, pids, protected, title, svcs = meta
        if protected:
            QMessageBox.warning(self, "系统核心保护", f"「{title}」属于 Windows 核心进程，禁止强杀。")
            return

        self._run_deep_kill(pids, title=title)

    def _suppress_selected_proc(self) -> None:
        meta = self._get_selected_proc_meta()
        if not meta:
            QMessageBox.information(self, APP_NAME, "请先选中一个软件。")
            return
        _, key, pids, protected, title, svcs = meta
        if protected:
            QMessageBox.warning(self, "系统核心保护", f"「{title}」属于系统核心进程，不可加入观察名单。")
            return
        sup: List[str] = self.cfg.setdefault("suppressed_apps", [])
        if key not in sup:
            sup.append(key)
        save_config(self.cfg)
        self._reload_suppressed_list()
        self._schedule_sample(True)
        QMessageBox.information(self, APP_NAME, "已加入观察名单。可在服务与重启观察页查看新实例、父进程和关联服务。")

    def _trim_selected_proc(self) -> None:
        meta = self._get_selected_proc_meta()
        if not meta:
            return
        _, _, pids, _, title, _ = meta
        ok_cnt = sum(1 for pid in pids if trim_process_memory(pid))
        QMessageBox.information(self, "工作集内存整理", f"已对「{title}」的 {ok_cnt}/{len(pids)} 个进程整理闲置工作集内存（不影响运行）。")
        self._schedule_sample(force_processes=True)

    def _toggle_selected_whitelist(self) -> None:
        meta = self._get_selected_proc_meta()
        if not meta:
            return
        _, key, _, _, title, _ = meta
        wl: List[str] = self.cfg.setdefault("whitelist", [])
        if key in wl:
            wl.remove(key)
            msg = f"已将「{title} ({key})」移出白名单。"
        else:
            wl.append(key)
            msg = f"已将「{title} ({key})」加入受保护白名单。"
        save_config(self.cfg)
        self._reload_whitelist_widget()
        self._render_taskmgr_table()
        QMessageBox.information(self, "白名单已更新", msg)

    def _open_selected_location(self) -> None:
        meta = self._get_selected_proc_meta()
        if not meta:
            return
        _, _, pids, _, _, _ = meta
        exe_path = get_process_exe_path(pids)
        if not open_in_explorer(exe_path):
            QMessageBox.warning(self, "无法定位", "未获取到该进程的可执行文件路径（可能需要管理员权限）。")

    # ================= 服务与重启观察盾逻辑 ================= #

    def _start_service_scan(self) -> None:
        if self._is_quitting:
            return
        if self._service_scan_worker and self._service_scan_worker.isRunning():
            return
        self.lbl_svc_stat.setText("正在扫描第三方常驻 Windows 服务...")
        self._service_scan_worker = ServiceScanWorker()
        self._service_scan_worker.finished_services.connect(self._on_service_scan_done)
        self._service_scan_worker.start()

    def _on_service_scan_done(self, records: List[ServiceRecord]) -> None:
        self._latest_services = records
        running_third = sum(1 for r in records if not r.protected and r.status == "running")
        self.lbl_svc_stat.setText(f"共检测到 {len(records)} 个应用服务，其中 {running_third} 个第三方守护服务正在运行")

        self.tbl_services.setRowCount(len(records))
        for row, rec in enumerate(records):
            it0 = QTableWidgetItem(rec.app_label)
            it0.setData(Qt.ItemDataRole.UserRole, rec)
            self.tbl_services.setItem(row, 0, it0)
            self.tbl_services.setItem(row, 1, QTableWidgetItem(rec.service_name))

            st_txt = "● 运行中" if rec.status == "running" else "○ 已停止"
            st_it = QTableWidgetItem(st_txt)
            st_it.setForeground(QColor("#FBBF24") if (rec.status == "running" and not rec.protected) else (QColor("#34D399") if rec.status == "running" else QColor("#64748B")))
            self.tbl_services.setItem(row, 2, st_it)

            start_map = {"automatic": "自动启动", "manual": "手动启动", "disabled": "已禁用"}
            sm_it = QTableWidgetItem(start_map.get(rec.start_type, rec.start_type))
            if rec.start_type == "automatic" and not rec.protected:
                sm_it.setForeground(QColor("#F87171"))
            elif rec.start_type == "manual":
                sm_it.setForeground(QColor("#34D399"))
            self.tbl_services.setItem(row, 3, sm_it)

            pid_txt = f"{rec.proc_name} (PID {rec.pid})" if rec.pid > 0 else rec.proc_name
            self.tbl_services.setItem(row, 4, QTableWidgetItem(pid_txt))

            prot_it = QTableWidgetItem("系统核心·锁定" if rec.protected else "第三方·可治理")
            prot_it.setForeground(QColor("#38BDF8") if rec.protected else QColor("#38BDF8"))
            self.tbl_services.setItem(row, 5, prot_it)

    def _run_service_action(self, mode: str) -> None:
        row = self.tbl_services.currentRow()
        if row < 0:
            QMessageBox.information(self, APP_NAME, "请先在服务列表中选中一个服务。")
            return
        rec: ServiceRecord = self.tbl_services.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if rec.protected or rec.proc_key in self.cfg.get("whitelist", []):
            QMessageBox.warning(self, "系统服务受保护", f"服务「{rec.service_name}」属于核心保护服务，禁止停止。")
            return

        action = {"stop": "停止服务", "stop_manual": "停止并改为手动", "restore_auto": "恢复保存的启动策略"}[mode]
        ans = QMessageBox.question(
            self, action, f"{rec.display_name} ({rec.service_name})\n{rec.binpath}\n"
            f"当前状态 {rec.status}，启动策略 {rec.start_type}\n\n"
            "操作可能影响关联软件。手动启动仍允许其他程序请求启动。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if ans != QMessageBox.StandardButton.Yes:
            return

        if self._service_action_worker and self._service_action_worker.isRunning():
            return
        self._service_action_worker = ServiceActionWorker(rec, mode)
        self._service_action_worker.finished_action.connect(self._on_service_action_done)
        self._service_action_worker.start()

    def _on_service_action_done(self, ok: bool, msg: str, need_admin: bool) -> None:
        if ok:
            QMessageBox.information(self, "服务治理完成", msg)
            self._wallpaper_push_log(msg)
            self.monitor._last_svc_scan_time = 0
            self._start_service_scan()
            self._schedule_sample(force_processes=True)
        elif need_admin and not self._is_admin:
            ans = QMessageBox.question(
                self,
                "需要管理员权限",
                f"{msg}\n\nWindows 修改或停止系统服务必须拥有管理员权限。是否立即以管理员身份重启轻盾管家？",
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._request_admin_elevation()
        else:
            QMessageBox.warning(self, "操作未完成", msg)

    def _on_toggle_suppression(self, checked: bool) -> None:
        self.cfg["suppression_enabled"] = checked
        save_config(self.cfg)

    def _reload_suppressed_list(self) -> None:
        self.list_suppressed.clear()
        for key in self.cfg.get("suppressed_apps", []):
            label = KNOWN_APPS.get(key, {}).get("label", key)
            hits = self.suppression_guard.per_app_hits.get(key, 0)
            txt = f"{label} ({key})" + (f" · 已记录{hits}次" if hits else "")
            item = QListWidgetItem(txt)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.list_suppressed.addItem(item)

    def _add_suppressed_from_input(self) -> None:
        raw = self.inp_suppress_add.text().strip()
        if not raw:
            return
        key = normalize_proc_key(raw)
        sup: List[str] = self.cfg.setdefault("suppressed_apps", [])
        if key not in sup:
            sup.append(key)
            save_config(self.cfg)
            self._reload_suppressed_list()
        self.inp_suppress_add.clear()
        self._schedule_sample(force_processes=True)

    def _remove_selected_suppressed(self) -> None:
        it = self.list_suppressed.currentItem()
        if not it:
            return
        key = it.data(Qt.ItemDataRole.UserRole)
        sup: List[str] = self.cfg.setdefault("suppressed_apps", [])
        if key in sup:
            sup.remove(key)
            save_config(self.cfg)
            self._reload_suppressed_list()

    # ================= 日常后台清理与白名单 ================= #

    def _refresh_daily_clean_table(self) -> None:
        daily_set = {normalize_proc_key(x) for x in self.cfg.get("daily_clean_targets", [])}
        wl_set = {normalize_proc_key(x) for x in self.cfg.get("whitelist", [])}

        prev_checked: Dict[str, bool] = {}
        for r in range(self.tbl_daily.rowCount()):
            c_it = self.tbl_daily.item(r, 0)
            if c_it:
                k = c_it.data(Qt.ItemDataRole.UserRole)
                prev_checked[k] = (c_it.checkState() == Qt.CheckState.Checked)

        candidates = [
            g for g in self._latest_groups
            if not g.protected and g.key not in wl_set and (g.key in daily_set or g.total_mem_mb >= 200)
        ]

        self.tbl_daily.blockSignals(True)
        self.tbl_daily.setRowCount(len(candidates))
        for r, g in enumerate(candidates):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setData(Qt.ItemDataRole.UserRole, g.key)
            default_on = g.key in daily_set and not g.service_names
            is_on = prev_checked.get(g.key, default_on)
            chk.setCheckState(Qt.CheckState.Checked if is_on else Qt.CheckState.Unchecked)
            self.tbl_daily.setItem(r, 0, chk)

            name_it = QTableWidgetItem(g.label)
            name_it.setData(Qt.ItemDataRole.UserRole, (g.pids, g.total_mem_mb, g.label, g.service_names))
            self.tbl_daily.setItem(r, 1, name_it)
            self.tbl_daily.setItem(r, 2, QTableWidgetItem(f"{g.count} 个"))

            mem_str = f"{g.total_mem_mb / 1024:.2f} GB" if g.total_mem_mb >= 1024 else f"{g.total_mem_mb:.0f} MB"
            m_it = QTableWidgetItem(mem_str)
            m_it.setForeground(QColor("#F87171") if g.total_mem_mb >= 1000 else QColor("#FBBF24"))
            self.tbl_daily.setItem(r, 3, m_it)
            self.tbl_daily.setItem(r, 4, QTableWidgetItem(g.activity_tag))

            advice = "关联服务，谨慎处理" if (g.key in daily_set and g.service_names) else ("推荐清理" if g.key in daily_set else "高内存占用（按需勾选）")
            a_it = QTableWidgetItem(advice)
            if g.key in daily_set:
                a_it.setForeground(QColor("#34D399"))
            self.tbl_daily.setItem(r, 5, a_it)

        self.tbl_daily.blockSignals(False)
        self._update_daily_estimate()

    def _update_daily_estimate(self) -> None:
        cnt = 0
        total_mb = 0.0
        for r in range(self.tbl_daily.rowCount()):
            c_it = self.tbl_daily.item(r, 0)
            n_it = self.tbl_daily.item(r, 1)
            if c_it and n_it and c_it.checkState() == Qt.CheckState.Checked:
                _, mb, _, _ = n_it.data(Qt.ItemDataRole.UserRole)
                cnt += 1
                total_mb += mb
        mem_s = f"{total_mb / 1024:.2f} GB" if total_mb >= 1024 else f"{total_mb:.0f} MB"
        self.lbl_daily_est.setText(f"已勾选 {cnt} 个后台软件，当前合计占用 {mem_s} 内存")

    def _execute_daily_clean(self) -> None:
        pids: List[int] = []
        names: List[str] = []
        svcs: List[str] = []
        for r in range(self.tbl_daily.rowCount()):
            c_it = self.tbl_daily.item(r, 0)
            n_it = self.tbl_daily.item(r, 1)
            if c_it and n_it and c_it.checkState() == Qt.CheckState.Checked:
                gpids, _, label, gsvcs = n_it.data(Qt.ItemDataRole.UserRole)
                pids.extend(gpids)
                names.append(label)
                for s in gsvcs:
                    if s not in svcs:
                        svcs.append(s)

        if not pids:
            QMessageBox.information(self, APP_NAME, "请先勾选要清理的后台软件。")
            return

        mode_desc = "先请求正常退出，超时后可逐项确认强制结束"
        ans = QMessageBox.question(
            self,
            "确认清理勾选后台",
            f"将清理以下 {len(names)} 个软件：\n" + "、".join(names)
            + f"\n\n执行策略：{mode_desc}\n是否继续？",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self._run_graceful_close(pids, title="日常后台清理完成", do_trim=True, related_services=svcs)

    def _open_quick_clean_dialog(self) -> None:
        if (self._junk_scan_worker and self._junk_scan_worker.isRunning()) or (
            self._junk_clean_worker and self._junk_clean_worker.isRunning()
        ):
            QMessageBox.information(
                self,
                "C 盘清理正在进行中",
                "「C 盘深度清理」页面当前正在执行扫描或清理任务，请等待其完成后再使用首页一键清理。",
            )
            return

        if self._quick_clean_dialog is not None and self._quick_clean_dialog.isVisible():
            self._quick_clean_dialog.raise_()
            self._quick_clean_dialog.activateWindow()
            return

        mem_summary = ""
        if self._latest_snapshot is not None:
            snap = self._latest_snapshot
            mem_summary = f"内存 {snap.mem_pct:.0f}%（可用 {snap.mem_free_gb:.1f} GB）"

        dlg = QuickCleanDialog(mem_summary=mem_summary, parent=self, auto_scan=True)
        dlg.open_daily_clean.connect(lambda: self._switch_page(3))
        dlg.open_c_drive_clean.connect(lambda: self._switch_page(5))
        dlg.clean_completed.connect(self._on_quick_clean_completed)
        dlg.finished.connect(self._on_quick_clean_dialog_closed)
        self._quick_clean_dialog = dlg
        dlg.show()

    def _on_quick_clean_dialog_closed(self) -> None:
        self._quick_clean_dialog = None

    def _on_quick_clean_completed(self, report: Dict[str, Any]) -> None:
        did_trim = bool(report.get("did_trim", False))
        trimmed = int(report.get("trimmed_procs", 0))
        delta_mb = float(report.get("mem_delta_mb", 0.0))
        trim_err = str(report.get("trim_error", "") or "")
        freed_bytes = int(report.get("freed_bytes", 0))
        deleted_files = int(report.get("deleted_files", 0))
        failed_files = int(report.get("failed_files", 0))

        parts: List[str] = []
        if did_trim and not trim_err:
            parts.append(f"内存 {_format_delta_mb(delta_mb)}")
            self.ball.show_boost_result(delta_mb)
        if freed_bytes > 0 or deleted_files > 0:
            parts.append(f"C 盘缓存 {format_size(freed_bytes)}")
        elif int(report.get("cleaned_categories", 0)) > 0:
            parts.append("C 盘缓存无需释放")

        has_issue = bool(trim_err) or failed_files > 0
        summary_body = " · ".join(parts) if parts else "已完成检测"
        if failed_files > 0:
            summary_body += f"（{failed_files} 项跳过/失败）"
        self.metric_panel.set_clean_feedback(
            f"上次一键清理：{summary_body}",
            tone="warn" if has_issue else "ok",
        )
        self._wallpaper_push_log(f"首页一键清理完成：{summary_body}")
        self.tray.showMessage(
            "一键清理完成" if not has_issue else "一键清理已结束（部分跳过）",
            f"整理 {trimmed} 个进程工作集，释放缓存 {format_size(freed_bytes)}（清理 {deleted_files} 个文件）",
            QSystemTrayIcon.MessageIcon.Warning if has_issue else QSystemTrayIcon.MessageIcon.Information,
            3000,
        )
        self._schedule_sample(force_processes=False)

    def _do_quick_memory_trim(self) -> None:
        if self._trim_worker and self._trim_worker.isRunning():
            return
        self.btn_quick_boost.setEnabled(False)
        self.btn_quick_boost.setText("整理中...")
        self._trim_worker = MemoryTrimWorker()
        self._trim_worker.finished_result.connect(self._on_quick_memory_trim_done)
        self._trim_worker.start()

    def _on_quick_memory_trim_done(self, trimmed: int, delta_mb: float) -> None:
        self.btn_quick_boost.setEnabled(True)
        self.btn_quick_boost.setText("整理内存")
        self.ball.show_boost_result(delta_mb)
        delta_txt = _format_delta_mb(delta_mb)
        self.metric_panel.set_clean_feedback(
            f"已整理 {trimmed} 个后台进程内存，可用内存变化 {delta_txt}",
            tone="info",
        )
        self._wallpaper_push_log(f"曲速内存整理完成：扫描 {trimmed} 进程，可用内存变化 {delta_txt}")
        self.tray.showMessage(
            "工作集内存整理完成",
            f"已整理 {trimmed} 个后台进程工作集，可用物理内存变化：{delta_txt}（未关闭任何正在使用的程序）",
            QSystemTrayIcon.MessageIcon.Information,
            2800,
        )
        self._schedule_sample(force_processes=False)

    def _reload_whitelist_widget(self) -> None:
        self.list_whitelist.clear()
        for key in self.cfg.get("whitelist", []):
            label = KNOWN_APPS.get(key, {}).get("label", key)
            item = QListWidgetItem(f"{label} ({key})")
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.list_whitelist.addItem(item)

    def _add_whitelist_from_input(self) -> None:
        raw = self.inp_wl_add.text().strip()
        if not raw:
            return
        key = normalize_proc_key(raw)
        wl: List[str] = self.cfg.setdefault("whitelist", [])
        if key not in wl:
            wl.append(key)
            save_config(self.cfg)
            self._reload_whitelist_widget()
            self._refresh_daily_clean_table()
        self.inp_wl_add.clear()

    def _remove_selected_whitelist_item(self) -> None:
        it = self.list_whitelist.currentItem()
        if not it:
            return
        key = it.data(Qt.ItemDataRole.UserRole)
        wl: List[str] = self.cfg.setdefault("whitelist", [])
        if key in wl:
            wl.remove(key)
            save_config(self.cfg)
            self._reload_whitelist_widget()
            self._refresh_daily_clean_table()

    # ================= 游戏曲速模式逻辑 ================= #

    def _toggle_game_mode(self) -> None:
        if not self.game_mgr.active:
            if self._game_worker and self._game_worker.isRunning():
                return

            if not self._latest_entries:
                self._schedule_sample(True)
                QMessageBox.information(self, APP_NAME, "正在读取进程，请在采样完成后重试。")
                return
            keys = {normalize_proc_key(x) for x in self.cfg.get("game_mode_close_targets", [])}
            eligible = self._close_targets([e.pid for e in self._latest_entries if e.key in keys])
            targets = []
            for group in self._latest_groups:
                pids = [pid for pid in group.pids if pid in eligible]
                if pids:
                    targets.append({"label": group.label, "mem_mb": group.total_mem_mb, "pids": pids})
            pids_to_close: List[int] = []
            if targets:
                lines = []
                total_mb = 0.0
                for item in targets:
                    mb = float(item["mem_mb"])
                    total_mb += mb
                    pids_to_close.extend(item["pids"])
                    mb_str = f"{mb / 1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB"
                    lines.append(f"• {item['label']}（{len(item['pids'])} 进程 · {mb_str}）")
                tot_str = f"{total_mb / 1024:.2f} GB" if total_mb >= 1024 else f"{total_mb:.0f} MB"
                preview_text = (
                    f"开启游戏曲速模式将尝试切换高性能电源计划，并优先向以下 {len(targets)} 个后台应用发送正常退出请求"
                    f"（合计约 {tot_str}，浏览器与开发工具已默认保留）：\n\n"
                    + "\n".join(lines)
                    + "\n\n超时未退出的进程稍后会再由你确认是否强制结束。是否开启？"
                )
            else:
                preview_text = (
                    "当前没有正在运行的待关闭后台目标。\n"
                    "开启游戏曲速模式将尝试切换高性能电源计划并整理闲置工作集内存，是否继续？"
                )

            ans = QMessageBox.question(self, "确认开启游戏曲速模式", preview_text)
            if ans != QMessageBox.StandardButton.Yes:
                return

            self.btn_toggle_game.setEnabled(False)
            self.btn_toggle_game.setText("⏳ 正在进入曲速模式...")
            self._game_worker = GameEnableWorker(self.game_mgr, pids_to_close)
            self._game_worker.expected = eligible
            self._game_worker.finished_enable.connect(self._on_game_mode_enabled)
            self._game_worker.start()
        else:
            self._game_auto_restore_timer.stop()
            self._had_game_during_mode = False
            res = self.game_mgr.disable()
            if not res["restored_power"]:
                self._apply_game_restore_failed_ui(res, auto=False)
                QMessageBox.warning(
                    self,
                    "电源计划恢复失败",
                    f"未能恢复原电源计划（{res.get('prev_power_name') or self.game_mgr.prev_power_name or '原计划'}）：\n"
                    f"{res['restore_error']}\n\n游戏模式仍保持开启状态，请点击「重试恢复电源计划」再次尝试。",
                )
                return
            self._apply_game_restored_ui(res, auto=False)
            self._wallpaper_push_log("游戏曲速模式已关闭，舰船恢复常规巡航状态")
            self._schedule_sample(force_processes=False)

    def _apply_game_restore_failed_ui(self, res: Dict[str, object], auto: bool = False) -> None:
        """电源计划恢复失败时统一页面、首页、托盘与内部状态（保持游戏模式激活与重试入口）"""
        prev_plan = str(res.get("prev_power_name") or self.game_mgr.prev_power_name or "原电源计划")
        cur_plan = str(res.get("power_plan") or self._current_power_plan or "高性能")
        err_msg = str(res.get("restore_error") or "未知错误")
        self._game_restore_failed = True
        self.game_hero.setObjectName("GameHeroActive")
        self.game_hero.style().unpolish(self.game_hero)
        self.game_hero.style().polish(self.game_hero)
        self.lbl_game_status.setText("游戏曲速模式：恢复失败，待重试")
        self.lbl_power_plan.setText(f"当前 Windows 电源计划：{cur_plan}（待恢复至：{prev_plan}）")
        self.lbl_game_report.setStyleSheet("color: #FBBF24; font-weight: 600; background: transparent;")
        prefix = "自动恢复电源计划失败" if auto else "退出恢复电源计划失败"
        self.lbl_game_report.setText(f"{prefix}（原计划：{prev_plan}）：{err_msg} · 请重试")
        self.btn_toggle_game.setText("重试恢复电源计划")
        self.act_tray_game.setText("重试恢复原电源计划（游戏模式）")
        self.lbl_guard_status.setText("电源恢复失败 · 待重试")
        self._apply_eclipse_theme(True, cur_plan, restore_failed=True)
        self._refresh_game_mode_gpu_banner()

    def _apply_game_restored_ui(self, res: Dict[str, object], auto: bool = False) -> None:
        """电源计划成功恢复并退出游戏模式后，统一回归常规态"""
        cur_plan = str(res.get("power_plan") or "平衡")
        self._game_restore_failed = False
        self._timer.setInterval(int(self.cfg.get("refresh_interval_ms", 2000)))
        self.game_hero.setObjectName("HeroCard")
        self.game_hero.style().unpolish(self.game_hero)
        self.game_hero.style().polish(self.game_hero)
        self.lbl_game_status.setText("游戏曲速模式：未开启")
        self.lbl_power_plan.setText(f"当前 Windows 电源计划：{cur_plan}")
        self.lbl_game_report.setStyleSheet("color: #34D399; font-weight: 600; background: transparent;")
        if auto:
            self.lbl_game_report.setText(f"受监控游戏已退出满 30 秒，已自动恢复原电源计划：{cur_plan}")
        else:
            self.lbl_game_report.setText(f"已退出游戏模式 · 当前计划 {cur_plan}")
        self.btn_toggle_game.setText("开启游戏模式")
        self.act_tray_game.setText("开启游戏曲速模式")
        self.lbl_guard_status.setText("实时传感在线")
        self._apply_eclipse_theme(False, cur_plan, restore_failed=False)
        self._refresh_game_mode_gpu_banner()

    def _refresh_game_mode_gpu_banner(self) -> None:
        if not hasattr(self, "lbl_game_gpu_banner"):
            return
        gpu = self._latest_gpu
        if gpu and gpu.available:
            self.lbl_game_gpu_banner.setText(
                f"GPU {gpu.gpu_util:.0f}% · 温度 {gpu.temp_c:.0f}°C · "
                f"显存 {gpu.mem_used_mb / 1024:.1f} / {gpu.mem_total_mb / 1024:.0f} GB · {gpu.name}"
            )
            col = "#FF6B35" if self.game_mgr.active else "#2DD4BF"
            self.lbl_game_gpu_banner.setStyleSheet(
                f"color: {col}; font-family: 'Consolas', 'Microsoft YaHei UI', monospace; font-size: 12.5px; font-weight: 700; background: transparent;"
            )
        else:
            self.lbl_game_gpu_banner.setText("GPU 占用：暂无数据 · 温度：暂无数据 · 显存：暂无数据")
            self.lbl_game_gpu_banner.setStyleSheet(
                "color: #64748B; font-size: 12px; font-weight: 600; background: transparent;"
            )

    def _on_game_mode_enabled(self, res: dict) -> None:
        self.btn_toggle_game.setEnabled(True)
        if self._is_quitting:
            return
        self._had_game_during_mode = bool(self._active_watched_games)
        self._timer.setInterval(max(5000, self._timer.interval()))
        self.game_hero.setObjectName("GameHeroActive")
        self.game_hero.style().unpolish(self.game_hero)
        self.game_hero.style().polish(self.game_hero)
        self.lbl_game_status.setText("游戏曲速模式：曲速推进中" if res["switched_power"] else "游戏模式：已开启（电源计划未切换）")
        self.lbl_power_plan.setText(f"当前 Windows 电源计划：{res['power_plan']}")

        delta_txt = _format_delta_mb(float(res["avail_delta_mb"]))
        report_parts = [
            res["power_error"] or "当前计划为 " + res["power_plan"],
            f"正常退出 {res['graceful_closed']} 进程",
            f"可用内存变化：{delta_txt}",
        ]
        self.lbl_game_report.setStyleSheet(
            ("color: #34D399;" if res["switched_power"] else "color: #FBBF24;")
            + " font-weight: 600; background: transparent;"
        )
        self.lbl_game_report.setText(" · ".join(report_parts))
        self.ai_copilot_page.finish_game_action(
            bool(res["switched_power"]), f"{self.lbl_game_status.text()}。{self.lbl_game_report.text()}"
        )
        self.btn_toggle_game.setText("退出游戏模式")
        self.act_tray_game.setText("关闭游戏曲速模式")
        self.lbl_guard_status.setText("游戏模式运行中")
        self._apply_eclipse_theme(True, res["power_plan"])
        self._refresh_game_mode_gpu_banner()
        self.ball.show_boost_result(float(res["avail_delta_mb"]))
        self._wallpaper_push_log(f"游戏曲速模式已开启 · 可用内存变化 {delta_txt}")

        still_running: List[Tuple[int, str]] = res.get("still_running", [])
        if still_running:
            self._run_deep_kill([pid for pid, _ in still_running], title="游戏模式剩余进程")

        if not res["switched_power"]:
            QMessageBox.warning(
                self,
                "电源计划切换未生效",
                f"游戏模式已启动，但电源计划切换未成功：\n{res['power_error']}\n当前仍为：{res['power_plan']}",
            )
        self._schedule_sample(force_processes=True)

    def _reload_game_targets_widget(self) -> None:
        self.list_game_targets.clear()
        for k in self.cfg.get("game_mode_close_targets", []):
            label = KNOWN_APPS.get(k, {}).get("label", k)
            it = QListWidgetItem(f"{label}  ({k})")
            it.setData(Qt.ItemDataRole.UserRole, k)
            self.list_game_targets.addItem(it)

    def _add_game_close_target(self) -> None:
        raw = self.inp_game_target.text().strip()
        if not raw:
            return
        k = normalize_proc_key(raw)
        arr: List[str] = self.cfg.setdefault("game_mode_close_targets", [])
        if k not in arr:
            arr.append(k)
            save_config(self.cfg)
            self._reload_game_targets_widget()
        self.inp_game_target.clear()

    def _del_game_close_target(self) -> None:
        it = self.list_game_targets.currentItem()
        if not it:
            return
        k = it.data(Qt.ItemDataRole.UserRole)
        arr: List[str] = self.cfg.setdefault("game_mode_close_targets", [])
        if k in arr:
            arr.remove(k)
            save_config(self.cfg)
            self._reload_game_targets_widget()

    def _on_toggle_auto_game(self, checked: bool) -> None:
        self.cfg["auto_game_detect"] = checked
        save_config(self.cfg)

    def _on_toggle_game_auto_restore(self, checked: bool) -> None:
        self.cfg["game_auto_restore_after_exit"] = checked
        save_config(self.cfg)
        if not checked and self._game_auto_restore_timer.isActive():
            self._game_auto_restore_timer.stop()

    def _on_game_auto_restore_timeout(self) -> None:
        if self._is_quitting or not self.game_mgr.active:
            return
        if not bool(self.cfg.get("game_auto_restore_after_exit", True)):
            return
        if self._active_watched_games:
            return
        self._had_game_during_mode = False
        res = self.game_mgr.disable()
        if res["restored_power"]:
            self._apply_game_restored_ui(res, auto=True)
            self.tray.showMessage(
                "已自动恢复原电源计划",
                f"受监控游戏已退出 30 秒，已自动关闭游戏模式并恢复电源计划：{res['power_plan']}",
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )
        else:
            self._apply_game_restore_failed_ui(res, auto=True)
            prev_plan = str(res.get("prev_power_name") or self.game_mgr.prev_power_name or "原电源计划")
            self.tray.showMessage(
                "自动恢复电源计划失败（待重试）",
                f"未能恢复至 {prev_plan}：{res['restore_error']}。请在轻盾管家点击「重试恢复电源计划」。",
                QSystemTrayIcon.MessageIcon.Warning,
                5000,
            )

    def _reload_watched_games_widget(self) -> None:
        self.list_watched_games.clear()
        for g in self.cfg.get("watched_games", []):
            self.list_watched_games.addItem(g)

    def _add_watched_game(self) -> None:
        raw = self.inp_watched_game.text().strip()
        if not raw:
            return
        if not raw.lower().endswith(".exe"):
            raw += ".exe"
        arr: List[str] = self.cfg.setdefault("watched_games", [])
        if raw.lower() not in [x.lower() for x in arr]:
            arr.append(raw)
            save_config(self.cfg)
            self._reload_watched_games_widget()
        self.inp_watched_game.clear()

    def _del_watched_game(self) -> None:
        it = self.list_watched_games.currentItem()
        if not it:
            return
        val = it.text()
        arr: List[str] = self.cfg.setdefault("watched_games", [])
        if val in arr:
            arr.remove(val)
            save_config(self.cfg)
            self._reload_watched_games_widget()

    # ================= C盘清理与大文件雷达（四态流转） ================= #

    def _set_junk_phase(self, phase: str) -> None:
        # phase: "idle" | "scanning" | "ready" | "result"
        styles = {
            "idle": ("未扫描", "#94A3B8", "rgba(148, 163, 184, 0.12)", "rgba(148, 163, 184, 0.28)"),
            "scanning": ("扫描中", "#56CCF2", "rgba(86, 204, 242, 0.14)", "rgba(86, 204, 242, 0.42)"),
            "ready": ("扫描完成", "#2DD4BF", "rgba(45, 212, 191, 0.14)", "rgba(45, 212, 191, 0.42)"),
            "result": ("清理结果", "#34D399", "rgba(52, 211, 153, 0.14)", "rgba(52, 211, 153, 0.42)"),
        }
        text, fg, bg, bd = styles.get(phase, styles["idle"])
        self.lbl_junk_phase.setText(text)
        self.lbl_junk_phase.setStyleSheet(
            f"color: {fg}; background-color: {bg}; border: 1px solid {bd}; "
            "border-radius: 10px; padding: 2px 10px; font-size: 11.5px; font-weight: 600;"
        )
        self.prog_junk.setVisible(phase == "scanning")
        self.btn_cancel_junk.setVisible(phase == "scanning")
        self.junk_bottom_bar.setVisible(phase == "ready")
        self.junk_result_banner.setVisible(phase == "result")

    def _cancel_junk_scan(self) -> None:
        if self._junk_scan_worker and self._junk_scan_worker.isRunning():
            self._junk_scan_worker.cancel()
            self.lbl_junk_status.setText("正在取消扫描...")
            self.btn_cancel_junk.setEnabled(False)

    def _update_junk_selection_summary(self, _item=None) -> None:
        if not hasattr(self, "lbl_junk_selected"):
            return
        sel_cats = 0
        est_bytes = 0
        has_perm = False
        for r in range(self.tbl_junk.rowCount()):
            chk = self.tbl_junk.item(r, 0)
            if chk and chk.checkState() == Qt.CheckState.Checked:
                cat: CleanCategory = chk.data(Qt.ItemDataRole.UserRole)
                if cat:
                    sel_cats += 1
                    est_bytes += cat.size_bytes
                    if cat.is_recycle_bin or "永久" in cat.risk_level:
                        has_perm = True
        self.lbl_junk_selected.setText(f"已选 {sel_cats} 个分类 · 预计释放 {format_size(est_bytes)}")
        if has_perm:
            self.lbl_junk_risk_note.setText("注意：包含回收站等永久删除项，清理后无法恢复")
        else:
            self.lbl_junk_risk_note.setText("所有已选项均为可再生缓存或临时文件")
        self.btn_clean_junk.setEnabled(sel_cats > 0 and est_bytes > 0)

    def _start_junk_scan(self) -> None:
        if self._junk_scan_worker and self._junk_scan_worker.isRunning():
            return
        self.btn_scan_junk.setEnabled(False)
        self.btn_cancel_junk.setEnabled(True)
        self.btn_clean_junk.setEnabled(False)
        self.prog_junk.setValue(0)
        self._set_junk_phase("scanning")
        self.lbl_junk_status.setText("正在扫描 C 盘安全垃圾目录与 C:\\ 回收站...")

        self._junk_scan_worker = JunkScanWorker()
        self._junk_scan_worker.progress.connect(self._on_junk_progress)
        self._junk_scan_worker.finished_scan.connect(self._on_junk_scan_done)
        self._junk_scan_worker.start()

    def _on_junk_progress(self, msg: str, pct: int) -> None:
        self.lbl_junk_status.setText(msg)
        self.prog_junk.setValue(pct)

    def _on_junk_scan_done(self, cats: List[CleanCategory]) -> None:
        self._junk_categories = cats
        self.btn_scan_junk.setEnabled(True)
        self.btn_scan_junk.setText("重新扫描")
        total_bytes = sum(c.size_bytes for c in cats)
        total_files = sum(c.file_count for c in cats)
        self.lbl_junk_status.setText(
            f"扫描完成：共发现 {total_files:,} 项，总计 {format_size(total_bytes)}（C:\\ 回收站默认不勾选）"
        )

        self.tbl_junk.blockSignals(True)
        try:
            self.tbl_junk.setRowCount(len(cats))
            for r, c in enumerate(cats):
                chk = QTableWidgetItem()
                chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                should_check = c.default_checked and (c.size_bytes > 0 or c.file_count > 0)
                chk.setCheckState(Qt.CheckState.Checked if should_check else Qt.CheckState.Unchecked)
                chk.setData(Qt.ItemDataRole.UserRole, c)
                self.tbl_junk.setItem(r, 0, chk)

                title_txt = f"{c.title} [永久删除风险]" if (c.is_recycle_bin or "永久" in c.risk_level) else c.title
                t_it = QTableWidgetItem(title_txt)
                if c.is_recycle_bin or "永久" in c.risk_level:
                    t_it.setForeground(QColor("#FBBF24"))
                self.tbl_junk.setItem(r, 1, t_it)

                safe_it = QTableWidgetItem(c.risk_level)
                if "永久" in c.risk_level or c.is_recycle_bin:
                    safe_it.setForeground(QColor("#F87171"))
                elif "极安全" in c.risk_level:
                    safe_it.setForeground(QColor("#34D399"))
                else:
                    safe_it.setForeground(QColor("#56CCF2"))
                self.tbl_junk.setItem(r, 2, safe_it)

                self.tbl_junk.setItem(r, 3, QTableWidgetItem(f"{c.file_count:,}"))
                sz_it = QTableWidgetItem(format_size(c.size_bytes))
                if c.size_bytes >= 500 * 1024 * 1024:
                    sz_it.setForeground(QColor("#F87171"))
                elif c.size_bytes >= 50 * 1024 * 1024:
                    sz_it.setForeground(QColor("#FBBF24"))
                self.tbl_junk.setItem(r, 4, sz_it)
                self.tbl_junk.setItem(r, 5, QTableWidgetItem(c.desc))
        finally:
            self.tbl_junk.blockSignals(False)

        self._set_junk_phase("ready")
        self._update_junk_selection_summary()

    def _start_junk_clean(self) -> None:
        selected: List[CleanCategory] = []
        for r in range(self.tbl_junk.rowCount()):
            chk = self.tbl_junk.item(r, 0)
            if chk and chk.checkState() == Qt.CheckState.Checked:
                cat: CleanCategory = chk.data(Qt.ItemDataRole.UserRole)
                if cat.size_bytes > 0 or cat.file_count > 0:
                    selected.append(cat)

        if not selected:
            QMessageBox.information(self, APP_NAME, "请先勾选至少一项有垃圾的分类。")
            return

        est = sum(c.size_bytes for c in selected)
        detail_lines = [f"• {c.title}：{c.file_count:,} 项（{format_size(c.size_bytes)}）" for c in selected]
        has_recycle = any(c.is_recycle_bin for c in selected)
        warn_extra = (
            "\n⚠️ 你已勾选「C 盘回收站」，本次仅清空 C:\\ 盘回收站（不影响 D/E 等其他盘符）。"
            if has_recycle else ""
        )
        ans = QMessageBox.warning(
            self,
            "确认永久清理 C 盘文件",
            f"即将清理以下 {len(selected)} 个分类（预计释放 {format_size(est)}）：\n\n"
            + "\n".join(detail_lines)
            + warn_extra
            + "\n\n⚠️ 警告：所选分类中的文件将被【永久删除】且无法恢复，请确认无需要保留的内容后再继续。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self.btn_scan_junk.setEnabled(False)
        self.btn_clean_junk.setEnabled(False)
        self.prog_junk.setValue(0)
        self._junk_clean_worker = JunkCleanWorker(selected)
        self._junk_clean_worker.progress.connect(self._on_junk_progress)
        self._junk_clean_worker.finished_clean.connect(self._on_junk_clean_done)
        self._junk_clean_worker.start()

    def _on_junk_clean_done(self, report) -> None:
        self.btn_scan_junk.setEnabled(True)
        self.prog_junk.setValue(100)
        if isinstance(report, dict):
            freed_bytes = int(report.get("freed_bytes", 0) or 0)
            deleted_files = int(report.get("deleted_files", 0) or 0)
            skipped_files = int(report.get("skipped_files", 0) or 0)
            failed_files = int(report.get("failed_files", 0) or 0)
            reasons = list(report.get("failure_reasons") or [])
        else:
            freed_bytes, deleted_files, skipped_files = report
            failed_files = 0
            reasons = []

        if failed_files > 0 or reasons:
            title = "C 盘清理部分完成（存在失败项）"
            msg = (
                f"清理已结束，但部分项目未能成功清理：\n\n"
                f"本次释放空间：{format_size(freed_bytes)}\n"
                f"成功删除文件：{deleted_files:,} 个\n"
                f"占用跳过：{skipped_files:,} 项\n"
                f"删除失败：{failed_files:,} 项"
            )
            if reasons:
                msg += "\n\n失败详情：\n• " + "\n• ".join(reasons[:8])
            self.lbl_junk_result.setText(
                f"清理部分完成：释放 {format_size(freed_bytes)} · 删除 {deleted_files:,} 项 · 跳过 {skipped_files:,} 项 · 失败 {failed_files:,} 项"
                + (f"（{reasons[0]}）" if reasons else "")
            )
            self._set_junk_phase("result")
            self._wallpaper_push_log(f"C 盘清理存在 {failed_files} 项失败，已释放 {format_size(freed_bytes)}")
            QMessageBox.warning(self, title, msg)
        else:
            msg = f"C 盘清理完成！\n\n本次释放空间：{format_size(freed_bytes)}\n已清理文件数：{deleted_files:,} 个"
            if skipped_files:
                msg += f"\n\n占用跳过：{skipped_files:,} 项（程序正在使用，已安全保留）"
            self.lbl_junk_result.setText(
                f"清理完成：本次释放 {format_size(freed_bytes)} · 成功删除 {deleted_files:,} 项"
                + (f" · 占用跳过 {skipped_files:,} 项" if skipped_files else "")
            )
            self._set_junk_phase("result")
            self._wallpaper_push_log(f"C 盘深度清理完成：释放 {format_size(freed_bytes)}")
            QMessageBox.information(self, "C 盘清理完成", msg)

        if not self._is_quitting:
            self._schedule_sample(force_processes=False)

    def _start_large_scan(self) -> None:
        if self._large_scan_worker and self._large_scan_worker.isRunning():
            return
        self.btn_scan_large.setEnabled(False)
        self.lbl_large_status.setText("正在扫描 C 盘用户目录大文件...")
        self._large_scan_worker = LargeFileScanWorker(float(self.spin_large_mb.value()))
        self._large_scan_worker.progress.connect(self.lbl_large_status.setText)
        self._large_scan_worker.finished_scan.connect(self._on_large_scan_done)
        self._large_scan_worker.start()

    def _on_large_scan_done(self, items: List[LargeFileEntry]) -> None:
        self._large_files = items
        self.btn_scan_large.setEnabled(True)
        total_mb = sum(x.size_mb for x in items)
        self.lbl_large_status.setText(f"共找到 {len(items)} 个大文件，合计占用 {total_mb / 1024:.2f} GB")

        self.tbl_large.setRowCount(len(items))
        for r, item in enumerate(items):
            it0 = QTableWidgetItem(item.name)
            it0.setData(Qt.ItemDataRole.UserRole, item)
            self.tbl_large.setItem(r, 0, it0)
            self.tbl_large.setItem(r, 1, QTableWidgetItem(item.folder))
            sz_it = QTableWidgetItem(f"{item.size_mb:.1f} MB")
            sz_it.setForeground(QColor("#F87171") if item.size_mb >= 500 else QColor("#FBBF24"))
            self.tbl_large.setItem(r, 2, sz_it)
            self.tbl_large.setItem(r, 3, QTableWidgetItem(item.modified_str))
            self.tbl_large.setItem(r, 4, QTableWidgetItem(item.path))

    def _get_selected_large_file(self) -> Optional[LargeFileEntry]:
        row = self.tbl_large.currentRow()
        if row < 0:
            return None
        it = self.tbl_large.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _open_selected_large_file(self) -> None:
        entry = self._get_selected_large_file()
        if entry:
            open_in_explorer(entry.path)

    def _trash_selected_large_file(self) -> None:
        entry = self._get_selected_large_file()
        if not entry:
            QMessageBox.information(self, APP_NAME, "请先选中一个大文件。")
            return
        ans = QMessageBox.question(
            self,
            "确认移入回收站",
            f"确定要将以下大文件移入回收站吗？（可在回收站还原）\n\n{entry.name}\n大小：{entry.size_mb:.1f} MB\n路径：{entry.path}",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if move_to_recycle_bin(entry.path):
            QMessageBox.information(self, "操作成功", f"已将「{entry.name}」安全移入回收站。")
            self._start_large_scan()
        else:
            QMessageBox.warning(self, "操作失败", "移入回收站失败，文件可能正被占用或权限不足。")

    # ================= 星舰锁屏壁纸逻辑 ================= #

    def _get_wallpaper_params(self) -> Tuple[str, str, int, bool]:
        theme_key = self.cmb_wall_theme.currentData() or "starfleet_cyan"
        style_key = self.cmb_wall_style.currentData() or "minimal_horizon"
        fps = int(self.cmb_wall_fps.currentData() or 20)
        pause_fs = self.chk_wall_pause.isChecked()
        return theme_key, style_key, fps, pause_fs

    # ================= 触发式按需动态壁纸管理（未开启零加载零开销） ================= #

    def _is_wallpaper_attached(self) -> bool:
        return bool(self.wallpaper_host is not None and getattr(self.wallpaper_host, "attached", False))

    def _wallpaper_push_log(self, msg: str) -> None:
        if self._is_wallpaper_attached() and self.wallpaper_host is not None:
            self.wallpaper_host.push_log(msg)

    def _ensure_wallpaper_host(self) -> Any:
        if self.wallpaper_host is None:
            from ui.starship_wallpaper import LockscreenOverlayHost
            self.wallpaper_host = LockscreenOverlayHost()
        return self.wallpaper_host

    def _ensure_wallpaper_preview(self) -> Any:
        if self.wallpaper_preview is None:
            from ui.starship_wallpaper import StarshipTelemetryCanvas
            self._wall_placeholder.setVisible(False)
            self.wallpaper_preview = StarshipTelemetryCanvas(preview_mode=True)
            self.wallpaper_preview.setMinimumHeight(370)
            self._wall_preview_layout.addWidget(self.wallpaper_preview, 1)
        return self.wallpaper_preview

    def _release_wallpaper_preview(self) -> None:
        if self.wallpaper_preview is not None:
            try:
                self.wallpaper_preview.stop_timers()
                self._wall_preview_layout.removeWidget(self.wallpaper_preview)
                self.wallpaper_preview.deleteLater()
            except Exception:
                pass
            self.wallpaper_preview = None
        if hasattr(self, "_wall_placeholder"):
            self._wall_placeholder.setVisible(True)

    def _on_load_wallpaper_preview_clicked(self) -> None:
        self._ensure_wallpaper_preview()
        self._sync_wallpaper_preview()

    def _sync_wallpaper_preview(self) -> None:
        if self.wallpaper_preview is None:
            return
        theme_key, style_key, _, _ = self._get_wallpaper_params()
        self.wallpaper_preview.set_theme(theme_key)
        self.wallpaper_preview.set_style(style_key)
        self.wallpaper_preview.update_telemetry(
            self._latest_snapshot,
            self._latest_groups,
            self.suppression_guard.total_intercepted,
            self.game_mgr.active,
        )
        if self._latest_gpu is not None:
            self.wallpaper_preview.update_gpu_telemetry(self._gpu_to_dict(self._latest_gpu))

    def _on_wallpaper_settings_changed(self) -> None:
        theme_key, style_key, fps, pause_fs = self._get_wallpaper_params()
        self.cfg["wallpaper_theme"] = theme_key
        self.cfg["wallpaper_style"] = style_key
        self.cfg["wallpaper_layout"] = "center"
        self.cfg["wallpaper_fps"] = fps
        self.cfg["wallpaper_pause_fullscreen"] = pause_fs
        save_config(self.cfg)

        self._sync_wallpaper_preview()
        if self._is_wallpaper_attached() and self.wallpaper_host is not None:
            self.wallpaper_host.update_settings(theme_key, style_key, fps, pause_fs)
        if self._fullscreen_preview is not None and self._fullscreen_preview.isVisible():
            self._fullscreen_preview.canvas.set_theme(theme_key)
            self._fullscreen_preview.canvas.set_style(style_key)
            self._fullscreen_preview.canvas.set_fps(fps)

    def _apply_windows_lockscreen_wallpaper(self) -> None:
        """离屏渲染当前选中款式与配色的高清居中星舰图，并调用 Windows 原生 WinRT 接口设为系统锁屏壁纸。"""
        from ui.starship_wallpaper import apply_windows_lockscreen_image, render_lockscreen_wallpaper_png

        theme_key, style_key, _, _ = self._get_wallpaper_params()
        gpu_dict = self._gpu_to_dict(self._latest_gpu) if self._latest_gpu is not None else None

        self.btn_wall_toggle.setEnabled(False)
        self.btn_wall_toggle.setText("正在生成并应用锁屏...")
        QApplication.processEvents()

        ok_render, img_or_err = render_lockscreen_wallpaper_png(
            theme_key=theme_key,
            style_key=style_key,
            snap=self._latest_snapshot,
            groups=self._latest_groups,
            gpu_info=gpu_dict,
            intercept_count=self.suppression_guard.total_intercepted,
            game_mode=self.game_mgr.active,
        )
        if not ok_render:
            self.btn_wall_toggle.setEnabled(True)
            self.btn_wall_toggle.setText("设为 Windows 锁屏壁纸")
            QMessageBox.warning(self, "锁屏壁纸生成失败", img_or_err)
            return

        class _LockscreenApplyWorker(QThread):
            done = Signal(bool, str)

            def __init__(self, path: str, parent=None) -> None:
                super().__init__(parent)
                self._path = path

            def run(self) -> None:
                ok, msg = apply_windows_lockscreen_image(self._path)
                self.done.emit(ok, msg)

        w = _LockscreenApplyWorker(img_or_err, self)
        self._lockscreen_worker = w

        def _on_done(ok: bool, msg: str) -> None:
            self.btn_wall_toggle.setEnabled(True)
            self.btn_wall_toggle.setText("设为 Windows 锁屏壁纸")
            if ok:
                self.tray.showMessage("星舰锁屏壁纸已更新", "已设为 Windows 锁屏壁纸，按 Win + L 即可查看。", QSystemTrayIcon.MessageIcon.Information, 3200)
                QMessageBox.information(self, "星舰锁屏壁纸已应用", msg)
            else:
                QMessageBox.warning(self, "锁屏壁纸应用提示", msg)

        w.done.connect(_on_done)
        w.start()

    def _open_system_lockscreen_settings(self) -> None:
        from ui.starship_wallpaper import open_windows_lockscreen_settings
        ok, msg = open_windows_lockscreen_settings()
        if not ok:
            QMessageBox.warning(self, "打开设置失败", msg)

    def _toggle_wallpaper(self) -> None:
        self._set_wallpaper_enabled(not self._is_wallpaper_attached(), silent=False)

    def _set_wallpaper_enabled(self, enable: bool, silent: bool = False) -> None:
        if enable:
            host = self._ensure_wallpaper_host()
            theme_key, layout_mode, fps, pause_fs = self._get_wallpaper_params()
            ok, msg = host.start(theme_key, layout_mode, fps, pause_fs)
            if ok:
                host.update_telemetry(
                    self._latest_snapshot,
                    self._latest_groups,
                    self.suppression_guard.total_intercepted,
                    self.game_mgr.active,
                )
                if self._latest_gpu is not None:
                    host.update_gpu_telemetry(self._gpu_to_dict(self._latest_gpu))
                self._refresh_wallpaper_buttons(True)
                if not silent:
                    self.tray.showMessage("星舰动态锁屏已启动", msg, QSystemTrayIcon.MessageIcon.Information, 2600)
            else:
                self._refresh_wallpaper_buttons(False)
                if not silent:
                    QMessageBox.warning(self, "动态锁屏启动提示", msg)
        else:
            if self.wallpaper_host is not None:
                self.wallpaper_host.stop()
                self.wallpaper_host = None
            self._refresh_wallpaper_buttons(False)
            if not silent:
                self.tray.showMessage("星舰动态锁屏已退出", "已释放锁屏渲染资源。", QSystemTrayIcon.MessageIcon.Information, 2200)

    def _refresh_wallpaper_buttons(self, active: bool) -> None:
        self.btn_top_wallpaper.setText("动态锁屏中" if active else " 锁屏壁纸")
        self.btn_top_wallpaper.setProperty("active", active)
        self.btn_top_wallpaper.style().unpolish(self.btn_top_wallpaper)
        self.btn_top_wallpaper.style().polish(self.btn_top_wallpaper)

        self.act_tray_wall.setText("退出星舰动态锁屏" if active else "启动星舰动态锁屏")

    def _open_fullscreen_preview(self) -> None:
        from ui.starship_wallpaper import FullscreenPreviewWindow
        theme_key, layout_mode, fps, _ = self._get_wallpaper_params()
        if self._fullscreen_preview is not None:
            try:
                self._fullscreen_preview.close()
            except Exception:
                pass
        prev = FullscreenPreviewWindow(theme_key, layout_mode, fps)
        prev.canvas.update_telemetry(
            self._latest_snapshot,
            self._latest_groups,
            self.suppression_guard.total_intercepted,
            self.game_mgr.active,
        )
        if self._latest_gpu is not None:
            prev.canvas.update_gpu_telemetry(self._gpu_to_dict(self._latest_gpu))
        prev.showFullScreen()
        self._fullscreen_preview = prev

    # ================= 开机启动管理逻辑 ================= #

    def _refresh_startup_table(self) -> None:
        self._startup_items = list_startup_items()
        self.tbl_startup.setRowCount(len(self._startup_items))
        high_cnt = 0
        for r, item in enumerate(self._startup_items):
            if item.enabled and item.impact == "高耗":
                high_cnt += 1
            it0 = QTableWidgetItem(item.name)
            it0.setData(Qt.ItemDataRole.UserRole, item)
            self.tbl_startup.setItem(r, 0, it0)

            st_it = QTableWidgetItem("已启用" if item.enabled else "已禁用")
            st_it.setForeground(QColor("#34D399") if item.enabled else QColor("#64748B"))
            self.tbl_startup.setItem(r, 1, st_it)

            imp_it = QTableWidgetItem(item.impact)
            if item.impact == "高耗":
                imp_it.setForeground(QColor("#F87171"))
            elif item.impact == "中":
                imp_it.setForeground(QColor("#FBBF24"))
            else:
                imp_it.setForeground(QColor("#94A3B8"))
            self.tbl_startup.setItem(r, 2, imp_it)

            self.tbl_startup.setItem(r, 3, QTableWidgetItem(item.scope))
            self.tbl_startup.setItem(r, 4, QTableWidgetItem(item.command))

        self.lbl_startup_stat.setText(
            f"共检测到 {len(self._startup_items)} 项开机启动项，其中 {high_cnt} 项处于启用状态且属于高耗资源软件"
        )

    def _toggle_selected_startup(self) -> None:
        row = self.tbl_startup.currentRow()
        if row < 0:
            QMessageBox.information(self, APP_NAME, "请先在列表中选中一个开机启动项。")
            return
        item: StartupItem = self.tbl_startup.item(row, 0).data(Qt.ItemDataRole.UserRole)
        ok, msg = toggle_startup_item(item)
        if ok:
            QMessageBox.information(self, "启动项已更新", msg)
            self._refresh_startup_table()
        else:
            if "管理员" in msg and not self._is_admin:
                ans = QMessageBox.question(self, "需要管理员权限", f"{msg}\n\n是否立即以管理员身份重启轻盾管家？")
                if ans == QMessageBox.StandardButton.Yes:
                    self._request_admin_elevation()
                    return
            QMessageBox.warning(self, "操作未完成", msg)

    # ================= 独立显卡监控开关与设备驱动体检 ================= #

    @staticmethod
    def _gpu_to_dict(gpu: GpuSnapshot) -> Dict[str, object]:
        return {
            "available": gpu.available,
            "name": gpu.name,
            "gpu_util": gpu.gpu_util,
            "mem_used_mb": gpu.mem_used_mb,
            "mem_total_mb": gpu.mem_total_mb,
            "temp_c": gpu.temp_c,
            "power_w": gpu.power_w,
            "pstate": gpu.pstate,
            "process_names": [p.name for p in gpu.processes],
        }

    def _start_gpu_query(self, include_adapters: bool = False) -> None:
        if self._is_quitting:
            return
        if self._gpu_worker and self._gpu_worker.isRunning():
            return
        self._gpu_worker = GpuQueryWorker(include_adapters=include_adapters)
        self._gpu_worker.finished_gpu.connect(self._on_gpu_ready)
        self._gpu_worker.start()

    def _on_gpu_ready(self, gpu: GpuSnapshot) -> None:
        if self._is_quitting:
            return
        self._latest_gpu = gpu
        gpu_dict = self._gpu_to_dict(gpu)

        # 实时同步给首页控制台与游戏模式页 GPU 指标条（仅对应页可见时刷新，避免后台无效重绘）
        main_vis = self.isVisible() and not self.isMinimized()
        cur_idx = self.stack.currentIndex()
        if main_vis and cur_idx == 4:
            self._refresh_game_mode_gpu_banner()
        if main_vis and cur_idx == 0 and self._replay_index < 0:
            self._render_dashboard_view()

        # 按需同步给已激活的动态壁纸与预览画布
        if self._is_wallpaper_attached() and self.wallpaper_host is not None:
            self.wallpaper_host.update_gpu_telemetry(gpu_dict)
        if self._fullscreen_preview is not None and self._fullscreen_preview.isVisible():
            self._fullscreen_preview.canvas.update_gpu_telemetry(gpu_dict)
        if self.wallpaper_preview is not None and main_vis and cur_idx == 6:
            self.wallpaper_preview.update_gpu_telemetry(gpu_dict)

        # 非硬件页直接返回，避免每 4 秒后台重写显卡进程表与标签
        if not (main_vis and cur_idx == 8) and not gpu.adapters:
            return

        # 更新硬件与驱动页
        if gpu.available:
            self.lbl_gpu_name.setText(gpu.name)
            adapter_note = ""
            if gpu.adapters:
                names = [a.name for a in gpu.adapters]
                adapter_note = "已检测到显示适配器：" + " · ".join(names)
            else:
                adapter_note = "实时监测 NVIDIA 独立显卡核心状态、显存占用与正在调用独显的程序"
            self.lbl_gpu_sub.setText(adapter_note)

            self.lbl_gpu_badge.setText(gpu.active_state)
            if gpu.active_state == "高性能运行中":
                b_col, b_bg = "#34D399", "rgba(52, 211, 153, 0.14)"
            elif gpu.active_state == "活跃待命中":
                b_col, b_bg = "#38BDF8", "rgba(56, 189, 248, 0.14)"
            else:
                b_col, b_bg = "#FBBF24", "rgba(251, 191, 36, 0.14)"
            self.lbl_gpu_badge.setStyleSheet(
                f"color: {b_col}; background-color: {b_bg}; "
                f"border: 1px solid {b_col}; border-radius: 12px; "
                f"padding: 5px 14px; font-weight: 700; font-size: 12px;"
            )

            self._gpu_metric_labels["util"].setText(f"{gpu.gpu_util:.0f}%")
            self._gpu_metric_labels["vram"].setText(
                f"{gpu.mem_used_mb / 1024:.2f} / {gpu.mem_total_mb / 1024:.1f} GB"
            )
            self._gpu_metric_labels["temp"].setText(f"{gpu.temp_c:.0f}°C  ·  {gpu.power_w:.1f} W")
            self._gpu_metric_labels["pstate"].setText(gpu.pstate)

            # 更新正在调用独显的进程表
            self.tbl_gpu_procs.setRowCount(len(gpu.processes))
            for r, gp in enumerate(gpu.processes):
                it0 = QTableWidgetItem(gp.name)
                it0.setData(Qt.ItemDataRole.UserRole, gp)
                self.tbl_gpu_procs.setItem(r, 0, it0)
                self.tbl_gpu_procs.setItem(r, 1, QTableWidgetItem(str(gp.pid)))
                mem_txt = f"{gp.used_mem_mb:.0f} MB" if gp.used_mem_mb is not None else "系统托管"
                self.tbl_gpu_procs.setItem(r, 2, QTableWidgetItem(mem_txt))
                self.tbl_gpu_procs.setItem(r, 3, QTableWidgetItem(gp.exe_path))
            self.lbl_gpu_proc_count.setText(f"当前调用独显的进程：{len(gpu.processes)} 个")
        else:
            self.lbl_gpu_name.setText("未检测到活跃 NVIDIA 独立显卡")
            self.lbl_gpu_sub.setText(gpu.error or "当前设备可能使用核显或未安装 NVIDIA 驱动")
            self.lbl_gpu_badge.setText("未激活")

    def _refresh_gpu_prefs_table(self) -> None:
        self._latest_gpu_prefs = list_gpu_app_preferences()
        self.tbl_gpu_prefs.setRowCount(len(self._latest_gpu_prefs))
        for r, pref in enumerate(self._latest_gpu_prefs):
            it0 = QTableWidgetItem(pref.app_name)
            it0.setData(Qt.ItemDataRole.UserRole, pref)
            self.tbl_gpu_prefs.setItem(r, 0, it0)

            if pref.mode == 2:
                m_txt, m_col = "强制独立显卡（高性能）", "#34D399"
            elif pref.mode == 1:
                m_txt, m_col = "节能模式", "#FBBF24"
            else:
                m_txt, m_col = "系统默认", "#94A3B8"
            it1 = QTableWidgetItem(m_txt)
            it1.setForeground(QColor(m_col))
            self.tbl_gpu_prefs.setItem(r, 1, it1)
            self.tbl_gpu_prefs.setItem(r, 2, QTableWidgetItem(pref.exe_path))

    def _pick_app_force_gpu(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择需要强制使用独立显卡的程序 (.exe)",
            "",
            "可执行程序 (*.exe)",
        )
        if not path:
            return
        ok, msg = set_gpu_app_preference(path, 2)
        if ok:
            self._refresh_gpu_prefs_table()
            QMessageBox.information(self, "独显高性能已设置", msg)
        else:
            QMessageBox.warning(self, "设置失败", msg)

    def _lock_selected_gpu_proc(self) -> None:
        row = self.tbl_gpu_procs.currentRow()
        if row < 0:
            QMessageBox.information(self, APP_NAME, "请先在列表中选中一个进程。")
            return
        gp = self.tbl_gpu_procs.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if not gp or not gp.exe_path:
            QMessageBox.warning(self, APP_NAME, "该进程缺少有效文件路径，无法写入图形首选项。")
            return
        ok, msg = set_gpu_app_preference(gp.exe_path, 2)
        if ok:
            self._refresh_gpu_prefs_table()
            QMessageBox.information(self, "独显高性能已锁定", msg)
        else:
            QMessageBox.warning(self, "设置失败", msg)

    def _change_selected_gpu_pref(self, mode: int) -> None:
        row = self.tbl_gpu_prefs.currentRow()
        if row < 0:
            QMessageBox.information(self, APP_NAME, "请先在规则列表中选中一个程序。")
            return
        pref: GpuAppPreference = self.tbl_gpu_prefs.item(row, 0).data(Qt.ItemDataRole.UserRole)
        ok, msg = set_gpu_app_preference(pref.exe_path, mode)
        if ok:
            self._refresh_gpu_prefs_table()
            self._refresh_gpu_candidates_table()
            QMessageBox.information(self, "GPU 策略已更新", msg)
        else:
            QMessageBox.warning(self, "操作失败", msg)

    def _refresh_gpu_all(self) -> None:
        self._start_gpu_query(include_adapters=True)
        self._refresh_gpu_prefs_table()
        self._refresh_gpu_candidates_table()

    def _refresh_gpu_candidates_table(self) -> None:
        self._latest_gpu_candidates = discover_gpu_candidate_apps(self._latest_gpu)
        self.tbl_gpu_candidates.setRowCount(len(self._latest_gpu_candidates))
        unlocked_cnt = 0
        for r, cand in enumerate(self._latest_gpu_candidates):
            it0 = QTableWidgetItem(cand.app_name)
            it0.setData(Qt.ItemDataRole.UserRole, cand)
            self.tbl_gpu_candidates.setItem(r, 0, it0)
            self.tbl_gpu_candidates.setItem(r, 1, QTableWidgetItem(cand.category))

            if cand.pref_mode == 2:
                st_txt, st_col = "已锁定独显高性能", "#34D399"
            else:
                unlocked_cnt += 1
                st_txt = "未锁定（建议开启）" if not cand.currently_on_gpu else "运行中·未锁定高性能"
                st_col = "#FBBF24"
            st_it = QTableWidgetItem(st_txt)
            st_it.setForeground(QColor(st_col))
            self.tbl_gpu_candidates.setItem(r, 2, st_it)
            self.tbl_gpu_candidates.setItem(r, 3, QTableWidgetItem(cand.reason))
            self.tbl_gpu_candidates.setItem(r, 4, QTableWidgetItem(cand.exe_path))

        self.lbl_gpu_cand_stat.setText(
            f"共识别 {len(self._latest_gpu_candidates)} 个吃显卡/图形渲染软件，其中 {unlocked_cnt} 个尚未锁定独显高性能"
        )

    def _lock_selected_candidate_app(self) -> None:
        row = self.tbl_gpu_candidates.currentRow()
        if row < 0:
            QMessageBox.information(self, APP_NAME, "请先在列表中选中一个软件。")
            return
        cand: GpuCandidateApp = self.tbl_gpu_candidates.item(row, 0).data(Qt.ItemDataRole.UserRole)
        ok, msg = set_gpu_app_preference(cand.exe_path, 2)
        if ok:
            self._refresh_gpu_prefs_table()
            self._refresh_gpu_candidates_table()
            QMessageBox.information(self, "独显高性能已开启", msg)
        else:
            QMessageBox.warning(self, "设置失败", msg)

    def _boost_all_candidate_apps(self) -> None:
        self._refresh_gpu_candidates_table()
        targets = [c for c in self._latest_gpu_candidates if c.pref_mode != 2]
        if not targets:
            QMessageBox.information(
                self,
                "全员独显加速",
                "当前识别到的所有图形/浏览器/视频/游戏软件都已经锁定为「独立显卡高性能」，无需重复设置。",
            )
            return
        names = "、".join(c.app_name for c in targets[:10])
        if len(targets) > 10:
            names += f" 等共 {len(targets)} 个软件"
        ans = QMessageBox.question(
            self,
            "一键开启全员独显加速（体验优先）",
            f"以下软件开启独立显卡高性能后可显著提升界面与渲染流畅度：\n\n{names}\n\n"
            "将通过 Windows 官方图形首选项（UserGpuPreferences）全部设为「高性能独立显卡」，"
            "不改动硬件驱动，随时可在下方规则列表一键恢复默认。\n是否立即生效？",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        ok_cnt, fail_cnt = batch_set_gpu_high_performance([c.exe_path for c in targets])
        self._refresh_gpu_prefs_table()
        self._refresh_gpu_candidates_table()
        msg = f"已成功将 {ok_cnt} 个软件锁定为「独立显卡高性能」（重启对应软件后生效）。"
        if fail_cnt:
            msg += f"\n另有 {fail_cnt} 个路径不可访问已跳过。"
        QMessageBox.information(self, "全员独显加速完成", msg)

    def _set_driver_feedback(self, text: str, level: str = "info", url: str = "") -> None:
        colors = {
            "info": "#94A3B8",
            "ok": "#34D399",
            "warn": "#FBBF24",
            "error": "#F87171",
            "active": "#38BDF8",
        }
        col = colors.get(level, "#94A3B8")
        if hasattr(self, "lbl_driver_action_feedback"):
            self.lbl_driver_action_feedback.setText(text)
            self.lbl_driver_action_feedback.setStyleSheet(
                f"color: {col}; font-size: 11.5px; font-weight: 600; background: transparent;"
            )
        self._last_feedback_url = (url or "").strip()
        if hasattr(self, "btn_copy_last_url"):
            self.btn_copy_last_url.setVisible(bool(self._last_feedback_url))

    def _copy_text_to_clipboard(self, text: str, label: str = "内容") -> None:
        if not text:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        self._set_driver_feedback(f"已复制{label}到剪贴板：{text[:90]}", level="ok")

    def _copy_last_feedback_url(self) -> None:
        if self._last_feedback_url:
            self._copy_text_to_clipboard(self._last_feedback_url, "链接")

    def _record_and_open_url(
        self,
        url: str,
        target_label: str,
        link_type_label: str = "",
        device_name: str = "",
    ) -> Tuple[bool, str]:
        ok, msg = open_url_detailed(url, link_type_label)
        self._last_driver_open_action = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "target_label": target_label,
            "device_name": device_name,
            "link_type": link_type_label,
            "url": url,
            "ok": ok,
            "message": msg,
        }
        if ok:
            self._set_driver_feedback(f"「{target_label}」{msg}", level="active", url=url)
        else:
            self._set_driver_feedback(f"打开「{target_label}」失败：{msg}", level="error", url=url)
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("浏览器打开失败")
            box.setText(f"无法打开「{target_label}」（{link_type_label or '链接'}）：\n{msg}\n\n链接地址：{url}")
            btn_copy = box.addButton("复制链接", QMessageBox.ButtonRole.ActionRole)
            box.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() == btn_copy:
                self._copy_text_to_clipboard(url, "链接")
        return ok, msg

    def _open_board_support_page(self) -> None:
        url = self._board_support_url
        if not url:
            self._set_driver_feedback("暂无主板支持页链接，请先点击「扫描设备驱动」。", level="warn")
            return
        s = self._latest_driver_summary or {}
        prod = str(s.get("board_product") or "本机主板")
        ver = str(s.get("board_version") or "")
        match_st = str(s.get("board_match_status") or "fallback")
        ltype = str(s.get("board_url_type_label") or "官方支持页")
        note = str(s.get("board_note") or "")
        if match_st != "exact" and note:
            ans = QMessageBox.question(
                self,
                "核对主板版本后打开",
                f"检测到主板：{prod} {ver}\n\n{note}\n\n链接类型：{ltype}\n目标地址：{url}\n\n是否继续请求浏览器打开？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._record_and_open_url(url, f"{prod} {ver}".strip(), ltype, device_name=f"主板 {prod} {ver}".strip())

    def _open_device_manager_with_feedback(self) -> None:
        ok, msg = open_device_manager_detailed()
        self._set_driver_feedback(msg, level="active" if ok else "error")
        if not ok:
            QMessageBox.warning(self, "打开设备管理器失败", msg)

    def _open_windows_update_with_feedback(self) -> None:
        ok, msg = open_windows_update_detailed()
        self._set_driver_feedback(msg, level="active" if ok else "error")
        if not ok:
            QMessageBox.warning(self, "打开 Windows 更新失败", msg)

    def _start_vendor_tool_probe(self) -> None:
        if self._is_quitting:
            return
        if self._tool_probe_worker and self._tool_probe_worker.isRunning():
            return
        self._tool_probe_worker = VendorToolProbeWorker()
        self._tool_probe_worker.finished_tools.connect(self._on_vendor_tool_probe_done)
        self._tool_probe_worker.start()

    def _on_vendor_tool_probe_done(self, tools: Dict[str, VendorToolStatus]) -> None:
        if self._is_quitting:
            return
        self._vendor_tools = dict(tools or {})
        intel = self._vendor_tools.get("intel_dsa")
        nv = self._vendor_tools.get("nvidia_app")

        if intel and intel.installed:
            self.btn_winget_intel.setText("打开 Intel 助手")
            ver_s = f" v{intel.version}" if intel.version else ""
            svc_s = "服务运行中" if intel.service_running else "服务未运行"
            self.btn_winget_intel.setToolTip(
                f"已安装 Intel 驱动与支持助手{ver_s}（{svc_s}）。注意：DSA 不提供主板芯片组 INF 驱动。"
            )
        else:
            self.btn_winget_intel.setText("获取 Intel 助手")
            self.btn_winget_intel.setToolTip(
                "未检测到本机安装 Intel 驱动与支持助手（DSA 不提供主板芯片组驱动，芯片组请走主板支持页）。"
            )

        if nv and nv.installed:
            self.btn_winget_nv.setText("打开 NVIDIA App")
            ver_s = f" v{nv.version}" if nv.version else ""
            self.btn_winget_nv.setToolTip(f"本机已安装 NVIDIA App{ver_s}，点击直接打开，无需重复安装。")
        else:
            self.btn_winget_nv.setText("获取 NVIDIA App")
            self.btn_winget_nv.setToolTip("本机未检测到 NVIDIA App，点击核对软件源或前往官网获取。")

        status_parts = []
        if intel:
            status_parts.append(
                f"Intel 助手：已安装({intel.version or '已检'})" if intel.installed else "Intel 助手：未安装"
            )
        if nv:
            status_parts.append(
                f"NVIDIA App：已安装({nv.version or '已检'})" if nv.installed else "NVIDIA App：未安装"
            )
        if status_parts and hasattr(self, "lbl_driver_action_feedback"):
            if "正在后台探测" in self.lbl_driver_action_feedback.text():
                self._set_driver_feedback("本机工具探测：" + " · ".join(status_parts), level="info")

    def _handle_vendor_tool_button(self, tool_key: str) -> None:
        tool = self._vendor_tools.get(tool_key)
        if tool is None:
            tool = detect_all_vendor_tools().get(tool_key)
            if tool:
                self._vendor_tools[tool_key] = tool
        if tool and tool.installed:
            ok, msg = launch_vendor_tool(tool)
            self._set_driver_feedback(msg, level="active" if ok else "error", url=tool.official_url if not ok else "")
            if not ok:
                QMessageBox.warning(self, f"打开 {tool.display_name} 失败", msg)
            return
        if not tool:
            return
        self._start_winget_install(tool.winget_id, tool.display_name, tool.official_url)

    def _start_driver_scan(self, is_recheck: bool = False) -> None:
        if self._is_quitting:
            return
        if self._driver_worker and self._driver_worker.isRunning():
            return
        if is_recheck and self._latest_drivers:
            self._driver_recheck_baseline = list(self._latest_drivers)
        self.btn_scan_drivers.setEnabled(False)
        self.btn_recheck_drivers.setEnabled(False)
        self.btn_check_wua.setEnabled(False)
        self.btn_scan_drivers.setText("复查中..." if is_recheck else "正在扫描...")
        self.lbl_driver_summary.setText(
            "正在按同一设备实例复扫错误码与驱动版本..." if is_recheck else "正在后台检查主板版本、异常设备与签名驱动..."
        )
        self.lbl_driver_summary.setStyleSheet("color: #38BDF8; font-size: 12px; font-weight: 600; background: transparent;")
        self._driver_worker = DriverScanWorker(is_recheck=is_recheck)
        self._driver_worker.finished_drivers.connect(self._on_driver_scan_done)
        self._driver_worker.start()

    def _format_driver_summary_banner(self, summary: Dict[str, Any]) -> Tuple[str, str]:
        scan_st = str(summary.get("scan_status") or "ok")
        scan_t = str(summary.get("scan_time") or "")
        miss = int(summary.get("missing_driver_count", 0) or 0)
        other = int(summary.get("other_error_count", 0) or 0)
        ok_cnt = int(summary.get("ok", 0) or 0)
        upd_checked = bool(summary.get("update_checked", False))
        upd_cnt = int(summary.get("update_available_count", 0) or 0)
        upd_src = str(summary.get("update_source") or "")
        upd_text = (
            f"有匹配更新 {upd_cnt}（{upd_src}）"
            if (upd_checked and upd_cnt > 0)
            else (f"未发现匹配更新（{upd_src}）" if upd_checked else "更新未检查")
        )

        if scan_st == "failed":
            err = str(summary.get("scan_error") or "扫描失败")
            return f"扫描失败：{err}", "#F87171"
        if scan_st == "empty":
            err = str(summary.get("scan_error") or "未获取到任何设备记录，不能判定为正常。")
            return f"空结果警告：{err}", "#FBBF24"

        prefix = "部分扫描完成 · " if scan_st == "partial" else ""
        base = f"{prefix}缺驱动 {miss} · 其他异常 {other} · {upd_text} · 正常 {ok_cnt}"
        if scan_t:
            base += f"（{scan_t}）"
        if scan_st == "partial" and summary.get("scan_error"):
            base += f" · 注意：{summary['scan_error']}"
        if miss > 0:
            return base, "#F87171"
        if other > 0 or scan_st == "partial":
            return base, "#FBBF24"
        return base, "#34D399"

    def _on_driver_scan_done(self, items: List[DriverItem], summary: Dict[str, Any], is_recheck: bool = False) -> None:
        self.btn_scan_drivers.setEnabled(True)
        self.btn_scan_drivers.setText("扫描设备驱动")
        if self._is_quitting:
            return

        scan_st = str(summary.get("scan_status") or "ok")
        if scan_st in ("failed", "empty"):
            # 失败或空结果时：严禁显示“全部正常”，保留上次有效结果并注明时间
            prev_time = str(self._latest_driver_summary.get("scan_time") or "")
            err_msg = str(summary.get("scan_error") or "扫描未返回有效设备")
            if self._latest_drivers and prev_time:
                self.lbl_driver_summary.setText(
                    f"{'扫描失败' if scan_st == 'failed' else '扫描结果为空'}：{err_msg}（当前保留 {prev_time} 的上次结果）"
                )
            else:
                self.lbl_driver_summary.setText(
                    f"{'扫描失败' if scan_st == 'failed' else '扫描结果为空'}：{err_msg}"
                )
            self.lbl_driver_summary.setStyleSheet("color: #F87171; font-size: 12px; font-weight: 600; background: transparent;")
            self.btn_recheck_drivers.setEnabled(bool(self._latest_drivers))
            self.btn_check_wua.setEnabled(bool(self._latest_drivers))
            if is_recheck:
                self._last_driver_recheck = compare_driver_recheck(
                    self._driver_recheck_baseline, [], after_scan_status=scan_st
                )
                self._set_driver_feedback(self._last_driver_recheck["summary"], level="error")
            return

        self._latest_drivers = items
        self._latest_driver_summary = dict(summary)
        self.btn_recheck_drivers.setEnabled(bool(items))
        self.btn_check_wua.setEnabled(bool(items))
        if hasattr(self, "btn_auto_install_drivers"):
            miss_cnt = int(summary.get("missing_driver_count") or 0)
            self.btn_auto_install_drivers.setEnabled(miss_cnt > 0)
            self.btn_auto_install_drivers.setText(f"自动补齐 {miss_cnt} 个缺失驱动" if miss_cnt > 0 else "暂无缺失驱动")

        self._board_support_url = str(summary.get("board_url") or "")
        board_prod = str(summary.get("board_product") or "未知主板")
        board_ver = str(summary.get("board_version") or "")
        board_mfg = str(summary.get("board_mfg") or "")
        board_os = str(summary.get("board_os") or "")
        url_type_lbl = str(summary.get("board_url_type_label") or "支持页")
        match_st = str(summary.get("board_match_status") or "fallback")
        ver_str = f" {board_ver}" if board_ver else "（未读到版本号）"
        match_tag = "精确匹配" if match_st == "exact" else ("需核对版本" if match_st == "candidate" else "通用入口")

        self.btn_board_site.setEnabled(bool(self._board_support_url))
        self.btn_board_site.setText(f"主板{url_type_lbl}")
        self.btn_board_site.setToolTip(str(summary.get("board_note") or self._board_support_url))
        self.lbl_board_info.setText(
            f"主板：{board_prod}{ver_str} ({board_mfg}) · {board_os or 'Windows'} · {match_tag}（{url_type_lbl}）"
        )

        banner_text, banner_color = self._format_driver_summary_banner(self._latest_driver_summary)
        self.lbl_driver_summary.setText(banner_text)
        self.lbl_driver_summary.setStyleSheet(
            f"color: {banner_color}; font-size: 12px; font-weight: 600; background: transparent;"
        )

        self._render_drivers_table()

        if is_recheck and self._driver_recheck_baseline:
            target_inst = self._selected_driver_item.instance_id if self._selected_driver_item else None
            recheck = compare_driver_recheck(
                self._driver_recheck_baseline,
                items,
                after_scan_status=scan_st,
                target_instance_id=None,
            )
            self._last_driver_recheck = recheck
            lvl = "ok" if recheck["status"] in ("fixed", "partial_fixed") else ("warn" if recheck["status"] == "reboot_required" else "info")
            self._set_driver_feedback(recheck["summary"], level=lvl)

    def _render_drivers_table(self) -> None:
        if not hasattr(self, "tbl_drivers"):
            return
        flt = str(self.cmb_driver_filter.currentData() or "default") if hasattr(self, "cmb_driver_filter") else "default"
        if flt == "missing_driver":
            rows = [x for x in self._latest_drivers if x.device_status_category == "missing_driver"]
        elif flt == "device_error":
            rows = [x for x in self._latest_drivers if x.device_status_category == "device_error"]
        elif flt == "update_available":
            rows = [x for x in self._latest_drivers if x.update_status == "update_available"]
        else:
            # default 与 all 均按 缺驱动 -> 其他异常 -> 正常 排序展示
            rows = list(self._latest_drivers)

        prev_inst = self._selected_driver_item.instance_id if self._selected_driver_item else ""
        self.tbl_drivers.setRowCount(len(rows))
        restored_row = -1
        for r, item in enumerate(rows):
            it0 = QTableWidgetItem(item.device_name)
            it0.setData(Qt.ItemDataRole.UserRole, item)
            it0.setToolTip(f"{item.device_name}\n硬件 ID：{item.hardware_id or '--'}\n实例：{item.instance_id or '--'}")
            self.tbl_drivers.setItem(r, 0, it0)

            st_it = QTableWidgetItem(item.short_status)
            st_it.setToolTip(item.status_label)
            if item.device_status_category == "missing_driver":
                st_it.setForeground(QColor("#F87171"))
            elif item.device_status_category == "device_error":
                st_it.setForeground(QColor("#FBBF24"))
            else:
                st_it.setForeground(QColor("#34D399"))
            self.tbl_drivers.setItem(r, 1, st_it)

            up_it = QTableWidgetItem(item.update_status_label)
            up_it.setToolTip(
                f"{item.update_status_label}"
                + (f" · 来源：{item.update_source} ({item.update_checked_at})" if item.update_source else "")
                + (f"\n候选：{item.update_candidate}" if item.update_candidate else "")
            )
            if item.update_status == "update_available":
                up_it.setForeground(QColor("#38BDF8"))
            elif item.update_status == "check_failed":
                up_it.setForeground(QColor("#FBBF24"))
            else:
                up_it.setForeground(QColor("#94A3B8"))
            self.tbl_drivers.setItem(r, 2, up_it)

            src_short = item.link_type_label if item.download_url else "无外部链接"
            dl_it = QTableWidgetItem(src_short)
            dl_it.setToolTip(f"{item.download_label}\n双击可打开：{item.download_url or '无'}")
            dl_it.setForeground(QColor("#38BDF8") if item.download_url else QColor("#64748B"))
            self.tbl_drivers.setItem(r, 3, dl_it)

            ver_date = f"{item.driver_version}" if item.driver_version != "--" else "--"
            if item.driver_date and item.driver_date != "--":
                ver_date = f"{ver_date} ({item.driver_date})"
            vd_it = QTableWidgetItem(ver_date)
            vd_it.setToolTip(f"版本：{item.driver_version}\n日期：{item.driver_date}（日期仅供参考，不直接判定新版）\n厂商：{item.manufacturer}")
            self.tbl_drivers.setItem(r, 4, vd_it)

            if prev_inst and item.instance_id == prev_inst:
                restored_row = r

        if restored_row >= 0:
            self.tbl_drivers.selectRow(restored_row)
        else:
            self.tbl_drivers.clearSelection()
            self._selected_driver_item = None
            self._update_selected_driver_detail(None)

    def _on_driver_selection_changed(self) -> None:
        row = self.tbl_drivers.currentRow()
        item: Optional[DriverItem] = None
        if 0 <= row < self.tbl_drivers.rowCount():
            it0 = self.tbl_drivers.item(row, 0)
            if it0 is not None:
                item = it0.data(Qt.ItemDataRole.UserRole)
        self._selected_driver_item = item
        self._update_selected_driver_detail(item)

    def _update_selected_driver_detail(self, item: Optional[DriverItem]) -> None:
        if item is None:
            self.lbl_drv_detail_title.setText(
                "未选中设备 · 请先在上方列表中选中设备，再打开所选设备支持页或复制硬件 ID"
            )
            self.lbl_drv_detail_body.setVisible(False)
            self.btn_open_selected_support.setEnabled(False)
            self.btn_open_selected_support.setToolTip("请先在上方列表中选中设备")
            self.btn_copy_drv_url.setEnabled(False)
            self.btn_copy_drv_hwid.setEnabled(False)
            self.btn_open_drv_ref.setEnabled(False)
            return

        full_hwid = item.full_hardware_ids[0] if item.full_hardware_ids else (item.hardware_id or "--")
        compat_txt = item.compatible_ids[0] if item.compatible_ids else "--"
        self.lbl_drv_detail_title.setText(
            f"已选设备：{item.device_name}  |  {item.short_status}  |  归类：{item.device_group_hint or item.device_class}"
        )
        lines = [
            f"• 设备状态：{item.status_label}   |   更新状态：{item.update_status_label}"
            + (f"（来源：{item.update_source}，{item.update_checked_at}）" if item.update_source else ""),
            f"• 目标厂商/来源：{item.target_vendor or item.manufacturer}   |   链接类型：{item.link_type_label}（{item.download_label}）",
            f"• 完整硬件 ID：{full_hwid}   |   兼容 ID：{compat_txt}",
            f"• 设备实例 ID：{item.instance_id or '--'}",
            f"• 下一步建议：{item.next_step or '请按硬件 ID 在对应官方入口核对适用驱动。'}",
        ]
        if item.update_candidate:
            lines.append(f"• 匹配更新候选：{item.update_candidate}")
        self.lbl_drv_detail_body.setText("\n".join(lines))
        self.lbl_drv_detail_body.setVisible(True)

        has_url = bool(item.download_url)
        self.btn_open_selected_support.setEnabled(has_url)
        self.btn_open_selected_support.setToolTip(
            f"打开「{item.download_label}」（{item.link_type_label}）：{item.download_url}" if has_url else "该设备无外部下载链接"
        )
        self.btn_copy_drv_url.setEnabled(has_url)
        self.btn_copy_drv_hwid.setEnabled(bool(item.full_hardware_ids or item.hardware_id))
        has_ref = bool(item.secondary_links)
        self.btn_open_drv_ref.setEnabled(has_ref)
        if has_ref:
            self.btn_open_drv_ref.setText(item.secondary_links[0].get("label", "官方参考说明")[:14])
            self.btn_open_drv_ref.setToolTip(item.secondary_links[0].get("url", ""))
        else:
            self.btn_open_drv_ref.setText("官方参考说明")

    def _on_driver_cell_double_clicked(self, row: int, col: int) -> None:
        if col == 3:
            self._open_selected_driver_download()

    def _open_selected_driver_download(self) -> None:
        item = self._selected_driver_item
        if item is None:
            self._set_driver_feedback("请先在上方驱动列表中选中一个设备，再点击「打开所选设备支持页」。", level="warn")
            QMessageBox.information(self, APP_NAME, "请先在驱动列表中选中需要查看支持页的设备（主板支持页请点击上方独立按钮）。")
            return
        if not item.download_url:
            self._set_driver_feedback(f"「{item.device_name}」暂无外部下载链接：{item.next_step}", level="warn")
            QMessageBox.information(self, APP_NAME, f"「{item.device_name}」没有外部支持页链接。\n\n{item.next_step}")
            return
        self._record_and_open_url(
            item.download_url,
            item.download_label or item.device_name,
            item.link_type_label,
            device_name=item.device_name,
        )

    def _copy_selected_driver_url(self) -> None:
        item = self._selected_driver_item
        if item and item.download_url:
            self._copy_text_to_clipboard(item.download_url, "设备支持页链接")

    def _copy_selected_driver_hwid(self) -> None:
        item = self._selected_driver_item
        if not item:
            return
        text = "\n".join(item.full_hardware_ids) if item.full_hardware_ids else item.hardware_id
        if text:
            self._copy_text_to_clipboard(text, "完整硬件 ID")

    def _open_selected_driver_secondary_ref(self) -> None:
        item = self._selected_driver_item
        if not item or not item.secondary_links:
            return
        ref = item.secondary_links[0]
        ltype = LINK_TYPE_LABELS.get(str(ref.get("type") or "doc_page"), "官方说明")
        self._record_and_open_url(
            str(ref.get("url") or ""),
            str(ref.get("label") or "官方参考说明"),
            ltype,
            device_name=item.device_name,
        )

    def _start_wua_driver_check(self) -> None:
        if self._is_quitting or not self._latest_drivers:
            return
        if self._wua_worker and self._wua_worker.isRunning():
            return
        self.btn_check_wua.setEnabled(False)
        self.btn_check_wua.setText("检查中...")
        for it in self._latest_drivers:
            it.update_status = "checking"
            it.update_status_label = "检测中"
        self._render_drivers_table()
        self._set_driver_feedback("正在通过 Windows Update Agent 只读查询驱动更新（不自动安装）...", level="active")
        self._wua_worker = WuaCheckWorker(self._latest_drivers)
        self._wua_worker.finished_wua.connect(self._on_wua_check_done)
        self._wua_worker.start()

    def _on_wua_check_done(self, res: Dict[str, Any]) -> None:
        self.btn_check_wua.setEnabled(bool(self._latest_drivers))
        self.btn_check_wua.setText("检查可选更新")
        if self._is_quitting:
            return
        status = str(res.get("status") or "check_failed")
        src = str(res.get("source") or "Windows Update")
        checked_at = str(res.get("checked_at") or time.strftime("%Y-%m-%d %H:%M:%S"))
        matched = res.get("matched_instances") or {}

        matched_cnt = 0
        for it in self._latest_drivers:
            inst_key = it.instance_id or f"{it.device_name}|{it.hardware_id}"
            it.update_source = src
            it.update_checked_at = checked_at
            if status == "check_failed":
                it.update_status = "check_failed"
                it.update_status_label = "查询失败"
                it.update_candidate = ""
            elif inst_key in matched:
                m = matched[inst_key]
                it.update_status = "update_available"
                it.update_status_label = "有匹配更新"
                it.update_candidate = f"{m.get('title', '')} ({m.get('date', '')})".strip()
                matched_cnt += 1
            else:
                it.update_status = "up_to_date"
                it.update_status_label = "未发现匹配更新"
                it.update_candidate = ""

        self._latest_driver_summary["update_checked"] = (status != "check_failed")
        self._latest_driver_summary["update_available_count"] = matched_cnt
        self._latest_driver_summary["update_source"] = src
        self._latest_driver_summary["update_checked_at"] = checked_at

        banner_text, banner_color = self._format_driver_summary_banner(self._latest_driver_summary)
        self.lbl_driver_summary.setText(banner_text)
        self.lbl_driver_summary.setStyleSheet(
            f"color: {banner_color}; font-size: 12px; font-weight: 600; background: transparent;"
        )
        self._render_drivers_table()
        lvl = "error" if status == "check_failed" else ("ok" if matched_cnt > 0 else "info")
        self._set_driver_feedback(str(res.get("message") or ""), level=lvl)

    def _install_local_driver_pkg(self) -> None:
        if self._local_drv_worker and self._local_drv_worker.isRunning():
            QMessageBox.information(self, APP_NAME, "上一项本地驱动安装正在后台处理中，请稍候。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择从官网下载的驱动安装包 (.exe / .msi / .inf)",
            "",
            "驱动文件 (*.exe *.msi *.inf)",
        )
        if not path:
            return
        info = inspect_local_driver_file(path)
        if not info.get("exists"):
            QMessageBox.warning(self, "文件不可用", str(info.get("error") or "无法读取所选文件"))
            return
        target_dev = self._selected_driver_item.device_name if self._selected_driver_item else "未指定单一设备（安装后将复查所有异常设备）"
        warn_line = f"\n⚠ 安全警示：{info['warning']}" if info.get("warning") else ""
        ans = QMessageBox.question(
            self,
            "安装前核对文件与数字签名",
            f"请确认该驱动包来自可信官方支持页（轻盾管家不自动安装驱动，也不更新 BIOS）：\n\n"
            f"• 文件名：{info['name']}（{info['size_text']}）\n"
            f"• 路径：{info['path']}\n"
            f"• 发布者：{info['publisher']}\n"
            f"• 数字签名：{info['signature_status']}{warn_line}\n"
            f"• 目标设备：{target_dev}\n\n"
            "安装程序启动或 INF 导入后，请务必点击「安装后复查」核验设备错误码与版本是否真正修复。\n是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            self._set_driver_feedback("已取消本次本地驱动安装。", level="info")
            return

        # 记录安装前基线，便于用户完成后点击“安装后复查”精确对比同一设备实例
        if self._latest_drivers:
            self._driver_recheck_baseline = list(self._latest_drivers)
        self.btn_inst_drv.setEnabled(False)
        self.btn_inst_drv.setText("正在启动/导入...")
        self._set_driver_feedback(f"正在处理本地驱动文件「{info['name']}」...", level="active")
        self._local_drv_worker = LocalDriverInstallWorker(path)
        self._local_drv_worker.finished_local.connect(self._on_local_driver_install_done)
        self._local_drv_worker.start()

    def _on_local_driver_install_done(self, res: Dict[str, Any]) -> None:
        self.btn_inst_drv.setEnabled(True)
        self.btn_inst_drv.setText("安装本地驱动 (.exe/.inf)")
        if self._is_quitting:
            return
        status = str(res.get("status") or "failed")
        msg = str(res.get("message") or "")
        if status == "waiting_installer":
            self._set_driver_feedback(
                "已启动驱动安装程序：等待安装完成。完成后请点击上方「安装后复查」核验结果。",
                level="active",
            )
            self.btn_recheck_drivers.setEnabled(True)
            QMessageBox.information(self, "等待安装完成", msg)
        elif status in ("inf_imported", "reboot_required"):
            lvl = "warn" if status == "reboot_required" else "active"
            self._set_driver_feedback(msg.splitlines()[0], level=lvl)
            self.btn_recheck_drivers.setEnabled(True)
            QMessageBox.information(self, "INF 驱动导入结果（待复查绑定）", msg)
        else:
            self._set_driver_feedback(msg.splitlines()[0] if msg else "本地驱动安装未完成", level="error")
            QMessageBox.warning(self, "安装未完成", msg)

    # ================= 进程可视化定位、彻底封停与官方驱动一键直装 ================= #

    def _locate_proc_by_key(self, key: str) -> None:
        """点击可视化图表条后，在下方进程表中自动高亮定位对应软件。"""
        if not key:
            return
        self.inp_proc_search.setText("")
        self.cmb_view_mode.setCurrentIndex(0)
        self._render_taskmgr_table()
        for r in range(self.tbl_procs.rowCount()):
            it = self.tbl_procs.item(r, 0)
            if not it:
                continue
            meta = it.data(Qt.ItemDataRole.UserRole)
            if meta and meta[1] == key:
                self.tbl_procs.selectRow(r)
                self.tbl_procs.scrollToItem(it)
                break

    def _lockdown_selected_proc(self) -> None:
        meta = self._get_selected_proc_meta()
        if not meta:
            QMessageBox.information(self, APP_NAME, "请先在进程列表中选中一个需要彻底封停的软件。")
            return
        label = meta.get("label") or meta.get("name") or "未知软件"
        exe_path = ""
        for pid in meta.get("pids", []):
            exe_path = get_process_exe_path(pid)
            if exe_path:
                break
        if not exe_path:
            QMessageBox.warning(self, APP_NAME, f"无法获取「{label}」的可执行文件路径，请尝试管理员提权后再操作。")
            return

        matched_tasks = find_related_scheduled_tasks(exe_path)
        task_text = ""
        if matched_tasks:
            task_list = "\n".join(f"  - {t['name']} (当前状态：{t['state']})" for t in matched_tasks)
            task_text = f"\n2. 同时禁用以下精确匹配的计划任务（解除封停时可恢复）：\n{task_list}"
        else:
            task_text = "\n2. 未发现与该路径精确匹配的根目录计划任务"

        ans = QMessageBox.question(
            self,
            "确认彻底封停（禁止自启）",
            f"确定要彻底封停「{label}」吗？\n\n"
            f"程序路径：{exe_path}\n\n"
            "封停后将执行：\n"
            "1. 立即结束该程序当前所有运行实例"
            f"{task_text}\n"
            "3. 后台持续拦截偷跑，直到你前往「服务与重启观察」点击「一键启动并放行」",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        ok, msg, record = lockdown_app_by_path(
            exe_path,
            label=label,
            whitelist=self.cfg.get("whitelist", []),
            tasks_to_disable=matched_tasks,
        )
        if not ok:
            QMessageBox.warning(self, "无法封停", msg)
            return

        locked_map = self.cfg.setdefault("locked_apps", {})
        locked_map[record["exe_path"].lower()] = record
        save_config(self.cfg)
        self._refresh_locked_apps_table()
        self._schedule_sample(force_processes=True)
        QMessageBox.information(self, "已彻底封停", msg)

    def _refresh_locked_apps_table(self) -> None:
        locked_map = self.cfg.get("locked_apps", {})
        if not isinstance(locked_map, dict):
            locked_map = {}
        rows = list(locked_map.items())
        self.tbl_locked_apps.setRowCount(len(rows))
        active_cnt = 0
        total_hits = 0
        for r, (k, rec) in enumerate(rows):
            is_locked = bool(rec.get("locked", False))
            hits = int(rec.get("hits", 0) or 0)
            total_hits += hits
            if is_locked:
                active_cnt += 1

            it0 = QTableWidgetItem(str(rec.get("label") or rec.get("key") or "未知"))
            it0.setData(Qt.ItemDataRole.UserRole, k)
            self.tbl_locked_apps.setItem(r, 0, it0)

            st_it = QTableWidgetItem("已封停 · 禁止偷跑" if is_locked else "已放行 · 可运行")
            st_it.setForeground(QColor("#F87171") if is_locked else QColor("#34D399"))
            self.tbl_locked_apps.setItem(r, 1, st_it)

            self.tbl_locked_apps.setItem(r, 2, QTableWidgetItem(f"{hits} 次"))
            tasks = rec.get("disabled_tasks") or []
            self.tbl_locked_apps.setItem(r, 3, QTableWidgetItem(f"{len(tasks)} 项" if tasks else "无"))
            self.tbl_locked_apps.setItem(r, 4, QTableWidgetItem(str(rec.get("exe_path") or "")))

        self.lbl_lockdown_stat.setText(
            f"当前封停中：{active_cnt} 款软件 · 累计拦截偷跑：{total_hits} 次（需使用时点击「一键启动并放行」）"
        )

    def _launch_selected_locked_app(self) -> None:
        row = self.tbl_locked_apps.currentRow()
        if row < 0:
            QMessageBox.information(self, APP_NAME, "请先在封停列表中选中一个软件。")
            return
        key = self.tbl_locked_apps.item(row, 0).data(Qt.ItemDataRole.UserRole)
        rec = self.cfg.get("locked_apps", {}).get(key)
        if not rec:
            return
        restore_tasks = False
        disabled_tasks = rec.get("disabled_tasks") or []
        if disabled_tasks:
            t_names = "、".join(t["name"] if isinstance(t, dict) else str(t) for t in disabled_tasks)
            ans = QMessageBox.question(
                self,
                "是否恢复已禁用的计划任务？",
                f"「{rec.get('label')}」此前禁用了以下计划任务：\n{t_names}\n\n"
                "选择「是」：启动软件并同步恢复上述计划任务；\n"
                "选择「否」：仅放行并启动软件（保持计划任务禁用，防止后台偷跑）。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            restore_tasks = (ans == QMessageBox.StandardButton.Yes)
        ok, msg = launch_and_unlock_app(rec, restore_tasks=restore_tasks)
        save_config(self.cfg)
        self._refresh_locked_apps_table()
        if ok:
            QMessageBox.information(self, "已放行并启动", msg)
        else:
            QMessageBox.warning(self, "启动失败", msg)

    def _relock_selected_app(self) -> None:
        row = self.tbl_locked_apps.currentRow()
        if row < 0:
            QMessageBox.information(self, APP_NAME, "请先在封停列表中选中一个软件。")
            return
        key = self.tbl_locked_apps.item(row, 0).data(Qt.ItemDataRole.UserRole)
        rec = self.cfg.get("locked_apps", {}).get(key)
        if not rec:
            return
        exe_path = str(rec.get("exe_path") or "")
        matched_tasks = find_related_scheduled_tasks(exe_path)
        prev_disabled = list(rec.get("disabled_tasks") or [])
        ok, msg, new_rec = lockdown_app_by_path(
            exe_path,
            label=str(rec.get("label") or ""),
            whitelist=self.cfg.get("whitelist", []),
            tasks_to_disable=matched_tasks,
        )
        if ok:
            new_rec["hits"] = int(rec.get("hits", 0) or 0)
            # 合并保留此前已禁用但未恢复的任务记录
            seen = {t["name"] if isinstance(t, dict) else str(t) for t in new_rec.get("disabled_tasks", [])}
            for old_t in prev_disabled:
                nm = old_t["name"] if isinstance(old_t, dict) else str(old_t)
                if nm and nm not in seen:
                    new_rec["disabled_tasks"].append(old_t)
            self.cfg["locked_apps"][key] = new_rec
            save_config(self.cfg)
            self._refresh_locked_apps_table()
            self._schedule_sample(force_processes=True)
            QMessageBox.information(self, "已重新封停", msg)
        else:
            QMessageBox.warning(self, "封停失败", msg)

    def _remove_selected_locked_app(self) -> None:
        row = self.tbl_locked_apps.currentRow()
        if row < 0:
            QMessageBox.information(self, APP_NAME, "请先在封停列表中选中一个软件。")
            return
        key = self.tbl_locked_apps.item(row, 0).data(Qt.ItemDataRole.UserRole)
        locked_map = self.cfg.get("locked_apps", {})
        rec = locked_map.get(key)
        if not rec:
            return

        disabled_tasks = rec.get("disabled_tasks") or []
        if disabled_tasks:
            t_names = "、".join(t["name"] if isinstance(t, dict) else str(t) for t in disabled_tasks)
            ans = QMessageBox.question(
                self,
                "移除封停前恢复计划任务？",
                f"「{rec.get('label')}」仍有 {len(disabled_tasks)} 个已禁用的计划任务：\n{t_names}\n\n"
                "是否先恢复这些计划任务再移除封停记录？\n"
                "（若恢复失败，将保留记录并仅解除进程拦截，方便你稍后提权重试）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes,
            )
            if ans == QMessageBox.StandardButton.Cancel:
                return
            if ans == QMessageBox.StandardButton.Yes:
                restored, failed = restore_disabled_tasks(rec)
                if failed:
                    rec["locked"] = False
                    save_config(self.cfg)
                    self._refresh_locked_apps_table()
                    detail = "\n".join(f"• {n}：{e}" for n, e in failed)
                    QMessageBox.warning(
                        self,
                        "部分计划任务恢复失败（已保留记录）",
                        f"已解除对「{rec.get('label')}」的进程拦截，但以下计划任务恢复失败（可能需要管理员权限）：\n\n"
                        f"{detail}\n\n已保留该条目记录，提权后可再次尝试恢复。",
                    )
                    return

        locked_map.pop(key, None)
        save_config(self.cfg)
        self._refresh_locked_apps_table()
        QMessageBox.information(self, "已移除封停", f"已解除对「{rec.get('label')}」的封停管控。")

    def _start_winget_install(self, pkg_id: str, label: str, official_url: str = "") -> None:
        if self._winget_worker and self._winget_worker.isRunning():
            QMessageBox.information(self, APP_NAME, "正在后台检查或获取官方工具，请稍候完成。")
            return
        ans = QMessageBox.question(
            self,
            f"获取官方工具：{label}",
            f"本机未检测到已安装的「{label}」。\n"
            f"将先校验 winget 软件源是否存在精确包 ID「{pkg_id}」，若存在则下载安装；"
            "若软件源不可用或包不存在，将提供官方网页入口。\n\n是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            self._set_driver_feedback(f"已取消获取 {label}。", level="info")
            return
        self.btn_winget_intel.setEnabled(False)
        self.btn_winget_nv.setEnabled(False)
        self._set_driver_feedback(f"正在核对 winget 软件源并获取「{label}」（{pkg_id}）...", level="active")
        self._winget_worker = WingetInstallWorker(pkg_id, label, official_url)
        self._winget_worker.finished_install.connect(self._on_winget_install_done)
        self._winget_worker.start()

    def _on_winget_install_done(self, res: Dict[str, Any]) -> None:
        self.btn_winget_intel.setEnabled(True)
        self.btn_winget_nv.setEnabled(True)
        if self._is_quitting:
            return
        status = str(res.get("status") or "failed")
        msg = str(res.get("message") or "")
        detail = str(res.get("detail") or "")
        fb_url = str(res.get("fallback_url") or "")
        code = res.get("exit_code")

        # 始终刷新一次本机工具探测状态，不覆盖上方驱动扫描摘要
        self._start_vendor_tool_probe()

        if status in ("installed", "already_installed"):
            self._set_driver_feedback(msg, level="ok")
            QMessageBox.information(self, "工具状态确认", f"{msg}\n\n{detail}" if detail else msg)
            return

        lvl = "info" if status == "cancelled" else "warn"
        self._set_driver_feedback(msg, level=lvl, url=fb_url)
        full_msg = f"{msg}\n返回码：{code}" + (f"\n\n输出摘要：\n{detail}" if detail else "")
        if fb_url and status in ("package_not_found", "source_unavailable", "timeout", "failed"):
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("未通过 winget 完成获取")
            box.setText(full_msg + f"\n\n官方网页入口：{fb_url}")
            btn_open = box.addButton("打开官方网页", QMessageBox.ButtonRole.AcceptRole)
            btn_copy = box.addButton("复制链接", QMessageBox.ButtonRole.ActionRole)
            box.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() == btn_open:
                self._record_and_open_url(fb_url, "官方工具页面", "官方支持页")
            elif box.clickedButton() == btn_copy:
                self._copy_text_to_clipboard(fb_url, "官方链接")
        else:
            QMessageBox.warning(self, "工具获取结果", full_msg)

    def _get_shared_driver_state(self) -> Dict[str, Any]:
        """向 AI 领航员暴露与界面完全一致的驱动扫描结果、选中设备、最近打开与复查记录（绝不包含设备序列号）。"""
        sel = self._selected_driver_item
        sel_dict = None
        if sel is not None:
            sel_dict = {
                "device_name": sel.device_name,
                "device_class": sel.device_class,
                "instance_id": sel.instance_id,
                "error_code": sel.error_code,
                "device_status_category": sel.device_status_category,
                "short_status": sel.short_status,
                "status_label": sel.status_label,
                "update_status": sel.update_status,
                "update_status_label": sel.update_status_label,
                "update_source": sel.update_source,
                "update_checked_at": sel.update_checked_at,
                "driver_version": sel.driver_version,
                "driver_date": sel.driver_date,
                "hardware_id_short": sel.hardware_id,
                "full_hardware_ids": list(sel.full_hardware_ids[:4]),
                "download_label": sel.download_label,
                "download_url": sel.download_url,
                "link_type": sel.link_type,
                "link_type_label": sel.link_type_label,
                "next_step": sel.next_step,
                "device_group_hint": sel.device_group_hint,
            }
        tools_summary = {
            k: {
                "display_name": v.display_name,
                "installed": v.installed,
                "version": v.version,
                "service_running": v.service_running,
                "note": v.note,
            }
            for k, v in self._vendor_tools.items()
        }
        return {
            "items": list(self._latest_drivers),
            "summary": dict(self._latest_driver_summary),
            "selected_device": sel_dict,
            "last_open_action": dict(self._last_driver_open_action),
            "last_recheck": dict(self._last_driver_recheck),
            "vendor_tools": tools_summary,
        }

    def _sync_driver_state_from_ai(self, items: List[DriverItem], summary: Dict[str, Any]) -> None:
        """AI 触发显式重新扫描后，同步回界面缓存，确保双方展示同一份结果。"""
        if not items and summary.get("scan_status") in ("failed", "empty"):
            return
        self._on_driver_scan_done(items, summary, is_recheck=False)

    # ================= AI 领航员页面与联动回调 ================= #

    def _build_ai_copilot_page(self) -> QWidget:
        self.ai_engine = AIAgentEngine(
            monitor=self.monitor,
            game_mgr=self.game_mgr,
            cfg=self.cfg,
            ui_hooks={
                "switch_page": self._switch_page,
                "set_game_mode": self._ai_hook_set_game_mode,
                "get_driver_state": self._get_shared_driver_state,
                "sync_driver_state": self._sync_driver_state_from_ai,
            },
        )
        self.ai_copilot_page = AICopilotPage(
            engine=self.ai_engine,
            cfg=self.cfg,
            on_action_executed=self._on_ai_action_executed,
            parent=self,
        )
        return self.ai_copilot_page

    def _ai_hook_set_game_mode(self, enable: bool) -> Tuple[Optional[bool], str]:
        if enable:
            if self.game_mgr.active:
                return True, "当前已处于游戏曲速模式。"
            previous_worker = self._game_worker
            self._toggle_game_mode()
            if self._game_worker is not previous_worker:
                return None, "已提交游戏模式请求，正在等待电源切换结果。"
            if self.game_mgr.active:
                return True, self.lbl_game_report.text()
            return False, "未开启游戏模式。已取消或进程数据尚未就绪。"
        if not self.game_mgr.active:
            return True, "当前已处于常规模式。"
        self._toggle_game_mode()
        if self.game_mgr.active:
            return False, "退出游戏模式时原电源计划恢复失败，请检查状态并重试。"
        return True, "已退出游戏曲速模式并恢复原电源计划。"

    def _on_ai_action_executed(self, action: ProposedAction, ok: bool, msg: str) -> None:
        if not ok:
            return
        hint = action.refresh_hint
        if hint in ("dashboard", "processes"):
            QTimer.singleShot(180, lambda: self._schedule_sample(force_processes=True))
        elif hint == "startup":
            QTimer.singleShot(150, self._refresh_startup_table)
        elif hint == "services":
            QTimer.singleShot(180, self._start_service_scan)
            if hasattr(self, "_refresh_locked_apps_table"):
                QTimer.singleShot(200, self._refresh_locked_apps_table)
        elif hint == "hardware":
            QTimer.singleShot(180, lambda: self._start_gpu_query(include_adapters=True))
        elif hint == "drivers":
            QTimer.singleShot(250, lambda: self._start_driver_scan(is_recheck=True))
        elif hint == "software":
            if hasattr(self, "software_page"):
                QTimer.singleShot(250, self.software_page._reload_installed)
        elif hint == "game_mode" and action.tool_name == "switch_power_scheme":
            self._current_power_plan = get_active_power_scheme()[1]
            self.lbl_power_plan.setText(f"当前 Windows 电源计划：{self._current_power_plan}")
            self.metric_panel.set_game_mode(self.game_mgr.active, self._current_power_plan)

    # ================= 驱动自动安装 / 旧驱动残留清理 / 文件解锁 / 硬盘健康 ================= #

    def _open_auto_driver_installer(self) -> None:
        if not self._latest_drivers:
            QMessageBox.information(self, "提示", "请先点击「扫描设备驱动」获取当前缺失设备清单。")
            return
        self._driver_recheck_baseline = list(self._latest_drivers)
        board_os = str(self._latest_driver_summary.get("board_os") or "")
        dlg = DriverCatalogInstallDialog(
            driver_items=self._latest_drivers,
            board_os=board_os,
            on_installed_callback=lambda: QTimer.singleShot(300, lambda: self._start_driver_scan(is_recheck=True)),
            parent=self,
        )
        dlg.exec()

    def _open_driver_store_cleaner(self) -> None:
        dlg = DriverStoreCleanDialog(parent=self)
        dlg.exec()

    def _open_file_lock_unlocker(self) -> None:
        def _kill_pid(pid: int, name: str) -> Tuple[bool, str]:
            try:
                p = psutil.Process(pid)
                p.terminate()
                try:
                    p.wait(timeout=2.5)
                except psutil.TimeoutExpired:
                    p.kill()
                return True, f"已结束占用进程 {name} (PID {pid})"
            except Exception as exc:
                return False, f"结束进程 {name} (PID {pid}) 失败：{exc}"

        dlg = FileLockUnlockDialog(kill_pid_callback=_kill_pid, parent=self)
        dlg.exec()

    def _start_disk_health_probe(self) -> None:
        if not hasattr(self, "lbl_disk_health_bar") or getattr(self, "_disk_health_probing", False):
            return
        self._disk_health_probing = True

        class _DiskHealthWorker(QThread):
            done = Signal(dict)

            def run(self) -> None:
                self.done.emit(query_disk_health())

        w = _DiskHealthWorker(self)
        self._disk_health_worker = w

        def _on_done(res: Dict[str, Any]) -> None:
            self._disk_health_probing = False
            if self._is_quitting or not hasattr(self, "lbl_disk_health_bar"):
                return
            disks = res.get("disks") or []
            if not res.get("ok") or not disks:
                self.lbl_disk_health_bar.setText(f"物理硬盘健康：{res.get('message') or '暂未读到健康状态'}")
                return
            parts: List[str] = []
            has_warn = bool(res.get("warnings"))
            for d in disks:
                seg = f"{d.friendly_name} ({d.media_type} {d.size_gb:.0f}GB · {d.health_status}"
                if d.temperature_c is not None:
                    seg += f" · {d.temperature_c}°C"
                if d.wear_pct is not None:
                    seg += f" · 磨损 {d.wear_pct}%"
                seg += ")"
                parts.append(seg)
            prefix = "⚠ 物理硬盘健康：" if has_warn else "物理硬盘健康："
            self.lbl_disk_health_bar.setText(prefix + " | ".join(parts))
            if has_warn:
                self.lbl_disk_health_bar.setStyleSheet("color: #FDBA74; font-size: 11.5px; font-weight: 600; background: transparent;")
            else:
                self.lbl_disk_health_bar.setStyleSheet("color: #6EE7B7; font-size: 11.5px; background: transparent;")

        w.done.connect(_on_done)
        w.start()



