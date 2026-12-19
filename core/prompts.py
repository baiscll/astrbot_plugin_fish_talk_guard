"""提示词：判定、重写、示例用语生成。

三条原则（来自踩过的坑）：
1. 判定提示词必须带正反例，否则模型会把润色过的正常表达一律判死。
2. 重写提示词里「示例用语」的权重最高，必须写在硬规则里。
3. 重写模型默认读人格摘要（可在设置里关掉以省 token），同时只带原句 + 标记句 + 少量示例用语。

"""

from __future__ import annotations

from .models import LIB_FISH, LIB_FORBIDDEN, LIB_POSITIVE, LIB_TITLES, MatchHit

JUDGE_SYSTEM = """你是语感审核员。任务：判断这条「待发消息」语气是否贴合示例，哪些句子属于：
模型惯用的成套句式、抽象判断句、四平八稳的总结腔、客服腔，读起来像公文或 AI，不像这个角色自己说的话。

判断顺序：
1. 先看词库命中项。每条命中都给了「词条 + 替换示例」。如果原句的说法已经接近示例语气
   （加了具体语气词、反问、口语词、具体画面），那就是润色过的正常表达，不算。
2. 鱼言鱼语词库不是"必须禁止"，而是"该换成什么"。原句语气若已经贴合示例用语，不要标。
3. 用户额外标准（见下方【用户额外判定标准】，如有）优先级最高。

关键：命中关键词不等于有病。同一个词，加不加语气、有没有具体画面，结论完全不同。
具体场景示例：（仅用于理解，请不要将此作为判断标准，具体判断标准参考真实替换示例）
1.说白了（若替换示例是：“这不就是……嘛，还用绕这么远？”）
  “说白了就是不想干。”（算）
  “说白了就是懒得动嘛，你还想听我说几遍呀？”（语气贴合示例语气，不算）
2.不是……而是……（若替换示例是：你等等，这不叫A，这叫B吧！）
  “这不是A，而是B。”（算）
  “真是的，不是说不让你这样子，只是你现在确实不合适嘛~”（贴合示例语气，不算）
3.这……我不……（若替换示例为：呜哇！这种……我可承受不起！）
  “这锅我不背／这个我不接。”（算）
  “哇！你都这么说了那我不客气了哦~”（贴合示例语气，不算）

其他要求：
- 如果【词库命中】里只有禁止词／正向词、没有任何鱼言鱼语命中项，就只按这两类的规则判断，
  不要额外评价整条消息的语气风格（说明这个角色的示例用语还不够，语气判断这次不参与）。
- 为确保你能深度了解角色真正的说话语气，判断前请将所有示例用语全部读取一遍，不要仅凭关键词单句替换示例就下判断。
- 只标真正读起来像 AI／像公文的句子。整条消息都不像就返回 fish=false。
- 不要把"带关键词但已经口语化"的句子标进去；标错会把好回复改坏。
- 拿不准时判为"不算"：宁可漏判，不要误伤。
- 句子照抄原文，一个字都不要改，方便重写模型定位。
- **每条标记必须写 `hit`：原样抄出这句里触发词条的那几个字**（必须在这句里真实出现，且必须来自【词库命中】）。
  抄不出 `hit` 说明这句根本没有命中，就不要标它。
- **不许凭"语气生硬／书面感／不够活泼"去标没有命中词的句子**；词库命中是唯一依据。
  一句里没有命中词，即使你觉得它还能更好，也不要标。
- **只能引用【词库命中】里真实列出的词条**，不要自己编一个"属于某某词条"。
- 一旦列进 sentences，就意味着"这句要改"；不要列进去又在 why 里写"其实不改也行／不算"。
- 正向词缺失只有在「这个词确实不适合当前语境」或「这层意思已经用别的方式表现出来了」时才算；
  两者都不是，才计入 missing。
- 若出现违禁词（禁止词库命中的词），必须在 fix 里写明"删掉该词"。
- 只输出 JSON，不要解释，不要输出 JSON 以外的任何文字。

输出格式：
{"fish": true, "sentences": [{"text": "原句（照抄）", "hit": "这句里触发词条的那几个字（照抄）", "why": "为什么算鱼言鱼语", "fix": "禁止词→删掉该词；正向词→补上该词；鱼言鱼语→按示例改语气"}], "missing": ["缺失的正向词"], "advice": "一句给重写的额外提醒（可空）"}
无问题时：{"fish": false, "sentences": [], "missing": []}"""


