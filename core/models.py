"""数据模型：词条、命中、判定结论、处理结果。

这里只放纯数据与序列化，不依赖 AstrBot，方便离线单测。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

# 三个词库的键名
LIB_FORBIDDEN = "forbidden"
LIB_POSITIVE = "positive"
LIB_FISH = "fish"
LIB_KEYS = (LIB_FORBIDDEN, LIB_POSITIVE, LIB_FISH)

LIB_TITLES = {
    LIB_FORBIDDEN: "禁止词",
    LIB_POSITIVE: "正向词",
    LIB_FISH: "鱼言鱼语",
}

# 词条形态
KIND_SINGLE = "single"
KIND_PARALLEL = "parallel"
KIND_TEMPLATE = "template"
#: 任一词：出现其中任意一个就算命中（禁止词/鱼言鱼语用；正向词的 parallel 本来就是"任一即达标"）
KIND_ANY = "any"
KINDS = (KIND_SINGLE, KIND_PARALLEL, KIND_TEMPLATE, KIND_ANY)

# 比例阈值的分母口径
BASIS_CHARS = "chars"  # 占总字数
BASIS_PUNCT = "punct"  # 占总标点数量
BASIS_TEXT = "text_chars"  # 占纯文本字数（去掉标点与空白）
BASIS_KEYS = (BASIS_CHARS, BASIS_PUNCT, BASIS_TEXT)
BASIS_TITLES = {
    BASIS_CHARS: "占总字数",
    BASIS_PUNCT: "占总标点数量",
    BASIS_TEXT: "占纯文本字数",
}
# 产品文档给的三档参考比例（仅作面板提示，不是默认值：默认比例阈值是 0＝不生效）
BASIS_DEFAULT_RATIO = {
    BASIS_CHARS: 0.01,
    BASIS_PUNCT: 0.10,
    BASIS_TEXT: 0.02,
}

# 阈值模式：次数 / 比例，二选一，不做"同时生效"
THRESHOLD_COUNT = "count"
THRESHOLD_RATIO = "ratio"
THRESHOLD_MODES = (THRESHOLD_COUNT, THRESHOLD_RATIO)
THRESHOLD_TITLES = {
    THRESHOLD_COUNT: "按次数",
    THRESHOLD_RATIO: "按比例",
}

# 摆放位置（只对正向词有意义）：auto 交给模型；head/tail 由程序统一附加
POSITION_AUTO = "auto"
POSITION_HEAD = "head"
POSITION_TAIL = "tail"
POSITION_KEYS = (POSITION_AUTO, POSITION_HEAD, POSITION_TAIL)
def register_library_titles(mapping: dict) -> None:
    """把自建词库的名字登记进 LIB_TITLES，提示词里就能显示成用户起的名字。"""
    for key, title in (mapping or {}).items():
        if key and title:
            LIB_TITLES[str(key)] = str(title)


POSITION_TITLES = {
    POSITION_AUTO: "自动（让模型决定）",
    POSITION_HEAD: "整条消息开头",
    POSITION_TAIL: "整条消息末尾",
}

# 匹配方式：字面 / 正则（正则只能用于"单独词"这一形态）
MATCH_LITERAL = "literal"
MATCH_REGEX = "regex"
MATCH_KEYS = (MATCH_LITERAL, MATCH_REGEX)
MATCH_TITLES = {
    MATCH_LITERAL: "字面匹配（按原样找这个词）",
    MATCH_REGEX: "正则匹配（自己写规则）",
}
#: 正则词条的最大长度，防手滑贴一整段
MAX_REGEX_LENGTH = 200


# 检测强度（只对"固定位置"的正向词有意义）
DETECT_STANDARD = "standard"
DETECT_ENHANCED = "enhanced"
DETECT_KEYS = (DETECT_STANDARD, DETECT_ENHANCED)
DETECT_TITLES = {
    DETECT_STANDARD: "标准（词出现在句子里就算满足）",
    DETECT_ENHANCED: "增强（必须出现在句首/句尾）",
}


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _clean_words(raw: Any) -> list[str]:
    """把用户输入的词/词表规整成非空字符串列表（保序去重）。"""
    if isinstance(raw, str):
        items: list[Any] = [raw]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        return []
    out: list[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


@dataclass
class LexiconItem:
    """一条词条。

    - single   ：单个词，出现即算候选（正向词则是"没出现"即候选）
    - parallel ：并列词，全部出现才算候选（正向词则是任一出即计数）
    - template ：模板句，全部出现**且按顺序**才算候选（用于鱼言鱼语库，如「不是…而是…」）
    """

    id: str
    kind: str = KIND_SINGLE
    words: list[str] = field(default_factory=list)
    threshold_mode: str = THRESHOLD_COUNT
    threshold_count: int = 1
    ratio: float = 0.0
    ratio_basis: str = BASIS_CHARS
    enabled: bool = True
    builtin: bool = False
    label: str = ""
    examples: list[str] = field(default_factory=list)
    note: str = ""
    #: 只对正向词有意义：打开后不看语境，缺了就必须补（判定模型无权豁免）
    force: bool = False
    #: 只对正向词有意义：auto=让模型自然塞进去；head/tail=由程序统一附加到开头/末尾
    position: str = POSITION_AUTO
    #: 只对"固定位置"的正向词有意义：standard=词出现即可；enhanced=必须在句首/句尾
    detect: str = DETECT_STANDARD
    #: 匹配方式：literal=字面；regex=把 words[0] 当正则用（只能配 single 形态）
    match_mode: str = MATCH_LITERAL
    #: 高嫌疑：出现即触发判定，不受"鱼言鱼语库总量阈值"限制
    always: bool = False

    # ---------- 序列化 ----------
    @classmethod
    def from_dict(cls, raw: dict, *, prefix: str = "item", builtin: bool = False) -> LexiconItem:
        raw = raw if isinstance(raw, dict) else {}
        kind = str(raw.get("kind") or KIND_SINGLE).strip().lower()
        if kind not in KINDS:
            kind = KIND_SINGLE
        # 兼容早期只写 word / parts 的写法
        words = _clean_words(raw.get("words"))
        if not words:
            words = _clean_words(raw.get("parts"))
        if not words:
            words = _clean_words(raw.get("word"))
        examples = _clean_words(raw.get("examples"))
        try:
            threshold = int(raw.get("threshold_count", 1))
        except (TypeError, ValueError):
            threshold = 1
        try:
            ratio = float(raw.get("ratio") or 0.0)
        except (TypeError, ValueError):
            ratio = 0.0
        basis = str(raw.get("ratio_basis") or BASIS_CHARS).strip()
        if basis not in BASIS_KEYS:
            basis = BASIS_CHARS
        # 阈值模式：次数 / 比例，二选一。老数据里 ratio>0 的按比例处理，其余按次数。
        mode = str(raw.get("threshold_mode") or "").strip().lower()
        if mode not in THRESHOLD_MODES:
            mode = THRESHOLD_RATIO if ratio > 0 else THRESHOLD_COUNT
        return cls(
            id=str(raw.get("id") or new_id(prefix)),
            kind=kind,
            words=words,
            threshold_mode=mode,
            threshold_count=max(1, threshold),
            ratio=max(0.0, min(1.0, ratio)),
            ratio_basis=basis,
            enabled=bool(raw.get("enabled", True)),
            builtin=bool(raw.get("builtin", builtin)),
            label=str(raw.get("label") or "").strip(),
            examples=examples,
            note=str(raw.get("note") or "").strip(),
            force=bool(raw.get("force", False)),
            position=(
                str(raw.get("position") or POSITION_AUTO)
                if str(raw.get("position") or POSITION_AUTO) in POSITION_KEYS
                else POSITION_AUTO
            ),
            detect=(
                str(raw.get("detect") or DETECT_STANDARD)
                if str(raw.get("detect") or DETECT_STANDARD) in DETECT_KEYS
                else DETECT_STANDARD
            ),
            always=bool(raw.get("always", False)),
            match_mode=(
                str(raw.get("match_mode") or MATCH_LITERAL)
                if str(raw.get("match_mode") or MATCH_LITERAL) in MATCH_KEYS
                else MATCH_LITERAL
            ),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "words": list(self.words),
            "threshold_mode": self.threshold_mode,
            "threshold_count": self.threshold_count,
            "ratio": self.ratio,
            "ratio_basis": self.ratio_basis,
            "enabled": self.enabled,
            "builtin": self.builtin,
            "label": self.label,
            "examples": list(self.examples),
            "note": self.note,
            "force": self.force,
            "position": self.position,
            "detect": self.detect,
            "match_mode": self.match_mode,
            "always": self.always,
        }

    # ---------- 便捷属性 ----------
    @property
    def display(self) -> str:
        """面板与提示词里展示用的一行文字。"""
        if self.label:
            return self.label
        if self.kind == KIND_TEMPLATE:
            return " … ".join(self.words)
        return " / ".join(self.words)

    @property
    def signature(self) -> str:
        """用于判定提示词里指代这条词条。"""
        return self.display or " / ".join(self.words)

    def validate(self) -> str | None:
        """返回错误说明；None 表示合法。"""
        if not self.words:
            return "词条内容是空的"
        if self.match_mode == MATCH_REGEX:
            if self.kind != KIND_SINGLE:
                return "正则匹配只能用于「单独词」形态（一个词条一条规则）"
            pattern = self.words[0]
            if len(pattern) > MAX_REGEX_LENGTH:
                return f"正则表达式太长（{len(pattern)} 字符，上限 {MAX_REGEX_LENGTH}）"
            import re as _re

            try:
                _re.compile(pattern)
            except _re.error as exc:
                return f"正则表达式写错了：{exc}"
            return None
        if self.kind == KIND_SINGLE and len(self.words) != 1:
            return "单独词只能填一个词，要填多个请改成并列词"
        if self.kind in (KIND_PARALLEL, KIND_TEMPLATE) and len(self.words) < 2:
            return "并列词／模板句至少要两个词"
        if self.kind == KIND_ANY and not self.words:
            return "任一词至少填一个词"
        if any(len(w) > 60 for w in self.words):
            return "单个词最长 60 字"
        if self.threshold_mode == THRESHOLD_RATIO and self.ratio <= 0:
            return "选了「按比例」就必须填具体比例（例如 1 表示 1%）；不想用比例请切回「按次数」"
        return None


@dataclass
class MatchHit:
    """一条命中记录。"""

    lib: str
    item: LexiconItem
    count: int = 0
    threshold: int = 0
    ratio: float = 0.0
    basis_value: int = 0
    reason: str = ""
    # 命中的具体片段（判定了哪些词出现了）
    matched_words: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "lib": self.lib,
            "lib_title": LIB_TITLES.get(self.lib, self.lib),
            "item_id": self.item.id,
            "label": self.item.display,
            "kind": self.item.kind,
            "words": list(self.item.words),
            "examples": list(self.item.examples),
            "count": self.count,
            "threshold": self.threshold,
            "ratio": self.ratio,
            "ratio_basis": self.item.ratio_basis if self.ratio else "",
            "basis_value": self.basis_value,
            "reason": self.reason,
            "matched_words": list(self.matched_words),
        }

    def to_prompt_line(self) -> str:
        """给判定/重写模型看的一行。

        注意：``display`` 是面板里的名字（可能和真正的词不一样），
        所以这里必须把**要改的真实词**单独写出来，否则模型会去补/删名字本身。
        """
        head = f"[{LIB_TITLES.get(self.lib, self.lib)}] {self.item.display}"
        words = "、".join(w for w in self.item.words if w)
        if self.item.match_mode == MATCH_REGEX and words:
            words = f"正则 {words}"
        if self.lib == LIB_POSITIVE:
            if self.basis_value:
                head += f"（缺失：当前占 {self.count}/{self.basis_value}＝{(self.count / self.basis_value if self.basis_value else 0):.1%}，要求 ≥{self.ratio:.1%}）"
            else:
                head += f"（缺失：应有 {self.threshold} 次，实际 {self.count} 次）"
            head += f"｜要补的词：{words}"
            if self.item.force:
                head += "【强制项：无论语境如何都必须补上，不要用「意思已经表达出来了」来豁免】"
            if self.item.position in (POSITION_HEAD, POSITION_TAIL):
                where = "整条消息开头" if self.item.position == POSITION_HEAD else "整条消息末尾"
                head += f"【摆放：{where}，由程序在你输出后统一附加，你不要自己写进句子】"
        elif self.basis_value:
            head += f"（出现 {self.count} 次，占 {self.basis_value} 的 {(self.count / self.basis_value if self.basis_value else 0):.1%}，阈值 {self.ratio:.1%}）"
        elif self.threshold > 1:
            head += f"（出现 {self.count} 次，阈值 {self.threshold} 次）"
        if self.lib == LIB_FORBIDDEN and words:
            head += f"｜要删的词：{words}"
        if self.item.note:
            note = self.item.note if len(self.item.note) <= 40 else self.item.note[:40] + "…"
            head += f"｜备注：{note}"
        if self.item.examples:
            head += "｜示例：" + "；".join(self.item.examples[:3])
        return head


@dataclass
class Verdict:
    """判定模型的结论。"""

    fish: bool = False
    reason: str = ""
    sentences: list[dict] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    ok: bool = True  # 调用与解析是否成功（False＝放行原文）
    #: 判定模型额外给重写的一句提醒（仅供参考，可空）
    advice: str = ""
    raw: str = ""

    @classmethod
    def pass_through(cls, reason: str = "", ok: bool = True, raw: str = "") -> Verdict:
        return cls(fish=False, reason=reason, ok=ok, raw=raw)

    def to_dict(self) -> dict:
        return {
            "fish": self.fish,
            "reason": self.reason,
            "sentences": list(self.sentences),
            "missing": list(self.missing),
            "ok": self.ok,
        }


@dataclass
class ProcessResult:
    """一次自检的完整结果，供日志/统计/面板预览使用。"""

    text: str = ""
    final_text: str = ""
    changed: bool = False
    skipped: str = ""  # 跳过原因（空串＝真的走过流程）
    hits: list[MatchHit] = field(default_factory=list)
    verdict: Verdict | None = None
    observe: bool = False
    fish_ready: bool = True
    merged: bool = False
    #: 模型原始输出（截断后记进观察日志，便于排查为什么跳过）
    raw_output: str = ""
    #: 三段式输出格式不合规（实验项用，便于统计失败率）
    format_failed: bool = False
    #: 这一轮走了全局判断（不看关键词，直接读整条消息）
    global_checked: bool = False
    #: usage 三段（缓存未命中输入 / 缓存命中输入 / 输出）——算成本要看这个
    judge_input_other: int = 0
    judge_input_cached: int = 0
    judge_output: int = 0
    rewrite_input_other: int = 0
    rewrite_input_cached: int = 0
    rewrite_output: int = 0
    #: 判定模型标了、但和命中词对不上、被丢掉的句子（排查用）
    dropped_marked: list = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    judge_tokens: int = 0
    rewrite_tokens: int = 0
    judge_ms: int = 0
    rewrite_ms: int = 0
    error: str = ""

    @property
    def hit_labels(self) -> list[str]:
        return [h.item.display for h in self.hits]

    def to_dict(self, *, with_text: bool = True) -> dict:
        data = {
            "changed": self.changed,
            "skipped": self.skipped,
            "observe": self.observe,
            "fish_ready": self.fish_ready,
            "merged": self.merged,
            "format_failed": self.format_failed,
            "global_checked": self.global_checked,
            "judge_input_other": self.judge_input_other,
            "judge_input_cached": self.judge_input_cached,
            "judge_output": self.judge_output,
            "rewrite_input_other": self.rewrite_input_other,
            "rewrite_input_cached": self.rewrite_input_cached,
            "rewrite_output": self.rewrite_output,
            "dropped_marked": self.dropped_marked,
            "conflicts": list(self.conflicts),
            "hits": [h.to_dict() for h in self.hits],
            "verdict": self.verdict.to_dict() if self.verdict else None,
            "judge_tokens": self.judge_tokens,
            "rewrite_tokens": self.rewrite_tokens,
            "judge_ms": self.judge_ms,
            "rewrite_ms": self.rewrite_ms,
            "error": self.error,
        }
        if with_text:
            data["text"] = self.text
            data["final_text"] = self.final_text or self.text
        return data
