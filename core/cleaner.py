import ctypes
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple


class SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("i64Size", ctypes.c_longlong),
        ("i64NumItems", ctypes.c_longlong),
    ]


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint),
        ("pFrom", ctypes.c_wchar_p),
        ("pTo", ctypes.c_wchar_p),
        ("fFlags", ctypes.c_uint16),
        ("fAnyOperationsAborted", ctypes.c_bool),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_wchar_p),
    ]


FO_DELETE = 0x0003
FOF_ALLOWUNDO = 0x0040
FOF_NOCONFIRMATION = 0x0010
FOF_NOERRORUI = 0x0400
FOF_SILENT = 0x0004

SHERB_NOCONFIRMATION = 0x00000001
SHERB_NOPROGRESSUI = 0x00000002
SHERB_NOSOUND = 0x00000004


@dataclass
class CleanCategory:
    id: str
    title: str
    desc: str
    paths: List[str] = field(default_factory=list)
    size_bytes: int = 0
    file_count: int = 0
    is_recycle_bin: bool = False
    default_checked: bool = True
    risk_level: str = "安全"  # 安全 | 建议确认


@dataclass
class LargeFileEntry:
    path: str
    name: str
    size_mb: float
    modified_str: str
    folder: str


def query_recycle_bin() -> Tuple[int, int]:
    """返回 (字节数, 文件数) — 仅查询系统盘以保证毫秒级响应"""
    info = SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(SHQUERYRBINFO)
    try:
        res = ctypes.windll.shell32.SHQueryRecycleBinW(_system_drive_root(), ctypes.byref(info))
        if res == 0:
            return max(0, info.i64Size), max(0, info.i64NumItems)
    except Exception:
        pass
    return 0, 0


def empty_recycle_bin(root_path: Optional[str] = None) -> bool:
    """仅清空指定盘符（默认系统盘）回收站，与扫描范围严格一致"""
    try:
        flags = SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND
        res = ctypes.windll.shell32.SHEmptyRecycleBinW(None, root_path or _system_drive_root(), flags)
        return res == 0
    except Exception:
        return False


def move_to_recycle_bin(path: str) -> bool:
    """将文件安全移入回收站（可恢复）"""
    if not os.path.exists(path):
        return False
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = os.path.normpath(path) + "\0\0"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return res == 0 and not op.fAnyOperationsAborted


def _system_drive_root() -> str:
    drv = (os.environ.get("SystemDrive") or "C:").strip().rstrip("\\/")
    return f"{drv}\\"


def _collect_chromium_caches(user_data_dir: str) -> List[str]:
    """收集 Chromium 系浏览器 Default / Profile * 下的安全静态缓存，绝不触碰书签/密码/Cookie。"""
    out: List[str] = []
    if not user_data_dir or not os.path.isdir(user_data_dir):
        return out
    try:
        entries = list(os.scandir(user_data_dir))
    except OSError:
        return out
    for e in entries:
        if not e.is_dir(follow_symlinks=False):
            continue
        nm = e.name.lower()
        if nm == "default" or nm.startswith("profile "):
            for sub in ("Cache", os.path.join("Cache", "Cache_Data"), "Code Cache", "GPUCache"):
                p = os.path.join(e.path, sub)
                if os.path.isdir(p):
                    out.append(p)
    # 根目录级 Shader / GrShaderCache
    for sub in ("ShaderCache", "GrShaderCache"):
        p = os.path.join(user_data_dir, sub)
        if os.path.isdir(p):
            out.append(p)
    return out


def _dedup_existing_dirs(paths: List[str]) -> List[str]:
    """去重并剔除嵌套子目录，避免扫描和清理重复计数。"""
    normed: List[str] = []
    seen = set()
    for p in paths:
        if not p or not os.path.isdir(p):
            continue
        ap = os.path.normpath(os.path.abspath(p))
        low = ap.lower()
        if low in seen:
            continue
        seen.add(low)
        normed.append(ap)
    # 按路径长度排序，剔除已被父目录包含的子目录
    normed.sort(key=len)
    final: List[str] = []
    for ap in normed:
        low = ap.lower()
        if any(low.startswith(parent.lower() + os.sep) for parent in final):
            continue
        final.append(ap)
    return final


