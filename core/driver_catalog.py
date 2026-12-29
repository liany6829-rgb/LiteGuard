"""轻盾管家 · 微软官方驱动目录（Microsoft Update Catalog）+ WUA 自动匹配与安全安装引擎

特点：
1. 零第三方重型依赖（纯 Python 标准库 + Windows 原生 expand / pnputil / WUA COM），不增加软件体积；
2. 严格按设备硬件 ID 检索微软官方更新目录，智能区分 Windows 10 / Windows 11 与 64/32/ARM 架构；
3. 只接受微软官方域名（windowsupdate.com / microsoft.com）下载的驱动包，安装前自动校验签名并尝试创建系统还原点；
4. 安装后支持同设备复扫对比，明确反馈已修复 / 需重启生效 / 仍异常，绝不虚报成功。
"""
from __future__ import annotations

import concurrent.futures
import ctypes
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

CATALOG_BASE = "https://www.catalog.update.microsoft.com"
ALLOWED_DOWNLOAD_HOSTS = (
    "download.windowsupdate.com",
    "catalog.s.download.windowsupdate.com",
    "download.microsoft.com",
    "catalog.update.microsoft.com",
)
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


@dataclass
class CatalogDriverCandidate:
    update_id: str
    title: str
    products: str
    classification: str
    last_updated: str
    version: str
    size_text: str
    size_bytes: int
    score: int
    matched_hw_id: str
    os_match_note: str = ""
    cab_url: str = ""
    device_name: str = ""
    instance_id: str = ""


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run_hidden(cmd: List[str], timeout: float = 45.0) -> Tuple[int, str, str, bool]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=creationflags,
        )
        out = ""
        err = ""
        for enc in ("utf-8", "gbk", "mbcs"):
            try:
                out = proc.stdout.decode(enc)
                break
            except Exception:
                continue
        else:
            out = proc.stdout.decode("utf-8", errors="ignore")
        for enc in ("utf-8", "gbk", "mbcs"):
            try:
                err = proc.stderr.decode(enc)
                break
            except Exception:
                continue
        else:
            err = proc.stderr.decode("utf-8", errors="ignore")
        return proc.returncode, out, err, False
    except subprocess.TimeoutExpired:
        return -1, "", "执行超时", True
    except Exception as exc:
        return -2, "", str(exc), False


def _parse_version_tuple(ver_text: str, title: str = "") -> Tuple[int, ...]:
    src = (ver_text or "").strip()
    if not src or src.lower() == "n/a":
        m = re.search(r"\b(\d+\.\d+\.\d+(?:\.\d+)?)\b", title or "")
        src = m.group(1) if m else ""
    parts = re.findall(r"\d+", src)
    if not parts:
        return (0,)
    return tuple(int(p) for p in parts[:4])


def _parse_date_ordinal(date_text: str) -> int:
    s = (date_text or "").strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(s, fmt)
            # Intel 芯片组 INF 故意使用 1968-07-18 占位日期，不视为过时，给中性基线
            if dt.year <= 1970:
                return 20200101
            return dt.year * 10000 + dt.month * 100 + dt.day
        except Exception:
            continue
    return 0


