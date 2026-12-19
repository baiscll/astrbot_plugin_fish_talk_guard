"""初始数据：内置鱼言鱼语词库、词库结构、配置默认值。

内置词条是中文「AI 腔」里最常见的成套句式（不是某个角色专属的说法）。

示例用语默认 **全部为空**。原因：内置示例会被误当成"这插件就该这么说话"，
装到具体角色上几乎必定崩人设；留空后可以在面板里按自己的人格一键生成、逐条手写或导入示例。

内置词条不可删除，只能关开关；开关状态在 lexicons.json 里维护。
"""

from __future__ import annotations

from .models import BASIS_CHARS, KIND_PARALLEL, KIND_SINGLE, KIND_TEMPLATE

LEXICONS_VERSION = 5


def _fish(item_id: str, label: str, kind: str, words: list[str], note: str = "") -> dict:
    """内置鱼言鱼语词条。示例留空，由用户生成/填写/导入预设。"""
    return {
        "id": item_id,
        "kind": kind,
        "label": label,
        "words": words,
        "examples": [],
        "threshold_count": 1,
        "ratio": 0.0,
        "ratio_basis": BASIS_CHARS,
        "enabled": True,
        "builtin": True,
        "note": note,
    }


#: 内置鱼言鱼语库。一般词条＝单个词；模板类＝多个词按顺序出现才触发。
BUILTIN_FISH: list[dict] = [{'id': 'fish_v1_01', 'kind': 'single', 'words': ['[这那][块层段点]'], 'label': '指认某个方面', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'regex', 'always': False, 'note': '难做的是A那块 / B那段还不清楚 / 这点我给你讲讲'}, {'id': 'fish_v1_02', 'kind': 'template', 'words': ['这', '我不'], 'label': '对某样事物的拒绝', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '这个我不接 / 这锅我不背 / 这账我不记'}, {'id': 'fish_v1_03', 'kind': 'any', 'words': ['说白了', '直白', '说到底', '简单说'], 'label': '讲解问题时用通俗解释', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '这个问题说白了，就是…… / 我用直白点的方式跟你讲…… / 说到底，还是……'}, {'id': 'fish_v1_04', 'kind': 'template', 'words': ['不', '是'], 'label': '先否定再肯定的并列排比', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '这不是A，而是B / 这不是……，也不是……，这是…… / 他不是在否认，他是在克制自己 / 不追参数性能，而是任务成本'}, {'id': 'fish_v1_05', 'kind': 'template', 'words': ['不', '而'], 'label': '先否再肯的并列排比补充', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '问题不在……而在于…… / 这不等于……而是说……'}, {'id': 'fish_v1_06', 'kind': 'single', 'words': ['[这算记还的对笔个][账帐]|[账帐][对算计单本]'], 'label': 'AI很喜欢算账', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'regex', 'always': False, 'note': '这账我记着 / 这笔记账上 / 账算你头上 / 你的账我记着'}, {'id': 'fish_v1_07', 'kind': 'single', 'words': ['我[守看盯接等记]着'], 'label': '我x着句式', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'regex', 'always': False, 'note': '睡吧，我守着 / 去吧，我等着 / 你说的我记着 / 有什么话都对我说吧，我接着'}, {'id': 'fish_v1_08', 'kind': 'any', 'words': ['码事', '回事', '一套'], 'label': '划分两件事的关系', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '这两件事不是一回事 / 这是两码事 / 这两个其实是一码事 / 这俩是一套'}, {'id': 'fish_v1_09', 'kind': 'single', 'words': ['我[认接记收]'], 'label': '接受某样事物', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'regex', 'always': False, 'note': '这个我认 / 我记下了 / 行，我收着'}, {'id': 'fish_v1_10', 'kind': 'any', 'words': ['综上', '总的', '一句话', '总结'], 'label': '总结性的模板话术', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '综上所述 / 总的来说 / 一句话总结 / 总结一下就是'}, {'id': 'fish_v1_11', 'kind': 'single', 'words': ['不[认接记收猜]'], 'label': '拒绝类常见话术', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'regex', 'always': False, 'note': '你说的我不认 / 这话题我不接 / 我不猜，直接给答案'}, {'id': 'fish_v1_12', 'kind': 'single', 'words': ['结论'], 'label': '结论', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '现在下结论还早 / 我不妄下结论 / 我先说结论'}, {'id': 'fish_v1_13', 'kind': 'any', 'words': ['不掺和', '不参与'], 'label': '不掺和', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '这事儿我不掺和 / 这话题我不参与'}, {'id': 'fish_v1_14', 'kind': 'any', 'words': ['区别在', '区别不在'], 'label': '讲两件事的差异', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '这两个事的区别在于…… / 他俩的区别不在……而是在……'}, {'id': 'fish_v1_15', 'kind': 'any', 'words': ['问题在', '问题不在'], 'label': '指出问题所在', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '问题不在A身上 / 关键问题在于……'}, {'id': 'fish_v1_16', 'kind': 'single', 'words': ['某种意义'], 'label': '某种意义', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '从某种意义上说…… / 某种意义上讲……'}, {'id': 'fish_v1_17', 'kind': 'single', 'words': ['注意的'], 'label': '注意的', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '需要你注意的点在于…… / 值得注意的是……'}, {'id': 'fish_v1_18', 'kind': 'template', 'words': ['真', '还'], 'label': '强调某件事实现途径', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '真要学明白还得单独上一门课 / 真想做成事还是得靠你自己 / 真出了问题还是得再改'}, {'id': 'fish_v1_19', 'kind': 'any', 'words': ['首先', '其次', '再者', '此外', '最后'], 'label': '长文讲解类连接词', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '首先，…… 其次，…… 最后，……'}, {'id': 'fish_v1_20', 'kind': 'template', 'words': ['是', '不是'], 'label': '先肯定再否定的并列排比', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '是点火的人，但不是在唯一添柴的人 / 这确实是……但这不是……'}, {'id': 'fish_v1_21', 'kind': 'single', 'words': ['意味着'], 'label': '意味着', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '这意味着…… / 但这并不意味着……'}, {'id': 'fish_v1_22', 'kind': 'any', 'words': ['接住', '接梗', '兜住'], 'label': '接梗类套话', 'examples': [], 'threshold_mode': 'count', 'threshold_count': 1, 'ratio': 0.0, 'ratio_basis': 'chars', 'enabled': True, 'builtin': True, 'force': False, 'position': 'auto', 'detect': 'standard', 'match_mode': 'literal', 'always': False, 'note': '我接住啦 / 这个梗我接住了 / 我兜住你的情绪'}]
#: 说明：这批是 v1 内置词库（22 条），作为新装插件的默认内置词条。
#: 内置词条可关、可删（删了可从存档恢复）。


