"""持久化：词库、统计、观察日志。

设计要点：
- 全部落地成插件目录下的 JSON 文件，改词库不用改代码、不用重启
- 写入走临时文件 + os.replace，避免写一半断电把词库写坏
- 读失败一律回落到默认值并备份坏文件，绝不让插件因为一个坏 JSON 起不来
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import defaults
from .models import (
    KIND_SINGLE,
    LIB_FISH,
    LIB_FORBIDDEN,
    LIB_KEYS,
    LIB_POSITIVE,
    LIB_TITLES,
    LexiconItem,
)

LEXICONS_FILE = "lexicons.json"
STATS_FILE = "stats.json"
LOGS_FILE = "logs.json"
ARCHIVE_DIR = "archives"


def _read_json(path: Path) -> Any:
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class JsonStore:
    """一个 JSON 文件的读写封装（带内存缓存 + 文件时间戳校验）。

    缓存必须校验 mtime：词库可能被面板、dev 脚本、甚至另一个插件实例改掉，
    只认内存缓存会读到旧数据（面板显示新词库，试跑却用旧词库判定）。
    """

    def __init__(self, path: Path, factory):
        self.path = Path(path)
        self._factory = factory
        self._lock = threading.RLock()
        self._data: Any = None
        self._mtime_ns: int | None = None

    def _file_mtime(self) -> int | None:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return None

    def load(self, *, force: bool = False) -> Any:
        with self._lock:
            mtime = self._file_mtime()
            if self._data is not None and not force and mtime == self._mtime_ns:
                return self._data
            data = None
            if mtime is not None:
                try:
                    data = _read_json(self.path)
                except Exception:
                    # 坏文件备份一份，便于用户手动救回来
                    try:
                        broken = self.path.with_suffix(f".broken-{int(time.time())}.json")
                        shutil.copy2(self.path, broken)
                    except Exception:
                        pass
                    data = None
            if not isinstance(data, dict):
                data = self._factory()
                self._data = data
                self.save()
                return data
            self._data = data
            self._mtime_ns = self._file_mtime()
            return data

    data = property(load)

    def save(self) -> None:
        with self._lock:
            if self._data is None:
                return
            try:
                _write_json(self.path, self._data)
                self._mtime_ns = self._file_mtime()
            except Exception:
                # 落盘失败不该影响消息发送，日志由调用方记
                pass

    def save(self) -> None:
        with self._lock:
            if self._data is None:
                return
            try:
                _write_json(self.path, self._data)
            except Exception:
                # 落盘失败不该影响消息发送，日志由调用方记
                pass

    def replace(self, new_data: dict) -> None:
        with self._lock:
            self._data = new_data
            self.save()


class LexiconStore:
    """三词库的读写与增删改。"""

    def __init__(self, plugin_dir: str | Path):
        self.plugin_dir = Path(plugin_dir)
        self._store = JsonStore(self.plugin_dir / LEXICONS_FILE, defaults.default_lexicons)

    # ---------- 读 ----------
    def load(self, *, force: bool = False) -> dict:
        data = self._store.load(force=force)
        return self._migrate(data)

    def _migrate(self, data: dict) -> dict:
        """补齐缺字段、补回被误删的内置词条。"""
        changed = False
        if int(data.get("version") or 0) < defaults.LEXICONS_VERSION:
            data["version"] = defaults.LEXICONS_VERSION
            changed = True
        # v4：旧的内置鱼言鱼语词条下架（用户自建库取代它们）。
        # 老用户的 lexicons.json 里可能还留着这些 builtin 条目，这里清掉，免得占着列表。
        # v5：新的默认内置鱼言鱼语（22 条）。
        # 只在真正从旧版本升级时清一次"清除内置"记录，不能每次加载都清（否则删除内置词条会被补回）。
        if int(data.get("version") or 0) <= 4 and int(data.get("_builtin_fish_cleaned") or 0) < 5:
            registry = data.get("removed_builtin_ids")
            if isinstance(registry, dict) and registry.get("fish"):
                registry["fish"] = []
                changed = True
            data["_builtin_fish_cleaned"] = 5
            changed = True
            fish_bucket = data.get(LIB_FISH)
            if isinstance(fish_bucket, dict) and isinstance(fish_bucket.get("items"), list):
                before = len(fish_bucket["items"])
                fish_bucket["items"] = [
                    it
                    for it in fish_bucket["items"]
                    if not (isinstance(it, dict) and it.get("builtin"))
                ]
                if len(fish_bucket["items"]) != before:
                    changed = True
            data["_builtin_fish_cleaned"] = 5
            changed = True
        for lib in LIB_KEYS:
            payload = data.get(lib)
            if not isinstance(payload, dict):
                data[lib] = {"enabled": True, "items": []}
                changed = True
                continue
            if "enabled" not in payload:
                payload["enabled"] = True
                changed = True
            items = payload.get("items")
            if not isinstance(items, list):
                payload["items"] = []
                changed = True
        # 内置词条：用户只能关开关，不能被删掉（三个库都适用）；
        # 例外：用户执行过"清除内置词条"，记在 removed_builtin_ids 里，这里就不再补回
        for lib, builtin_items in (
            (LIB_FISH, defaults.BUILTIN_FISH),
            (LIB_POSITIVE, defaults.builtin_positive()),
        ):
            bucket = data.get(lib) or {}
            items = bucket.get("items")
            if not isinstance(items, list):
                items = []
                bucket["items"] = items
                data[lib] = bucket
            removed = self._removed_builtin_ids(lib)
            by_id = {
                str(it.get("id")): it for it in items if isinstance(it, dict)
            }
            for builtin in builtin_items:
                if builtin["id"] in removed:
                    continue
                current = by_id.get(builtin["id"])
                if current is None:
                    items.append(dict(builtin))
                    changed = True
                else:
                    # 只同步"代码定义"的字段（词表升级能自动跟进）；
                    # 用户可改的字段（开关、示例、阈值、强制、位置…）一律保留
                    for key in ("kind", "words", "label", "match_mode", "builtin", "note"):
                        if key in builtin and current.get(key) != builtin[key]:
                            current[key] = builtin[key]
                            changed = True
        if changed:
            self._store.save()
        return data

    def snapshot(self) -> dict:
        """给面板与流水线用的规范视图（词条已规整为 LexiconItem.to_dict）。"""
        data = self.load()
        out: dict[str, Any] = {"version": data.get("version", defaults.LEXICONS_VERSION)}
        for lib in self.library_ids():
            payload = self._payload(data, lib)
            items = [
                LexiconItem.from_dict(raw, prefix=lib, builtin=bool(raw.get("builtin")))
                for raw in (payload.get("items") or [])
                if isinstance(raw, dict)
            ]
            style = self.is_style_lib(lib)
            out[lib] = {
                "enabled": bool(payload.get("enabled", True)),
                "title": str(payload.get("name") or LIB_TITLES.get(lib, lib)),
                "kind": "style" if style else lib,
                "builtin": lib in LIB_KEYS,
                "items": [item.to_dict() for item in items],
            }
            default_threshold = 2 if style else 1
            try:
                value = int(payload.get("trigger_min_matches", default_threshold) or default_threshold)
            except (TypeError, ValueError):
                value = default_threshold
            out[lib]["trigger_min_matches"] = max(1, value)
        # 让提示词里能用上用户起的词库名
        from .models import register_library_titles  # noqa: PLC0415

        register_library_titles({lib: out[lib]["title"] for lib in out if lib != "version"})
        return out

    def items(self, lib: str) -> list[LexiconItem]:
        payload = self.snapshot().get(lib) or {}
        return [LexiconItem.from_dict(raw) for raw in payload.get("items", [])]

    def enabled_libraries(self) -> dict[str, bool]:
        snap = self.snapshot()
        return {lib: bool((snap.get(lib) or {}).get("enabled", True)) for lib in self.library_ids()}

    def enabled_items(self) -> dict[str, list[LexiconItem]]:
        snap = self.snapshot()
        out: dict[str, list[LexiconItem]] = {}
        for lib in self.library_ids():
            if not (snap.get(lib) or {}).get("enabled", True):
                out[lib] = []
                continue
            out[lib] = [
                LexiconItem.from_dict(raw)
                for raw in (snap.get(lib) or {}).get("items", [])
                if raw.get("enabled", True)
            ]
        return out

    # ---------- 词库注册表（三内置 + 用户自建） ----------
    def library_ids(self) -> list[str]:
        """全部词库 key：三内置在前，自建在后（按创建顺序）。"""
        data = self._raw()
        custom = data.get("custom") or {}
        return list(LIB_KEYS) + [key for key in custom if isinstance(custom.get(key), dict)]

    def library_meta(self) -> list[dict]:
        """面板用的词库列表：[{key, title, kind, builtin, enabled}]。kind: forbidden/positive/style。"""
        data = self._raw()
        custom = data.get("custom") or {}
        out: list[dict] = []
        for lib in LIB_KEYS:
            payload = data.get(lib) or {}
            out.append(
                {
                    "key": lib,
                    "title": payload.get("name") or LIB_TITLES.get(lib, lib),
                    "kind": lib,
                    "builtin": True,
                    "enabled": bool(payload.get("enabled", True)),
                }
            )
        for key, payload in custom.items():
            if not isinstance(payload, dict):
                continue
            out.append(
                {
                    "key": key,
                    "title": payload.get("name") or "未命名词库",
                    "kind": "style",
                    "builtin": False,
                    "enabled": bool(payload.get("enabled", True)),
                }
            )
        return out

    def is_style_lib(self, lib: str) -> bool:
        """风格库（鱼言鱼语 + 自建库）：靠示例判断语气，需要 3 条以上示例才启用。"""
        return lib not in (LIB_FORBIDDEN, LIB_POSITIVE)

    def change_text(self, lib: str) -> str:
        from .models import LIB_TITLES  # noqa: PLC0415

        title = LIB_TITLES.get(lib, lib)
        data = self._raw()
        custom = data.get("custom") or {}
        payload = custom.get(lib) if isinstance(custom, dict) else None
        if isinstance(payload, dict) and payload.get("name"):
            title = payload["name"]
        elif lib in LIB_KEYS:
            payload = data.get(lib) or {}
            if payload.get("name"):
                title = payload["name"]
        return title

    def create_library(self, name: str) -> dict:
        """新建一个风格库（功能与鱼言鱼语库一致，但没有内置词条）。"""
        name = (name or "").strip()
        if not name:
            raise ValueError("词库名称不能为空")
        if len(name) > 24:
            raise ValueError("词库名称最长 24 字")
        data = self._raw()
        custom = data.setdefault("custom", {})
        for payload in custom.values():
            if isinstance(payload, dict) and str(payload.get("name") or "") == name:
                raise ValueError("已经有同名词库了")
        for lib in LIB_KEYS:
            if LIB_TITLES.get(lib) == name:
                raise ValueError("已经有同名词库了")
        key = "lib_" + uuid.uuid4().hex[:8]
        custom[key] = {
            "name": name,
            "enabled": True,
            "trigger_min_matches": 2,
            "items": [],
        }
        self.save()
        return {"key": key, "name": name}

    def rename_library(self, lib: str, name: str) -> None:
        name = (name or "").strip()
        if not name:
            raise ValueError("词库名称不能为空")
        if len(name) > 24:
            raise ValueError("词库名称最长 24 字")
        data = self._raw()
        if lib in LIB_KEYS:
            self._bucket(data, lib)["name"] = name
        else:
            custom = data.get("custom") or {}
            if lib not in custom:
                raise ValueError(f"未知词库: {lib}")
            custom[lib]["name"] = name
        self.save()

    def delete_library(self, lib: str) -> None:
        """删除自建词库（内置三库不能删）。"""
        if lib in LIB_KEYS:
            raise ValueError("内置词库不能删除")
        data = self._raw()
        custom = data.get("custom") or {}
        if lib not in custom:
            raise ValueError(f"未知词库: {lib}")
        del custom[lib]
        self.save()

    # ---------- 写 ----------
    def _raw(self) -> dict:
        return self._store.load()

    def _payload(self, data: dict, lib: str) -> dict:
        """任意词库的原始 dict（内置三库在顶层，自建库在 custom 下）。"""
        if lib in LIB_KEYS:
            payload = data.get(lib)
            return payload if isinstance(payload, dict) else {}
        custom = data.get("custom") or {}
        payload = custom.get(lib) if isinstance(custom, dict) else None
        return payload if isinstance(payload, dict) else {}

    def _bucket(self, data: dict, lib: str) -> dict:
        """取（必要时创建）某个词库的读写 dict。"""
        if lib in LIB_KEYS:
            bucket = data.get(lib)
            if not isinstance(bucket, dict):
                bucket = {"enabled": True, "items": []}
                data[lib] = bucket
            bucket.setdefault("items", [])
            return bucket
        custom = data.setdefault("custom", {})
        bucket = custom.get(lib)
        if not isinstance(bucket, dict):
            bucket = {
                "name": lib,
                "enabled": True,
                "trigger_min_matches": 2,
                "items": [],
            }
            custom[lib] = bucket
        bucket.setdefault("items", [])
        return bucket

    def save(self) -> None:
        self._store.save()

    def set_library_enabled(self, lib: str, enabled: bool) -> None:
        if lib not in self.library_ids():
            raise ValueError(f"未知词库: {lib}")
        data = self._raw()
        self._bucket(data, lib)["enabled"] = bool(enabled)
        self.save()

    def set_library_threshold(self, lib: str, value: int) -> None:
        """库级别的触发阈值（鱼言鱼语：命中几条才交给判定模型）。"""
        if lib not in self.library_ids():
            raise ValueError(f"未知词库: {lib}")
        data = self._raw()
        bucket = self._bucket(data, lib)
        bucket["trigger_min_matches"] = max(1, int(value))
        self.save()

    def upsert(self, lib: str, payload: dict) -> LexiconItem:
        """新增或更新一条词条。payload 里带 id 且已存在＝更新。"""
        if lib not in self.library_ids():
            raise ValueError(f"未知词库: {lib}")
        existing_raw = self.find(lib, str(payload.get("id") or ""))
        item = LexiconItem.from_dict(
            {**(existing_raw or {}), **payload},
            prefix=lib,
            builtin=bool((existing_raw or {}).get("builtin")),
        )
        err = item.validate()
        if err:
            raise ValueError(err)
        conflict = self.find_conflict(lib, item)
        if conflict:
            raise ValueError(conflict)
        data = self._raw()
        bucket = self._bucket(data, lib)
        items = bucket.setdefault("items", [])
        for idx, raw in enumerate(items):
            if isinstance(raw, dict) and raw.get("id") == item.id:
                # 内置词条的 builtin 标记与 id 不可被改掉
                items[idx] = item.to_dict()
                self.save()
                return item
        items.append(item.to_dict())
        self.save()
        return item

    def find(self, lib: str, item_id: str) -> dict | None:
        if not item_id:
            return None
        for raw in self._payload(self._raw(), lib).get("items") or []:
            if isinstance(raw, dict) and str(raw.get("id")) == item_id:
                return raw
        return None

    # ---------- 冲突检测 ----------
    OTHER_LIB = {LIB_FORBIDDEN: LIB_POSITIVE, LIB_POSITIVE: LIB_FORBIDDEN}

    def find_conflict(self, lib: str, item: LexiconItem) -> str | None:
        """新增/修改前的查重。

        1. 同一个词不能既在禁止词库又在正向词库（一边要求别说、一边要求必须说）。
        2. 同一个词库内也不允许重复（重复词条会各自命中一次，判定与重写都会重复触发）。
        """
        # ① 同一词库内重复（只查单独词：并列词/模板句之间共用部件是正常的）
        if item.kind == KIND_SINGLE:
            for raw in self._payload(self._raw(), lib).get("items") or []:
                if not isinstance(raw, dict) or str(raw.get("id")) == item.id:
                    continue
                if str(raw.get("kind") or "single") != KIND_SINGLE:
                    continue
                dup = [w for w in item.words if w in (raw.get("words") or [])]
                if dup:
                    label = raw.get("label") or " / ".join(raw.get("words") or [])
                    return (
                        f"「{'、'.join(dup)}」这条词库里已经有了（{label}），"
                        "重复词条会重复触发判定，请直接改那一条或换个词"
                    )

        # ② 跨库冲突
        other = self.OTHER_LIB.get(lib)
        if not other:
            return None
        other_words: dict[str, str] = {}
        for raw in self._payload(self._raw(), other).get("items") or []:
            if not isinstance(raw, dict) or not raw.get("enabled", True):
                continue
            label = raw.get("label") or " / ".join(raw.get("words") or [])
            for word in raw.get("words") or []:
                word = str(word).strip()
                if word:
                    other_words.setdefault(word, str(label))
        hits = [w for w in item.words if w in other_words]
        if not hits:
            return None
        names = "、".join(f"「{w}」（在{LIB_TITLES.get(other, other)}库：{other_words[w]}）" for w in hits)
        return f"{names} 已经存在，同一个词不能同时出现在禁止词和正向词里，请先删掉或改掉那一条"

    def list_conflicts(self) -> list[dict]:
        """扫描现有词库里的问题（导入/手改 json 后可能出现）。

        - ``kind="cross"``  ：同一个词同时在禁止词与正向词
        - ``kind="duplicate"``：同一个库里有重复词
        """
        snap = self.snapshot()

        def index(lib: str, *, single_only: bool = False) -> dict[str, list[dict]]:
            out: dict[str, list[dict]] = {}
            for raw in snap.get(lib, {}).get("items", []):
                if single_only and str(raw.get("kind") or "single") != KIND_SINGLE:
                    continue
                label = raw.get("label") or " / ".join(raw.get("words") or [])
                for word in raw.get("words") or []:
                    word = str(word).strip()
                    if word:
                        out.setdefault(word, []).append({"id": raw["id"], "label": label})
            return out

        out: list[dict] = []
        forbidden = index(LIB_FORBIDDEN)
        positive = index(LIB_POSITIVE)
        for word, f_items in forbidden.items():
            for p_item in positive.get(word, []):
                out.append(
                    {
                        "kind": "cross",
                        "word": word,
                        "forbidden_id": f_items[0]["id"],
                        "forbidden_label": f_items[0]["label"],
                        "positive_id": p_item["id"],
                        "positive_label": p_item["label"],
                    }
                )
        for lib in (LIB_FORBIDDEN, LIB_POSITIVE, LIB_FISH):
            for word, entries in index(lib, single_only=True).items():
                if len(entries) > 1:
                    out.append(
                        {
                            "kind": "duplicate",
                            "lib": lib,
                            "lib_title": LIB_TITLES.get(lib, lib),
                            "word": word,
                            "labels": [e["label"] for e in entries],
                            "ids": [e["id"] for e in entries],
                        }
                    )
        return out

    def delete(self, lib: str, item_id: str) -> bool:
        if lib not in self.library_ids():
            raise ValueError(f"未知词库: {lib}")
        data = self._raw()
        bucket = self._bucket(data, lib)
        items = bucket.get("items") or []
        for idx, raw in enumerate(items):
            if isinstance(raw, dict) and str(raw.get("id")) == item_id:
                # 内置词条也允许删：删了记进 removed_builtin_ids，避免下次加载又被补回来；
                # 误删了用「恢复内置词条」找回来（恢复会清空这份记录）。
                if raw.get("builtin"):
                    registry = data.setdefault("removed_builtin_ids", {})
                    killed = registry.setdefault(lib, [])
                    if item_id not in killed:
                        killed.append(item_id)
                items.pop(idx)
                self.save()
                return True
        return False

    def set_item_enabled(self, lib: str, item_id: str, enabled: bool) -> bool:
        data = self._raw()
        for raw in self._payload(data, lib).get("items") or []:
            if isinstance(raw, dict) and str(raw.get("id")) == item_id:
                raw["enabled"] = bool(enabled)
                self.save()
                return True
        return False

    def set_examples(self, lib: str, item_id: str, examples: list[str]) -> bool:
        data = self._raw()
        for raw in self._payload(data, lib).get("items") or []:
            if isinstance(raw, dict) and str(raw.get("id")) == item_id:
                raw["examples"] = [str(x).strip() for x in examples if str(x).strip()][:5]
                self.save()
                return True
        return False

    def reset_thresholds(self, lib: str | None = None) -> int:
        """把次数/比例阈值恢复默认（次数 1、比例关闭）。返回受影响条数。"""
        data = self._raw()
        libs = [lib] if lib else self.library_ids()
        count = 0
        for key in libs:
            for raw in self._payload(data, key).get("items") or []:
                if not isinstance(raw, dict):
                    continue
                raw["threshold_count"] = 1
                raw["ratio"] = 0.0
                raw["ratio_basis"] = "chars"
                count += 1
        self.save()
        return count

    def clear_examples(self, lib: str, item_id: str | None = None) -> int:
        """清空示例：给了 item_id 只清那一条，否则清整个库。返回清掉的词条数。"""
        if lib not in self.library_ids():
            raise ValueError(f"未知词库: {lib}")
        data = self._raw()
        bucket = self._payload(data, lib)
        cleared = 0
        for raw in bucket.get("items") or []:
            if not isinstance(raw, dict):
                continue
            if item_id and str(raw.get("id")) != item_id:
                continue
            if raw.get("examples"):
                raw["examples"] = []
                cleared += 1
        self.save()
        return cleared

    def purge_builtins(self, lib: str) -> int:
        """把某个库里的内置词条彻底移除，并记住"用户不要它们了"。

        `_migrate` 会跳过记在这里的 id，所以不会被悄悄补回来；
        「恢复内置词条」会清空这份记录并重新装回。
        """
        if lib not in self.library_ids():
            raise ValueError(f"未知词库: {lib}")
        data = self._raw()
        bucket = self._bucket(data, lib)
        items = bucket.get("items") or []
        removed_ids = [str(it.get("id")) for it in items if isinstance(it, dict) and it.get("builtin")]
        bucket["items"] = [it for it in items if not (isinstance(it, dict) and it.get("builtin"))]
        registry = data.setdefault("removed_builtin_ids", {})
        killed = registry.setdefault(lib, [])
        for item_id in removed_ids:
            if item_id not in killed:
                killed.append(item_id)
        self.save()
        return len(removed_ids)

    def _removed_builtin_ids(self, lib: str) -> set[str]:
        registry = self._raw().get("removed_builtin_ids") or {}
        values = registry.get(lib) or []
        return {str(v) for v in values}

    def restore_builtin_fish(self) -> int:
        """把内置词条按出厂内容恢复（鱼言鱼语 + 正向词的"语气词保底"）。返回恢复条数。"""
        data = self._raw()
        # 恢复意味着"用户又需要内置词条了"，清掉之前的清除记录
        data["removed_builtin_ids"] = {}
        restored = 0
        for lib, builtin_items in (
            (LIB_FISH, defaults.BUILTIN_FISH),
            (LIB_POSITIVE, defaults.builtin_positive()),
        ):
            bucket = self._bucket(data, lib)
            by_id = {
                str(raw.get("id")): raw
                for raw in bucket.get("items") or []
                if isinstance(raw, dict)
            }
            for builtin in builtin_items:
                current = by_id.get(builtin["id"])
                if current is None:
                    bucket.setdefault("items", []).append(dict(builtin))
                else:
                    # 只刷新"代码定义"的字段；示例、开关、阈值这些用户可改的一律保留
                    for key in ("kind", "words", "label", "match_mode", "note", "builtin"):
                        if key in builtin:
                            current[key] = builtin[key]
                restored += 1
        self.save()
        return restored

    def export(self) -> dict:
        return self.snapshot()

    def import_data(self, payload: dict) -> None:
        """整包导入（存档/备份用）。只接受已知词库键，其余忽略。"""
        if not isinstance(payload, dict):
            raise ValueError("导入内容不是 JSON 对象")
        new_data = defaults.default_lexicons()
        new_data["version"] = defaults.LEXICONS_VERSION
        new_data.setdefault("custom", {})
        for lib in LIB_KEYS:
            src = payload.get(lib)
            if not isinstance(src, dict):
                continue
            new_data[lib]["enabled"] = bool(src.get("enabled", True))
            items = []
            for raw in src.get("items") or []:
                if not isinstance(raw, dict):
                    continue
                item = LexiconItem.from_dict(raw, prefix=lib, builtin=bool(raw.get("builtin")))
                if item.validate() is None:
                    items.append(item.to_dict())
            new_data[lib]["items"] = items
        # 自建词库原样带过来（名称、阈值、词条都保留）
        for key, src in (payload.get("custom") or {}).items():
            if not isinstance(src, dict):
                continue
            items = []
            for raw in src.get("items") or []:
                if not isinstance(raw, dict):
                    continue
                item = LexiconItem.from_dict(raw, prefix=key, builtin=False)
                if item.validate() is None:
                    items.append(item.to_dict())
            new_data["custom"][key] = {
                "name": src.get("name") or key,
                "enabled": bool(src.get("enabled", True)),
                "trigger_min_matches": src.get("trigger_min_matches", 2),
                "items": items,
            }
        self._store.replace(new_data)
        self._migrate(self._store.load())


class StatsStore:
    """token 与调用次数统计（面板「统计」页的数据源）。

    另外记一份"命中轮次 / 总轮次"：命中率随时间下降，正是本插件"越用越省"的量化证据。
    """

    MAX_TURNS = 500
    #: 没命中的轮次只加计数，不落盘（否则每条消息都要写文件）；最多 30 秒刷一次
    FLUSH_INTERVAL = 30.0

    def __init__(self, plugin_dir: str | Path):
        self._store = JsonStore(Path(plugin_dir) / STATS_FILE, defaults.default_stats)
        self._last_flush = 0.0

    def load(self) -> dict:
        return self._store.load()

    def bump(self, hit: bool) -> None:
        """记一轮"查过了"（命中/未命中都记），用于算命中率趋势。"""
        data = self._store.load()
        totals = data.setdefault("totals", {})
        totals["turns"] = int(totals.get("turns", 0)) + 1
        if hit:
            totals["hit_turns"] = int(totals.get("hit_turns", 0)) + 1
        day = time.strftime("%Y-%m-%d")
        daily = data.setdefault("daily", {})
        row = daily.setdefault(day, {"turns": 0, "hit_turns": 0})
        row["turns"] = int(row.get("turns", 0)) + 1
        if hit:
            row["hit_turns"] = int(row.get("hit_turns", 0)) + 1
        if time.time() - self._last_flush >= self.FLUSH_INTERVAL:
            self._store.save()
            self._last_flush = time.time()

    def add(self, *, judge_tokens: int = 0, rewrite_tokens: int = 0,
            judge_calls: int = 0, rewrite_calls: int = 0,
            example_tokens: int = 0, example_calls: int = 0,
            judge_input_other: int = 0, judge_input_cached: int = 0, judge_output: int = 0,
            rewrite_input_other: int = 0, rewrite_input_cached: int = 0, rewrite_output: int = 0,
            turn: dict | None = None) -> None:
        data = self._store.load()
        totals = data.setdefault("totals", {})
        totals["judge_tokens"] = int(totals.get("judge_tokens", 0)) + max(0, judge_tokens)
        totals["rewrite_tokens"] = int(totals.get("rewrite_tokens", 0)) + max(0, rewrite_tokens)
        totals["judge_calls"] = int(totals.get("judge_calls", 0)) + max(0, judge_calls)
        totals["rewrite_calls"] = int(totals.get("rewrite_calls", 0)) + max(0, rewrite_calls)
        totals["example_tokens"] = int(totals.get("example_tokens", 0)) + max(0, example_tokens)
        totals["example_calls"] = int(totals.get("example_calls", 0)) + max(0, example_calls)
        # usage 三段：缓存未命中输入 / 缓存命中输入 / 输出
        for key, value in (
            ("judge_input_other", judge_input_other),
            ("judge_input_cached", judge_input_cached),
            ("judge_output", judge_output),
            ("rewrite_input_other", rewrite_input_other),
            ("rewrite_input_cached", rewrite_input_cached),
            ("rewrite_output", rewrite_output),
        ):
            totals[key] = int(totals.get(key, 0)) + max(0, value)
        # 按天记账（图表用）：token 与调用次数
        day = time.strftime("%Y-%m-%d")
        row = data.setdefault("daily", {}).setdefault(
            day,
            {"turns": 0, "hit_turns": 0, "judge_tokens": 0, "rewrite_tokens": 0,
             "example_tokens": 0, "judge_calls": 0, "rewrite_calls": 0},
        )
        row["judge_tokens"] = int(row.get("judge_tokens", 0)) + max(0, judge_tokens)
        for key, value in (
            ("judge_input_other", judge_input_other),
            ("judge_input_cached", judge_input_cached),
            ("judge_output", judge_output),
            ("rewrite_input_other", rewrite_input_other),
            ("rewrite_input_cached", rewrite_input_cached),
            ("rewrite_output", rewrite_output),
        ):
            row[key] = int(row.get(key, 0)) + max(0, value)
        row["rewrite_tokens"] = int(row.get("rewrite_tokens", 0)) + max(0, rewrite_tokens)
        row["example_tokens"] = int(row.get("example_tokens", 0)) + max(0, example_tokens)
        row["judge_calls"] = int(row.get("judge_calls", 0)) + max(0, judge_calls)
        row["rewrite_calls"] = int(row.get("rewrite_calls", 0)) + max(0, rewrite_calls)
        if turn:
            if turn.get("changed"):
                row["rewrite_turns"] = int(row.get("rewrite_turns", 0)) + 1
            turns = data.setdefault("turns", [])
            turns.append(turn)
            # 有 token 记录的轮次：平均值必须用它当分母。
            # 早期版本没有这个字段，summary() 会回落到数组长度，避免历史数据算错。
            totals["token_turns"] = int(totals.get("token_turns", 0)) + 1
            if len(turns) > self.MAX_TURNS:
                del turns[: len(turns) - self.MAX_TURNS]
        self._store.save()

    def summary(self) -> dict:
        """给面板/接口用的统计视图。

        口径必须写清楚，否则很容易算错（踩过：拿"自检轮次"当分母去除"历史总 token"，
        得出一个虚高的每轮成本）：
        - ``turn_records``   ：有 token 记录的轮次（只有命中/观察才会记录），平均值用它
        - ``turns_checked``  ：自"命中率计数"上线后自检过的轮次（含未命中），命中率用它
        - ``token_turns``    ：累计有 token 的轮次（不受 500 条窗口影响）
        """
        data = self._store.load()
        totals = dict(data.get("totals") or {})
        records = list(data.get("turns") or [])
        judge_tokens = int(totals.get("judge_tokens", 0))
        rewrite_tokens = int(totals.get("rewrite_tokens", 0))
        example_tokens = int(totals.get("example_tokens", 0))
        token_turns = int(totals.get("token_turns") or len(records))
        checked = int(totals.get("turns", 0))
        hit_turns = int(totals.get("hit_turns", 0))

        io_input_other = int(totals.get("judge_input_other", 0)) + int(
            totals.get("rewrite_input_other", 0)
        )
        io_input_cached = int(totals.get("judge_input_cached", 0)) + int(
            totals.get("rewrite_input_cached", 0)
        )
        io_output = int(totals.get("judge_output", 0)) + int(totals.get("rewrite_output", 0))
        totals.update(
            {
                "input_other": io_input_other,
                "input_cached": io_input_cached,
                "output_tokens": io_output,
                "cache_hit_rate": (
                    round(io_input_cached / (io_input_cached + io_input_other), 4)
                    if (io_input_cached + io_input_other)
                    else 0.0
                ),
                "turn_records": len(records),
                "token_turns": token_turns,
                # 自检轮次只从"命中率计数"上线那一刻开始算，别和历史总量混在一起
                "turns_checked": checked,
                "hit_turns": hit_turns,
                "hit_rate": round(hit_turns / checked, 4) if checked else 0.0,
                "total_tokens": judge_tokens + rewrite_tokens + example_tokens,
                "avg_tokens_per_turn": (
                    round((judge_tokens + rewrite_tokens) / token_turns) if token_turns else 0
                ),
                "avg_judge_per_call": (
                    round(judge_tokens / int(totals.get("judge_calls") or 1))
                    if judge_tokens
                    else 0
                ),
                "avg_rewrite_per_call": (
                    round(rewrite_tokens / int(totals.get("rewrite_calls") or 1))
                    if rewrite_tokens
                    else 0
                ),
            }
        )
        daily: dict[str, dict] = {}
        for day, raw in (data.get("daily") or {}).items():
            if not isinstance(raw, dict):
                continue
            turns = int(raw.get("turns", 0))
            hits = int(raw.get("hit_turns", 0))
            judge_t = int(raw.get("judge_tokens", 0))
            rewrite_t = int(raw.get("rewrite_tokens", 0))
            example_t = int(raw.get("example_tokens", 0))
            daily[day] = {
                "input_other": int(raw.get("judge_input_other", 0)) + int(raw.get("rewrite_input_other", 0)),
                "input_cached": int(raw.get("judge_input_cached", 0)) + int(raw.get("rewrite_input_cached", 0)),
                "output_tokens": int(raw.get("judge_output", 0)) + int(raw.get("rewrite_output", 0)),
                "turns": turns,
                "hit_turns": hits,
                "hit_rate": round(hits / turns, 4) if turns else 0.0,
                "rewrite_turns": int(raw.get("rewrite_turns", 0)),
                "tokens": judge_t + rewrite_t + example_t,
                "judge_tokens": judge_t,
                "rewrite_tokens": rewrite_t,
                "example_tokens": example_t,
                "avg_tokens_per_turn": round((judge_t + rewrite_t) / turns) if turns else 0,
            }
        return {
            "totals": totals,
            "recent": records[-30:],
            "daily": daily,
        }


class LogStore:
    """观察日志：环形缓冲，面板里看最近命中与判定。"""

    MAX_ENTRIES = 500

    def __init__(self, plugin_dir: str | Path):
        self._store = JsonStore(Path(plugin_dir) / LOGS_FILE, defaults.default_logs)

    def add(self, entry: dict, keep: int = 200) -> None:
        data = self._store.load()
        entries = data.setdefault("entries", [])
        entries.append(entry)
        keep = max(10, min(self.MAX_ENTRIES, int(keep or 200)))
        if len(entries) > keep:
            del entries[: len(entries) - keep]
        self._store.save()

    def recent(self, limit: int = 50) -> list[dict]:
        entries = list((self._store.load().get("entries") or []))
        return entries[-max(1, limit):][::-1]

    def clear(self) -> None:
        self._store.replace(defaults.default_logs())
