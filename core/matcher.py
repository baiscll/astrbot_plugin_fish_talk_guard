"""匹配引擎：纯代码、零 token。

三个词库的命中语义（对齐产品文档「五、关键词规则」）：

- 禁止词 · 单独词 ：出现即算候选，出现次数 ≥ 阈值（或占比 ≥ 比例阈值）才上报判定
- 禁止词 · 并列词 ：并列词全部出现才算候选，成组次数 ≥ 阈值才上报
- 正向词 · 单独词 ：没出现（或出现次数 < 阈值）即算候选，交判定模型确认是不是真不该出现
- 正向词 · 并列词 ：任一出现即计数，计数 < 阈值即算候选
- 鱼言鱼语 · 单独词：出现即候选
- 鱼言鱼语 · 模板句：模板词全部出现**且按顺序**才算候选

比例阈值的分母有三种口径（产品文档给的默认值）：占总字数 1% / 占总标点数量 10% / 占纯文本字数 2%。
"""

from __future__ import annotations

import re
import unicodedata

from .models import (
    DETECT_ENHANCED,
    POSITION_HEAD,
    POSITION_TAIL,
    BASIS_CHARS,
    BASIS_DEFAULT_RATIO,
    BASIS_PUNCT,
    BASIS_TEXT,
    KIND_PARALLEL,
    KIND_ANY,
    KIND_SINGLE,
    KIND_TEMPLATE,
    LIB_FISH,
    LIB_FORBIDDEN,
    LIB_POSITIVE,
    MATCH_REGEX,
    THRESHOLD_RATIO,
    LexiconItem,
    MatchHit,
)


def is_punct(ch: str) -> bool:
    """标点判定：Unicode 标点类 + 常见全角/半角符号。"""
    if ch.isspace():
        return False
    if unicodedata.category(ch).startswith("P"):
        return True
    return ch in "～~·…—–─│／＼｜＋－＝％＆＃＠＄＾＿｀"


def text_stats(text: str) -> dict[str, int]:
    """统计三种比例口径的分母。"""
    chars = len(text)
    punct = sum(1 for ch in text if is_punct(ch))
    text_chars = len(re.sub(r"[^\w\u4e00-\u9fff]", "", text))
    return {BASIS_CHARS: chars, BASIS_PUNCT: punct, BASIS_TEXT: text_chars}


def basis_value(stats: dict[str, int], basis: str) -> int:
    return max(0, int(stats.get(basis, stats.get(BASIS_CHARS, 0))))


def _ordered_count(text: str, words: list[str]) -> int:
    """模板句：按顺序完整出现几次（贪心扫描）。"""
    if not words or any(not w for w in words):
        return 0
    count = 0
    pos = 0
    while True:
        start = text.find(words[0], pos)
        if start < 0:
            return count
        cursor = start + len(words[0])
        ok = True
        for word in words[1:]:
            idx = text.find(word, cursor)
            if idx < 0:
                ok = False
                break
            cursor = idx + len(word)
        if ok:
            count += 1
            pos = cursor
        else:
            pos = start + 1


def _group_count(text: str, words: list[str]) -> int:
    """并列词：同时出现的次数 = 各词出现次数的最小值。"""
    if not words:
        return 0
    return min(text.count(w) for w in words)


def _regex_count(pattern: str, text: str) -> int:
    """正则词条的命中次数（非重叠）。规则写错时按 0 处理，不让插件崩。"""
    try:
        return sum(1 for _ in re.finditer(pattern, text))
    except re.error:
        return 0


def count_for(item: LexiconItem, text: str) -> tuple[int, list[str]]:
    """返回（计数，实际命中的词）。"""
    if item.match_mode == MATCH_REGEX:
        pattern = item.words[0] if item.words else ""
        n = _regex_count(pattern, text)
        hits = [m.group(0) for m in re.finditer(pattern, text)] if n else []
        return n, hits
    if item.kind == KIND_SINGLE:
        word = item.words[0]
        n = text.count(word)
        return n, ([word] if n else [])
    if item.kind == KIND_ANY:
        # 任一词：出现其中一个就算数，计数按总出现次数
        present = [w for w in item.words if w in text]
        return sum(text.count(w) for w in item.words), present
    if item.kind == KIND_TEMPLATE:
        n = _ordered_count(text, item.words)
        present = [w for w in item.words if w in text]
        return n, present
    # parallel
    n = _group_count(text, item.words)
    present = [w for w in item.words if w in text]
    return n, present


def effective_ratio(item: LexiconItem) -> float:
    """词条真正生效的比例阈值；0 表示没在按比例判定。"""
    if item.threshold_mode != THRESHOLD_RATIO:
        return 0.0
    return max(0.0, item.ratio)


