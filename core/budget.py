"""输出预算：按原文长度给模型留 max_tokens。

为什么要动态算：思考型模型会先吐 reasoning 再吐正文，固定 1600/1800 会被打满，
正文被截断，表现为"重写结果过短"或"JSON 解析失败"。宁可多给额度——
只有真正生成的 token 才计费，给多了不花钱。
"""

from __future__ import annotations


def rewrite_budget(text: str, *, merged: bool = False) -> int:
    """原文越长，输出预算越大。

    中文一字符≈1 token；乘 2.4/3.2 覆盖"改完比原文长"的情况，
    再加固定余量给思考型模型的 reasoning 部分。
    """
    chars = len(text or "")
    if merged:
        return max(1400, min(8000, int(chars * 3.2) + 700))
    return max(1000, min(8000, int(chars * 2.4) + 500))