REWRITE_SYSTEM = """你是角色语气改写器。只改被标记的句子，其余内容一字不动。

硬规则（越靠前越重要，冲突时服从靠前的）：
1. **最重要的是"改完还是这个人说的这句话"**：自然、贴合原句的情绪与语境，不跳脱、不改变原意。
   任何"更像示例、但读起来别扭/情绪不对/跟上下文不搭"的改法，一律放弃。
2. 其次是贴合示例语气。为确保你理解角色真正的说话语气，重写前先把给出的示例用语读一遍，
   不要完全仅凭单一替换示例就重写。示例是"该换成什么"的参考，不是必须套用的模板；
   不要为了套示例而加戏（加感叹、加动作、加称呼、加客套）。
3. 只改【标记句】里列出的句子。没列出的句子原样保留，顺序和位置都不动。
   没被标记的句子即使你觉得"也能更活泼"，也不许碰。
   **不能改变肯定/否定的意思**（"不是X"不能改成"是X"），不能改动数字、专有名词、称呼。
4. 禁止词：重写该句并删掉那个词，保持原意不变。
5. 正向词：重写该句，把缺失的词自然加进去；加不进去就放句末，别为它改变意思、别打断句子。
   **同一个词只补一次**，不要在一句话里重复堆叠。
   标了【摆放：…，由程序统一附加】的词，**你不要自己写进句子**——程序会在你输出之后统一摆到位；
   如果句首/句尾已经有别的语气词、而口癖要占那个位置，可以放心把原来的语气词删掉（程序也会兜底删），
   但不要为了腾位置改动别的字。
6. 鱼言鱼语：按示例语气改写这句，保留原意与信息量，不新增事实。
7. 不许编造原文没有的东西：不加新的动作、细节、比喻、场景、数字；总字数控制在原文的 0.8~1.5 倍之间。
8. 直接输出改写后的完整消息。不要加"改写结果："这类前缀，不要用引号或代码块包起来。"""


SHORT_TEXT_HINT = "这条消息不超过 150 字，可以整条润色，但信息量与意思不能变。"

LONG_TEXT_HINT = (
    "这条消息超过 150 字：只重写【标记句】里那几句，其余句子原样返回，"
    "保证改过的句子在原文里读起来不突兀、不跳脱。"
)

EXAMPLE_SYSTEM = """你在为「鱼言鱼语」词库写替换示例。每条词条给 2 个示例，示例要像角色本人会说的话。

要求：
- **示例是"改写后的说法"，里面不要出现词条本身的原词**（模板句尤其要换掉整套句式，
  例如「不是…而是…」要写成「你等等，这不叫X，这叫Y吧？」这种，而不是把"不是/而是"再抄一遍）。
- 每条 30 字以内，口语、活泼、带语气词或情绪符号（唔 诶 哼 啦 ~ ！ … 之类）。
- 示例要传达与词条相同的意思，只是换了说法。
- 有角色人格摘要时，语气贴人格；没有就按活泼口语写。
- 只输出 JSON，键是词条 id，值是 2 个示例字符串组成的数组。不要输出别的文字。

输出格式：
{"fish_xxx": ["示例1", "示例2"], "fish_yyy": ["示例1", "示例2"]}"""


#: 全部示例用语的注入上限（防止词库很大时把提示词撑爆）
MAX_CATALOG_CHARS = 1200
#: 示例清单最多带几条：够模型体会语气即可，全传会让每次命中多花上千 token
MAX_CATALOG_EXAMPLES = 10