def threshold_met(item: LexiconItem, count: int, stats: dict[str, int]) -> tuple[bool, str]:
    """阈值是否达标。次数与比例**二选一**，不会同时生效。

    返回（是否达标，说明）。
    """
    threshold = max(1, int(item.threshold_count))
    ratio = effective_ratio(item)
    if ratio > 0:
        base = basis_value(stats, item.ratio_basis)
        actual = (count / base) if base else 0.0
        if actual >= ratio:
            return True, f"占比 {actual:.1%}（阈值 {ratio:.1%}）"
        return False, ""
    # 按次数；比例模式下没填比例时也退回次数，避免"0% 必中"的坑
    if count >= threshold:
        return True, f"出现 {count} 次（阈值 {threshold} 次）" if threshold > 1 else ""
    return False, ""


def _hit(
    lib: str,
    item: LexiconItem,
    count: int,
    present: list[str],
    reason: str,
    stats: dict[str, int],
    ratio: float = 0.0,
) -> MatchHit:
    return MatchHit(
        lib=lib,
        item=item,
        count=count,
        threshold=max(1, int(item.threshold_count)),
        ratio=ratio,
        basis_value=basis_value(stats, item.ratio_basis) if ratio else 0,
        reason=reason,
        matched_words=present,
    )

def match_forbidden(item: LexiconItem, text: str, stats: dict[str, int]) -> MatchHit | None:
    """禁止词：出现了才可能命中。"""
    if not item.enabled or not item.words:
        return None
    count, present = count_for(item, text)
    if count <= 0:
        return None
    ok, reason = threshold_met(item, count, stats)
    if not ok:
        return None
    # 并列词/模板句必须"全部出现"才算完整命中
    if item.kind in (KIND_PARALLEL, KIND_TEMPLATE) and len(present) < len(item.words):
        return None
    return _hit(
        LIB_FORBIDDEN,
        item,
        count,
        present,
        reason or f"出现 {count} 次",
        stats,
        effective_ratio(item),
    )


_EDGE_PUNCT = " \n\t，,。！？!?~～…、；;：:"
#: 句末标点：允许口癖后面还跟着这些（注意不含 ~，因为它可能是口癖本身的一部分）
_TAIL_PUNCT = "。！？!?…，,、；;：:"


def at_head(text: str, word: str) -> bool:
    """词是否在句首（忽略开头的标点/空白；词本身以标点开头时按原样比）。"""
    if not word:
        return False
    t = text.lstrip(" \n\t")
    if t.startswith(word):
        return True
    return t.lstrip(_EDGE_PUNCT).startswith(word)


def at_tail(text: str, word: str) -> bool:
    """词是否在句尾（允许后面跟句末标点；词本身以 ~ 结尾时按原样比）。"""
    if not word:
        return False
    t = text.rstrip(" \n\t")
    if t.endswith(word):
        return True
    return t.rstrip(_TAIL_PUNCT).endswith(word)


def match_positive(item: LexiconItem, text: str, stats: dict[str, int]) -> MatchHit | None:
    """正向词：没达到应出现的量才命中（候选＝缺失）。"""
    if not item.enabled or not item.words:
        return None
    if item.match_mode == MATCH_REGEX or item.kind == KIND_SINGLE:
        count, present = count_for(item, text)
    elif item.kind == KIND_TEMPLATE:
        count, present = count_for(item, text)
    else:  # parallel：任一出即计数
        count = sum(text.count(w) for w in item.words)
        present = [w for w in item.words if w in text]

    # 增强检测：固定位置的口癖，必须在句首/句尾才算满足（词出现在中间不算）
    if item.detect == DETECT_ENHANCED and item.position == POSITION_HEAD and count > 0:
        if not any(at_head(text, w) for w in item.words):
            count = 0
    if item.detect == DETECT_ENHANCED and item.position == POSITION_TAIL and count > 0:
        if not any(at_tail(text, w) for w in item.words):
            count = 0

    ok, _reason = threshold_met(item, count, stats)
    if ok:
        return None
    threshold = max(1, int(item.threshold_count))
    ratio = effective_ratio(item)
    if ratio > 0:
        base = basis_value(stats, item.ratio_basis)
        reason = f"占比 {((count / base) if base else 0):.1%}，低于阈值 {ratio:.1%}"
    else:
        reason = f"未达到应出现次数（应有 {threshold} 次，实际 {count} 次）"
    return _hit(LIB_POSITIVE, item, count, present, reason, stats, ratio)


