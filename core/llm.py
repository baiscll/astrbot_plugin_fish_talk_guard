"""模型调用层：超时、备用模型兜底、token 估算。

对外只暴露 ``ModelClient.complete``：给定首选模型，失败就按备用列表依次重试，
全部失败抛 ``LLMUnavailable``，由流水线捕获后放行原文。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from .defaults import EMPTY_PROVIDER_VALUES


class LLMUnavailable(RuntimeError):
    """所有模型都调不通。"""


@dataclass
class Completion:
    text: str = ""
    provider_id: str = ""
    tokens: int = 0
    input_other: int = 0    # 缓存未命中的输入
    input_cached: int = 0   # 缓存命中的输入
    output_tokens: int = 0  # 输出
    elapsed_ms: int = 0
    attempts: list[str] = field(default_factory=list)


class LLMBackend(Protocol):
    """AstrBot Context 里我们用得到的那一小部分（方便离线测试替换）。"""

    async def llm_generate(self, **kwargs: Any):  # pragma: no cover - 协议声明
        ...


def is_empty_provider(value: Any) -> bool:
    return str(value or "").strip().lower() in EMPTY_PROVIDER_VALUES


def estimate_tokens(prompt: str, output: str) -> int:
    """没有 usage 时的粗估：中文约 1 token / 1.6 字。"""
    return max(1, int((len(prompt or "") + len(output or "")) / 1.6))


def _usage_parts(resp: Any) -> dict:
    """拆出 usage 的三段：缓存未命中的输入 / 缓存命中的输入 / 输出。

    AstrBot 的 TokenUsage 就是这三段（input_other / input_cached / output），
    只存 total 会丢掉"缓存命中"这个最影响成本的字段。
    """
    usage = getattr(resp, "usage", None)
    if usage is None:
        return {}
    out = {
        "input_other": int(getattr(usage, "input_other", 0) or 0),
        "input_cached": int(getattr(usage, "input_cached", 0) or 0),
        "output": int(getattr(usage, "output", 0) or 0),
    }
    if isinstance(usage, dict):
        out = {
            "input_other": int(usage.get("input_other") or usage.get("prompt_tokens") or 0),
            "input_cached": int(usage.get("input_cached") or 0),
            "output": int(usage.get("output") or usage.get("completion_tokens") or 0),
        }
    return out


def _usage_total(resp: Any) -> int | None:
    usage = getattr(resp, "usage", None)
    if usage is None:
        return None
    total = getattr(usage, "total", None)
    if total is None and isinstance(usage, dict):
        total = usage.get("total") or usage.get("total_tokens")
    try:
        total = int(total)
    except (TypeError, ValueError):
        return None
    return total if total > 0 else None


class ModelClient:
    def __init__(
        self,
        backend: LLMBackend,
        *,
        fallback_ids: list[str] | None = None,
        default_provider_id: str = "",
        logger: Any = None,
    ):
        self.backend = backend
        self.fallback_ids = [p for p in (fallback_ids or []) if p and not is_empty_provider(p)]
        self.default_provider_id = "" if is_empty_provider(default_provider_id) else default_provider_id
        self.logger = logger

    def resolve(self, provider_id: str, default_provider_id: str = "") -> str:
        """空值回落到本次对话正在用的模型。"""
        pid = str(provider_id or "").strip()
        if is_empty_provider(pid):
            pid = str(default_provider_id or "").strip()
        if is_empty_provider(pid):
            pid = self.default_provider_id
        return pid

    def chain(self, provider_id: str, default_provider_id: str = "") -> list[str]:
        first = self.resolve(provider_id, default_provider_id)
        out: list[str] = []
        for pid in [first, *self.fallback_ids]:
            if pid and pid not in out:
                out.append(pid)
        return out

    async def complete(
        self,
        provider_id: str,
        *,
        system_prompt: str,
        prompt: str,
        max_tokens: int = 800,
        timeout: float = 20.0,
        purpose: str = "judge",
        default_provider_id: str = "",
    ) -> Completion:
        chain = self.chain(provider_id, default_provider_id)
        if not chain:
            raise LLMUnavailable(f"{purpose}: 没有可用的模型（判定/重写模型都未配置，且拿不到当前对话模型）")

        started = time.perf_counter()
        attempts: list[str] = []
        last_error: Exception | None = None
        for pid in chain:
            budget = max(1, int(max_tokens))
            # 思考型模型会把预算全花在 reasoning 上、正文返回空：
            # 同一模型把预算翻倍再试一次，仍空才换下一个模型
            resp = None
            for attempt_index in range(3):
                attempts.append(pid)
                try:
                    call = self.backend.llm_generate(
                        prompt=prompt,
                        system_prompt=system_prompt,
                        chat_provider_id=pid,
                        max_tokens=budget,
                    )
                    resp = await asyncio.wait_for(call, timeout=max(0.05, float(timeout)))
                except asyncio.TimeoutError:
                    last_error = TimeoutError(f"{pid} 超时 {timeout}s")
                    self._warn(f"[{purpose}] 模型 {pid} 超时（{timeout}s），尝试下一个")
                    resp = None
                    break
                except Exception as exc:  # noqa: BLE001 - 任何异常都降级
                    last_error = exc
                    self._warn(f"[{purpose}] 模型 {pid} 调用失败：{exc}，尝试下一个")
                    resp = None
                    break

                text = str(getattr(resp, "completion_text", "") or "").strip()
                if text:
                    break
                if attempt_index < 2 and budget < 8000:
                    budget = min(8000, budget * 2)
                    self._warn(
                        f"[{purpose}] 模型 {pid} 返回空内容（可能是思考 token 占满），"
                        f"把预算提到 {budget} 重试"
                    )
                    continue
                last_error = ValueError(f"{pid} 返回空内容")
                self._warn(f"[{purpose}] 模型 {pid} 返回空内容，尝试下一个")
                resp = None
                break

            if resp is None:
                continue
            text = str(getattr(resp, "completion_text", "") or "").strip()
            if not text:
                continue

            parts = _usage_parts(resp)
            tokens = _usage_total(resp) or estimate_tokens(system_prompt + prompt, text)
            return Completion(
                text=text,
                provider_id=pid,
                tokens=tokens,
                input_other=int(parts.get("input_other") or 0),
                input_cached=int(parts.get("input_cached") or 0),
                output_tokens=int(parts.get("output") or 0),
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                attempts=attempts,
            )

        raise LLMUnavailable(f"{purpose}: 全部模型调用失败（{last_error}）")

    def _warn(self, message: str) -> None:
        if self.logger is not None:
            try:
                self.logger.warning(message)
            except Exception:
                pass