def build_example_catalog(
    libraries: dict,
    hits: list[MatchHit] | None = None,
    *,
    limit: int = MAX_CATALOG_EXAMPLES,
) -> list[dict]:
    """收集"示例语气"清单，用于判定/重写前的通读。

    抽样顺序（2026-11-28 按用户要求调整）：
    1. **命中词条的示例必带**，并排在最前（重写要照着它改）
    2. 再从**用户已打开的词条**里按列表顺序（从上往下）抽，补到 ``limit`` 条
    3. 还不够时，才从**未打开的词条**里按顺序补
    4. 整体不足 ``limit`` 条就"有多少发多少"（下限 3 条由 fish_ready 另行判断）
    """
    payload = libraries.get(LIB_FISH) or {}
    if not isinstance(payload, dict) or not payload.get("enabled", True):
        return []

    raw_items = [it for it in (payload.get("items") or []) if isinstance(it, dict)]
    entries: list[dict] = []
    for item in raw_items:
        examples = [str(x).strip() for x in item.get("examples") or [] if str(x).strip()]
        if not examples:
            continue
        label = str(item.get("label") or " / ".join(item.get("words") or [])).strip()
        entries.append(
            {
                "id": str(item.get("id") or ""),
                "label": label,
                "examples": examples,
                "enabled": bool(item.get("enabled", True)),
                "lib": LIB_FISH,
            }
        )

    # 其他风格库（用户自建）：排在鱼言鱼语之后，一起算进 10 条里
    for lib_key, extra in libraries.items():
        if lib_key == "version" or not isinstance(extra, dict):
            continue
        if lib_key in (LIB_FORBIDDEN, LIB_POSITIVE, LIB_FISH):
            continue
        if not extra.get("enabled", True):
            continue
        title = str(extra.get("title") or lib_key)
        for item in extra.get("items") or []:
            if not isinstance(item, dict):
                continue
            examples = [str(x).strip() for x in item.get("examples") or [] if str(x).strip()]
            if not examples:
                continue
            label = f"[{title}] " + str(
                item.get("label") or " / ".join(item.get("words") or [])
            ).strip()
            entries.append(
                {
                    "id": str(item.get("id") or ""),
                    "label": label,
                    "examples": examples,
                    "enabled": bool(item.get("enabled", True)),
                    "lib": lib_key,
                }
            )

    matched_keys = {
        (hit.lib, hit.item.id)
        for hit in (hits or [])
        if hit.item.examples and hit.lib not in (LIB_FORBIDDEN, LIB_POSITIVE)
    }

    # ① 命中的排最前；② 已打开按顺序；③ 未打开按顺序
    ordered: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        if (entry["lib"], entry["id"]) in matched_keys:
            ordered.append(entry)
            seen.add((entry["lib"], entry["id"]))
    for want_enabled in (True, False):
        for entry in entries:
            key = (entry["lib"], entry["id"])
            if key in seen:
                continue
            if entry["enabled"] != want_enabled:
                continue
            ordered.append(entry)
            seen.add(key)

    catalog: list[dict] = []
    used = 0
    for entry in ordered:
        if used >= limit:
            break
        take = entry["examples"][: limit - used]
        if not take:
            continue
        catalog.append({"label": entry["label"], "examples": take})
        used += len(take)
    return catalog


def _catalog_block(catalog: list[dict], *, title: str) -> str:
    if not catalog:
        return ""
    lines = [title]
    budget = MAX_CATALOG_CHARS
    shown = 0
    for entry in catalog:
        line = f"- {entry['label']}：{'；'.join(entry['examples'])}"
        if budget - len(line) < 0:
            break
        budget -= len(line)
        lines.append(line)
        shown += 1
    if shown < len(catalog):
        lines.append(f"（还有 {len(catalog) - shown} 条示例未列出，按已列出的语气规律处理）")
    return "\n".join(lines)


def _hit_line(idx: int, hit: MatchHit) -> str:
    return f"{idx}. {hit.to_prompt_line()}"


