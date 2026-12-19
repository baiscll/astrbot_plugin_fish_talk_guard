"""判定模块：把"可疑"变成"确实有问题"，并标出要改的句子。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .llm import Completion, ModelClient
from .models import LIB_FISH, LIB_POSITIVE, LIB_TITLES, MatchHit, Verdict
from .parse import as_bool, as_str, as_str_list, normalize_sentences, parse_json_object
from .prompts import build_judge_prompt


@dataclass
class JudgeOutcome:
    verdict: Verdict
    tokens: int = 0
    elapsed_ms: int = 0

    @property
    def ok(self) -> bool:
        return self.verdict.ok


def examples_for(sentence: str, hits: list[MatchHit]) -> list[str]:
    """给一条标记句配上最相关的示例用语。"""
    out: list[str] = []
    for hit in hits:
        if not hit.item.examples:
            continue
        if any(word and word in sentence for word in hit.item.words):
            for example in hit.item.examples:
                if example not in out:
                    out.append(example)
    if not out:
        for hit in hits:
            if hit.lib not in (LIB_POSITIVE, "forbidden"):
                for example in hit.item.examples:
                    if example not in out:
                        out.append(example)
    if not out:
        for hit in hits:
            for example in hit.item.examples:
                if example not in out:
                    out.append(example)
    return out[:3]


def sentences_for_hits(text: str, hits: list[MatchHit]) -> list[dict]:
    """判定模型没给句子（或强制项需要补）时：用命中的词条反向定位原句。"""
    sentences: list[dict] = []
    # 先按句末标点切句
    raw_sentences = [s for s in re.split(r"(?<=[。！？!?…\n])", text) if s.strip()]
    if not raw_sentences:
        raw_sentences = [text]
    for hit in hits:
        needle = [w for w in hit.item.words if w]
        target = ""
        for sentence in raw_sentences:
            if any(word in sentence for word in needle):
                target = sentence.strip()
                break
        if not target and hit.lib != LIB_POSITIVE:
            target = raw_sentences[0].strip()
        if not target:
            target = raw_sentences[0].strip()
        words = "、".join(w for w in hit.item.words if w)
        if hit.lib == "forbidden":
            fix = f"重写这句并删掉「{words}」，意思不变"
        elif hit.lib == "positive":
            fix = f"重写这句并把「{words}」自然补进去，别硬塞"
        else:
            fix = "按示例语气改写这句，意思不变"
        record = {
            "text": target,
            "why": f"命中{LIB_TITLES.get(hit.lib, hit.lib)}：{hit.item.display}",
            "fix": fix,
            "examples": list(hit.item.examples[:3]),
        }
        if target and record not in sentences:
            sentences.append(record)
    return sentences


class Judge:
    def __init__(self, client: ModelClient, *, extra_prompt: str = ""):
        self.client = client
        self.extra_prompt = extra_prompt or ""

    async def run(
        self,
        text: str,
        hits: list[MatchHit],
        *,
        provider_id: str = "",
        timeout: float = 20.0,
        context_text: str = "",
        persona: str = "",
        default_provider_id: str = "",
        example_catalog: list[dict] | None = None,
        global_check: bool = False,
        lexicon_digest: list[dict] | None = None,
        allow_advice: bool = False,
        style_prompt: str = "",
    ) -> JudgeOutcome:
        system, prompt = build_judge_prompt(
            text,
            hits,
            context_text=context_text,
            persona=persona,
            extra_prompt=self.extra_prompt,
            example_catalog=example_catalog,
            global_check=global_check,
            lexicon_digest=lexicon_digest,
            allow_advice=allow_advice,
            style_prompt=style_prompt,
        )
        completion: Completion = await self.client.complete(
            provider_id,
            system_prompt=system,
            prompt=prompt,
            max_tokens=900,
            timeout=timeout,
            purpose="判定",
            default_provider_id=default_provider_id,
        )
        data = parse_json_object(completion.text)
        if data is None:
            verdict = Verdict.pass_through(reason="判定结果解析失败，放行原文", ok=False, raw=completion.text)
            return JudgeOutcome(verdict, completion.tokens, completion.elapsed_ms)

        fish = as_bool(data.get("fish"))
        sentences = normalize_sentences(data.get("sentences"), text)
        missing = as_str_list(data.get("missing"))
        reason = as_str(data.get("reason") or data.get("why") or data.get("summary"))

        for sentence in sentences:
            if not sentence.get("examples"):
                sentence["examples"] = examples_for(sentence["text"], hits)

        if fish and not sentences:
            sentences = sentences_for_hits(text, hits)
            if not reason:
                reason = "模型判定命中，但未返回具体句子，按词库命中定位"

        verdict = Verdict(
            fish=fish,
            reason=reason,
            sentences=sentences,
            missing=missing,
            advice=as_str(data.get("advice"))[:80],
            ok=True,
            raw=completion.text,
        )
        return JudgeOutcome(verdict, completion.tokens, completion.elapsed_ms)
