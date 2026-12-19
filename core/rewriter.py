"""重写模块：只改被标记的句子，改完还要过一遍安全校验。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .llm import ModelClient
from .models import MatchHit
from .parse import clean_rewrite_output
from .postprocess import apply_fixed_positions
from .prompts import build_rewrite_prompt
from .budget import rewrite_budget

#: 长度比值允许区间（可在面板里改，单位 %；0＝不校验这一侧）。
#: 加语气词本身会让句子变长，上限过紧会把正常改写拦掉，所以默认上限 1.7。
#: 提示词里另有"0.8~1.5 倍"的软约束，编造细节由数字校验和提示词硬规则兜。
MIN_LEN_RATIO = 0.55
MAX_LEN_RATIO = 1.7
#: 用户可调范围（产品要求 0~1000%）
LEN_RATIO_LIMIT = 10.0
#: 原文里的数字（金额/数量/时间）必须基本保留，否则视为改坏了
MIN_NUMBER_KEEP_RATIO = 0.8
#: 模型把提示词结构抄回来的痕迹
META_MARKERS = ("【原文】", "【标记句】", "示例语气（权重最高）", "怎么改：", "【最近对话】")


@dataclass
class RewriteOutcome:
    text: str | None = None
    tokens: int = 0
    elapsed_ms: int = 0
    rejected: str = ""
    input_other: int = 0
    input_cached: int = 0
    output_tokens: int = 0


def _numbers(text: str) -> list[str]:
    return re.findall(r"\d+(?:\.\d+)?", text or "")


def validate_rewrite(
    original: str,
    candidate: str,
    *,
    min_ratio: float = MIN_LEN_RATIO,
    max_ratio: float = MAX_LEN_RATIO,
) -> tuple[bool, str]:
    """安全校验：宁可发原文，也不要发一条改坏的回复。

    ``min_ratio`` / ``max_ratio`` 是用户可调的边界（0 表示不校验这一侧）。
    """
    if not candidate:
        return False, "重写结果为空"
    if candidate.strip() == original.strip():
        return False, "重写结果与原文相同"
    if any(marker in candidate for marker in META_MARKERS):
        return False, "重写结果把提示词结构抄了回来"
    if len(original) >= 10:
        if min_ratio > 0 and len(candidate) < max(3, int(len(original) * min_ratio)):
            return False, f"重写结果过短（{len(candidate)} 字），疑似丢内容"
        if max_ratio > 0 and len(original) >= 20:
            ratio = len(candidate) / max(1, len(original))
            if ratio > max_ratio:
                return False, f"重写结果过长（{ratio:.0%}），超过上限 {max_ratio:.0%}"
    origin_numbers = _numbers(original)
    if origin_numbers:
        kept = sum(1 for n in origin_numbers if n in candidate)
        if kept / len(origin_numbers) < MIN_NUMBER_KEEP_RATIO:
            return False, "重写结果丢了原文的数字（金额/数量/时间），放弃改写"
    else:
        # 原文没有数字，重写却冒出新数字＝在编造细节
        invented = [n for n in _numbers(candidate) if n not in original]
        if invented:
            return False, f"重写结果编造了原文没有的数字（{invented[0]}），放弃改写"
    return True, ""


class Rewriter:
    def __init__(
        self,
        client: ModelClient,
        *,
        extra_prompt: str = "",
        minimal_change: bool = True,
        enhance: bool = False,
        style_prompt: str = "",
    ):
        self.client = client
        self.extra_prompt = extra_prompt or ""
        self.minimal_change = minimal_change
        self.enhance = enhance
        self.style_prompt = style_prompt

    async def run(
        self,
        text: str,
        hits: list[MatchHit],
        *,
        marked_sentences: list[dict] | None = None,
        provider_id: str = "",
        timeout: float = 30.0,
        context_text: str = "",
        persona: str = "",
        default_provider_id: str = "",
        example_catalog: list[dict] | None = None,
        advice: str = "",
        min_ratio: float = MIN_LEN_RATIO,
        max_ratio: float = MAX_LEN_RATIO,
    ) -> RewriteOutcome:
        system, prompt = build_rewrite_prompt(
            text,
            hits,
            marked_sentences=marked_sentences,
            context_text=context_text,
            persona=persona,
            extra_prompt=self.extra_prompt,
            example_catalog=example_catalog,
            minimal_change=self.minimal_change,
            enhance=self.enhance,
            advice=advice,
            style_prompt=self.style_prompt,
        )
        completion = await self.client.complete(
            provider_id,
            system_prompt=system,
            prompt=prompt,
            max_tokens=rewrite_budget(text),
            timeout=timeout,
            purpose="重写",
            default_provider_id=default_provider_id,
        )
        candidate = clean_rewrite_output(completion.text)
        # 固定位置的口癖/尾音交给代码摆，模型只负责把句子写自然
        candidate = apply_fixed_positions(candidate, hits)
        ok, reason = validate_rewrite(text, candidate, min_ratio=min_ratio, max_ratio=max_ratio)
        parts = dict(
            input_other=int(getattr(completion, "input_other", 0) or 0),
            input_cached=int(getattr(completion, "input_cached", 0) or 0),
            output_tokens=int(getattr(completion, "output_tokens", 0) or 0),
        )
        if not ok:
            return RewriteOutcome(
                text=None,
                tokens=completion.tokens,
                elapsed_ms=completion.elapsed_ms,
                rejected=reason,
                **parts,
            )
        return RewriteOutcome(
            text=candidate,
            tokens=completion.tokens,
            elapsed_ms=completion.elapsed_ms,
            **parts,
        )