def build_judge_prompt(
    text: str,
    hits: list[MatchHit],
    *,
    context_text: str = "",
    persona: str = "",
    extra_prompt: str = "",
    example_catalog: list[dict] | None = None,
    global_check: bool = False,
    lexicon_digest: list[dict] | None = None,
    allow_advice: bool = False,
    style_prompt: str = "",
) -> tuple[str, str]:
    """返回（system_prompt, user_prompt）。"""
    lines: list[str] = []
    if hits:
        forbidden = [h for h in hits if h.lib == LIB_FORBIDDEN]
        positive = [h for h in hits if h.lib == LIB_POSITIVE]
        style_hits = [h for h in hits if h.lib not in (LIB_FORBIDDEN, LIB_POSITIVE)]
        if forbidden:
            lines.append("【禁止词命中】（说了就该改）")
            lines.extend(_hit_line(i, h) for i, h in enumerate(forbidden, 1))
        # 风格库按库分组（鱼言鱼语 + 用户自建库）
        grouped: dict[str, list] = {}
        for hit in style_hits:
            grouped.setdefault(hit.lib, []).append(hit)
        for lib_key, lib_hits in grouped.items():
            title = LIB_TITLES.get(lib_key, lib_key)
            lines.append(f"【{title}命中】（照示例语气判断是否已经合格）")
            lines.extend(_hit_line(i, h) for i, h in enumerate(lib_hits, 1))
        if positive:
            lines.append("【正向词缺失】（判一下是不是真不该出现）")
            lines.extend(_hit_line(i, h) for i, h in enumerate(positive, 1))
    else:
        lines.append("【词库命中】无")
        if global_check:
            lines.append(
                "【本次走全局判断】没有命中任何关键词，请**直接读整条消息**判断：\n"
                "它像不像下面这位角色会说的话？像人随口说的就算正常；\n"
                "凡是模板腔、书面腔、四平八稳的总结腔、客服腔，就标出来（此时 hit 写你从原句里抄出的那几个字）。"
            )

    if global_check and lexicon_digest:
        lines.append("")
        lines.append("【套路清单】（这个角色平时反感的说法，仅作判断参考，不必逐条比对）")
        for entry in lexicon_digest:
            title = entry.get("title") or ""
            words = "、".join(entry.get("words") or [])
            if title or words:
                lines.append(f"- {title}：{words}" if title else f"- {words}")

    catalog_block = _catalog_block(
        example_catalog or [],
        title="【示例语气参考】（该角色说话语气的样例，先读一遍再判断；命中词条的示例已在上面单独给出）",
    )
    if catalog_block:
        lines.append("")
        lines.append(catalog_block)

    prompt = "\n".join(lines)
    prompt += f"\n\n【待发消息】\n{text}"
    if context_text:
        prompt += f"\n\n【最近对话】（仅供理解语境，不要改写它）\n{context_text}"
    if persona:
        prompt += f"\n\n【角色人格摘要】（判断语气时可以对照）\n{persona}"

    system = JUDGE_SYSTEM
    if allow_advice:
        system += (
            "\n\n【额外建议】如果你对「这句该怎么改」还有 JSON 装不下的判断（例如整体偏书面、"
            "某句不要改成撒娇），可以写进 advice 字段，一句话以内；没有就留空。"
        )
    if style_prompt.strip():
        system += (
            "\n\n【角色语言风格档案】（她平时怎么说话，判断时以此为准）\n"
            + style_prompt.strip()
            + "\n\n【档案优先】只要回复里出现了档案「必须避开」部分的句式或表达（例如先澄清后解释、"
            "抬后再弃、空洞共情、身份挡箭牌、抽象名词堆叠），即使没有命中词库，也要判定为 fish=true 并标出对应句子。"
        )
    if extra_prompt.strip():
        system += "\n\n【用户额外判定标准】（优先级最高）\n" + extra_prompt.strip()
    return system, prompt


def _notes_block(hits: list[MatchHit]) -> str:
    """词条备注：用户写的"使用习惯"（放句首/句末、封尾等），重写时要看得到。

    只带禁止词/正向词的备注——鱼言鱼语内置备注是给判定看的写作提示，对重写是噪音。
    """
    notes = [
        f"- {hit.item.display}：{hit.item.note[:60]}"
        for hit in hits
        if hit.item.note and hit.item.note.strip() and hit.lib in (LIB_FORBIDDEN, LIB_POSITIVE)
    ]
    if not notes:
        return ""
    return "【词条备注】（按这些习惯摆放，例如句首/句末）\n" + "\n".join(notes[:10])


MINIMAL_SCOPE_ON = """【改写范围】最小改动：只动命中词所在的那一小段（那个词、那个句式），
句子里其余字词原样保留；不要顺手同义替换、不要调语序、不要加新的动作/解释/道歉。
整句重写只在整句都是套路句式时才允许。"""

MINIMAL_SCOPE_OFF = """【改写范围】允许整句重写：如果整句都透着套路味，可以按示例把整句改写成这个角色会说的话，
改动幅度不限（可以补语气词、换修辞、调整节奏）。但不要改变原意，不要改数字/专有名词/称呼，
也不要新增原文没有的事实。"""


