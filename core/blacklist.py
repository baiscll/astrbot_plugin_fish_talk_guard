"""黑名单匹配：把"一行一个/逗号分隔"的文本解析成条目，再和会话标识比对。"""

from __future__ import annotations


def parse_blacklist(text: str) -> list[str]:
    """解析黑名单文本：支持换行、中英文逗号、分号；忽略空项。"""
    raw = (text or "").replace("，", ",").replace("；", ",").replace(";", ",")
    parts: list[str] = []
    for line in raw.splitlines():
        for token in line.split(","):
            token = token.strip()
            if token and token not in parts:
                parts.append(token)
    return parts


def match_blacklist(text: str, fields) -> str | None:
    """命中则返回命中的条目，否则 None。``fields`` 是若干会话标识（任一包含即命中）。"""
    tokens = parse_blacklist(text)
    if not tokens:
        return None
    haystack = " ".join(str(f or "") for f in fields)
    for token in tokens:
        if token in haystack:
            return token
    return None
