"""轻盾管家 · AI 后台问题日志与成功方案记忆引擎

职责：
1. 持续记录电脑常发问题（如内存持续飙高、CPU 卡顿元凶、独显高负载、C 盘告急、常见后台偷跑等）；
2. 当 AI 或用户通过某套方案成功解决并回访确认满意时，记住该方案（issue_key -> 工具与参数）；
3. 下次再出现同类问题时，后台高负载提醒窗与 AI 领航员均可直接匹配“已记住方案”，一键照此执行；
4. 数据严格保存在本机 %LOCALAPPDATA%\\LiteGuard\\ai_memory.json，不混入代码仓库。
"""
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional


def _default_memory_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", ".")) / "LiteGuard"
    return base / "ai_memory.json"


class AIMemoryStore:
    """线程安全的本地问题日志 + 成功方案记忆库。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or _default_memory_path()
        self._lock = threading.Lock()
        self._data: Dict[str, Any] = {
            "version": 1,
            "issues": {},      # issue_key -> dict
            "playbooks": {},   # playbook_id -> dict
            "feedbacks": [],   # 最近 60 条回访记录
        }
        self._load()

    def _load(self) -> None:
        try:
            if self.path.exists():
                with open(self.path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    self._data["issues"] = raw.get("issues") if isinstance(raw.get("issues"), dict) else {}
                    self._data["playbooks"] = raw.get("playbooks") if isinstance(raw.get("playbooks"), dict) else {}
                    self._data["feedbacks"] = raw.get("feedbacks") if isinstance(raw.get("feedbacks"), list) else []
        except Exception:
            pass

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            tmp.replace(self.path)
        except Exception:
            pass

    # ---------------- 问题日志 ---------------- #

    def record_issue(
        self,
        issue_key: str,
        category: str,
        title: str,
        detail: str,
        metric_value: float = 0.0,
        target_app: str = "",
        source: str = "monitor",
    ) -> Dict[str, Any]:
        """登记一次检测到的问题，同签名自动聚合频次与最近发生时间。"""
        key = (issue_key or category or "general").strip().lower()
        now_ts = time.time()
        now_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_ts))
        with self._lock:
            issues = self._data["issues"]
            rec = issues.get(key)
            if rec is None:
                rec = {
                    "issue_key": key,
                    "category": category,
                    "title": title,
                    "detail": detail,
                    "target_app": target_app,
                    "count": 1,
                    "peak_value": round(float(metric_value), 1),
                    "first_seen": now_str,
                    "last_seen": now_str,
                    "last_ts": now_ts,
                    "source": source,
                }
                issues[key] = rec
            else:
                # 60 秒内同一问题只更新最新详情，不重复刷高次数
                if now_ts - float(rec.get("last_ts", 0.0)) >= 60.0:
                    rec["count"] = int(rec.get("count", 1)) + 1
                rec["title"] = title or rec.get("title", "")
                rec["detail"] = detail or rec.get("detail", "")
                if target_app:
                    rec["target_app"] = target_app
                rec["peak_value"] = max(float(rec.get("peak_value", 0.0)), round(float(metric_value), 1))
                rec["last_seen"] = now_str
                rec["last_ts"] = now_ts
                rec["source"] = source

            # 最多保留最近活跃的 80 条问题签名
            if len(issues) > 80:
                ordered = sorted(issues.items(), key=lambda kv: float(kv[1].get("last_ts", 0.0)), reverse=True)
                self._data["issues"] = dict(ordered[:80])
            self._save_locked()
            return dict(rec)

    def get_frequent_issues(self, limit: int = 12) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._data["issues"].values())
        items.sort(key=lambda x: (int(x.get("count", 0)), float(x.get("last_ts", 0.0))), reverse=True)
        return [dict(x) for x in items[:limit]]

    def clear_issues(self) -> None:
        with self._lock:
            self._data["issues"] = {}
            self._save_locked()

    # ---------------- 已验证成功方案记忆 ---------------- #

    def remember_solution(
        self,
        issue_key: str,
        category: str,
        issue_title: str,
        tool_name: str,
        arguments: Dict[str, Any],
        action_title: str,
        effect_summary: str = "",
        target_app: str = "",
    ) -> Dict[str, Any]:
        """用户回访确认满意后记住该执行方案；同问题同工具自动合并更新。"""
        ikey = (issue_key or category or tool_name).strip().lower()
        now_ts = time.time()
        now_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_ts))
        args_clean = dict(arguments or {})

        with self._lock:
            playbooks = self._data["playbooks"]
            existing_id: Optional[str] = None
            for pid, pb in playbooks.items():
                if (
                    pb.get("issue_key") == ikey
                    and pb.get("tool_name") == tool_name
                    and (pb.get("target_app") or "").lower() == (target_app or "").lower()
                ):
                    existing_id = pid
                    break

            if existing_id is not None:
                pb = playbooks[existing_id]
                pb["arguments"] = args_clean
                pb["action_title"] = action_title
                pb["issue_title"] = issue_title or pb.get("issue_title", "")
                pb["success_count"] = int(pb.get("success_count", 1)) + 1
                pb["last_effect"] = effect_summary or pb.get("last_effect", "")
                pb["updated_at"] = now_str
                pb["updated_ts"] = now_ts
                pb["enabled"] = True
            else:
                pid = uuid.uuid4().hex[:10]
                pb = {
                    "id": pid,
                    "issue_key": ikey,
                    "category": category or "general",
                    "issue_title": issue_title,
                    "target_app": target_app or "",
                    "tool_name": tool_name,
                    "arguments": args_clean,
                    "action_title": action_title,
                    "last_effect": effect_summary,
                    "success_count": 1,
                    "created_at": now_str,
                    "updated_at": now_str,
                    "updated_ts": now_ts,
                    "enabled": True,
                }
                playbooks[pid] = pb

            self._save_locked()
            return dict(pb)

    def record_feedback(
        self,
        action_title: str,
        tool_name: str,
        satisfied: bool,
        remembered: bool,
        issue_key: str = "",
        effect_summary: str = "",
    ) -> None:
        now_str = time.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            self._data["feedbacks"].insert(
                0,
                {
                    "time": now_str,
                    "action_title": action_title,
                    "tool_name": tool_name,
                    "issue_key": issue_key,
                    "satisfied": bool(satisfied),
                    "remembered": bool(remembered),
                    "effect": effect_summary[:180],
                },
            )
            self._data["feedbacks"] = self._data["feedbacks"][:60]
            # 若用户明确反馈“效果不好”，停用对应的同名记住方案，避免再次推荐
            if not satisfied and issue_key:
                ikey = issue_key.strip().lower()
                for pb in self._data["playbooks"].values():
                    if pb.get("issue_key") == ikey and pb.get("tool_name") == tool_name:
                        pb["enabled"] = False
            self._save_locked()

    def find_playbook(
        self,
        issue_key: str = "",
        category: str = "",
        target_app: str = "",
    ) -> Optional[Dict[str, Any]]:
        """按优先级匹配用户已记住的有效方案：精确 issue_key > 同类+同应用 > 同类通用方案。"""
        ikey = (issue_key or "").strip().lower()
        cat = (category or "").strip().lower()
        tapp = (target_app or "").strip().lower()

        with self._lock:
            pbs = [dict(p) for p in self._data["playbooks"].values() if p.get("enabled", True)]

        if not pbs:
            return None

        pbs.sort(key=lambda x: (int(x.get("success_count", 0)), float(x.get("updated_ts", 0.0))), reverse=True)

        if ikey:
            for pb in pbs:
                if (pb.get("issue_key") or "").lower() == ikey:
                    return pb
        if cat and tapp:
            for pb in pbs:
                if (pb.get("category") or "").lower() == cat and (pb.get("target_app") or "").lower() == tapp:
                    return pb
        if cat:
            for pb in pbs:
                if (pb.get("category") or "").lower() == cat and not pb.get("target_app"):
                    return pb
            for pb in pbs:
                if (pb.get("category") or "").lower() == cat:
                    return pb
        return None

    def list_playbooks(self) -> List[Dict[str, Any]]:
        with self._lock:
            pbs = [dict(p) for p in self._data["playbooks"].values() if p.get("enabled", True)]
        pbs.sort(key=lambda x: (int(x.get("success_count", 0)), float(x.get("updated_ts", 0.0))), reverse=True)
        return pbs

    def remove_playbook(self, playbook_id: str) -> bool:
        with self._lock:
            if playbook_id in self._data["playbooks"]:
                del self._data["playbooks"][playbook_id]
                self._save_locked()
                return True
        return False

    def clear_playbooks(self) -> None:
        with self._lock:
            self._data["playbooks"] = {}
            self._save_locked()

    def list_feedbacks(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(x) for x in self._data["feedbacks"][:limit]]

    # ---------------- 注入 AI 领航员的精简记忆上下文 ---------------- #

    def build_prompt_context(self) -> str:
        issues = self.get_frequent_issues(limit=4)
        pbs = self.list_playbooks()[:4]
        if not issues and not pbs:
            return ""
        lines: List[str] = ["[本机历史问题与已记住有效方案]"]
        if issues:
            lines.append("常发问题：")
            for it in issues:
                lines.append(
                    f"- {it.get('title')}（累计 {it.get('count', 1)} 次，最近 {it.get('last_seen', '')}，峰值 {it.get('peak_value', 0)}）"
                )
        if pbs:
            lines.append("用户已确认有效的记住方案（遇同类问题可优先推荐照此执行）：")
            for pb in pbs:
                lines.append(
                    f"- 针对「{pb.get('issue_title')}」→ 方案「{pb.get('action_title')}」(tool={pb.get('tool_name')}, 成功 {pb.get('success_count', 1)} 次, 效果={pb.get('last_effect', '')})"
                )
        return "\n".join(lines)