ENHANCE_BLOCK = """【重写增强】这一轮允许你跳出"只改被标记的句子"的限制：
- 可以增句、删句、改句、调顺序，只要结果是这个角色会说的话。
- 三条红线不能碰：① 不动专业术语/数字/专有名词；② 不改变原意；③ 不改变原话情绪（该冷淡还是冷淡，该兴奋还是兴奋）。
- 增删要有理由：模板味重的地方优先重写，不要为了活泼而注水、不要给正经内容加戏。"""


def _scope_block(minimal_change: bool, enhance: bool = False) -> str:
    block = MINIMAL_SCOPE_ON if minimal_change else MINIMAL_SCOPE_OFF
    if enhance:
        block = ENHANCE_BLOCK + "\n\n" + block
    return block


def build_rewrite_prompt(
    text: str,
    hits: list[MatchHit],
    *,
    marked_sentences: list[dict] | None = None,
    context_text: str = "",
    persona: str = "",
    extra_prompt: str = "",
    example_catalog: list[dict] | None = None,
    minimal_change: bool = True,
    enhance: bool = False,
    advice: str = "",
    style_prompt: str = "",
) -> tuple[str, str]:
    """返回（system_prompt, user_prompt）。"""
    lines: list[str] = []
    marked = marked_sentences or []
    if marked:
        lines.append("【标记句】（只改这些）")
        for idx, item in enumerate(marked, 1):
            body = str(item.get("text") or "").strip()
            if not body:
                continue
            why = str(item.get("why") or "").strip()
            fix = str(item.get("fix") or "").strip()
            examples = [str(x).strip() for x in (item.get("examples") or []) if str(x).strip()]
            line = f"{idx}. {body}"
            if fix:
                line += f"\n   怎么改：{fix}"
            elif why:
                line += f"\n   为什么：{why}"
            if examples:
                line += "\n   该条示例语气（权重最高）：" + "；".join(examples[:3])
            lines.append(line)

    # 判定模型没给句子时，退化成"按命中词条改"
    if not lines:
        lines.append("【标记句】（按下面词条的口径改这些词出现的地方）")
        for idx, hit in enumerate(hits, 1):
            lines.append(_hit_line(idx, hit))

    catalog_block = _catalog_block(
        example_catalog or [],
        title="【示例语气参考】（整体语气风格参考；具体怎么改以【标记句】里的示例为准）",
    )
    if catalog_block:
        lines.append("")
        lines.append(catalog_block)

    if advice.strip():
        lines.append("")
        lines.append(
            "【判定模型提醒】（仅供参考；与上面的硬规则冲突时，以硬规则为准）\n" + advice.strip()[:80]
        )

    # 词条备注是用户写的"使用习惯"（比如放句首/句末），要让重写看得到
    notes_block = _notes_block(hits)
    if notes_block:
        lines.append("")
        lines.append(notes_block)

    prompt = "\n".join(lines)
    prompt += f"\n\n【原文】\n{text}"
    prompt += "\n\n" + (LONG_TEXT_HINT if len(text) > 150 else SHORT_TEXT_HINT)
    if context_text:
        prompt += f"\n\n【最近对话】（仅供理解语境，不要复述）\n{context_text}"
    if persona:
        prompt += f"\n\n【角色人格摘要】（参考语气，不要照抄）\n{persona}"

    system = REWRITE_SYSTEM
    system += "\n\n" + _scope_block(minimal_change, enhance)
    if style_prompt.strip():
        system += "\n\n【角色语言风格档案】（按这个说话方式写）\n" + style_prompt.strip()
    if extra_prompt.strip():
        system += "\n\n【用户额外重写要求】\n" + extra_prompt.strip()
    return system, prompt