def match_fish(item: LexiconItem, text: str, stats: dict[str, int]) -> MatchHit | None:
    """鱼言鱼语：出现了即候选（模板句要求按顺序出现）。"""
    if not item.enabled or not item.words:
        return None
    count, present = count_for(item, text)
    if count <= 0:
        return None
    if item.kind in (KIND_PARALLEL, KIND_TEMPLATE) and len(present) < len(item.words):
        return None
    ok, reason = threshold_met(item, count, stats)
    if not ok:
        return None
    return _hit(LIB_FISH, item, count, present, reason or f"出现 {count} 次", stats, 0.0)


_LIB_MATCHERS = {
    LIB_FORBIDDEN: match_forbidden,
    LIB_POSITIVE: match_positive,
    LIB_FISH: match_fish,
}


def match_library(lib: str, items: list[LexiconItem], text: str, stats: dict[str, int]) -> list[MatchHit]:
    """跑一个词库。未知词库（用户自建）按风格库处理，和鱼言鱼语同构。"""
    matcher = _LIB_MATCHERS.get(lib) or match_fish
    hits: list[MatchHit] = []
    for item in items:
        hit = matcher(item, text, stats)
        if hit is not None:
            # 通用匹配器（match_fish）内部写的是 LIB_FISH，这里按实际词库归位，
            # 否则自建库的命中会被算到鱼言鱼语头上（阈值、标题都会错）
            if hit.lib != lib:
                hit.lib = lib
            hits.append(hit)
    return hits


def match_all(
    libraries: dict[str, dict],
    text: str,
    *,
    enabled_libs: dict[str, bool] | None = None,
) -> list[MatchHit]:
    """跑全部启用的词库。

    ``libraries`` 形如 ``{"forbidden": {"enabled": True, "items": [...]}, ...}``。
    """
    stats = text_stats(text)
    hits: list[MatchHit] = []
    for lib, payload in libraries.items():
        if enabled_libs is not None and not enabled_libs.get(lib, True):
            continue
        if isinstance(payload, dict):
            if not payload.get("enabled", True):
                continue
            raw_items = payload.get("items") or []
        elif isinstance(payload, (list, tuple)):
            raw_items = list(payload)
        else:
            # snapshot 里的 version 之类的标量键，跳过
            continue
        items = [
            raw if isinstance(raw, LexiconItem) else LexiconItem.from_dict(raw)
            for raw in raw_items
        ]
        hits.extend(match_library(lib, items, text, stats))
    return hits


def describe_ratio_rule(item: LexiconItem) -> str:
    """面板/日志里描述一条词条的阈值规则。"""
    parts: list[str] = []
    if item.threshold_count > 1:
        parts.append(f"≥{item.threshold_count} 次")
    ratio = effective_ratio(item)
    if ratio > 0:
        from .models import BASIS_TITLES

        parts.append(f"{BASIS_TITLES.get(item.ratio_basis, item.ratio_basis)} ≥{ratio:.1%}")
    return " / ".join(parts) or "出现即命中"


def conflict_words(libraries: dict) -> dict[str, str]:
    """找出同时出现在「禁止词」和「正向词」里的词。

    同一个词既要求"不出现"又要求"必须出现"，判了等于没判，所以这类词两边都不生效。
    返回 ``{词: 说明}``。
    """
    def words_of(lib: str) -> dict[str, str]:
        payload = libraries.get(lib) or {}
        out: dict[str, str] = {}
        for item in payload.get("items") or []:
            if not isinstance(item, dict) or not item.get("enabled", True):
                continue
            label = item.get("label") or " / ".join(item.get("words") or [])
            for word in item.get("words") or []:
                word = str(word).strip()
                if word:
                    out.setdefault(word, label)
        return out

    forbidden = words_of(LIB_FORBIDDEN)
    positive = words_of(LIB_POSITIVE)
    conflicts: dict[str, str] = {}
    for word, forbidden_label in forbidden.items():
        if word in positive:
            conflicts[word] = f"禁止词「{forbidden_label}」与正向词「{positive[word]}」都包含「{word}」"
    return conflicts


def drop_conflicting_hits(hits: list[MatchHit], conflicts: dict[str, str]) -> list[MatchHit]:
    """把词条里含冲突词的命中丢掉（这类词两边都不判）。"""
    if not conflicts:
        return hits
    kept: list[MatchHit] = []
    for hit in hits:
        if any(str(w).strip() in conflicts for w in hit.item.words):
            continue
        kept.append(hit)
    return kept


__all__ = [
    "BASIS_DEFAULT_RATIO",
    "basis_value",
    "conflict_words",
    "count_for",
    "describe_ratio_rule",
    "drop_conflicting_hits",
    "effective_ratio",
    "is_punct",
    "match_all",
    "match_fish",
    "match_forbidden",
    "match_library",
    "match_positive",
    "text_stats",
    "threshold_met",
]