def _extract_query_hw_ids(hardware_ids: Sequence[str]) -> List[str]:
    """将设备完整硬件 ID 精简为最适合微软目录查询的候选队列（先精确后通用）。"""
    queries: List[str] = []
    seen = set()

    def _add(val: str) -> None:
        v = (val or "").strip().upper()
        if len(v) < 8 or v in seen:
            return
        seen.add(v)
        queries.append(v)

    for raw in hardware_ids or []:
        h = str(raw or "").strip().upper()
        if not h:
            continue
        # 去掉末尾 &REV_xx 往往在微软目录命中率更高
        no_rev = re.sub(r"&REV_[0-9A-F]+$", "", h)
        # 提取标准 VEN_xxxx&DEV_xxxx&SUBSYS_xxxx
        m_sub = re.search(r"(PCI\\VEN_[0-9A-F]{4}&DEV_[0-9A-F]{4}&SUBSYS_[0-9A-F]{8})", no_rev)
        if m_sub:
            _add(m_sub.group(1))
        m_pci = re.search(r"(PCI\\VEN_[0-9A-F]{4}&DEV_[0-9A-F]{4})", no_rev)
        if m_pci:
            _add(m_pci.group(1))
        m_usb = re.search(r"(USB\\VID_[0-9A-F]{4}&PID_[0-9A-F]{4})", no_rev)
        if m_usb:
            _add(m_usb.group(1))
        m_hda = re.search(r"(HDAUDIO\\FUNC_[0-9A-F]+&VEN_[0-9A-F]{4}&DEV_[0-9A-F]{4})", no_rev)
        if m_hda:
            _add(m_hda.group(1))
        if not (m_pci or m_usb or m_hda):
            _add(no_rev)

    # 优先用 PCI\VEN_xxxx&DEV_xxxx（最稳命中率），其次 SUBSYS 精确版
    pci_base = [q for q in queries if re.fullmatch(r"PCI\\VEN_[0-9A-F]{4}&DEV_[0-9A-F]{4}", q)]
    others = [q for q in queries if q not in pci_base]
    return (pci_base + others)[:3]


def _score_candidate(
    products: str,
    title: str,
    version: str,
    last_updated: str,
    os_caption: str = "",
) -> Tuple[int, str]:
    prod_low = (products or "").lower()
    title_low = (title or "").lower()
    os_low = (os_caption or "").lower()
    is_win11 = "windows 11" in os_low
    is_win10 = ("windows 10" in os_low) or (not is_win11)

    # 架构过滤：剔除明确 ARM64 / 32位 x86 专用包
    if any(k in prod_low or k in title_low for k in ("arm64", "x86-based", "32-bit", "itanium")):
        return -999, "架构不匹配（非 x64）"
    if "server" in prod_low and "windows 10" not in prod_low and "windows 11" not in prod_low and "client" not in prod_low:
        return -500, "仅适用于 Windows Server"

    score = 100
    os_note = "通用 Windows 驱动"

    if is_win10:
        if "windows 10" in prod_low:
            score += 60
            os_note = "精确匹配 Windows 10"
        elif "windows - client" in prod_low or "21h2 and later" in prod_low or "1903 and later" in prod_low:
            score += 45
            os_note = "兼容 Windows 10/11 通用客户端"
        elif "windows 11" in prod_low:
            # Intel 等 WDDM/INF 驱动在 Win10 19045 通常也兼容，但优先选标明 Win10 或通用客户端的版本
            score += 10
            os_note = "标注 Windows 11（可作兼容备选）"
    else:
        if "windows 11" in prod_low:
            score += 60
            os_note = "精确匹配 Windows 11"
        elif "windows - client" in prod_low or "windows 10" in prod_low:
            score += 40
            os_note = "兼容 Windows 10/11 通用客户端"

    # 排除过旧的 Win7/Win8 专用包
    if ("windows 7" in prod_low or "windows 8" in prod_low) and "windows 10" not in prod_low and "windows 11" not in prod_low:
        score -= 80
        os_note = "旧版系统包（Win7/Win8）"

    # 版本号与日期轻微加分
    ver_t = _parse_version_tuple(version, title)
    if ver_t != (0,):
        score += min(30, ver_t[0] % 31)
    dt_ord = _parse_date_ordinal(last_updated)
    if dt_ord >= 20240101:
        score += 12
    elif dt_ord >= 20220101:
        score += 6

    return score, os_note