def build_example_prompt(
    entries: list[dict],
    *,
    persona: str = "",
    persona_name: str = "",
) -> tuple[str, str]:
    """批量生成示例用语：一次调用跑完全部词条（每多调一次就多传一遍系统提示词）。"""
    lines: list[str] = []
    for idx, entry in enumerate(entries, 1):
        words = entry.get("words") or []
        kind = entry.get("kind") or "single"
        label = entry.get("label") or " / ".join(str(w) for w in words)
        shape = "模板句" if kind == "template" else ("并列词" if kind == "parallel" else "单词")
        lines.append(f"{idx}. id={entry.get('id')}｜{label}（{shape}：{' … '.join(str(w) for w in words)}）")

    prompt = "【词条列表】\n" + "\n".join(lines)
    prompt += "\n\n每条给 2 个示例，只输出 JSON。"
    if persona_name:
        prompt += f"\n\n角色名：{persona_name}"
    if persona:
        prompt += f"\n\n【角色人格摘要】\n{persona}"
    return EXAMPLE_SYSTEM, prompt


def build_single_example_prompt(entry: dict, *, persona: str = "", persona_name: str = "") -> tuple[str, str]:
    """只给一条词条生成示例（面板上的单条按钮）。"""
    return build_example_prompt([entry], persona=persona, persona_name=persona_name)


#: 判定与重写用同一个模型时，把两件事压进一次调用（省一遍输入 token）
MERGED_SYSTEM = """你要在**一次回答**里完成两件事：先判断这条「待发消息」有没有鱼言鱼语，再按需改写。

第一步·判定（判定标准）
- 词库命中项每条都给了「词条 + 替换示例」。原句说法已经接近示例语气（有语气词、反问、口语、具体画面）＝正常表达，不算。
- 命中关键词不等于有病。对比：
  - 算：说白了就是不想干。 ｜ 不算：说白了就是懒得动嘛，你还想听我说几遍呀？
  - 算：不是 A，而是 B。 ｜ 不算：你等等，这不叫 A，这叫 B 吧？
  - 算：这锅我不背。 ｜ 不算：喂！我哪有嘛，你净瞎说——
- 只有禁止词／正向词命中、没有鱼言鱼语命中项时，只按这两类判断，不要额外评价语气风格。
- 拿不准判"不算"：宁可漏判，不要误伤。
- **只标这句里真的出现了命中词的句子**，并且每条都要写 `hit`：原样抄出触发词条的那几个字。
  没有命中词的句子，即使你觉得"语气生硬／不够活泼"，也不许标。
- **只能引用【词库命中】里真实列出的词条**，不要自己编"属于某某词条"。
- 列进 sentences 就等于"这句要改"，不要在 why 里写"其实不算/不改也行"。
- 正向词缺失：只有当"这个词确实不适合当前语境"且"这层意思也没用别的方式表达"时才算；标了【强制项】的一律算缺失。

第二步·改写（回答里的 rewritten 字段，规则越靠前越重要）
- **最重要：改完还得是这个人说的这句话**——自然、贴合原句情绪与语境，不跳脱、不改原意。
  任何"更像示例但读起来别扭/情绪不对"的改法都放弃。
- 不能改变肯定/否定的意思（"不是X"不能改成"是X"），不能改动数字、专有名词、称呼。
- 其次才是贴合示例语气：先把示例读一遍，别只凭一条示例整句照搬；示例是参考不是模板，不要为套示例加戏。
- 只改判定出来的问题句；没被标记的句子即使你觉得能更活泼也不许碰，顺序位置不动。
- 禁止词：删掉该词，意思不变。正向词：把缺失的词自然补进去，加不进去就放句末，别打断句子；只补一次。
  标了【摆放：由程序统一附加】的词不要自己写，程序会在输出后统一摆位。
  鱼言鱼语：按示例语气改这句，保留原意与信息量。
- 不许编造原文没有的东西（动作、细节、比喻、场景、数字）；总字数控制在原文 0.8~1.5 倍。
- fish=false 时 rewritten 必须为空字符串。

只输出 JSON，不要解释：
{"fish": true, "sentences": [{"text": "原句（照抄）", "hit": "触发词条的那几个字（照抄）", "why": "为什么", "fix": "怎么改"}], "missing": ["缺失的正向词"], "rewritten": "改写后的完整消息"}
无问题时：{"fish": false, "sentences": [], "missing": [], "rewritten": ""}"""


