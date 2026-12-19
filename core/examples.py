"""示例用语生成：一次调用跑完整库（省 token），也支持单条重生成。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .llm import ModelClient
from .models import LIB_FISH, LIB_KEYS, LexiconItem
from .parse import as_str_list, parse_json_object
from .prompts import build_example_prompt
from .store import LexiconStore

MAX_EXAMPLES_PER_ITEM = 5


@dataclass
class GenerateResult:
    generated: int = 0
    skipped: int = 0
    tokens: int = 0
    elapsed_ms: int = 0
    examples: dict[str, list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "generated": self.generated,
            "skipped": self.skipped,
            "tokens": self.tokens,
            "elapsed_ms": self.elapsed_ms,
            "examples": self.examples,
            "errors": self.errors,
        }


def _entry_payload(item: LexiconItem) -> dict:
    return {
        "id": item.id,
        "label": item.display,
        "kind": item.kind,
        "words": list(item.words),
    }


class ExampleGenerator:
    def __init__(self, client: ModelClient, store: LexiconStore):
        self.client = client
        self.store = store

    def _collect(
        self,
        lib: str,
        ids: list[str] | None,
        only_missing: bool,
    ) -> list[LexiconItem]:
        items = self.store.items(lib)
        if ids:
            wanted = {str(i) for i in ids}
            items = [item for item in items if item.id in wanted]
        if only_missing:
            items = [item for item in items if not item.examples]
        return items

    async def generate(
        self,
        *,
        lib: str = LIB_FISH,
        ids: list[str] | None = None,
        only_missing: bool = True,
        provider_id: str = "",
        timeout: float = 90.0,
        persona: str = "",
        persona_name: str = "",
        default_provider_id: str = "",
    ) -> GenerateResult:
        if lib not in self.store.library_ids():
            return GenerateResult(errors=[f"未知词库: {lib}"])
        result = GenerateResult()
        items = self._collect(lib, ids, only_missing)
        if not items:
            result.skipped = len(self.store.items(lib))
            result.errors.append("没有需要生成示例的词条（都已有示例，或词库为空）")
            return result

        entries = [_entry_payload(item) for item in items]
        system, prompt = build_example_prompt(entries, persona=persona, persona_name=persona_name)
        # 一次调用跑完全部词条：每多调一次就多传一遍系统提示词
        completion = await self.client.complete(
            provider_id,
            system_prompt=system,
            prompt=prompt,
            max_tokens=min(4000, 160 * len(entries) + 400),
            timeout=timeout,
            purpose="生成示例用语",
            default_provider_id=default_provider_id,
        )
        result.tokens = completion.tokens
        result.elapsed_ms = completion.elapsed_ms

        data: Any = parse_json_object(completion.text)
        if not isinstance(data, dict):
            result.errors.append("返回内容不是 JSON，示例未写入")
            return result
        # 模型偶尔会把结果包一层 {"examples": {...}}
        if "examples" in data and isinstance(data["examples"], dict):
            data = data["examples"]

        by_id = {item.id: item for item in items}
        for item_id, raw in data.items():
            key = str(item_id).strip()
            item = by_id.get(key)
            if item is None:
                # 模型把 id 写成 label 时兜底匹配
                item = next((i for i in items if i.display == key or " / ".join(i.words) == key), None)
            if item is None:
                continue
            examples = as_str_list(raw)
            if not examples:
                continue
            examples = [ex for ex in examples if ex][:MAX_EXAMPLES_PER_ITEM]
            if self.store.set_examples(lib, item.id, examples):
                result.examples[item.id] = examples
                result.generated += 1

        result.skipped = max(0, len(items) - result.generated)
        if result.generated == 0:
            result.errors.append("模型没有返回任何可用的示例")
        return result

    async def generate_one(
        self,
        item_id: str,
        *,
        lib: str = LIB_FISH,
        provider_id: str = "",
        timeout: float = 60.0,
        persona: str = "",
        persona_name: str = "",
        default_provider_id: str = "",
    ) -> GenerateResult:
        return await self.generate(
            lib=lib,
            ids=[item_id],
            only_missing=False,
            provider_id=provider_id,
            timeout=timeout,
            persona=persona,
            persona_name=persona_name,
            default_provider_id=default_provider_id,
        )