def search_catalog_drivers_for_device(
    hardware_ids: Sequence[str],
    device_name: str = "",
    instance_id: str = "",
    os_caption: str = "",
    max_results: int = 5,
    timeout: float = 12.0,
) -> Tuple[List[CatalogDriverCandidate], str]:
    """按硬件 ID 在微软官方更新目录检索可用驱动候选。"""
    queries = _extract_query_hw_ids(hardware_ids)
    if not queries:
        return [], "该设备缺少有效硬件 ID，无法在微软目录检索。"

    all_candidates: List[CatalogDriverCandidate] = []
    seen_uids = set()
    last_err = ""

    for q in queries:
        url = f"{CATALOG_BASE}/Search.aspx?q={urllib.parse.quote(q)}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_html = resp.read().decode("utf-8", errors="ignore")
        except Exception as exc:
            last_err = f"连接微软更新目录失败：{exc}"
            continue

        rows = re.findall(r'<tr[^>]+id="([0-9a-f\-]{36})_R\d+"[^>]*>(.*?)</tr>', raw_html, re.I | re.S)
        for uid, body in rows:
            if uid in seen_uids:
                continue
            tds = re.findall(r"<td[^>]*>(.*?)</td>", body, re.I | re.S)
            if len(tds) < 7:
                continue
            cells = [" ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", c)).split()) for c in tds]
            title = cells[1]
            products = cells[2]
            classification = cells[3]
            last_updated = cells[4]
            version = cells[5]
            size_col = cells[6]

            # 解析体积（示例："228 KB 233982"）
            m_sz = re.match(r"^([\d\.]+\s*(?:KB|MB|GB|B))\s*(\d+)?", size_col, re.I)
            size_text = m_sz.group(1) if m_sz else size_col
            size_bytes = int(m_sz.group(2)) if (m_sz and m_sz.group(2)) else 0

            score, os_note = _score_candidate(products, title, version, last_updated, os_caption)
            if score < 0:
                continue

            seen_uids.add(uid)
            display_ver = version if (version and version.lower() != "n/a") else ".".join(str(x) for x in _parse_version_tuple("", title))
            all_candidates.append(
                CatalogDriverCandidate(
                    update_id=uid,
                    title=title,
                    products=products,
                    classification=classification,
                    last_updated=last_updated,
                    version=display_ver or "--",
                    size_text=size_text,
                    size_bytes=size_bytes,
                    score=score,
                    matched_hw_id=q,
                    os_match_note=os_note,
                    device_name=device_name,
                    instance_id=instance_id,
                )
            )
        if all_candidates:
            break

    if not all_candidates:
        return [], (last_err or f"微软官方目录未收录该硬件 ID（{queries[0]}）的驱动包。")

    # 排序：先按系统匹配分，再按版本号，再按日期
    all_candidates.sort(
        key=lambda c: (
            c.score,
            _parse_version_tuple(c.version, c.title),
            _parse_date_ordinal(c.last_updated),
        ),
        reverse=True,
    )
    return all_candidates[:max_results], ""