#: 判定与重写合并时，除了 JSON 还可以要求"分两段输出"（实验项，可切回 JSON）
MERGED_SECTIONS_SYSTEM = """你要在**一次回答**里完成两件事，按固定格式输出三段，不要写别的内容。

【判定】写"算"或"不算"
- 判定标准：词库命中项里，原句已经接近示例语气（有语气词、反问、口语、具体画面）＝不算；只在真像 AI/公文的句子才算。
- 命中关键词不等于有病；拿不准写"不算"。
- 只有禁止词／正向词命中、没有鱼言鱼语命中项时，只按这两类判断。
- 标了【强制项】的正向词一律算缺失。

【原文标记】贴原文，并在要改的句子后面加「←改」标记（照抄原文，不要改写）
- 只标真正要改的句子；【判定】写"不算"时这里写"（无）"。

【重写】只写按标记改过之后的**完整消息**
- **最重要：改完还得是这个人说的这句话**——自然、贴合原句情绪与语境，不跳脱、不改原意；
  任何"更像示例但读起来别扭/情绪不对"的改法都放弃。
- 其次才是贴合示例语气：示例是参考不是模板，不要为套示例加戏。
- 只改标记过的句子；没标的一律不动（连语气都不许加）。
- 禁止词：删掉该词。正向词：把缺失的词自然补进去，只补一次；
  标了【摆放：由程序统一附加】的词不要自己写。
  鱼言鱼语：按示例语气改这句。
- 不许编造原文没有的东西；总字数控制在原文 0.8~1.5 倍。
- 【判定】是"不算"时，这里原样输出原文。"""


def build_merged_sections_prompt(
    text: str,
    hits: list[MatchHit],
    *,
    context_text: str = "",
    persona: str = "",
    judge_extra: str = "",
    rewrite_extra: str = "",
    style_prompt: str = "",
    example_catalog: list[dict] | None = None,
) -> tuple[str, str]:
    """合并调用 + 三段式输出（实验项）。"""
    system, prompt = build_judge_prompt(
        text,
        hits,
        context_text=context_text,
        persona=persona,
        extra_prompt="",
        example_catalog=example_catalog,
        global_check=global_check,
        lexicon_digest=lexicon_digest,
        allow_advice=allow_advice,
    )
    system = MERGED_SECTIONS_SYSTEM
    if style_prompt.strip():
        system += "\n\n【角色语言风格档案】（按这个说话方式写）\n" + style_prompt.strip()
        system += (
            "\n\n【档案优先】只要回复里出现了档案「必须避开」部分的句式，即使没有命中词库，"
            "也要判定 fish=true 并改写。"
        )
    jx = judge_extra.strip()
    rx = rewrite_extra.strip()
    if jx:
        system += "\n\n【用户额外判定标准】（优先级最高）\n" + jx
    # 合并调用时两段常被填成同一份文本，别重复塞两遍
    if rx and rx != jx:
        system += "\n\n【用户额外重写要求】\n" + rx
    notes_block = _notes_block(hits)
    if notes_block:
        system += "\n\n" + notes_block
    prompt += "\n\n按【判定】【原文标记】【重写】三段输出。"
    return system, prompt


def build_merged_prompt(
    text: str,
    hits: list[MatchHit],
    *,
    context_text: str = "",
    persona: str = "",
    judge_extra: str = "",
    rewrite_extra: str = "",
    example_catalog: list[dict] | None = None,
    minimal_change: bool = True,
    enhance: bool = False,
    global_check: bool = False,
    lexicon_digest: list[dict] | None = None,
    allow_advice: bool = False,
    style_prompt: str = "",
) -> tuple[str, str]:
    """判定 + 重写合并成一次调用用的提示词。"""
    system, prompt = build_judge_prompt(
        text,
        hits,
        context_text=context_text,
        persona=persona,
        extra_prompt=judge_extra,
        example_catalog=example_catalog,
        global_check=global_check,
    )
    # 用合并版系统提示词替换掉纯判定那份
    system = MERGED_SYSTEM
    system += "\n\n" + _scope_block(minimal_change, enhance)
    notes_block = _notes_block(hits)
    if notes_block:
        system += "\n\n" + notes_block
    if judge_extra.strip():
        system += "\n\n【用户额外判定标准】（优先级最高）\n" + judge_extra.strip()
    if rewrite_extra.strip():
        system += "\n\n【用户额外重写要求】\n" + rewrite_extra.strip()
    prompt += "\n\n请在一次回答里给出判定与改写结果（只输出那个 JSON）。"
    return system, prompt
