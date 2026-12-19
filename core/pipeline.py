"""标准模式流水线：正则预筛 → 判定 → 重写。

安全边界（每一条都对应一个踩过的坑）：
- 预筛没命中就完全不花钱（0 token）
- 每轮最多重写 1 次，重写结果不再复检（防死循环）
- 判定/重写任一环节超时、报错、解析失败 → 直接发原文
- 重写结果长度剧变、丢数字、抄提示词结构 → 放弃改写，发原文
- 观察模式下只记录，不动消息
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field

from .budget import rewrite_budget
from .judge import Judge, examples_for, sentences_for_hits
from .llm import LLMUnavailable, ModelClient
from .matcher import conflict_words, drop_conflicting_hits, match_all
from .models import LIB_FISH, LIB_FORBIDDEN, LIB_POSITIVE, MATCH_REGEX, ProcessResult, Verdict
from .parse import (
    as_bool,
    as_str,
    clean_rewrite_output,
    normalize_sentences,
    parse_json_object,
    parse_sections,
)
from .postprocess import apply_fixed_positions
from .prompts import build_example_catalog, build_merged_prompt, build_merged_sections_prompt
from .rewriter import LEN_RATIO_LIMIT, Rewriter, validate_rewrite
from .store import LexiconStore, LogStore, StatsStore


#: 鱼言鱼语库需要的最少示例总数——示例太少，模型没法据此判断"角色真正的语气"
MIN_FISH_EXAMPLES = 3


def apply_fish_trigger(hits: list, libraries: dict) -> tuple[list, str]:
    """风格库的"总量阈值"：命中词条数不够就不触发判定（按库分别算）。

    用户的观察：鱼言鱼语之所以一眼假，往往是因为这些套路句式**成批出现**；
    只中一个词（尤其"我认""我记着"这种）多半是正常口语。
    所以按"本条在这个库里命中了几个词条"来判：

    - 命中词条数 ≥ 该库的 ``trigger_min_matches``（风格库默认 2）→ 触发
    - 只要有一条是「高嫌疑」（``always``）→ 该库无条件触发
    - 否则把这个库的命中全部丢掉（其他库不受影响）

    返回（过滤后的命中，说明）。
    """
    kept = list(hits)
    notes: list[str] = []
    for lib, payload in libraries.items():
        if lib == "version" or not isinstance(payload, dict):
            continue
        if lib in (LIB_FORBIDDEN, LIB_POSITIVE):
            continue
        lib_hits = [hit for hit in kept if hit.lib == lib]
        if not lib_hits:
            continue
        try:
            threshold = max(1, int(payload.get("trigger_min_matches", 2) or 2))
        except (TypeError, ValueError):
            threshold = 2
        if len(lib_hits) >= threshold:
            continue
        if any(hit.item.always for hit in lib_hits):
            continue
        kept = [hit for hit in kept if hit.lib != lib]
        title = str(payload.get("title") or lib)
        notes.append(
            f"{title}命中 {len(lib_hits)} 条，未达触发阈值 {threshold} 条"
            f"（{'、'.join(hit.item.display for hit in lib_hits)}）"
        )
    return kept, "；".join(notes)


def _attribute_merged_to_rewrite(result) -> None:
    """合并调用只有一次请求，判定/重写无法拆分。

    口径（用户定的）：**有改写 → 整次调用算重写消耗；没改写 → 只算判定消耗**。
    """
    result.rewrite_tokens = int(result.judge_tokens or 0) + int(result.rewrite_tokens or 0)
    result.rewrite_input_other = int(result.judge_input_other or 0) + int(result.rewrite_input_other or 0)
    result.rewrite_input_cached = int(result.judge_input_cached or 0) + int(result.rewrite_input_cached or 0)
    result.rewrite_output = int(result.judge_output or 0) + int(result.rewrite_output or 0)
    result.rewrite_ms = int(result.judge_ms or 0) + int(result.rewrite_ms or 0)
    result.judge_tokens = 0
    result.judge_input_other = 0
    result.judge_input_cached = 0
    result.judge_output = 0
    result.judge_ms = 0


def lexicon_digest(libraries: dict, *, limit: int = 40, max_chars: int = 1200) -> list[dict]:
    """全局判断用的「套路清单」：只取风格库（鱼言鱼语 + 自建库）的词条名与词，不带示例。"""
    out: list[dict] = []
    total = 0
    for lib_key, payload in libraries.items():
        if lib_key == "version" or not isinstance(payload, dict):
            continue
        if lib_key in (LIB_FORBIDDEN, LIB_POSITIVE):
            continue
        if not payload.get("enabled", True):
            continue
        title = str(payload.get("title") or lib_key)
        for item in payload.get("items") or []:
            if not isinstance(item, dict) or not item.get("enabled", True):
                continue
            words = [str(w) for w in (item.get("words") or []) if str(w).strip()]
            if not words:
                continue
            label = str(item.get("label") or "").strip()
            chunk = len("、".join(words)) + len(label) + 4
            if len(out) >= limit or total + chunk > max_chars:
                return out
            out.append({"title": f"[{title}] {label}" if label else f"[{title}]", "words": words})
            total += chunk
    return out


def keep_marked_by_hits(sentences: list[dict], hits: list) -> tuple[list[dict], list[str]]:
    """只保留"句子 + 引用的命中词"能对上的标记句。

    判定模型常见两种毛病：
    - 凭"语气生硬/书面感"去标一句根本没命中词的句子；
    - 编一个不在命中项里的词条，或把"其实不用改"的句子也列进来。

    这里做机械校验：每句必须给出 ``hit``（触发词条的那几个字），
    且它必须真实出现在这句里、并且属于本次命中的词/词条片段。对不上的直接丢。
    """
    if not sentences:
        return sentences, []
    if any(hit.lib == LIB_POSITIVE for hit in hits):
        # 有正向词缺失时不拦：缺失的词本来就不在原文里，不能拿"对不上"来判
        return sentences, []

    tokens: set[str] = set()
    for hit in hits:
        tokens.update(w for w in (hit.matched_words or []) if w)
        if hit.item.match_mode != MATCH_REGEX:
            tokens.update(w for w in hit.item.words if w)

    kept: list[dict] = []
    dropped: list[str] = []
    # 有"≥2 字"的命中词时，只认能对上这种词的举证：
    # 否则模型抄个"这""是"就能把一句无关的话保下来
    strong = {t for t in tokens if len(t) >= 2}
    for sentence in sentences:
        body = sentence.get("text") or ""
        quote = str(sentence.get("hit") or "").strip()
        pool = strong or tokens
        quote_ok = bool(quote) and quote in body and any(
            t and (t in quote or (quote in t and len(quote) >= 2)) for t in pool
        )
        if quote_ok:
            kept.append(sentence)
        elif not quote and any(t in body for t in (strong or tokens)):
            # 模型没写 hit，但句子里确实有命中词
            kept.append(sentence)
        else:
            dropped.append(body[:24])
    return kept, dropped


def style_lib_keys(libraries: dict) -> list[str]:
    """风格库：鱼言鱼语 + 用户自建库（都靠示例判断语气）。"""
    return [
        lib
        for lib, payload in libraries.items()
        if lib != "version"
        and isinstance(payload, dict)
        and lib not in (LIB_FORBIDDEN, LIB_POSITIVE)
    ]


def style_libs_ready(libraries: dict) -> dict[str, bool]:
    """每个风格库是否"够格参与检索"：启用 + 有词条 + 示例总数 ≥ 3。"""
    out: dict[str, bool] = {}
    for lib in style_lib_keys(libraries):
        payload = libraries.get(lib) or {}
        items = [
            it for it in (payload.get("items") or [])
            if isinstance(it, dict) and it.get("enabled", True)
        ]
        if not items:
            out[lib] = False
            continue
        total = sum(
            len([x for x in (it.get("examples") or []) if str(x).strip()]) for it in items
        )
        out[lib] = total >= MIN_FISH_EXAMPLES
    return out


def fish_example_count(libraries: dict) -> int:
    """鱼言鱼语库里启用中的词条一共有多少条示例。"""
    payload = libraries.get(LIB_FISH) or {}
    if not isinstance(payload, dict) or not payload.get("enabled", True):
        return 0
    total = 0
    for item in payload.get("items") or []:
        if not isinstance(item, dict) or not item.get("enabled", True):
            continue
        total += len([x for x in (item.get("examples") or []) if str(x).strip()])
    return total


def fish_ready(libraries: dict) -> bool:
    """鱼言鱼语检索是否可用：示例足够多才让模型判断语气；不够就只跑关键词。

    示例不足时的处理：没填示例的角色，鱼言鱼语库不参与检索（更保守，避免误判）：
    示例不足时**只关掉鱼言鱼语库**，禁止词/正向词照常生效（它们不依赖示例）。
    """
    payload = libraries.get(LIB_FISH) or {}
    if not isinstance(payload, dict) or not payload.get("enabled", True):
        return False
    items = [
        it for it in (payload.get("items") or [])
        if isinstance(it, dict) and it.get("enabled", True)
    ]
    if not items:
        return False
    return fish_example_count(libraries) >= MIN_FISH_EXAMPLES


@dataclass
class RunOptions:
    """一轮自检用到的配置快照（每轮重新取，面板改完即时生效）。"""

    enabled: bool = True
    observe_only: bool = False
    judge_provider_id: str = ""
    rewrite_provider_id: str = ""
    judge_timeout: float = 20.0
    rewrite_timeout: float = 30.0
    max_rewrite: int = 1
    min_chars: int = 6
    reply_max_chars: int = 1200
    judge_extra_prompt: str = ""
    rewrite_extra_prompt: str = ""
    #: 判定与重写用同一个模型时，压成一次调用（省一遍输入 token）
    merge_judge_rewrite: bool = False
    #: 合并调用的输出格式：json（默认）/ sections（三段式，实验项）
    merged_output_format: str = "json"
    #: 是否把"这条回复是在回谁"的那一句用户消息带给判定/重写（默认开，成本约几十 token）
    read_context: bool = True
    #: 最小改动：只动命中词那一小段（默认开；关掉则允许整句重写，方便高冷/霸总等不适合"加语气词"的人设）
    rewrite_minimal_change: bool = False
    #: 发给模型的示例清单上限（默认 10；0=不限，词库小时可调大）
    example_catalog_limit: int = 10
    #: 全局判断：不依赖关键词命中，直接让判定模型读整条消息像不像这个角色说的话
    global_check: bool = False
    #: 全局判断的抽样：每 N 条消息检查一次（1=每条；控制成本用）
    global_check_every: int = 3
    #: 全局判断时把「套路清单」（风格库词条，不带示例）一起给判定模型
    global_full_lexicon: bool = True
    #: 允许判定模型额外给一句 advice 给重写参考
    judge_advice: bool = True
    #: 重写增强：允许增删改句（守"不碰术语/不改语义/不改情绪"三条红线）
    rewrite_enhance: bool = False
    #: 角色语言风格档案（服务端注入，空串＝不注入）
    style_prompt: str = ""
    #: 完全二次重写：每条回复都直接交重写模型，不走判定
    rewrite_all: bool = False
    #: 把角色人格摘要给判定模型 / 重写模型
    judge_persona: bool = True
    rewrite_persona: bool = True
    #: 严格举证：标记句必须对得上命中词（默认关，否则"整条消息都有 AI 味"这类合理标记会被挡掉）
    strict_marked_guard: bool = False
    #: 改写结果允许的长度区间（相对原文，1.0 = 100%；0 表示不校验这一侧）
    min_len_ratio: float = 0.55
    max_len_ratio: float = 1.7

    @classmethod
    def from_config(cls, cfg: dict) -> RunOptions:
        def _bool(key: str, default: bool) -> bool:
            value = cfg.get(key)
            return default if value is None else bool(value)

        def _float(key: str, default: float) -> float:
            try:
                return float(cfg.get(key, default) or default)
            except (TypeError, ValueError):
                return default

        def _int(key: str, default: int) -> int:
            try:
                return int(cfg.get(key, default) or default)
            except (TypeError, ValueError):
                return default

        return cls(
            enabled=_bool("enabled", True),
            # 观察模式只记录不改写；默认直接改写
            observe_only=_bool("observe_only", False),
            judge_provider_id=str(cfg.get("judge_provider_id") or ""),
            rewrite_provider_id=str(cfg.get("rewrite_provider_id") or ""),
            judge_timeout=_float("judge_timeout_seconds", 20.0),
            rewrite_timeout=_float("rewrite_timeout_seconds", 30.0),
            # 产品要求：每轮最多重写一次，填更大也只按 1 执行
            max_rewrite=1 if _int("max_rewrite_per_turn", 1) >= 1 else 1,
            min_chars=max(1, _int("min_chars", 6)),
            reply_max_chars=max(50, _int("reply_max_chars", 1200)),
            judge_extra_prompt=str(cfg.get("judge_extra_prompt") or ""),
            rewrite_extra_prompt=str(cfg.get("rewrite_extra_prompt") or ""),
            merge_judge_rewrite=_bool("merge_judge_rewrite", False),
            read_context=_bool("read_context", True),
            rewrite_minimal_change=_bool("rewrite_minimal_change", False),
            example_catalog_limit=max(0, int(cfg.get("example_catalog_limit") or 10)),
            global_check=_bool("global_check", False),
            global_check_every=max(1, int(cfg.get("global_check_every") or 3)),
            global_full_lexicon=_bool("global_full_lexicon", True),
            judge_advice=_bool("judge_advice", True),
            rewrite_enhance=_bool("rewrite_enhance", False),
            rewrite_all=_bool("rewrite_all", False),
            judge_persona=_bool("judge_persona", True),
            rewrite_persona=_bool("rewrite_persona", True),
            strict_marked_guard=_bool("strict_marked_guard", False),
            merged_output_format=(
                "sections" if str(cfg.get("merged_output_format") or "json").lower() == "sections" else "json"
            ),
            min_len_ratio=max(0.0, min(LEN_RATIO_LIMIT, _float("rewrite_min_len_percent", 55.0) / 100.0)),
            max_len_ratio=max(0.0, min(LEN_RATIO_LIMIT, _float("rewrite_max_len_percent", 170.0) / 100.0)),
        )


@dataclass
class Pipeline:
    store: LexiconStore
    logs: LogStore
    stats: StatsStore
    client: ModelClient
    logger: object | None = None

    _judge_cache: dict = field(default_factory=dict, repr=False)
    #: 全局判断的抽样计数器（只在真实消息上累加，试跑不计）
    _turn_seq: int = field(default=0, repr=False)

    # ---------- 内部构造 ----------
    def _judge(self, opts: RunOptions) -> Judge:
        return Judge(self.client, extra_prompt=opts.judge_extra_prompt)

    def _rewriter(self, opts: RunOptions) -> Rewriter:
        return Rewriter(
            self.client,
            extra_prompt=opts.rewrite_extra_prompt,
            style_prompt=opts.style_prompt,
            minimal_change=opts.rewrite_minimal_change,
            enhance=opts.rewrite_enhance,
        )

    # ---------- 主流程 ----------
    def pick_global_turn(self, opts: RunOptions) -> bool:
        """按"轮"抽全局判断：这一轮抽到了，本轮所有输出都走全局判断。"""
        if not opts.global_check:
            return False
        self._turn_seq += 1
        every = max(1, opts.global_check_every)
        return self._turn_seq % every == 0

    async def process(
        self,
        text: str,
        opts: RunOptions,
        *,
        context_text: str = "",
        persona: str = "",
        default_provider_id: str = "",
        dry_run: bool = False,
        source: str = "hook",
        global_turn_override: bool | None = None,
    ) -> ProcessResult:
        result = ProcessResult(text=text, final_text=text)
        if not opts.enabled:
            result.skipped = "插件总开关关闭"
            return result
        stripped = (text or "").strip()
        if not stripped:
            result.skipped = "空消息"
            return result
        if len(stripped) < opts.min_chars:
            result.skipped = f"短于 {opts.min_chars} 字"
            return result
        if len(stripped) > opts.reply_max_chars:
            result.skipped = f"长于 {opts.reply_max_chars} 字，整条跳过"
            return result

        # ① 正则预筛（零成本）
        libraries = self.store.snapshot()
        # 示例不足 3 条时，鱼言鱼语库不参与检索（模型没法凭一两条示例判断角色语气）；
        # 禁止词 / 正向词不依赖示例，照常检索。
        ready = style_libs_ready(libraries)
        fish_on = any(ready.values())
        result.fish_ready = bool(ready.get(LIB_FISH, False))
        enabled_libs = {lib: False for lib, ok in ready.items() if not ok} or None
        hits = match_all(libraries, stripped, enabled_libs=enabled_libs)
        # 同一个词既在禁止词又在正向词里 → 两边都不判（判了也自相矛盾）
        conflicts = conflict_words(libraries)
        result.conflicts = list(conflicts.values())
        if conflicts:
            hits = drop_conflicting_hits(hits, conflicts)
        # 鱼言鱼语库的总量阈值：命中太少（且没有高嫌疑词）就不惊动判定模型
        hits, threshold_note = apply_fish_trigger(hits, libraries)
        result.hits = hits

        # 全局判断：不看关键词，每隔 N 条让判定模型读一遍整条消息像不像这个角色说的话。
        # 有命中时照常走命中路径（更准也更省）；没命中时才是全局判断补位的地方。
        global_turn = False
        if opts.global_check:
            if dry_run:
                # 试跑＝手动触发，直接按全局判断跑一遍，方便对比效果
                global_turn = True
            elif global_turn_override is not None:
                # 同一轮里的多次输出：沿用这一轮的抽样结果
                global_turn = bool(global_turn_override)
            else:
                global_turn = self.pick_global_turn(opts)
        result.global_checked = bool(global_turn)
        if not dry_run:
            # 命中率趋势：越用越省的量化依据
            try:
                self.stats.bump(bool(hits))
            except Exception:
                pass
        if opts.rewrite_all:
            return await self._run_rewrite_all(
                stripped,
                result,
                opts,
                libraries=libraries,
                fish_on=fish_on,
                context_text=context_text,
                persona=persona,
                default_provider_id=default_provider_id,
                dry_run=dry_run,
                source=source,
            )

        if not result.hits and not global_turn:
            result.skipped = "正则未命中"
            if not fish_on:
                result.skipped += "（鱼言鱼语库因示例不足 3 条暂不检索）"
            if threshold_note:
                result.skipped = threshold_note
            if conflicts:
                result.skipped += "；有冲突词被跳过"
            return result

        result.observe = bool(opts.observe_only)
        if opts.observe_only:
            # 观察模式：只记录，不判定不重写（也不花钱）
            result.skipped = "观察模式"
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        # 判定与重写都要"体会示例语气"，但只带命中项 + 少量样例，不倒整个词库
        catalog_limit = opts.example_catalog_limit if opts.example_catalog_limit > 0 else 10_000
        example_catalog = (
            build_example_catalog(libraries, result.hits, limit=catalog_limit) if fish_on else []
        )

        # 判定与重写落到同一个模型时，可以压成一次调用（省一遍输入 token）。
        judge_pid = self.client.resolve(opts.judge_provider_id, default_provider_id)
        rewrite_pid = self.client.resolve(opts.rewrite_provider_id, default_provider_id)
        has_forced = any(hit.lib == LIB_POSITIVE and hit.item.force for hit in result.hits)
        if opts.merge_judge_rewrite and judge_pid and judge_pid == rewrite_pid and not has_forced:
            return await self._run_merged(
                stripped,
                result,
                opts,
                example_catalog=example_catalog,
                context_text=context_text,
                persona=persona,
                global_turn=global_turn,
                digest=(
                    lexicon_digest(libraries)
                    if (global_turn and opts.global_full_lexicon)
                    else None
                ),
                default_provider_id=default_provider_id,
                provider_id=judge_pid,
                dry_run=dry_run,
                source=source,
            )

        # ② 判定
        try:
            outcome = await self._judge(opts).run(
                stripped,
                result.hits,
                provider_id=opts.judge_provider_id,
                timeout=opts.judge_timeout,
                context_text=context_text,
                persona=persona if opts.judge_persona else "",
                default_provider_id=default_provider_id,
                example_catalog=example_catalog,
                global_check=bool(not result.hits and global_turn),
                style_prompt=opts.style_prompt,
                lexicon_digest=(
                    lexicon_digest(libraries)
                    if (global_turn and opts.global_full_lexicon)
                    else None
                ),
                allow_advice=opts.judge_advice,
            )
        except LLMUnavailable as exc:
            result.error = str(exc)
            result.skipped = "判定模型不可用，放行原文"
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        result.verdict = outcome.verdict
        result.judge_tokens = outcome.tokens
        result.judge_input_other = int(getattr(outcome, "input_other", 0) or 0)
        result.judge_input_cached = int(getattr(outcome, "input_cached", 0) or 0)
        result.judge_output = int(getattr(outcome, "output_tokens", 0) or 0)
        result.judge_ms = outcome.elapsed_ms

        # 强制正向词：不看语境，缺了就必须补。判定模型说"正常表达"也照样进重写。
        forced_hits = [
            hit for hit in result.hits if hit.lib == LIB_POSITIVE and hit.item.force
        ]
        if forced_hits:
            forced_sentences = sentences_for_hits(stripped, forced_hits)
            if not outcome.verdict.fish:
                outcome.verdict.fish = True
                outcome.verdict.reason = "强制正向词缺失（不看语境，必须补上）"
                outcome.verdict.sentences = forced_sentences
            else:
                existing = {str(s.get("text") or "") for s in outcome.verdict.sentences}
                outcome.verdict.sentences.extend(
                    s for s in forced_sentences if str(s.get("text") or "") not in existing
                )

        if not outcome.verdict.ok or not outcome.verdict.fish:
            result.skipped = outcome.verdict.reason or "判定为正常表达"
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        # 标记句必须对得上命中词（防止判了"生硬"却没命中、或编造词条）。
        # 全局判断没有命中词，这条校验不适用。
        if not opts.strict_marked_guard or (not result.hits and global_turn):
            kept, dropped = list(outcome.verdict.sentences), []
        else:
            kept, dropped = keep_marked_by_hits(outcome.verdict.sentences, result.hits)
        result.dropped_marked = dropped
        if not kept and dropped:
            outcome.verdict.sentences = []
            result.skipped = (
                "标记句和命中词对不上，放行原文（" + "；".join(dropped[:3]) + "）"
            )
            if not dry_run:
                self._record(result, opts, source=source)
            return result
        outcome.verdict.sentences = kept

        # ③ 重写（每轮最多一次，写死在这里）
        try:
            rewrite = await self._rewriter(opts).run(
                stripped,
                result.hits,
                marked_sentences=outcome.verdict.sentences,
                advice=outcome.verdict.advice,
                provider_id=opts.rewrite_provider_id,
                timeout=opts.rewrite_timeout,
                context_text=context_text,
                persona=persona if opts.rewrite_persona else "",
                default_provider_id=default_provider_id,
                example_catalog=example_catalog,
            )
        except LLMUnavailable as exc:
            result.error = str(exc)
            result.skipped = "重写模型不可用，放行原文"
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        result.rewrite_tokens = rewrite.tokens
        result.rewrite_input_other = int(getattr(rewrite, "input_other", 0) or 0)
        result.rewrite_input_cached = int(getattr(rewrite, "input_cached", 0) or 0)
        result.rewrite_output = int(getattr(rewrite, "output_tokens", 0) or 0)
        result.rewrite_ms = rewrite.elapsed_ms
        if rewrite.text is None:
            result.skipped = f"重写未通过校验：{rewrite.rejected}"
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        result.final_text = rewrite.text
        result.changed = True
        if not dry_run:
            self._record(result, opts, source=source)
        return result

    # ---------- 合并调用（判定 + 重写一次完成） ----------
    async def _retry_merged(
        self,
        provider_id: str,
        system: str,
        prompt: str,
        opts: RunOptions,
        *,
        note: str,
    ):
        """合并调用失败时，带着"上一次哪里不对"再问一次；再失败就返回 None。"""
        try:
            return await self.client.complete(
                provider_id,
                system_prompt=system + "\n\n【补充要求】" + note,
                prompt=prompt,
                max_tokens=rewrite_budget(prompt, merged=True),
                timeout=opts.judge_timeout,
                purpose="重写",
                default_provider_id=opts.judge_provider_id or "",
            )
        except Exception:
            return None

    async def _run_rewrite_all(
        self,
        text: str,
        result: ProcessResult,
        opts: RunOptions,
        *,
        libraries: dict,
        fish_on: bool,
        context_text: str,
        persona: str,
        default_provider_id: str,
        dry_run: bool,
        source: str,
    ) -> ProcessResult:
        """完全二次重写：不判定，每条都直接重写一次。"""
        result.observe = bool(opts.observe_only)
        if opts.observe_only:
            result.skipped = "观察模式"
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        catalog_limit = opts.example_catalog_limit if opts.example_catalog_limit > 0 else 10_000
        example_catalog = (
            build_example_catalog(libraries, result.hits, limit=catalog_limit) if fish_on else []
        )
        rewriter = Rewriter(
            self.client,
            extra_prompt=opts.rewrite_extra_prompt,
            style_prompt=opts.style_prompt,
            minimal_change=False,
            enhance=opts.rewrite_enhance,
        )
        try:
            outcome = await rewriter.run(
                text,
                [],
                marked_sentences=[{"text": text}],
                provider_id=opts.rewrite_provider_id,
                timeout=opts.rewrite_timeout,
                context_text=context_text,
                persona=persona if opts.rewrite_persona else "",
                default_provider_id=default_provider_id,
                example_catalog=example_catalog,
                min_ratio=opts.min_len_ratio,
                max_ratio=opts.max_len_ratio,
            )
        except Exception as exc:  # noqa: BLE001 - 任何异常都不能挡消息
            result.error = str(exc)
            result.skipped = "完全二次重写调用失败，放行原文"
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        result.rewrite_tokens = int(outcome.tokens or 0)
        result.rewrite_input_other = int(getattr(outcome, "input_other", 0) or 0)
        result.rewrite_input_cached = int(getattr(outcome, "input_cached", 0) or 0)
        result.rewrite_output = int(getattr(outcome, "output_tokens", 0) or 0)
        result.rewrite_ms = int(outcome.elapsed_ms or 0)
        if not outcome.text:
            result.skipped = "完全二次重写未通过校验：" + (outcome.rejected or "未返回结果")
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        result.final_text = outcome.text
        result.changed = True
        if not dry_run:
            self._record(result, opts, source=source)
        return result

    async def _run_merged(
        self,
        text: str,
        result: ProcessResult,
        opts: RunOptions,
        *,
        global_turn: bool = False,
        digest: list[dict] | None = None,
        example_catalog: list[dict],
        context_text: str,
        persona: str,
        default_provider_id: str,
        provider_id: str,
        dry_run: bool,
        source: str,
    ) -> ProcessResult:
        sections_mode = opts.merged_output_format == "sections"
        if sections_mode:
            system, prompt = build_merged_sections_prompt(
                text,
                result.hits,
                context_text=context_text,
                persona=persona if (opts.judge_persona or opts.rewrite_persona) else "",
                judge_extra=opts.judge_extra_prompt,
                rewrite_extra=opts.rewrite_extra_prompt,
                example_catalog=example_catalog,
                minimal_change=opts.rewrite_minimal_change,
                enhance=opts.rewrite_enhance,
                style_prompt=opts.style_prompt,
                global_check=bool(not result.hits and global_turn),
                lexicon_digest=digest,
                allow_advice=opts.judge_advice,
            )
        else:
            system, prompt = build_merged_prompt(
                text,
                result.hits,
                context_text=context_text,
                persona=persona if (opts.judge_persona or opts.rewrite_persona) else "",
                judge_extra=opts.judge_extra_prompt,
                rewrite_extra=opts.rewrite_extra_prompt,
                example_catalog=example_catalog,
                minimal_change=opts.rewrite_minimal_change,
                enhance=opts.rewrite_enhance,
                style_prompt=opts.style_prompt,
                global_check=bool(not result.hits and global_turn),
                lexicon_digest=digest,
                allow_advice=opts.judge_advice,
            )
        try:
            completion = await self.client.complete(
                provider_id,
                system_prompt=system,
                prompt=prompt,
                max_tokens=rewrite_budget(text, merged=True),
                timeout=max(opts.judge_timeout, opts.rewrite_timeout),
                purpose="判定+重写",
                default_provider_id=default_provider_id,
            )
        except LLMUnavailable as exc:
            result.error = str(exc)
            result.skipped = "判定+重写模型不可用，放行原文"
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        result.raw_output = completion.text
        result.judge_tokens = completion.tokens
        result.judge_input_other = int(getattr(completion, "input_other", 0) or 0)
        result.judge_input_cached = int(getattr(completion, "input_cached", 0) or 0)
        result.judge_output = int(getattr(completion, "output_tokens", 0) or 0)
        result.judge_ms = completion.elapsed_ms
        result.merged = True
        if sections_mode:
            sections = parse_sections(completion.text)
            if sections is None:
                result.verdict = Verdict.pass_through(
                    "三段式输出格式不合规，放行原文", ok=False, raw=completion.text
                )
                result.skipped = "三段式输出格式不合规，放行原文"
                result.format_failed = True
                if not dry_run:
                    self._record(result, opts, source=source)
                return result
            verdict_text = sections["verdict"]
            fish = ("算" in verdict_text) and ("不算" not in verdict_text)
            sentences = sentences_for_hits(text, result.hits) if fish else []
            rewritten = clean_rewrite_output(sections["rewritten"])
            result.verdict = Verdict(
                fish=fish,
                reason=("三段式判定：" + (verdict_text[:40] or "未给出")),
                sentences=sentences,
                ok=True,
                raw=completion.text,
            )
            if not fish:
                result.skipped = result.verdict.reason
                if not dry_run:
                    self._record(result, opts, source=source)
                return result
            rewritten = apply_fixed_positions(rewritten, result.hits)
            ok, reason = validate_rewrite(
                text,
                rewritten,
                min_ratio=opts.min_len_ratio,
                max_ratio=opts.max_len_ratio,
            )
            if not ok:
                retry = await self._retry_merged(
                    provider_id,
                    system,
                    prompt,
                    opts,
                    note=(
                        f"上一次的改写没通过长度校验（{reason}）。"
                        "改写后长度要和原文接近（85%~125%），不要压缩、不要漏掉任何一句话的意思。"
                        "仍然只输出三段式格式。"
                    ),
                )
                if retry is not None:
                    sections2 = parse_sections(retry.text) or {}
                    rewritten2 = clean_rewrite_output(sections2.get("rewritten", ""))
                    if rewritten2:
                        rewritten2 = apply_fixed_positions(rewritten2, result.hits)
                        ok2, reason2 = validate_rewrite(
                            text,
                            rewritten2,
                            min_ratio=opts.min_len_ratio,
                            max_ratio=opts.max_len_ratio,
                        )
                        result.raw_output = retry.text
                        if ok2:
                            result.final_text = rewritten2
                            result.changed = True
                            _attribute_merged_to_rewrite(result)
                            if not dry_run:
                                self._record(result, opts, source=source)
                            return result
                        reason = reason2
                result.skipped = f"合并改写未通过校验：{reason}"
                if not dry_run:
                    self._record(result, opts, source=source)
                return result
            result.final_text = rewritten
            result.changed = True
            _attribute_merged_to_rewrite(result)
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        data = parse_json_object(completion.text)
        if data is None:
            retry = await self._retry_merged(
                provider_id,
                system,
                prompt,
                opts,
                note="上一次的输出不是合法 JSON。只输出一个 JSON 对象，不要任何解释文字、不要 Markdown 代码块。",
            )
            if retry is not None:
                completion = retry
                result.raw_output = completion.text
                result.judge_tokens += completion.tokens
                result.judge_input_other += int(getattr(completion, "input_other", 0) or 0)
                result.judge_input_cached += int(getattr(completion, "input_cached", 0) or 0)
                result.judge_output += int(getattr(completion, "output_tokens", 0) or 0)
                data = parse_json_object(completion.text)
        if data is None:
            result.verdict = Verdict.pass_through("合并调用结果解析失败，放行原文", ok=False, raw=completion.text)
            result.skipped = "合并调用结果解析失败，放行原文"
            if not dry_run:
                self._record(result, opts, source=source)
            return result

        fish = as_bool(data.get("fish"))
        sentences = normalize_sentences(data.get("sentences"), text)
        if not opts.strict_marked_guard or (not result.hits and global_turn):
            sentences, dropped = sentences, []
        else:
            sentences, dropped = keep_marked_by_hits(sentences, result.hits)
        result.dropped_marked = dropped
        for sentence in sentences:
            if not sentence.get("examples"):
                sentence["examples"] = examples_for(sentence["text"], result.hits)
        rewritten = clean_rewrite_output(as_str(data.get("rewritten")))
        result.verdict = Verdict(
            fish=fish,
            reason=as_str(data.get("reason")),
            sentences=sentences,
            missing=[str(x) for x in (data.get("missing") or [])],
            advice=as_str(data.get("advice"))[:80],
            ok=True,
            raw=completion.text,
        )
        if not fish:
            result.skipped = result.verdict.reason or "判定为正常表达"
            if not dry_run:
                self._record(result, opts, source=source)
            return result
        if not sentences and result.dropped_marked:
            # 判了"有问题"，但一条标记都对不上命中词 → 说明标错了，放行原文
            result.skipped = (
                "标记句和命中词对不上，放行原文（"
                + "；".join(result.dropped_marked[:3])
                + "）"
            )
            if not dry_run:
                self._record(result, opts, source=source)
            return result
        if not sentences:
            sentences = sentences_for_hits(text, result.hits)
            result.verdict.sentences = sentences
        rewritten = apply_fixed_positions(rewritten, result.hits)
        ok, reason = validate_rewrite(
            text,
            rewritten,
            min_ratio=opts.min_len_ratio,
            max_ratio=opts.max_len_ratio,
        )
        if not ok:
            # 弱模型常把长回复压成几句，这里带着"上次太短"再问一次
            retry = await self._retry_merged(
                provider_id,
                system,
                prompt,
                opts,
                note=(
                    f"上一次改写没通过长度校验（{reason}）。"
                    "改写后长度要接近原文（85%~125%），不要压缩、不要漏句。只输出 JSON。"
                ),
            )
            if retry is not None:
                data2 = parse_json_object(retry.text) or {}
                rewritten2 = clean_rewrite_output(as_str(data2.get("rewritten")))
                if rewritten2 and as_bool(data2.get("fish")):
                    rewritten2 = apply_fixed_positions(rewritten2, result.hits)
                    ok2, reason2 = validate_rewrite(
                        text,
                        rewritten2,
                        min_ratio=opts.min_len_ratio,
                        max_ratio=opts.max_len_ratio,
                    )
                    result.raw_output = retry.text
                    if ok2:
                        result.final_text = rewritten2
                        result.changed = True
                        result.judge_tokens += retry.tokens
                        result.judge_input_other += int(getattr(retry, "input_other", 0) or 0)
                        result.judge_input_cached += int(getattr(retry, "input_cached", 0) or 0)
                        result.judge_output += int(getattr(retry, "output_tokens", 0) or 0)
                        _attribute_merged_to_rewrite(result)
                        if not dry_run:
                            self._record(result, opts, source=source)
                        return result
                    reason = reason2
            result.skipped = f"合并改写未通过校验：{reason}"
            if not dry_run:
                self._record(result, opts, source=source)
            return result
        result.final_text = rewritten
        result.changed = True
        _attribute_merged_to_rewrite(result)
        if not dry_run:
            self._record(result, opts, source=source)
        return result

    # ---------- 记录 ----------
    def _record(self, result: ProcessResult, opts: RunOptions, *, source: str) -> None:
        try:
            self.stats.add(
                judge_tokens=result.judge_tokens,
                rewrite_tokens=result.rewrite_tokens,
                judge_input_other=result.judge_input_other,
                judge_input_cached=result.judge_input_cached,
                judge_output=result.judge_output,
                rewrite_input_other=result.rewrite_input_other,
                rewrite_input_cached=result.rewrite_input_cached,
                rewrite_output=result.rewrite_output,
                judge_calls=1 if (result.verdict is not None and result.judge_tokens) else 0,
                rewrite_calls=1 if result.rewrite_tokens else 0,
                turn={
                    "ts": int(time.time()),
                    "judge": result.judge_tokens,
                    "rewrite": result.rewrite_tokens,
                    "hit": bool(result.hits),
                    "changed": result.changed,
                    "observe": result.observe,
                    "mode": "standard",
                },
            )
        except Exception:
            pass
        try:
            entry = {
                "ts": int(time.time()),
                "time": time.strftime("%m-%d %H:%M:%S"),
                "source": source,
                "observe": result.observe,
                "changed": result.changed,
                "skipped": result.skipped,
                "hits": [hit.to_dict() for hit in result.hits],
                "text": result.text,
                "final_text": result.final_text if result.changed else "",
                "verdict": result.verdict.to_dict() if result.verdict else None,
                "judge_tokens": result.judge_tokens,
                "rewrite_tokens": result.rewrite_tokens,
                "judge_ms": result.judge_ms,
                "rewrite_ms": result.rewrite_ms,
                "merged": result.merged,
                "model_output": (result.raw_output or "")[:800],
                "conflicts": list(result.conflicts),
                "error": result.error,
            }
            self.logs.add(entry, keep=200)
        except Exception:
            pass
        if self.logger is not None:
            try:
                labels = "、".join(result.hit_labels) or "-"
                if result.changed:
                    self.logger.info(
                        "[fish_guard] 已重写（命中：%s）%s → %s",
                        labels,
                        result.text[:40],
                        result.final_text[:40],
                    )
                elif result.observe:
                    self.logger.info("[fish_guard] 观察命中：%s｜%s", labels, result.text[:60])
                else:
                    self.logger.info(
                        "[fish_guard] 命中但未改写：%s｜%s",
                        labels,
                        result.skipped or result.text[:60],
                    )
            except Exception:
                pass

    def options_dict(self, opts: RunOptions) -> dict:
        return asdict(opts)
