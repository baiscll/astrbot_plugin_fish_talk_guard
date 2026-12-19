"""语气词与情绪符号表：读插件目录下的 tone_table.json。

设计来源见工作区《交接-语气词与情绪符号表.md》：
- 判断"有没有人味"要用**宽口径**：命中任意一个语气词／情绪符号／颜文字就算有，放行；
  只有"一个都没有"才可能要补。宁漏勿误。
- 表是数据文件，加词不用改代码：改 tone_table.json 即可（会按 mtime 自动重读）。

这里只负责"读表 + 给默认词条用"，检测本身交给词库（正向词/任一词/正则）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
TABLE_PATH = PLUGIN_DIR / "tone_table.json"

#: 读不到文件时的兜底（保证插件不会因为少一个 json 就废掉）
FALLBACK = {
    "particles": {
        "single": ["啊", "呀", "呢", "吧", "嘛", "哦", "啦", "呗", "嗯", "唔", "诶", "哎", "嘿", "哈", "哼", "哇", "呜", "喵"],
        "multi": ["诶嘿", "嘿嘿", "嘻嘻", "哈哈", "哎呀", "好嘞", "好呀", "略略"],
        "meme": [],
    },
    "symbols": {"single": ["～", "~", "！", "？", "…"], "pairs": ["……", "！？"]},
    "kaomoji": {"pattern": ""},
}

_cache: dict | None = None
_cache_mtime: int | None = None


def _mtime() -> int | None:
    try:
        return TABLE_PATH.stat().st_mtime_ns
    except OSError:
        return None


def load_table() -> dict:
    """读取语气词表（带 mtime 缓存；文件改了就自动重读）。"""
    global _cache, _cache_mtime
    mtime = _mtime()
    if _cache is not None and mtime == _cache_mtime:
        return _cache
    data = None
    if mtime is not None:
        try:
            with open(TABLE_PATH, encoding="utf-8-sig") as f:
                data = json.load(f)
        except Exception:
            data = None
    if not isinstance(data, dict):
        data = FALLBACK
    _cache = data
    _cache_mtime = mtime
    return data


def _dedup(items: list) -> list[str]:
    out: list[str] = []
    for item in items or []:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


def particle_words(include_meme: bool = False) -> list[str]:
    """语气词：单字 + 多字（可按需带上网络语气词）。"""
    particles = load_table().get("particles") or {}
    words = _dedup(list(particles.get("single") or []) + list(particles.get("multi") or []))
    if include_meme:
        words += [w for w in _dedup(particles.get("meme") or []) if w not in words]
    return words


def meme_words() -> list[str]:
    return _dedup((load_table().get("particles") or {}).get("meme") or [])


def symbol_words() -> list[str]:
    symbols = load_table().get("symbols") or {}
    return _dedup(list(symbols.get("single") or []) + list(symbols.get("pairs") or []))


def kaomoji_pattern() -> str:
    pattern = str((load_table().get("kaomoji") or {}).get("pattern") or "").strip()
    if not pattern:
        return ""
    try:
        re.compile(pattern)
    except re.error:
        return ""
    return pattern


def has_tone(text: str) -> bool:
    """宽口径：有没有语气（供测试/诊断用；插件内部用词库判定）。"""
    if any(p in text for p in particle_words(include_meme=True)):
        return True
    if any(s in text for s in symbol_words()):
        return True
    pattern = kaomoji_pattern()
    if pattern and re.search(pattern, text):
        return True
    return False