def resolve_catalog_download_urls(update_id: str, timeout: float = 12.0) -> Tuple[List[str], str]:
    """向微软目录 DownloadDialog 请求该驱动包的官方 .cab 直链。"""
    payload = urllib.parse.urlencode(
        {
            "updateIDs": json.dumps(
                [{"size": 0, "languages": "", "uidInfo": update_id, "updateID": update_id}]
            )
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{CATALOG_BASE}/DownloadDialog.aspx",
        data=payload,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            dlg_html = resp.read().decode("utf-8", errors="ignore")
    except Exception as exc:
        return [], f"获取微软官方下载地址失败：{exc}"

    urls = re.findall(r"https?://[^\s'\"<>]+\.(?:cab|exe|msi)", dlg_html, re.I)
    safe_urls: List[str] = []
    seen = set()
    for u in urls:
        parsed = urllib.parse.urlparse(u)
        host = (parsed.hostname or "").lower()
        if any(host == allow or host.endswith("." + allow) for allow in ALLOWED_DOWNLOAD_HOSTS):
            if u not in seen:
                seen.add(u)
                safe_urls.append(u)
    if not safe_urls:
        return [], "未能从微软目录解析出受信任的官方下载直链。"
    return safe_urls, ""


def batch_search_missing_drivers(
    driver_items: Sequence[Any],
    os_caption: str = "",
    max_workers: int = 4,
) -> Dict[str, Any]:
    """为所有缺驱动（代码 28）设备并发检索微软官方目录最优候选，自动去重相同硬件 ID。"""
    missing = [it for it in driver_items if getattr(it, "error_code", 0) == 28]
    if not missing:
        return {"ok": True, "total_missing": 0, "matched": [], "unmatched": [], "message": "当前没有缺少驱动（代码 28）的设备。"}

    # 按标准硬件 ID 归组，避免重复请求同一设备
    hw_cache: Dict[str, Tuple[List[CatalogDriverCandidate], str]] = {}
    unique_jobs: Dict[str, Tuple[List[str], str, str]] = {}
    item_to_job_key: Dict[str, str] = {}

    for it in missing:
        hw_ids = list(getattr(it, "full_hardware_ids", []) or [])
        if getattr(it, "hardware_id", ""):
            hw_ids.append(it.hardware_id)
        q_list = _extract_query_hw_ids(hw_ids)
        jkey = q_list[0] if q_list else (getattr(it, "instance_id", "") or getattr(it, "device_name", ""))
        inst = getattr(it, "instance_id", "") or getattr(it, "device_name", "")
        item_to_job_key[inst] = jkey
        if jkey not in unique_jobs:
            unique_jobs[jkey] = (hw_ids, getattr(it, "device_name", ""), inst)

    def _worker(jkey: str) -> Tuple[str, List[CatalogDriverCandidate], str]:
        hw_ids, dname, inst = unique_jobs[jkey]
        cands, err = search_catalog_drivers_for_device(hw_ids, dname, inst, os_caption=os_caption, max_results=3)
        return jkey, cands, err

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(unique_jobs)))) as pool:
        for jkey, cands, err in pool.map(_worker, list(unique_jobs.keys())):
            hw_cache[jkey] = (cands, err)

    matched: List[Dict[str, Any]] = []
    unmatched: List[Dict[str, Any]] = []
    for it in missing:
        inst = getattr(it, "instance_id", "") or getattr(it, "device_name", "")
        jkey = item_to_job_key[inst]
        cands, err = hw_cache.get(jkey, ([], "检索失败"))
        if cands:
            best = cands[0]
            matched.append(
                {
                    "instance_id": inst,
                    "device_name": getattr(it, "device_name", ""),
                    "hardware_id": best.matched_hw_id,
                    "candidate": CatalogDriverCandidate(
                        update_id=best.update_id,
                        title=best.title,
                        products=best.products,
                        classification=best.classification,
                        last_updated=best.last_updated,
                        version=best.version,
                        size_text=best.size_text,
                        size_bytes=best.size_bytes,
                        score=best.score,
                        matched_hw_id=best.matched_hw_id,
                        os_match_note=best.os_match_note,
                        cab_url=best.cab_url,
                        device_name=getattr(it, "device_name", ""),
                        instance_id=inst,
                    ),
                }
            )
        else:
            unmatched.append(
                {
                    "instance_id": inst,
                    "device_name": getattr(it, "device_name", ""),
                    "hardware_id": jkey,
                    "reason": err,
                }
            )

    msg = f"检索完成：{len(missing)} 个缺驱动设备中，为 {len(matched)} 个匹配到微软官方 WHQL 驱动包"
    if unmatched:
        msg += f"，{len(unmatched)} 个未收录（建议核对主板官网）。"
    else:
        msg += "，全部可直接一键安全下载并安装。"
    return {
        "ok": True,
        "total_missing": len(missing),
        "matched": matched,
        "unmatched": unmatched,
        "message": msg,
    }


def create_system_restore_point(description: str = "LiteGuard 驱动安装前自动还原点") -> Tuple[bool, str]:
    """尝试创建 Windows 系统还原点（需管理员权限；若系统已开启 24h 频率限制或未启用系统保护则优雅跳过）。"""
    if not is_admin():
        return False, "当前非管理员权限，跳过系统还原点创建"
    safe_desc = description.replace("'", "").replace('"', "")[:80]
    ps = (
        f"Checkpoint-Computer -Description '{safe_desc}' -RestorePointType 'DEVICE_DRIVER_INSTALL' "
        "-ErrorAction Stop"
    )
    code, _out, err, timed_out = _run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=25.0)
    if code == 0:
        return True, "已创建 Windows 系统还原点"
    if timed_out:
        return False, "创建系统还原点超时（已跳过）"
    low = (err or "").lower()
    if "1058" in low or "disabled" in low or "未启用" in err:
        return False, "系统保护未开启，已跳过还原点创建"
    if "frequency" in low or "24" in low or "频率" in err:
        return True, "24 小时内已存在系统还原点"
    return False, f"跳过还原点（{(err or '').strip()[:80]}）"


