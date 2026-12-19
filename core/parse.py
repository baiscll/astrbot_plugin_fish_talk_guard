"""模型输出的宽松解析。

模型经常会：包一层 ```json、前后写"好的，结果如下："、把 JSON 写坏一点。
这里一律容错——解析不出来就返回 None，由调用方"放行原文"，绝不因为解析失败阻塞消息。
"""

from __future__ import annotations

import json
import re
from typing import Any


def strip_fence(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json|JSON)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _extract_balanced(text: str, open_ch: str, close_ch: str) -> str | None:
    """从一段文字里截出第一个完整的 {...} 或 [...]（跳过字符串里的括号）。"""
    start = text.find(open_ch)
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    return None


def parse_json(raw: str) -> Any:
    """尽量把模型输出解析成 JSON 对象/数组，失败返回 None。"""
    if not raw:
        return None
    text = strip_fence(raw)
    for candidate in (text, _extract_balanced(text, "{", "}"), _extract_balanced(text, "[", "]")):
        if not candidate:
            continue
        try:
            return json.loads(candidate)
        except Exception:
            # 常见脏活：中文引号、尾逗号、单引号
            fixed = (
                candidate.replace("“", '"')
                .replace("”", '"')
                .replace("，", ",")
                .replace("：", ":")
            )
            fixed = re.sub(r",\s*([}\]])", r"\1", fixed)
            try:
                return json.loads(fixed)
            except Exception:
                continue
    return None


def parse_json_object(raw: str) -> dict | None:
    data = parse_json(raw)
    if isinstance(data, dict):
        return data
    if isinstance(data, list) and data and isinstance(data[0], dict):
        # 模型有时把 {"sentences": [...]} 写成 [...]，包一层回去
        return {"sentences": data}
    return None


def as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "y", "是", "有", "算"}
    return False


def as_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            text = as_str(item)
            if text and text not in out:
                out.append(text)
        return out
    return []


_STRIP_PREFIXES = (
    "改写结果：",
    "改写结果:",
    "修改结果：",
    "修改后：",
    "改写后：",
    "结果：",
    "好的，",
    "好的:",
)


def clean_rewrite_output(raw: str) -> str:
    """清掉重写模型爱加的壳：代码块、前缀、整体引号。"""
    text = strip_fence(raw)
    for _ in range(3):
        before = text
        for prefix in _STRIP_PREFIXES:
            if text.startswith(prefix):
                text = text[len(prefix) :].strip()
        text = strip_fence(text)
        if len(text) >= 2 and text[0] in "\"“「『" and text[-1] in "\"”」』":
            text = text[1:-1].strip()
        if text == before:
            break
    return text.strip()


def parse_sections(raw: str) -> dict | None:
    """解析"判定 / 原文标记 / 重写"三段式输出（实验模式）。

    返回 ``{"verdict": "算"|"不算", "marked": str, "rewritten": str}``；
    找不到关键段落就返回 None（调用方按"放行原文"处理）。
    """
    if not raw:
        return None
    text = strip_fence(raw)
    # 三种标记都容忍全角/半角方括号、有无"】"
    head = re.search(r"[【\[]\s*判定\s*[】\]]", text)
    mark = re.search(r"[【\[]\s*原文标记\s*[】\]]", text)
    rew = re.search(r"[【\[]\s*重写\s*[】\]]", text)
    if not (mark and rew):
        return None
    verdict = ""
    if head and mark.start() > head.start():
        verdict = text[head.end(): mark.start()].strip()
    rewritten = text[rew.end():].strip()
    rewritten = re.sub(r"^[:：]\s*", "", rewritten)
    marked = text[mark.end(): rew.start()].strip()
    return {
        "verdict": verdict,
        "marked": marked,
        "rewritten": strip_fence(rewritten),
    }


def normalize_sentences(raw_sentences: Any, original: str) -> list[dict]:
    """规整判定模型返回的句子列表；只保留原句里真能找到的句子。"""
    out: list[dict] = []
    if isinstance(raw_sentences, dict):
        raw_sentences = [raw_sentences]
    if not isinstance(raw_sentences, (list, tuple)):
        return out
    for item in raw_sentences:
        if isinstance(item, str):
            body = item.strip()
            why = ""
            fix = ""
            hit = ""
        elif isinstance(item, dict):
            body = as_str(item.get("text") or item.get("sentence") or item.get("原句"))
            why = as_str(item.get("why") or item.get("reason") or item.get("原因"))
            fix = as_str(item.get("fix") or item.get("how") or item.get("改法"))
            hit = as_str(item.get("hit") or item.get("trigger") or item.get("命中"))
        else:
            continue
        if not body:
            continue
        if body not in original:
            # 模型改了字/加了省略号，退一步按去空白比对；仍找不到就丢掉这条
            compact = re.sub(r"\s+", "", body)
            haystack = re.sub(r"\s+", "", original)
            if compact and compact in haystack:
                body = compact
            else:
                continue
        record = {"text": body, "why": why, "fix": fix, "hit": hit, "examples": []}
        if record not in out:
            out.append(record)
    return out
