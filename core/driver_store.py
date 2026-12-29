"""轻盾管家 · 旧驱动残留安全扫描与清理引擎（借鉴开源项目 DriverStore Explorer / RAPR）

特点：
1. 零第三方依赖，直接解析 Windows 原生 pnputil /enum-drivers + Win32_PnPSignedDriver；
2. 仅将「当前无任何设备占用」且「已有更新版本替代（同原始 INF + 提供商）」的过时旧驱动包标记为可安全清理；
3. 删除时严格调用 `pnputil /delete-driver <oemXX.inf>`（不加 /force），由 Windows 内核兜底拒绝删除任何仍在使用的驱动。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

DRIVER_STORE_REPO = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "DriverStore" / "FileRepository"


@dataclass
class DriverStoreEntry:
    published_name: str      # e.g. oem14.inf
    original_name: str       # e.g. nv_dispi.inf
    provider: str
    class_name: str
    date: str
    version: str
    in_use: bool
    obsolete: bool
    size_mb: float
    folder_path: str = ""
    reason: str = ""


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run_hidden(cmd: List[str], timeout: float = 30.0) -> Tuple[int, str, str]:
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
        return p.returncode, out, err
    except Exception as exc:
        return -1, "", str(exc)


def _parse_version_tuple(ver_str: str) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", ver_str or "")
    return tuple(int(x) for x in nums[:4]) if nums else (0,)


def _dir_size_mb(path: Path) -> float:
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for fn in files:
                try:
                    total += (Path(root) / fn).stat().st_size
                except OSError:
                    pass
    except OSError:
        return 0.0
    return round(total / (1024 * 1024), 2)


def _build_repo_size_index() -> Dict[str, List[Tuple[str, float]]]:
    """扫描 DriverStore/FileRepository 目录，按 original_inf 前缀索引路径和体积。"""
    index: Dict[str, List[Tuple[str, float]]] = {}
    if not DRIVER_STORE_REPO.exists():
        return index
    try:
        for entry in DRIVER_STORE_REPO.iterdir():
            if not entry.is_dir():
                continue
            name_low = entry.name.lower()
            # 常见目录名格式：nv_dispi.inf_amd64_xxxxxx
            m = re.match(r"^([^_].*?\.inf)_", name_low)
            key = m.group(1) if m else name_low.split("_")[0]
            sz = _dir_size_mb(entry)
            index.setdefault(key, []).append((str(entry), sz))
    except OSError:
        pass
    # 同名目录按体积降序，方便匹配
    for k in index:
        index[k].sort(key=lambda x: x[1], reverse=True)
    return index


def _get_in_use_inf_names() -> Set[str]:
    """查询当前系统所有设备正在使用的 oemXX.inf 集合。"""
    ps = (
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        "@(Get-CimInstance Win32_PnPSignedDriver -ErrorAction SilentlyContinue | "
        "Where-Object { $_.InfName -like 'oem*.inf' } | "
        "Select-Object -ExpandProperty InfName -Unique) | ConvertTo-Json -Compress"
    )
    code, out, _err = _run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=20.0)
    used: Set[str] = set()
    if code == 0 and out.strip():
        try:
            raw = json.loads(out.strip())
            if isinstance(raw, str):
                used.add(raw.strip().lower())
            elif isinstance(raw, list):
                for item in raw:
                    if item:
                        used.add(str(item).strip().lower())
        except Exception:
            pass
    return used


def _parse_pnputil_drivers(raw_text: str) -> List[Dict[str, str]]:
    """兼容中英文 Windows 的 pnputil /enum-drivers 输出解析。"""
    blocks: List[Dict[str, str]] = []
    cur: Dict[str, str] = {}

    def _flush() -> None:
        if cur.get("published_name"):
            blocks.append(dict(cur))
        cur.clear()

    for line in (raw_text or "").splitlines():
        s = line.strip()
        if not s:
            _flush()
            continue
        if ":" not in s and "：" not in s:
            continue
        sep = ":" if ":" in s else "："
        k, v = s.split(sep, 1)
        kl = k.strip().lower()
        val = v.strip()
        if kl in ("published name", "发布名称"):
            if cur.get("published_name"):
                _flush()
            cur["published_name"] = val.lower()
        elif kl in ("original name", "原始名称"):
            cur["original_name"] = val.lower()
        elif kl in ("provider name", "提供程序名称", "提供商名称"):
            cur["provider"] = val
        elif kl in ("class name", "类名"):
            cur["class_name"] = val
        elif kl in ("driver version", "驱动程序版本"):
            # 示例："12/03/2025 32.0.15.7688"
            parts = val.split()
            if len(parts) >= 2:
                cur["date"] = parts[0]
                cur["version"] = parts[1]
            else:
                cur["version"] = val
    _flush()
    return blocks


def scan_obsolete_driver_store() -> Dict[str, Any]:
    """扫描 Windows DriverStore 中的第三方驱动包，精准识别安全可清理的过时旧版驱动。"""
    code, out, err = _run_hidden(["pnputil", "/enum-drivers"], timeout=25.0)
    if code != 0 or not out.strip():
        return {
            "ok": False,
            "message": f"读取系统驱动仓库失败（{err or f'返回码 {code}'}）。",
            "all_entries": [],
            "obsolete_entries": [],
            "reclaimable_mb": 0.0,
        }

    raw_blocks = _parse_pnputil_drivers(out)
    in_use_set = _get_in_use_inf_names()
    repo_index = _build_repo_size_index()

    # 按 (original_name, provider) 分组判断哪一个版本最新
    grouped: Dict[Tuple[str, str], List[Dict[str, str]]] = {}
    for b in raw_blocks:
        key = (b.get("original_name", ""), (b.get("provider", "") or "").lower())
        grouped.setdefault(key, []).append(b)

    newest_pub_by_group: Dict[Tuple[str, str], str] = {}
    for gkey, glist in grouped.items():
        glist_sorted = sorted(
            glist,
            key=lambda x: (
                x.get("published_name", "") in in_use_set,
                _parse_version_tuple(x.get("version", "")),
            ),
            reverse=True,
        )
        newest_pub_by_group[gkey] = glist_sorted[0].get("published_name", "")

    entries: List[DriverStoreEntry] = []
    used_folder_cursor: Dict[str, int] = {}

    for b in raw_blocks:
        pub = b.get("published_name", "")
        orig = b.get("original_name", "")
        prov = b.get("provider", "未知")
        cls_name = b.get("class_name", "")
        ver = b.get("version", "--")
        dt = b.get("date", "--")
        in_use = pub in in_use_set

        gkey = (orig, prov.lower())
        group_cnt = len(grouped.get(gkey, []))
        is_newest = newest_pub_by_group.get(gkey) == pub

        # 估算体积（按 FileRepository 同名目录列表分配）
        folders = repo_index.get(orig, [])
        idx = used_folder_cursor.get(orig, 0)
        folder_path = ""
        size_mb = 0.0
        if idx < len(folders):
            folder_path, size_mb = folders[idx]
            used_folder_cursor[orig] = idx + 1
        elif folders:
            folder_path, size_mb = folders[-1]

        obsolete = False
        reason = "正在使用" if in_use else "唯一版本（建议保留）"
        if not in_use and group_cnt >= 2 and not is_newest:
            obsolete = True
            reason = f"已有更新版本（同包共存 {group_cnt} 份），当前无设备使用"

        entries.append(
            DriverStoreEntry(
                published_name=pub,
                original_name=orig,
                provider=prov,
                class_name=cls_name,
                date=dt,
                version=ver,
                in_use=in_use,
                obsolete=obsolete,
                size_mb=size_mb,
                folder_path=folder_path,
                reason=reason,
            )
        )

    obsolete_list = [e for e in entries if e.obsolete]
    obsolete_list.sort(key=lambda x: x.size_mb, reverse=True)
    reclaimable_mb = round(sum(e.size_mb for e in obsolete_list), 2)

    if obsolete_list:
        msg = f"共扫描 {len(entries)} 个第三方驱动包，发现 {len(obsolete_list)} 个可安全清理的旧版残留驱动（预计可释放约 {reclaimable_mb:.1f} MB）。"
    else:
        msg = f"共扫描 {len(entries)} 个第三方驱动包，驱动仓库非常干净，暂未发现过时冗余旧驱动。"

    return {
        "ok": True,
        "message": msg,
        "all_entries": entries,
        "obsolete_entries": obsolete_list,
        "reclaimable_mb": reclaimable_mb,
    }


def delete_obsolete_drivers(published_names: List[str]) -> Dict[str, Any]:
    """安全删除选中的旧驱动包（严格不加 /force，由 Windows 保证不删正在使用的驱动）。"""
    if not published_names:
        return {"ok": False, "deleted": [], "failed": [], "message": "未选中要清理的旧驱动。"}
    if not _is_admin():
        return {
            "ok": False,
            "need_admin": True,
            "deleted": [],
            "failed": [],
            "message": "清理系统驱动仓库（DriverStore）需要管理员权限，请用管理员身份启动轻盾管家后再执行。",
        }

    deleted: List[str] = []
    failed: List[Dict[str, str]] = []
    for pub in published_names:
        name = str(pub or "").strip().lower()
        if not re.fullmatch(r"oem\d+\.inf", name):
            failed.append({"name": name, "reason": "非法驱动名称格式"})
            continue
        code, out, err = _run_hidden(["pnputil", "/delete-driver", name], timeout=25.0)
        if code == 0:
            deleted.append(name)
        else:
            reason = (err or out).strip().splitlines()[-1] if (err or out).strip() else f"返回码 {code}"
            failed.append({"name": name, "reason": reason[:140]})

    msg = f"已安全删除 {len(deleted)} 个旧驱动残留"
    if failed:
        msg += f"，{len(failed)} 个因仍被系统保护或占用而跳过。"
    else:
        msg += "，C 盘驱动仓库空间已释放。"

    return {
        "ok": len(deleted) > 0,
        "deleted": deleted,
        "failed": failed,
        "message": msg,
    }
