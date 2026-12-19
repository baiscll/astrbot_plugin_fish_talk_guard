"""风格档案：从真实回复里学"她怎么说话"，注入判定与重写提示词。

设计要点：
- 没有 `style.json`（或档案为空/停用）→ **完全不注入**，行为与旧版一致
- 一份档案 = 一段可编辑的提示词 + 若干条样本 + 一份反馈记录
- 样本三类：好（贴合角色 / 够有趣）、太 AI、脱离角色
- 提示词由模型提炼，但**四条硬约束写死**，避免模型把描述执行成"表演"
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

STYLE_FILE = "style.json"

#: 反馈类别（面板上就是这几个按钮）
KIND_GOOD_CHARACTER = "good_character"
KIND_GOOD_FUNNY = "good_funny"
KIND_BAD_AI = "bad_ai"
KIND_BAD_OFFROLE = "bad_offrole"

KIND_LABELS = {
    KIND_GOOD_CHARACTER: "贴合角色",
    KIND_GOOD_FUNNY: "够有趣",
    KIND_BAD_AI: "太 AI 了",
    KIND_BAD_OFFROLE: "脱离角色",
}

GOOD_KINDS = (KIND_GOOD_CHARACTER, KIND_GOOD_FUNNY)
BAD_KINDS = (KIND_BAD_AI, KIND_BAD_OFFROLE)

#: 提炼时固定追加的硬约束（不由模型决定，避免它把"短句"执行成诗体）
HARD_CONSTRAINTS = (
    "不许把回复拆成短行或诗体，保持自然成段的聊天口吻",
    "必须拆掉原文的模板骨架（第一/第二/第三、首先/其次/最后、综上所述/总而言之、从XX角度讲）",
    "长度与原文接近（85%~120%），不为有个性而注水或加戏",
    "专业术语、数字、专有名词一个字都不能改，原意与情绪强度不变",
)

DEFAULT_PROFILE = {
    "name": "默认档案",
    "enabled": True,
    "prompt": "",
    "samples": [],
    "distilled_at": "",
    "source_count": 0,
}


def _now() -> int:
    return int(time.time())


def _empty() -> dict:
    return {"version": 1, "active": "", "profiles": []}


class StyleStore:
    """style.json 的读写与档案操作。"""

    def __init__(self, plugin_dir: str | Path):
        self.path = Path(plugin_dir) / STYLE_FILE

    # ---------- 基础读写 ----------
    def load(self) -> dict:
        if not self.path.exists():
            return _empty()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            return _empty()
        if not isinstance(data, dict):
            return _empty()
        data.setdefault("version", 1)
        data.setdefault("active", "")
        data.setdefault("profiles", [])
        if not isinstance(data["profiles"], list):
            data["profiles"] = []
        # 旧版本有「能接梗」评价（good_banter），已取消：迁移为「贴合角色」
        for profile in data["profiles"]:
            if not isinstance(profile, dict):
                continue
            for sample in profile.get("samples") or []:
                if isinstance(sample, dict) and sample.get("kind") == "good_banter":
                    sample["kind"] = "good_character"
        return data

    def save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- 查询 ----------
    def profiles(self) -> list[dict]:
        return list(self.load().get("profiles") or [])

    def get(self, profile_id: str = "") -> dict | None:
        data = self.load()
        pid = profile_id or data.get("active") or ""
        for profile in data.get("profiles") or []:
            if profile.get("id") == pid:
                return profile
        return None

    def active_prompt(self) -> str:
        """要注入的提示词：没档案 / 停用 / 空提示词 → 返回空串（不注入）。"""
        profile = self.get()
        if not profile or not profile.get("enabled", True):
            return ""
        return str(profile.get("prompt") or "").strip()

    def summary(self) -> dict:
        data = self.load()
        profile = self.get() or {}
        samples = list(profile.get("samples") or [])
        counts = {kind: 0 for kind in KIND_LABELS}
        for item in samples:
            kind = str(item.get("kind") or "")
            if kind in counts:
                counts[kind] += 1
        return {
            "profiles": len(data.get("profiles") or []),
            "active": data.get("active") or "",
            "name": profile.get("name") or "",
            "enabled": bool(profile.get("enabled", True)),
            "prompt_length": len(str(profile.get("prompt") or "")),
            "samples": len(samples),
            "good": sum(counts[k] for k in GOOD_KINDS),
            "bad": sum(counts[k] for k in BAD_KINDS),
            "counts": counts,
            "distilled_at": profile.get("distilled_at") or "",
            "ready": len(samples) >= 5,
        }

    # ---------- 档案操作 ----------
    def create(self, name: str) -> dict:
        data = self.load()
        profile = dict(DEFAULT_PROFILE)
        profile["id"] = f"profile_{int(time.time() * 1000)}"
        profile["name"] = (name or "新档案").strip()[:40]
        profile["samples"] = []
        data["profiles"].append(profile)
        if not data.get("active"):
            data["active"] = profile["id"]
        self.save(data)
        return profile

    def update(self, profile_id: str, *, name: str | None = None, prompt: str | None = None,
               enabled: bool | None = None) -> bool:
        data = self.load()
        for profile in data.get("profiles") or []:
            if profile.get("id") != profile_id:
                continue
            if name is not None:
                profile["name"] = name.strip()[:40] or profile.get("name")
            if prompt is not None:
                profile["prompt"] = prompt
            if enabled is not None:
                profile["enabled"] = bool(enabled)
            self.save(data)
            return True
        return False

    def activate(self, profile_id: str) -> bool:
        data = self.load()
        if not any(p.get("id") == profile_id for p in data.get("profiles") or []):
            return False
        data["active"] = profile_id
        self.save(data)
        return True

    def delete(self, profile_id: str) -> bool:
        data = self.load()
        before = len(data.get("profiles") or [])
        data["profiles"] = [p for p in data.get("profiles") or [] if p.get("id") != profile_id]
        if len(data["profiles"]) == before:
            return False
        if data.get("active") == profile_id:
            data["active"] = data["profiles"][0]["id"] if data["profiles"] else ""
        self.save(data)
        return True

    # ---------- 样本（反馈） ----------
    def add_sample(self, profile_id: str, text: str, kind: str, *, note: str = "", source: str = "") -> dict | None:
        text = (text or "").strip()
        if not text or kind not in KIND_LABELS:
            return None
        data = self.load()
        for profile in data.get("profiles") or []:
            if profile.get("id") != profile_id:
                continue
            samples = profile.setdefault("samples", [])
            # 同一段文本同一类别不重复记
            for item in samples:
                if item.get("text") == text and item.get("kind") == kind:
                    item["ts"] = _now()
                    item["note"] = note or item.get("note", "")
                    self.save(data)
                    return item
            item = {
                "id": f"s_{_now()}_{len(samples)}",
                "text": text[:600],
                "kind": kind,
                "note": (note or "").strip()[:200],
                "source": source,
                "ts": _now(),
            }
            samples.append(item)
            self.save(data)
            return item
        return None

    def remove_sample(self, profile_id: str, sample_id: str) -> bool:
        data = self.load()
        for profile in data.get("profiles") or []:
            if profile.get("id") != profile_id:
                continue
            before = len(profile.get("samples") or [])
            profile["samples"] = [s for s in profile.get("samples") or [] if s.get("id") != sample_id]
            if len(profile["samples"]) != before:
                self.save(data)
                return True
        return False

    def samples_grouped(self, profile_id: str = "") -> dict:
        profile = self.get(profile_id) or {}
        groups: dict[str, list[dict]] = {kind: [] for kind in KIND_LABELS}
        for item in profile.get("samples") or []:
            kind = str(item.get("kind") or "")
            if kind in groups:
                groups[kind].append(item)
        return groups

    # ---------- 导入导出 ----------
    def export_payload(self) -> dict:
        return self.load()

    def import_payload(self, payload: Any) -> bool:
        if not isinstance(payload, dict) or not isinstance(payload.get("profiles"), list):
            raise ValueError("档案格式不对（需要 profiles 数组）")
        data = {
            "version": int(payload.get("version") or 1),
            "active": str(payload.get("active") or ""),
            "profiles": payload["profiles"],
        }
        self.save(data)
        return True