def builtin_positive() -> list[dict]:
    """正向词库里的内置条目（都是"保底"性质，其中只有语气词默认开）。

    - 语气词保底：默认开。整条回复一个语气词都没有才算缺失。
    - 情绪符号保底：默认关。打开后，没有 ~ ！ ？ 这类符号的正式回复都会过一次判定。
    - 网络语气保底：默认关（meme 类群语境差异大，交接文档建议默认关闭）。
    - 颜文字保底：默认关（正则兜底，可能误伤数学括号）。
    """
    from . import tone

    def _item(
        item_id: str,
        kind: str,
        words: list[str],
        label: str,
        note: str,
        *,
        enabled: bool,
        match_mode: str = "literal",
    ) -> dict:
        return {
            "id": item_id,
            "kind": kind,
            "words": words,
            "label": label,
            "examples": [],
            "threshold_mode": "count",
            "threshold_count": 1,
            "ratio": 0.0,
            "ratio_basis": BASIS_CHARS,
            "enabled": enabled,
            "builtin": True,
            "force": False,
            "position": "auto",
            "detect": "standard",
            "match_mode": match_mode,
            "note": note,
        }

    items = [
        _item(
            "positive_builtin_particles",
            "any",
            tone.particle_words(),
            "语气词保底（出现任意一个即可）",
            "一条回复里一个语气词都没有时才会命中。不需要就在面板关掉这条。",
            enabled=True,
        ),
        _item(
            "positive_builtin_symbols",
            "any",
            tone.symbol_words(),
            "情绪符号保底（出现任意一个即可）",
            "一条回复里一个情绪符号（～！？…）都没有时才命中。默认关：打开后正式回复也会被判一次，成本上升。",
            enabled=False,
        ),
        _item(
            "positive_builtin_meme",
            "any",
            tone.meme_words(),
            "网络语气保底（233/666/草…）",
            "网络语气词，群语境差异大，默认关。想用再开。",
            enabled=False,
        ),
        _item(
            "positive_builtin_kaomoji",
            "single",
            [tone.kaomoji_pattern()] if tone.kaomoji_pattern() else ["颜文字不存在"],
            "颜文字保底（正则）",
            "用正则兜底检测颜文字。默认关；短回复才建议开，长文里的数学括号可能误伤。",
            enabled=False,
            match_mode="regex",
        ),
    ]
    return items


def default_lexicons() -> dict:
    """三词库初始状态：禁止词为空（用户自己填）、正向词带"语气词保底"、
    鱼言鱼语带内置词条（示例为空）。"""
    return {
        "version": LEXICONS_VERSION,
        "forbidden": {"enabled": True, "items": []},
        "positive": {"enabled": True, "items": builtin_positive()},
        "fish": {"enabled": True, "items": [dict(item) for item in BUILTIN_FISH]},
    }


def default_stats() -> dict:
    return {
        "version": 1,
        "totals": {
            "judge_calls": 0,
            "judge_tokens": 0,
            "rewrite_calls": 0,
            "rewrite_tokens": 0,
            "example_calls": 0,
            "example_tokens": 0,
        },
        "turns": [],
    }


def default_logs() -> dict:
    return {"version": 1, "entries": []}


#: 插件配置里"等于没配"的值，用来判断是否要回落到当前对话模型
EMPTY_PROVIDER_VALUES = ("", "none", "null", "default", "auto")
