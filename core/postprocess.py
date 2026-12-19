"""输出后处理：把"固定位置"的补充词（口癖、尾音）由程序摆到位。

为什么不让模型自己放：同一个提示词下，模型会把固定尾音放到句中、句末、甚至放两次。
这类"位置"是确定性的规则，交给代码比交给模型可靠——模型只负责把句子改写自然，
词由程序在输出后统一附加。
"""

from __future__ import annotations

import re

from .models import LIB_POSITIVE, POSITION_HEAD, POSITION_TAIL, MatchHit

#: 结尾标点集合：这些后面直接接词，不再补逗号
_TAIL_PUNCT = "，,。！？!?~～…、；;：: \n"
#: 开头标点集合：这些前面直接接词
_HEAD_PUNCT = "，,。！？!?~～…、；;：: \n"
#: 常见句首语气词：往句首加口癖时，把挡路的那个换掉（否则会出现"唔唔，唔，……"）
HEAD_PARTICLES = (
    "唔", "嗯", "诶", "欸", "哎", "唉", "嘛", "呀", "啦", "哈",
    "哦", "噢", "喔", "喂", "咦", "嘛", "啊", "诶嘿",
)


def collect_fixed_positions(hits: list[MatchHit]) -> tuple[list[str], list[str]]:
    """返回（放开头的词，放末尾的词）。"""
    head: list[str] = []
    tail: list[str] = []
    for hit in hits:
        if hit.lib != LIB_POSITIVE:
            continue
        words = [w for w in hit.item.words if w]
        if not words:
            continue
        if hit.item.position == POSITION_TAIL:
            tail.extend(w for w in words if w not in tail)
        elif hit.item.position == POSITION_HEAD:
            head.extend(w for w in words if w not in head)
    return head, tail


def _strip_head_particle(body: str) -> str:
    """句首已经有别的语气词时把它去掉，好给口癖腾位置。

    只在"语气词 + 逗号/顿号/空格"这种明确用法下才动，避免误伤"哈哈哈""啊这"这类实词。
    """
    for particle in HEAD_PARTICLES:
        if not body.startswith(particle):
            continue
        rest = body[len(particle):]
        if rest[:1] and rest[0] in "，,、 ":
            trimmed = rest.lstrip("，,、 ")
            if trimmed:
                return trimmed
    return body


def _join_head(word: str, body: str) -> str:
    if not body:
        return word
    if word and word[-1] in _HEAD_PUNCT:
        return word + body
    return word + "，" + body


def _join_tail(body: str, word: str) -> str:
    if not body:
        return word
    if body[-1] in _TAIL_PUNCT:
        return body + word
    return body + "，" + word


def apply_fixed_positions(text: str, hits: list[MatchHit]) -> str:
    """把标记了 head/tail 的补充词摆到指定位置。

    模型被要求"不要自己写这些词"，但它偶尔还是会写——这里先删干净再摆，
    避免出现"句中一个、句末又一个"的重复。
    """
    head_words, tail_words = collect_fixed_positions(hits)
    if not head_words and not tail_words:
        return text

    out = text
    for word in head_words + tail_words:
        if word in out:
            out = out.replace(word, "")
    # 删除后可能留下连续逗号 / 句尾孤立逗号，清理一下
    out = re.sub(r"[，,]{2,}", "，", out)
    out = re.sub(r"[，,]\s*([。！？!?~～…])", r"\1", out)
    out = out.strip()
    out = out.strip("，,")

    for word in head_words:
        out = _join_head(word, _strip_head_particle(out))
    for word in tail_words:
        out = _join_tail(out, word)
    return out