def build_clean_categories() -> List[CleanCategory]:
    local_app = os.environ.get("LOCALAPPDATA", "")
    roaming_app = os.environ.get("APPDATA", "")
    user_temp = os.environ.get("TEMP", "")
    user_profile = os.environ.get("USERPROFILE", "")
    sys_root = os.environ.get("SystemRoot", r"C:\Windows")
    prog_data = os.environ.get("ProgramData", r"C:\ProgramData")
    prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    prog_x64 = os.environ.get("ProgramFiles", r"C:\Program Files")

    # 1) 浏览器安全缓存（多 Profile 自动发现，绝不删登录态/密码/书签）
    browser_cache_raw: List[str] = []
    for ud in (
        os.path.join(local_app, "Microsoft", "Edge", "User Data"),
        os.path.join(local_app, "Google", "Chrome", "User Data"),
        os.path.join(local_app, "Quark", "User Data"),
        os.path.join(local_app, "BraveSoftware", "Brave-Browser", "User Data"),
        os.path.join(local_app, "360ChromeX", "Chrome", "User Data"),
        os.path.join(local_app, "360Chrome", "Chrome", "User Data"),
    ):
        browser_cache_raw.extend(_collect_chromium_caches(ud))
    # Firefox cache2
    ff_profiles = os.path.join(local_app, "Mozilla", "Firefox", "Profiles")
    if os.path.isdir(ff_profiles):
        try:
            for e in os.scandir(ff_profiles):
                if e.is_dir(follow_symlinks=False):
                    c2 = os.path.join(e.path, "cache2")
                    if os.path.isdir(c2):
                        browser_cache_raw.append(c2)
        except OSError:
            pass
    browser_cache_paths = _dedup_existing_dirs(browser_cache_raw)

    # 2) 通讯办公安全缓存（仅清理运行时临时/小程序缓存与日志，严禁碰聊天记录、原图与接收文件）
    chat_office_raw: List[str] = [
        # 微信 PC 版 / WMPF 小程序渲染缓存 & 日志（绝对不碰 Msg/FileStorage 聊天文件）
        os.path.join(roaming_app, "Tencent", "WeChat", "log"),
        os.path.join(roaming_app, "Tencent", "WeChat", "XPlugin", "Plugins", "WMPFRuntime"),
        os.path.join(roaming_app, "Tencent", "xwechat", "log"),
        os.path.join(roaming_app, "Tencent", "xwechat", "all_users", "cache"),
        # QQ NT 缓存与临时文件（绝不碰 nt_db 聊天库）
        os.path.join(roaming_app, "Tencent", "QQ", "Cache"),
        os.path.join(roaming_app, "Tencent", "QQ", "Code Cache"),
        os.path.join(roaming_app, "Tencent", "QQ", "GPUCache"),
        os.path.join(local_app, "Tencent", "QQ", "nt_temp"),
        # 企业微信 / 钉钉 / 飞书 / Discord
        os.path.join(roaming_app, "Tencent", "WXWork", "Cache"),
        os.path.join(roaming_app, "Tencent", "WXWork", "Log"),
        os.path.join(roaming_app, "DingTalk", "Cache"),
        os.path.join(roaming_app, "DingTalk", "GPUCache"),
        os.path.join(local_app, "DingTalk", "log"),
        os.path.join(local_app, "LarkShell", "Cache"),
        os.path.join(local_app, "LarkShell", "GPUCache"),
        os.path.join(roaming_app, "discord", "Cache"),
        os.path.join(roaming_app, "discord", "Code Cache"),
        os.path.join(roaming_app, "discord", "GPUCache"),
    ]
    chat_office_paths = _dedup_existing_dirs(chat_office_raw)

    # 3) 创作、开发、游戏平台与显卡着色器安全缓存（严禁触碰剪映草稿工程与 Steam 游戏本体/存档）
    app_cache_raw: List[str] = [
        # 剪映专业版仅清理渲染缓存/GPU缓存（绝不碰 JianyingPro Drafts 草稿目录）
        os.path.join(local_app, "JianyingPro", "User Data", "Cache"),
        os.path.join(local_app, "JianyingPro", "User Data", "GPUCache"),
        os.path.join(local_app, "JianyingPro", "User Data", "Log"),
        # Adobe Media Cache Files
        os.path.join(roaming_app, "Adobe", "Common", "Media Cache Files"),
        os.path.join(roaming_app, "Adobe", "Common", "Peak Files"),
        # Steam / Epic 网页与日志缓存（绝不碰 steamapps 与 userdata 存档）
        os.path.join(local_app, "Steam", "htmlcache"),
        os.path.join(prog_x86, "Steam", "appcache", "httpcache"),
        os.path.join(prog_x86, "Steam", "dumps"),
        os.path.join(local_app, "EpicGamesLauncher", "Saved", "webcache"),
        os.path.join(local_app, "EpicGamesLauncher", "Saved", "webcache_4430"),
        # VS Code / Cursor 安全缓存（绝不碰扩展、设置与工作区）
        os.path.join(roaming_app, "Code", "Cache"),
        os.path.join(roaming_app, "Code", "CachedData"),
        os.path.join(roaming_app, "Code", "Code Cache"),
        os.path.join(roaming_app, "Code", "GPUCache"),
        os.path.join(roaming_app, "Cursor", "Cache"),
        os.path.join(roaming_app, "Cursor", "CachedData"),
        os.path.join(roaming_app, "Cursor", "Code Cache"),
        os.path.join(roaming_app, "Cursor", "GPUCache"),
        # 影音桌面应用安全缓存
        os.path.join(local_app, "Douyin", "Cache"),
        os.path.join(roaming_app, "douyin", "Cache"),
        os.path.join(roaming_app, "douyin", "GPUCache"),
        os.path.join(roaming_app, "bilibili", "Cache"),
        os.path.join(roaming_app, "bilibili", "GPUCache"),
        os.path.join(local_app, "Netease", "CloudMusic", "Cache"),
        # 显卡着色器与开发包缓存（重跑会自动重建）
        os.path.join(local_app, "NVIDIA", "DXCache"),
        os.path.join(local_app, "NVIDIA", "GLCache"),
        os.path.join(local_app, "AMD", "DxCache"),
        os.path.join(local_app, "AMD", "GLCache"),
        os.path.join(local_app, "D3DSCache"),
        os.path.join(local_app, "pip", "cache"),
        os.path.join(local_app, "npm-cache"),
        os.path.join(local_app, "uv", "cache"),
    ]
    # 兼容装在非默认盘或 Program Files 的 Steam
    for extra_steam in (os.path.join(prog_x64, "Steam", "appcache", "httpcache"),):
        app_cache_raw.append(extra_steam)
    _ = user_profile
    app_cache_paths = _dedup_existing_dirs(app_cache_raw)

    categories = [
        CleanCategory(
            id="user_temp",
            title="用户临时文件 (Temp)",
            desc="软件安装、解压、运行残留的临时垃圾文件，可安全清理",
            paths=_dedup_existing_dirs([user_temp]),
            default_checked=True,
            risk_level="安全",
        ),
        CleanCategory(
            id="win_temp",
            title="Windows 系统临时目录",
            desc=f"{os.path.join(sys_root, 'Temp')} 下的系统临时文件（使用中的文件会自动跳过）",
            paths=_dedup_existing_dirs([os.path.join(sys_root, "Temp")]),
            default_checked=True,
            risk_level="安全",
        ),
        CleanCategory(
            id="recycle_bin",
            title="系统盘回收站（永久清空）",
            desc=f"仅清空 {_system_drive_root()} 回收站内文件；清理后将永久删除且不可恢复，默认不勾选",
            is_recycle_bin=True,
            default_checked=False,
            risk_level="需确认",
        ),
        CleanCategory(
            id="crash_dumps",
            title="系统与程序崩溃转储日志",
            desc="程序崩溃生成的 .dmp 转储与错误报告，通常体积较大且无保留必要",
            paths=_dedup_existing_dirs([
                os.path.join(local_app, "CrashDumps"),
                os.path.join(sys_root, "Minidump"),
                os.path.join(prog_data, "Microsoft", "Windows", "WER", "ReportArchive"),
                os.path.join(prog_data, "Microsoft", "Windows", "WER", "ReportQueue"),
            ]),
            default_checked=True,
            risk_level="安全",
        ),
        CleanCategory(
            id="browser_cache",
            title="浏览器安全缓存 (Edge / Chrome / 夸克 / Firefox 等)",
            desc="覆盖多配置文件静态缓存与 GPU 缓存，绝不删除书签、密码与登录态",
            paths=browser_cache_paths,
            default_checked=True,
            risk_level="安全",
        ),
        CleanCategory(
            id="chat_office_cache",
            title="通讯办公安全缓存 (微信 / QQ / 钉钉 / 飞书 / Discord)",
            desc="仅清理小程序渲染缓存、GPU 缓存与运行日志，严禁触碰聊天记录、原图与接收文件",
            paths=chat_office_paths,
            default_checked=True,
            risk_level="安全",
        ),
        CleanCategory(
            id="app_cache",
            title="创作·游戏·开发安全缓存 (剪映 / Steam / VSCode / 着色器 / pip)",
            desc="剪映预览缓存（不含草稿）、Steam 网页缓存（不含游戏与存档）、IDE/着色器/包管理器缓存",
            paths=app_cache_paths,
            default_checked=True,
            risk_level="安全",
        ),
        CleanCategory(
            id="win_update",
            title="Windows 更新下载缓存",
            desc="已安装更新残留的安装包缓存（部分需管理员权限）",
            paths=_dedup_existing_dirs([os.path.join(sys_root, "SoftwareDistribution", "Download")]),
            default_checked=False,
            risk_level="建议确认",
        ),
    ]
    return categories


