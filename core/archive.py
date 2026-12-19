"""存档：全量快照（词库 + 全部设置）。

按用户设计文档（《存档功能的详细解释》）实现：

1. **实时自动存档**（固定槽位 `live`）
   - 永远跟进当前设置：用户改任何东西，它都立刻被覆盖成最新状态
   - **不能应用**（它本身就是当前状态）、不能删除
   - 排在列表最上方

2. **手动存档**：用户点「导出当前设置到存档槽」时新建，随时可应用

3. **备份存档**：应用某个存档前，如果"当前未保存的设置"与**已有存档**都不相同，
   就新建一份备份（保存用户即将被覆盖的状态）；如果已有完全相同的存档，则不再新建

4. **覆写到当前存档**：应用过某个存档、之后又改了设置，该存档行会出现
   「将当前设置覆写到该存档」按钮，二次确认后覆盖（原内容会丢）
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

ARCHIVE_DIR = "archives"
LIVE_SLOT_ID = "live"
LIVE_SLOT_NAME = "实时自动存档"
#: 记录"最近一次应用的是哪个存档"，用于面板显示"覆写到该存档"
META_FILE = "_meta.json"

KIND_LIVE = "live"
KIND_MANUAL = "manual"
KIND_BACKUP = "backup"
KIND_LABELS = {KIND_LIVE: "实时", KIND_MANUAL: "手动", KIND_BACKUP: "备份"}
#: 自动备份最多保留多少份（超了要用户确认才删最旧的）
BACKUP_LIMIT = 20

#: 存档要带的设置：面板上所有用户可调项
ARCHIVED_SETTINGS = (
    "enabled",
    "mode",
    "observe_only",
    "judge_provider_id",
    "rewrite_provider_id",
    "fallback_provider_ids",
    "judge_timeout_seconds",
    "rewrite_timeout_seconds",
    "merge_judge_rewrite",
    "merged_output_format",
    "read_context",
    "global_check",
    "global_check_every",
    "judge_persona",
    "rewrite_persona",
    "strict_marked_guard",
    "rewrite_minimal_change",
    "example_catalog_limit",
    "rewrite_min_len_percent",
    "rewrite_max_len_percent",
    "min_chars",
    "reply_max_chars",
    "judge_extra_prompt",
    "rewrite_extra_prompt",
    "example_persona_name",
    "blacklist",
)


def _safe_name(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|]+", "_", (name or "").strip())
    return name[:40] or "未命名"


def _stamp_minute() -> str:
    return time.strftime("%m-%d %H:%M", time.localtime())


def _stamp_ymd_hm() -> str:
    """2026-11-29 16:39 —— 自动备份与手动存档的默认名字都用它"""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime())


def _stamp_full() -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime())


class BackupLimitReached(Exception):
    """自动备份已达上限：再存一份就要删掉最旧的那份。"""

    def __init__(self, oldest: dict):
        super().__init__("自动备份已达上限")
        self.oldest = oldest


class ArchiveStore:
    def __init__(self, plugin_dir: str | Path):
        self.dir = Path(plugin_dir) / ARCHIVE_DIR
        self.dir.mkdir(parents=True, exist_ok=True)

    # ---------- 路径 ----------
    def _path(self, slot_id: str) -> Path | None:
        slot_id = (slot_id or "").strip()
        if not slot_id or "/" in slot_id or "\\" in slot_id or ".." in slot_id:
            return None
        path = self.dir / (slot_id + ".json")
        try:
            if path.resolve().parent != self.dir.resolve():
                return None
        except OSError:
            return None
        return path if path.exists() else None

    # ---------- meta（最近应用的存档） ----------
    def _meta(self) -> dict:
        path = self.dir / META_FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def _save_meta(self, meta: dict) -> None:
        try:
            (self.dir / META_FILE).write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass

    def last_applied(self) -> str:
        return str(self._meta().get("last_applied") or "")

    def _set_last_applied(self, slot_id: str) -> None:
        meta = self._meta()
        meta["last_applied"] = slot_id
        self._save_meta(meta)

    # ---------- 读 ----------
    def _read(self, path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            return None
        return data if isinstance(data, dict) and isinstance(data.get("lexicons"), dict) else None

    def _row(self, path: Path, data: dict) -> dict:
        lexicons = data.get("lexicons") or {}
        libs = {
            key: len((payload or {}).get("items") or [])
            for key, payload in lexicons.items()
            if isinstance(payload, dict) and key != "version"
        }
        kind = data.get("kind") or (KIND_BACKUP if data.get("auto") else KIND_MANUAL)
        if path.stem == LIVE_SLOT_ID:
            kind = KIND_LIVE
        return {
            "id": path.stem,
            "name": data.get("name") or path.stem,
            "created_at": data.get("created_at") or _stamp_full(),
            "kind": kind,
            "kind_label": KIND_LABELS.get(kind, kind),
            "auto": kind == KIND_LIVE,
            "libraries": libs,
            "items": sum(libs.values()),
            "mtime": path.stat().st_mtime,
        }

    def list(self) -> list[dict]:
        """实时存档永远第一；其余按时间倒序。"""
        live: list[dict] = []
        rest: list[dict] = []
        for path in self.dir.glob("*.json"):
            if path.name.startswith("diagnostics-") or path.name.startswith("_"):
                continue
            data = self._read(path)
            if data is None:
                continue
            row = self._row(path, data)
            (live if row["kind"] == KIND_LIVE else rest).append(row)
        rest.sort(key=lambda r: (r["mtime"], r["id"]), reverse=True)
        return live + rest

    def load(self, slot_id: str) -> dict | None:
        path = self._path(slot_id)
        return self._read(path) if path else None

    # ---------- 写 ----------
    def _payload(self, name: str, lexicons: dict, settings: dict, *, kind: str, style: dict | None = None) -> dict:
        return {
            "name": name,
            "created_at": _stamp_full(),
            "kind": kind,
            "version": 3,
            "lexicons": lexicons,
            "settings": {k: settings.get(k) for k in ARCHIVED_SETTINGS if k in settings},
            "style": style or {"profiles": [], "active": ""},
        }

    def save_live(self, lexicons: dict, settings: dict, style: dict | None = None) -> None:
        """实时自动存档：覆盖写，永远等于当前状态。"""
        payload = self._payload(LIVE_SLOT_NAME, lexicons, settings, kind=KIND_LIVE, style=style)
        (self.dir / f"{LIVE_SLOT_ID}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def save(self, name: str, lexicons: dict, settings: dict, *, kind: str = KIND_MANUAL,
             style: dict | None = None) -> dict:
        now = time.time()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        ms = int((now % 1) * 1000)
        tag = hashlib.sha1((name or "slot").encode("utf-8")).hexdigest()[:6]
        slot_id = f"{stamp}{ms:03d}-{tag}"
        while (self.dir / f"{slot_id}.json").exists():
            slot_id += "x"
        payload = self._payload(name, lexicons, settings, kind=kind, style=style)
        (self.dir / f"{slot_id}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return {"id": slot_id, "name": payload["name"], "created_at": payload["created_at"]}

    def backups(self) -> list[dict]:
        """所有自动备份（按时间倒序，最新的在前）。"""
        return [row for row in self.list() if row["kind"] == KIND_BACKUP]

    def backup_limit_reached(self) -> dict | None:
        """备份到上限时返回最旧的一份（供上层提示"保存会丢掉它"）。"""
        backups = self.backups()
        if len(backups) < BACKUP_LIMIT:
            return None
        return backups[-1]

    def save_backup(self, lexicons: dict, settings: dict, *, force: bool = False,
                    style: dict | None = None) -> dict | None:
        """应用前备份。

        - 已有完全相同的存档 → 返回 None，不重复建
        - 备份已达上限且没给 force → 抛 BackupLimitReached（带上最旧那份，供面板提示）
        - 给了 force → 删掉最旧的再建新的
        """
        if self.find_same(lexicons, settings):
            return None
        oldest = self.backup_limit_reached()
        if oldest is not None:
            if not force:
                raise BackupLimitReached(oldest)
            try:
                self.delete(oldest["id"])
            except (ValueError, OSError):
                pass
        return self.save(f"自动备份 {_stamp_ymd_hm()}", lexicons, settings, kind=KIND_BACKUP, style=style)

    def overwrite(self, slot_id: str, lexicons: dict, settings: dict) -> bool:
        """把当前设置覆写进已有存档（保留原名字/时间）。"""
        path = self._path(slot_id)
        if path is None or path.stem == LIVE_SLOT_ID:
            return False
        data = self._read(path) or {}
        payload = self._payload(
            str(data.get("name") or path.stem),
            lexicons,
            settings,
            kind=str(data.get("kind") or KIND_MANUAL),
        )
        payload["created_at"] = data.get("created_at") or payload["created_at"]
        payload["overwritten_at"] = _stamp_full()
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return True

    def rename(self, slot_id: str, name: str) -> bool:
        """重命名手动/备份存档；实时自动存档名字固定，不允许改。"""
        name = (name or "").strip()
        if not name:
            raise ValueError("存档名称不能为空")
        if len(name) > 40:
            raise ValueError("存档名称最长 40 字")
        path = self._path(slot_id)
        if path is None:
            return False
        if path.stem == LIVE_SLOT_ID:
            raise ValueError("实时自动存档名称固定，不能重命名")
        data = self._read(path) or {}
        data["name"] = name
        # 重命名备份 = 把它"转正"成一般存档：不再计入自动备份上限，也不会被自动清理
        if data.get("kind") == KIND_BACKUP:
            data["kind"] = KIND_MANUAL
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return True

    def delete(self, slot_id: str) -> bool:
        path = self._path(slot_id)
        if path is None:
            return False
        data = self._read(path) or {}
        kind = data.get("kind") or (KIND_BACKUP if data.get("auto") else KIND_MANUAL)
        if path.stem == LIVE_SLOT_ID or kind == KIND_LIVE:
            raise ValueError("实时自动存档是安全网，不能删除")
        try:
            path.unlink()
            return True
        except OSError:
            return False

    # ---------- 比较 ----------
    def _project(self, settings: dict) -> dict:
        return {k: settings.get(k) for k in ARCHIVED_SETTINGS if k in settings}

    def same_as(self, slot: dict, lexicons: dict, settings: dict) -> bool:
        stored = slot.get("settings") or {}
        return stored == self._project(settings) and (slot.get("lexicons") or {}) == lexicons

    def find_same(self, lexicons: dict, settings: dict) -> dict | None:
        """在已有存档里找一份和当前完全一致的（排除实时存档）。"""
        for row in self.list():
            if row["kind"] == KIND_LIVE:
                continue
            data = self.load(row["id"])
            if data and self.same_as(data, lexicons, settings):
                return row
        return None

    def prune_legacy(self) -> int:
        """清理旧版本遗留：重复的"应用前自动备份"只留最新一份，并统一叫"自动备份"。"""
        candidates: list[Path] = []
        for path in self.dir.glob("*.json"):
            if path.stem == LIVE_SLOT_ID:
                continue
            data = self._read(path)
            if not data:
                continue
            if data.get("name") in ("应用前自动备份", "pre-apply-backup"):
                candidates.append(path)
        removed = 0
        if candidates:
            candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            keep = candidates[0]
            data = self._read(keep) or {}
            data["name"] = "自动备份（旧版迁移）"
            data["kind"] = KIND_BACKUP
            keep.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            for path in candidates[1:]:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        # 旧的 autosave-* 也清掉（现在只有 live 一份）
        for path in self.dir.glob("autosave-*.json"):
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
        return removed

    # ---------- 导入 ----------
    def normalize_import(self, payload: Any) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("存档格式不对（应为 JSON 对象）")
        lexicons = payload.get("lexicons")
        if not isinstance(lexicons, dict):
            raise ValueError("存档里没有 lexicons")
        settings = payload.get("settings") if isinstance(payload.get("settings"), dict) else {}
        return {
            "name": str(payload.get("name") or "导入的存档"),
            "lexicons": lexicons,
            "settings": {k: v for k, v in settings.items() if k in ARCHIVED_SETTINGS},
        }