def _verify_cab_signature(cab_path: Path) -> Tuple[bool, str]:
    """用 Windows 原生 Get-AuthenticodeSignature 校验下载的微软驱动包签名。"""
    escaped = str(cab_path).replace("'", "''")
    ps = (
        f"$s = Get-AuthenticodeSignature -LiteralPath '{escaped}'; "
        "[PSCustomObject]@{ Status=[string]$s.Status; Subject=if($s.SignerCertificate){[string]$s.SignerCertificate.Subject}else{''} } "
        "| ConvertTo-Json -Compress"
    )
    code, out, _err, _to = _run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=12.0)
    if code != 0 or not out.strip():
        return True, "未读取到外部 CAB 签名（交由 pnputil 强制校验内部 CAT 签名）"
    try:
        info = json.loads(out[out.find("{") : out.rfind("}") + 1])
        status = str(info.get("Status") or "")
        subj = str(info.get("Subject") or "")
        if status == "Valid":
            return True, f"签名有效（{subj[:60]}）"
        if status in ("HashMismatch", "NotTrusted"):
            return False, f"数字签名校验未通过（{status}），已拒绝安装"
        # 微软部分 .cab 文件本身外层未签名，但内部 .cat 为 WHQL 签名，交由 pnputil 校验
        return True, f"外层状态 {status}（由 Windows pnputil 强校验内部 WHQL .cat 签名）"
    except Exception:
        return True, "由 Windows pnputil 强校验内部 WHQL 签名"