def _scan_dir_fast(path: str, cancel_check: Optional[Callable[[], bool]] = None) -> Tuple[int, int]:
    total_bytes = 0
    file_count = 0
    stack = [path]
    while stack:
        if cancel_check and cancel_check():
            break
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_file(follow_symlinks=False):
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                            file_count += 1
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return total_bytes, file_count


def build_safe_clean_categories() -> List[CleanCategory]:
    """仅返回可一键安全清理的 C 盘临时缓存分类（严格排除回收站与需确认项）"""
    return [
        cat
        for cat in build_clean_categories()
        if cat.risk_level == "安全" and cat.default_checked and not cat.is_recycle_bin
    ]


def scan_safe_c_drive_junk(
    progress_cb: Optional[Callable[[str, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> List[CleanCategory]:
    """快速扫描安全级 C 盘临时缓存分类，供首页一键清理预览与执行使用"""
    categories = build_safe_clean_categories()
    total = len(categories)
    for idx, cat in enumerate(categories):
        if cancel_check and cancel_check():
            break
        if progress_cb:
            progress_cb(f"正在扫描：{cat.title}...", int((idx / max(total, 1)) * 100))
        sz_sum = 0
        cnt_sum = 0
        for p in cat.paths:
            if cancel_check and cancel_check():
                break
            sz, cnt = _scan_dir_fast(p, cancel_check)
            sz_sum += sz
            cnt_sum += cnt
        cat.size_bytes = sz_sum
        cat.file_count = cnt_sum
    if progress_cb:
        progress_cb("安全级缓存扫描完成", 100)
    return categories


def scan_c_drive_junk(
    progress_cb: Optional[Callable[[str, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> List[CleanCategory]:
    categories = build_clean_categories()
    total = len(categories)
    for idx, cat in enumerate(categories):
        if cancel_check and cancel_check():
            break
        if progress_cb:
            progress_cb(f"正在扫描：{cat.title}...", int((idx / max(total, 1)) * 100))
        if cat.is_recycle_bin:
            sz, cnt = query_recycle_bin()
            cat.size_bytes = sz
            cat.file_count = cnt
        else:
            sz_sum = 0
            cnt_sum = 0
            for p in cat.paths:
                if cancel_check and cancel_check():
                    break
                sz, cnt = _scan_dir_fast(p, cancel_check)
                sz_sum += sz
                cnt_sum += cnt
            cat.size_bytes = sz_sum
            cat.file_count = cnt_sum
    if progress_cb:
        progress_cb("C盘垃圾扫描完成", 100)
    return categories


def clean_selected_categories_detailed(
    categories: List[CleanCategory],
    progress_cb: Optional[Callable[[str, int], None]] = None,
) -> Dict[str, object]:
    """
    清理所选分类并按分类统计成功、跳过与失败原因：
    返回 {"freed_bytes", "deleted_files", "skipped_files", "failed_files", "failure_reasons"}
    """
    freed_bytes = 0
    deleted_files = 0
    skipped_files = 0
    failed_files = 0
    failure_reasons: List[str] = []
    total = max(len(categories), 1)

    for idx, cat in enumerate(categories):
        if progress_cb:
            progress_cb(f"正在清理：{cat.title}...", int((idx / total) * 100))
        if cat.is_recycle_bin:
            before_sz, before_cnt = query_recycle_bin()
            if empty_recycle_bin():
                freed_bytes += before_sz
                deleted_files += before_cnt
            else:
                failed_files += max(1, before_cnt)
                failure_reasons.append(f"{cat.title}：清空系统盘回收站失败（可能存在权限限制或文件被占用）")
            continue

        cat_failed = 0
        cat_perm_err = 0
        for root_path in cat.paths:
            if not os.path.isdir(root_path):
                continue
            try:
                with os.scandir(root_path) as it:
                    entries = list(it)
            except PermissionError:
                cat_failed += 1
                cat_perm_err += 1
                continue
            except OSError:
                skipped_files += 1
                continue

            for entry in entries:
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_file(follow_symlinks=False):
                        sz = entry.stat(follow_symlinks=False).st_size
                        os.remove(entry.path)
                        freed_bytes += sz
                        deleted_files += 1
                    elif entry.is_dir(follow_symlinks=False):
                        sub_sz, sub_cnt, sub_skip, sub_fail, sub_perm = _clean_sub_dir(entry.path)
                        freed_bytes += sub_sz
                        deleted_files += sub_cnt
                        skipped_files += sub_skip
                        cat_failed += sub_fail
                        cat_perm_err += sub_perm
                        try:
                            os.rmdir(entry.path)
                        except PermissionError:
                            cat_failed += 1
                            cat_perm_err += 1
                        except OSError:
                            skipped_files += 1
                except PermissionError:
                    cat_failed += 1
                    cat_perm_err += 1
                except OSError:
                    skipped_files += 1
                    continue

        if cat_failed > 0:
            failed_files += cat_failed
            reason = f"{cat.title}：有 {cat_failed} 项删除失败"
            if cat_perm_err > 0:
                reason += f"（含 {cat_perm_err} 项权限不足，可尝试管理员权限）"
            failure_reasons.append(reason)

    if progress_cb:
        progress_cb("C盘垃圾清理完成" if failed_files == 0 else "C盘清理已结束（存在失败项）", 100)
    return {
        "freed_bytes": freed_bytes,
        "deleted_files": deleted_files,
        "skipped_files": skipped_files,
        "failed_files": failed_files,
        "failure_reasons": failure_reasons,
    }


def clean_selected_categories(
    categories: List[CleanCategory],
    progress_cb: Optional[Callable[[str, int], None]] = None,
) -> Tuple[int, int, int]:
    """兼容旧接口：返回 (释放字节数, 删除文件数, 跳过与失败总数)"""
    res = clean_selected_categories_detailed(categories, progress_cb=progress_cb)
    return (
        int(res["freed_bytes"]),
        int(res["deleted_files"]),
        int(res["skipped_files"]) + int(res["failed_files"]),
    )


def _clean_sub_dir(dir_path: str) -> Tuple[int, int, int, int, int]:
    freed = 0
    deleted = 0
    skipped = 0
    failed = 0
    perm_errors = 0

    def _on_walk_error(err: OSError) -> None:
        nonlocal skipped, failed, perm_errors
        if isinstance(err, PermissionError):
            failed += 1
            perm_errors += 1
        else:
            skipped += 1

    for root, dirs, files in os.walk(dir_path, topdown=False, onerror=_on_walk_error):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                sz = os.path.getsize(fp)
                os.remove(fp)
                freed += sz
                deleted += 1
            except PermissionError:
                failed += 1
                perm_errors += 1
            except OSError:
                skipped += 1
        for dn in dirs:
            dp = os.path.join(root, dn)
            try:
                os.rmdir(dp)
            except PermissionError:
                failed += 1
                perm_errors += 1
            except OSError:
                skipped += 1
    return freed, deleted, skipped, failed, perm_errors


def scan_c_large_files(
    min_mb: float = 100.0,
    max_results: int = 80,
    progress_cb: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> List[LargeFileEntry]:
    """扫描用户常用目录（下载/桌面/文档/视频）中体积超过 min_mb 的大文件"""
    home = str(Path.home())
    scan_roots = [
        ("下载目录", os.path.join(home, "Downloads")),
        ("桌面", os.path.join(home, "Desktop")),
        ("文档", os.path.join(home, "Documents")),
        ("视频", os.path.join(home, "Videos")),
    ]
    min_bytes = int(min_mb * 1024 * 1024)
    results: List[LargeFileEntry] = []

    for label, root_dir in scan_roots:
        if cancel_check and cancel_check():
            break
        if not os.path.isdir(root_dir):
            continue
        if progress_cb:
            progress_cb(f"正在扫描 C 盘大文件：{label}...")
        stack = [root_dir]
        while stack:
            if cancel_check and cancel_check():
                break
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_file(follow_symlinks=False):
                                st = entry.stat(follow_symlinks=False)
                                if st.st_size >= min_bytes:
                                    mtime = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
                                    results.append(
                                        LargeFileEntry(
                                            path=entry.path,
                                            name=entry.name,
                                            size_mb=round(st.st_size / (1024 ** 2), 1),
                                            modified_str=mtime,
                                            folder=label,
                                        )
                                    )
                            elif entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                        except OSError:
                            continue
            except OSError:
                continue

    results.sort(key=lambda x: x.size_mb, reverse=True)
    return results[:max_results]


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 ** 2:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 ** 3:
        return f"{num_bytes / (1024 ** 2):.1f} MB"
    return f"{num_bytes / (1024 ** 3):.2f} GB"



@dataclass
class FolderSpaceEntry:
    path: str
    name: str
    size_bytes: int
    recent_bytes: int
    file_count: int
    has_subdirs: bool = False


@dataclass
class DiskSpaceReport:
    target_path: str
    scope_desc: str
    top_folders: List[FolderSpaceEntry] = field(default_factory=list)
    recent_growth_folders: List[FolderSpaceEntry] = field(default_factory=list)
    max_items: int = 30
    recent_days: int = 7
    scanned_files: int = 0
    skipped_dirs: int = 0
    truncated: bool = False


_SYSTEM_SKIP_NAMES = {
    "$recycle.bin",
    "system volume information",
    "$windows.~bt",
    "recovery",
    "config.msi",
    "msocache",
}


def _scan_subtree_stats(
    root_dir: str,
    recent_cutoff: float,
    max_files_per_subtree: int = 45000,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[int, int, int, int, bool]:
    """统计单个目录子树总大小、近期新增大小、文件数、跳过目录数与是否截断。"""
    total_size = 0
    recent_size = 0
    file_count = 0
    skipped_dirs = 0
    truncated = False
    stack = [root_dir]

    while stack:
        if cancel_check and cancel_check():
            truncated = True
            break
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            sz = st.st_size
                            total_size += sz
                            if st.st_mtime >= recent_cutoff:
                                recent_size += sz
                            file_count += 1
                            if file_count >= max_files_per_subtree:
                                truncated = True
                                return total_size, recent_size, file_count, skipped_dirs, truncated
                        elif entry.is_dir(follow_symlinks=False):
                            if entry.name.lower() in _SYSTEM_SKIP_NAMES:
                                skipped_dirs += 1
                                continue
                            stack.append(entry.path)
                    except OSError:
                        skipped_dirs += 1
                        continue
        except OSError:
            skipped_dirs += 1
            continue

    return total_size, recent_size, file_count, skipped_dirs, truncated


def analyze_disk_space_usage(
    target_path: str,
    max_items: int = 30,
    recent_days: int = 7,
    max_files_per_subtree: int = 45000,
    progress_cb: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> DiskSpaceReport:
    """
    扫描任意磁盘根目录或指定文件夹的一级子目录空间占用与近期增长排行，支持逐层展开。
    同时明确返回扫描范围、展示上限与跳过/截断说明。
    """
    norm_path = target_path.strip()
    if len(norm_path) == 2 and norm_path[1] == ":":
        norm_path += "\\"

    recent_cutoff = time.time() - recent_days * 86400.0
    entries: List[FolderSpaceEntry] = []
    root_files_size = 0
    root_recent_size = 0
    root_file_count = 0
    total_scanned_files = 0
    total_skipped_dirs = 0
    any_truncated = False

    if os.path.isdir(norm_path):
        try:
            with os.scandir(norm_path) as it:
                children = list(it)
        except OSError:
            children = []
            total_skipped_dirs += 1

        for ch in children:
            if cancel_check and cancel_check():
                any_truncated = True
                break
            try:
                if ch.is_symlink():
                    continue
                if ch.is_file(follow_symlinks=False):
                    st = ch.stat(follow_symlinks=False)
                    root_files_size += st.st_size
                    if st.st_mtime >= recent_cutoff:
                        root_recent_size += st.st_size
                    root_file_count += 1
                    total_scanned_files += 1
                elif ch.is_dir(follow_symlinks=False):
                    if ch.name.lower() in _SYSTEM_SKIP_NAMES:
                        total_skipped_dirs += 1
                        continue
                    if progress_cb:
                        progress_cb(f"正在分析目录：{ch.path}")
                    sz, rec_sz, fcnt, skp, trunc = _scan_subtree_stats(
                        ch.path,
                        recent_cutoff=recent_cutoff,
                        max_files_per_subtree=max_files_per_subtree,
                        cancel_check=cancel_check,
                    )
                    total_scanned_files += fcnt
                    total_skipped_dirs += skp
                    any_truncated = any_truncated or trunc

                    has_sub = False
                    try:
                        with os.scandir(ch.path) as sub_it:
                            for s in sub_it:
                                if not s.is_symlink() and s.is_dir(follow_symlinks=False):
                                    has_sub = True
                                    break
                    except OSError:
                        pass

                    entries.append(
                        FolderSpaceEntry(
                            path=ch.path,
                            name=ch.name,
                            size_bytes=sz,
                            recent_bytes=rec_sz,
                            file_count=fcnt,
                            has_subdirs=has_sub,
                        )
                    )
            except OSError:
                total_skipped_dirs += 1
                continue

    if root_file_count > 0:
        entries.append(
            FolderSpaceEntry(
                path=norm_path,
                name="[当前目录散落文件]",
                size_bytes=root_files_size,
                recent_bytes=root_recent_size,
                file_count=root_file_count,
                has_subdirs=False,
            )
        )

    top_folders = sorted(entries, key=lambda x: x.size_bytes, reverse=True)[:max_items]
    recent_growth = sorted(
        [e for e in entries if e.recent_bytes > 0],
        key=lambda x: x.recent_bytes,
        reverse=True,
    )[:max_items]

    scope_desc = (
        f"扫描范围：{norm_path} 下的一级子目录与散落文件（跳过回收站/系统卷信息及无权限目录）；"
        f"展示上限：每栏最多 {max_items} 项；近期增长统计近 {recent_days} 天修改的文件"
    )
    if any_truncated:
        scope_desc += f"（单目录超 {max_files_per_subtree:,} 文件时已快速封顶，双击可继续下钻精确查看）"

    return DiskSpaceReport(
        target_path=norm_path,
        scope_desc=scope_desc,
        top_folders=top_folders,
        recent_growth_folders=recent_growth,
        max_items=max_items,
        recent_days=recent_days,
        scanned_files=total_scanned_files,
        skipped_dirs=total_skipped_dirs,
        truncated=any_truncated,
    )