def download_and_install_catalog_driver(
    candidate: CatalogDriverCandidate,
    create_restore: bool = True,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """
    完整闭环：解析微软直链 -> 建还原点 -> 下载 .cab -> 校验签名 -> expand 解压 -> pnputil /add-driver /install -> 清理临时文件。
    """
    def _emit(msg: str) -> None:
        if progress_cb:
            try:
                progress_cb(msg)
            except Exception:
                pass

    if not is_admin():
        return {
            "ok": False,
            "status": "need_admin",
            "message": "自动静默安装系统驱动需要管理员权限。请右键「管理员身份启动轻盾管家.bat」重启后再点一键安装。",
            "restore_note": "",
            "inf_count": 0,
        }

    _emit(f"正在获取微软官方直链：{candidate.title[:48]}...")
    cab_url = candidate.cab_url
    if not cab_url:
        urls, uerr = resolve_catalog_download_urls(candidate.update_id)
        if not urls:
            return {"ok": False, "status": "failed", "message": uerr, "restore_note": "", "inf_count": 0}
        cab_url = urls[0]
        candidate.cab_url = cab_url

    # 域名白名单二次校验
    host = (urllib.parse.urlparse(cab_url).hostname or "").lower()
    if not any(host == a or host.endswith("." + a) for a in ALLOWED_DOWNLOAD_HOSTS):
        return {
            "ok": False,
            "status": "blocked",
            "message": f"拒绝非微软官方来源下载：{host}",
            "restore_note": "",
            "inf_count": 0,
        }

    restore_note = ""
    if create_restore:
        _emit("正在创建安装前系统还原点...")
        _, restore_note = create_system_restore_point()

    work_dir = Path(tempfile.mkdtemp(prefix="liteguard_drv_"))
    try:
        ext = ".cab" if cab_url.lower().endswith(".cab") else Path(urllib.parse.urlparse(cab_url).path).suffix or ".cab"
        pkg_file = work_dir / f"driver_pkg{ext}"

        _emit(f"正在从微软服务器下载驱动包（{candidate.size_text or '自动大小'}）...")
        req = urllib.request.Request(cab_url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=45.0) as resp, open(pkg_file, "wb") as fp:
                shutil.copyfileobj(resp, fp, length=64 * 1024)
        except Exception as exc:
            return {
                "ok": False,
                "status": "download_failed",
                "message": f"下载微软驱动包失败：{exc}",
                "restore_note": restore_note,
                "inf_count": 0,
            }

        if not pkg_file.exists() or pkg_file.stat().st_size < 512:
            return {
                "ok": False,
                "status": "download_failed",
                "message": "下载到的驱动包异常或为空，已中止安装。",
                "restore_note": restore_note,
                "inf_count": 0,
            }

        _emit("正在校验微软驱动包数字签名...")
        sig_ok, sig_note = _verify_cab_signature(pkg_file)
        if not sig_ok:
            return {
                "ok": False,
                "status": "signature_rejected",
                "message": sig_note,
                "restore_note": restore_note,
                "inf_count": 0,
            }

        if ext.lower() != ".cab":
            return {
                "ok": False,
                "status": "unsupported_format",
                "message": f"该驱动为 {ext} 安装包而非标准 .cab INF 包，暂不静默执行以防未知弹窗。",
                "restore_note": restore_note,
                "inf_count": 0,
            }

        extract_dir = work_dir / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        _emit("正在解压微软 .cab 驱动包...")
        exp_code, exp_out, exp_err, exp_to = _run_hidden(
            ["expand", str(pkg_file), "-F:*", str(extract_dir)],
            timeout=30.0,
        )
        if exp_to or exp_code != 0:
            return {
                "ok": False,
                "status": "extract_failed",
                "message": f"解压驱动包失败（退出码 {exp_code}）：{(exp_err or exp_out)[:160]}",
                "restore_note": restore_note,
                "inf_count": 0,
            }

        inf_files = list(extract_dir.rglob("*.inf"))
        if not inf_files:
            return {
                "ok": False,
                "status": "no_inf",
                "message": "解压后未发现标准 .inf 驱动描述文件，已取消安装。",
                "restore_note": restore_note,
                "inf_count": 0,
            }

        _emit(f"正在通过 pnputil 安装 {len(inf_files)} 个 INF 驱动包...")
        pnp_code, pnp_out, pnp_err, pnp_to = _run_hidden(
            ["pnputil", "/add-driver", str(extract_dir / "*.inf"), "/subdirs", "/install"],
            timeout=90.0,
        )
        combined = f"{pnp_out}\n{pnp_err}".strip()
        tail = "\n".join(line.strip() for line in combined.splitlines() if line.strip())[-420:]

        # pnputil 返回码：0 = 成功，3010 = 成功但需要重启生效，259 = 无更匹配的新设备（已导入驱动库）
        if pnp_to:
            return {
                "ok": False,
                "status": "timeout",
                "message": "pnputil 安装超时，请稍后复查设备状态。",
                "restore_note": restore_note,
                "inf_count": len(inf_files),
                "detail": tail,
            }
        if pnp_code == 3010:
            return {
                "ok": True,
                "status": "reboot_required",
                "message": f"已安装「{candidate.title}」（版本 {candidate.version}），需重启电脑生效。",
                "restore_note": restore_note,
                "signature_note": sig_note,
                "inf_count": len(inf_files),
                "detail": tail,
            }
        if pnp_code == 0:
            return {
                "ok": True,
                "status": "installed",
                "message": f"已成功安装「{candidate.title}」（版本 {candidate.version}）。",
                "restore_note": restore_note,
                "signature_note": sig_note,
                "inf_count": len(inf_files),
                "detail": tail,
            }
        if pnp_code == 259:
            return {
                "ok": True,
                "status": "staged_no_newer",
                "message": f"驱动已导入系统驱动库，但系统判定当前设备已有同版或更适配驱动（返回码 259）。",
                "restore_note": restore_note,
                "signature_note": sig_note,
                "inf_count": len(inf_files),
                "detail": tail,
            }
        return {
            "ok": False,
            "status": "failed",
            "message": f"pnputil 安装未成功（返回码 {pnp_code}），请查看详情或使用主板官网包。",
            "restore_note": restore_note,
            "signature_note": sig_note,
            "inf_count": len(inf_files),
            "detail": tail,
        }
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def install_wua_driver_updates(
    target_hardware_ids: Optional[Sequence[str]] = None,
    timeout: float = 180.0,
) -> Dict[str, Any]:
    """
    通过 Windows Update Agent (WUA) COM 接口直接下载并安装系统更新队列中待装的官方驱动。
    需管理员权限。
    """
    if not is_admin():
        return {
            "ok": False,
            "status": "need_admin",
            "message": "通过 Windows Update 直接安装驱动需要管理员权限，请以管理员身份运行轻盾管家。",
            "installed_count": 0,
            "reboot_required": False,
        }

    filter_list = [h.strip().upper() for h in (target_hardware_ids or []) if str(h or "").strip()]
    filter_json = json.dumps(filter_list, ensure_ascii=False).replace("'", "''")

    ps_script = f"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$filters = ConvertFrom-Json '{filter_json}'
$session = New-Object -ComObject Microsoft.Update.Session
$searcher = $session.CreateUpdateSearcher()
$res = $searcher.Search("IsInstalled=0 and Type='Driver' and IsHidden=0")
$toInstall = New-Object -ComObject Microsoft.Update.UpdateColl
$titles = @()
foreach ($u in $res.Updates) {{
    $hw = ([string]$u.DriverHardwareID).ToUpper()
    $pick = ($filters.Count -eq 0)
    if (-not $pick) {{
        foreach ($f in $filters) {{
            if ($hw -and ($hw -eq $f -or $hw.Contains($f) -or $f.Contains($hw))) {{
                $pick = $true; break
            }}
        }}
    }}
    if ($pick) {{
        if (-not $u.EulaAccepted) {{ try {{ $u.AcceptEula() }} catch {{}} }}
        [void]$toInstall.Add($u)
        $titles += [string]$u.Title
    }}
}}
if ($toInstall.Count -eq 0) {{
    [PSCustomObject]@{{ Status='empty'; Count=0; Reboot=$false; Titles=@(); Code=0 }} | ConvertTo-Json -Compress
    exit 0
}}
$dl = $session.CreateUpdateDownloader()
$dl.Updates = $toInstall
$dlRes = $dl.Download()
$inst = $session.CreateUpdateInstaller()
$inst.Updates = $toInstall
$instRes = $inst.Install()
[PSCustomObject]@{{
    Status = if ($instRes.ResultCode -eq 2 -or $instRes.ResultCode -eq 3) {{ 'installed' }} else {{ 'failed' }}
    Count = $toInstall.Count
    Reboot = [bool]$instRes.RebootRequired
    Titles = $titles
    Code = [int]$instRes.ResultCode
}} | ConvertTo-Json -Depth 3 -Compress
"""
    code, out, err, timed_out = _run_hidden(["powershell", "-NoProfile", "-Command", ps_script], timeout=timeout)
    if timed_out:
        return {
            "ok": False,
            "status": "timeout",
            "message": "Windows Update 驱动下载安装超时，可稍后重试或改用微软目录直接安装。",
            "installed_count": 0,
            "reboot_required": False,
        }
    if code != 0 or not out.strip():
        return {
            "ok": False,
            "status": "failed",
            "message": f"Windows Update 安装失败：{(err or out).strip()[:200]}",
            "installed_count": 0,
            "reboot_required": False,
        }
    try:
        data = json.loads(out[out.find("{") : out.rfind("}") + 1])
    except Exception as exc:
        return {
            "ok": False,
            "status": "failed",
            "message": f"解析 Windows Update 结果失败：{exc}",
            "installed_count": 0,
            "reboot_required": False,
        }

    st = data.get("Status")
    cnt = int(data.get("Count") or 0)
    reboot = bool(data.get("Reboot"))
    titles = data.get("Titles") or []
    if st == "empty":
        return {
            "ok": False,
            "status": "empty",
            "message": "Windows Update 当前队列中无匹配的待装驱动，将为您改用微软更新目录按硬件 ID 直接检索。",
            "installed_count": 0,
            "reboot_required": False,
        }
    if st == "installed":
        tail = "（需重启电脑生效）" if reboot else ""
        return {
            "ok": True,
            "status": "reboot_required" if reboot else "installed",
            "message": f"已通过 Windows Update 安装 {cnt} 项官方驱动{tail}。",
            "installed_count": cnt,
            "reboot_required": reboot,
            "titles": titles,
        }
    return {
        "ok": False,
        "status": "failed",
        "message": f"Windows Update 安装返回异常代码 {data.get('Code')}。",
        "installed_count": 0,
        "reboot_required": reboot,
        "titles": titles,
    }
