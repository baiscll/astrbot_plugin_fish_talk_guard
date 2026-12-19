"""面板 Web API。

路由统一挂在 ``/{plugin_name}/<endpoint>`` 下：面板通过 AstrBot 的插件页桥
（``window.AstrBotPluginView.apiGet/apiPost``）调用，最终落到
``/api/plugins/extensions/<plugin_name>/<endpoint>``。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from astrbot.api import logger

try:  # quart 在 AstrBot 的 dashboard 里有兼容层；测试环境可能没有
    from quart import request
except Exception:  # pragma: no cover
    request = None  # type: ignore[assignment]

from .core.archive import ARCHIVED_SETTINGS, LIVE_SLOT_ID, ArchiveStore, BackupLimitReached
from .core.style import KIND_LABELS
from .core.models import (
    BASIS_DEFAULT_RATIO,
    BASIS_TITLES,
    LIB_FISH,
    LIB_KEYS,
    LIB_TITLES,
    POSITION_TITLES,
    DETECT_TITLES,
    MATCH_TITLES,
)

PLUGIN_NAME_FALLBACK = "astrbot_plugin_fish_talk_guard"

SETTING_KEYS = {
    "enabled",
    "mode",
    "observe_only",
    "judge_provider_id",
    "rewrite_provider_id",
    "fallback_provider_ids",
    "judge_timeout_seconds",
    "rewrite_timeout_seconds",
    "merge_judge_rewrite",
    "merged_output_format",
    "read_context",
    "global_check",
    "global_full_lexicon",
    "judge_advice",
    "rewrite_enhance",
    "rewrite_all",
    "global_check_every",
    "judge_persona",
    "strict_marked_guard",
    "rewrite_persona",
    "rewrite_minimal_change",
    "example_catalog_limit",
    "rewrite_min_len_percent",
    "rewrite_max_len_percent",
    "max_rewrite_per_turn",
    "min_chars",
    "reply_max_chars",
    "judge_extra_prompt",
    "rewrite_extra_prompt",
    "example_persona_name",
    "blacklist",
    "log_keep_turns",
}


def _ok(data: Any = None, **extra) -> dict:
    payload = {"ok": True, "data": data}
    payload.update(extra)
    return payload


def _err(message: str, **extra) -> dict:
    payload = {"ok": False, "error": message, "data": None}
    payload.update(extra)
    return payload


async def _body() -> dict:
    if request is None:
        return {}
    try:
        data = await request.get_json(silent=True)
    except Exception:
        data = None
    return data if isinstance(data, dict) else {}


def _query_int(name: str, default: int) -> int:
    if request is None:
        return default
    try:
        return int(request.args.get(name) or default)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- providers
def _provider_list(plugin) -> list[dict]:
    out: list[dict] = []
    try:
        providers = plugin.context.get_all_providers()
    except Exception:
        providers = []
    for provider in providers or []:
        try:
            meta = provider.meta()
            pid = str(getattr(meta, "id", "") or "")
            model = str(getattr(meta, "model", "") or "")
            ptype = str(getattr(meta, "type", "") or "")
        except Exception:
            pid = model = ptype = ""
        if not pid:
            continue
        out.append({"id": pid, "model": model, "type": ptype})
    return out


def _default_provider_id(plugin) -> str:
    """面板侧也要能"跟随当前对话模型"：这里取全局默认 provider 的 id。"""
    try:
        provider = plugin.context.get_using_provider(None)
        meta = provider.meta() if provider is not None else None
        return str(getattr(meta, "id", "") or "")
    except Exception:
        return ""


# ------------------------------------------------------------------- state
async def api_state(plugin, **kwargs):
    try:
        settings = {key: plugin.cfg(key, None) for key in SETTING_KEYS}
        # 缺省的键用 schema 默认值填上：否则面板读到 null → 复选框显示为关，而运行时用的是默认开
        try:
            _schema_file = Path(__file__).resolve().parent / "_conf_schema.json"
            _schema = json.loads(_schema_file.read_text(encoding="utf-8-sig"))
            for _key in list(settings):
                if settings.get(_key) is None and isinstance(_schema.get(_key), dict):
                    _default = _schema[_key].get("default")
                    if _default is not None:
                        settings[_key] = _default
        except Exception:
            pass
        settings["fallback_provider_ids"] = plugin.cfg("fallback_provider_ids", "")
        lexicons = plugin.store.snapshot()
        stats = plugin.stats.summary()
        from .core.pipeline import MIN_FISH_EXAMPLES, fish_example_count, fish_ready

        return _ok(
            {
                "settings": settings,
                "lexicons": lexicons,
                "libraries": plugin.store.library_meta(),
                "can_create_library": True,
                "stats": stats,
                "providers": _provider_list(plugin),
                "basis": {
                    "keys": list(BASIS_TITLES.keys()),
                    "titles": BASIS_TITLES,
                    "defaults": BASIS_DEFAULT_RATIO,
                },
                "threshold_modes": ["count", "ratio"],
                "positions": [
                    {"key": key, "title": title} for key, title in POSITION_TITLES.items()
                ],
                "detects": [
                    {"key": key, "title": title} for key, title in DETECT_TITLES.items()
                ],
                "match_modes": [
                    {"key": key, "title": title} for key, title in MATCH_TITLES.items()
                ],
                "conflicts": plugin.store.list_conflicts(),
                "meta": {
                    "plugin_name": getattr(plugin, "name", PLUGIN_NAME_FALLBACK),
                    "observe_only": bool(plugin.cfg("observe_only", True)),
                    "log_count": len(plugin.logs.recent(500)),
                    "fish_ready": fish_ready(lexicons),
                    "fish_example_count": fish_example_count(lexicons),
                    "fish_min_examples": MIN_FISH_EXAMPLES,
                },
            }
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[fish_guard] state 失败：{exc}")
        return _err(f"读取状态失败：{exc}")


# ---------------------------------------------------------------- settings
async def api_settings(plugin, **kwargs):
    body = await _body()
    patch = body.get("settings")
    if not isinstance(patch, dict):
        return _err("缺少 settings")
    applied: dict[str, Any] = {}
    for key, value in patch.items():
        if key not in SETTING_KEYS:
            continue
        applied[key] = value
    if not applied:
        return _err("没有可保存的字段")
    try:
        for key, value in applied.items():
            plugin.config[key] = value
        save = getattr(plugin.config, "save_config", None)
        if callable(save):
            save()
    except Exception as exc:  # noqa: BLE001
        return _err(f"保存失败：{exc}")
    return _ok({"applied": applied})


# ---------------------------------------------------------------- lexicon
async def api_lexicon(plugin, **kwargs):
    body = await _body()
    action = str(body.get("action") or "").strip()
    lib = str(body.get("lib") or "").strip()
    try:
        if action == "upsert":
            item = body.get("item")
            if not isinstance(item, dict):
                return _err("缺少 item")
            saved = plugin.store.upsert(lib, item)
            return _ok({"item": saved.to_dict()})
        if action == "delete":
            deleted = plugin.store.delete(lib, str(body.get("id") or ""))
            return _ok({"deleted": deleted})
        if action == "toggle":
            changed = plugin.store.set_item_enabled(
                lib, str(body.get("id") or ""), bool(body.get("enabled", True))
            )
            return _ok({"changed": changed})
        if action == "library_enabled":
            plugin.store.set_library_enabled(lib, bool(body.get("enabled", True)))
            return _ok({"enabled": bool(body.get("enabled", True))})
        if action == "library_threshold":
            value = max(1, min(20, int(body.get("threshold") or 2)))
            plugin.store.set_library_threshold(lib, value)
            return _ok({"threshold": value})
        if action == "create_library":
            made = plugin.store.create_library(str(body.get("name") or ""))
            return _ok({"library": made, "lexicons": plugin.store.snapshot()})
        if action == "rename_library":
            plugin.store.rename_library(lib, str(body.get("name") or ""))
            return _ok({"renamed": True})
        if action == "delete_library":
            plugin.store.delete_library(lib)
            return _ok({"deleted": True})
        if action == "examples":
            saved = plugin.store.set_examples(
                lib, str(body.get("id") or ""), list(body.get("examples") or [])
            )
            return _ok({"changed": saved})
        if action == "restore_builtin":
            count = plugin.store.restore_builtin_fish()
            plugin.autosave()
            return _ok({"restored": count, "lexicons": plugin.store.snapshot()})
        if action == "clear_examples":
            count = plugin.store.clear_examples(lib, str(body.get("id") or "") or None)
            return _ok({"cleared": count})
        if action == "reset_thresholds":
            count = plugin.store.reset_thresholds(lib or None)
            return _ok({"reset": count})
        if action == "import":
            plugin.store.import_data(body.get("data") or {})
            plugin.autosave()
            return _ok(plugin.store.snapshot())
        return _err(f"未知操作：{action or '（空）'}")
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[fish_guard] lexicon 失败：{exc}")
        return _err(f"操作失败：{exc}")


# -------------------------------------------------------- generate examples
async def _persona_text(plugin) -> tuple[str, str]:
    """取人格摘要（生成示例时参考语气用）。取不到就返回空串。"""
    name = str(plugin.cfg("example_persona_name", "") or "").strip()
    try:
        manager = getattr(plugin.context, "persona_manager", None)
        if manager is None:
            return "", name
        persona = await manager.get_default_persona_v3()
        prompt = str(getattr(persona, "system_prompt", "") or "")
        if not name:
            name = str(getattr(persona, "name", "") or "")
        return prompt[:1500], name
    except Exception:
        return "", name


async def api_generate_examples(plugin, **kwargs):
    body = await _body()
    lib = str(body.get("lib") or LIB_FISH).strip()
    ids = body.get("ids")
    ids = [str(i) for i in ids] if isinstance(ids, list) and ids else None
    only_missing = bool(body.get("only_missing", True))
    persona, persona_name = await _persona_text(plugin)
    opts = plugin.options()
    try:
        result = await plugin.examples.generate(
            lib=lib,
            ids=ids,
            only_missing=only_missing,
            provider_id=opts.rewrite_provider_id,
            timeout=float(body.get("timeout") or 90.0),
            persona=persona,
            persona_name=persona_name,
            default_provider_id=_default_provider_id(plugin),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[fish_guard] 生成示例失败：{exc}")
        return _err(f"生成失败：{exc}")
    try:
        plugin.stats.add(example_tokens=result.tokens, example_calls=1)
    except Exception:
        pass
    payload = result.to_dict()
    payload["lexicons"] = plugin.store.snapshot()
    return _ok(payload)


# ---------------------------------------------------------------- preview
async def api_preview(plugin, **kwargs):
    body = await _body()
    text = str(body.get("text") or "").strip()
    if not text:
        return _err("缺少待检测文本")
    opts = plugin.options()
    # 试跑就是用来验证流程的：忽略观察模式与总开关的"不花钱"保护，照真流程跑一遍
    opts.enabled = True
    opts.observe_only = False
    # 试跑要和真实链路一致：判定/重写开着"读人格"时，这里也把人格带上
    want_persona = bool(body.get("with_persona")) or opts.judge_persona or opts.rewrite_persona
    persona, _ = (await _persona_text(plugin)) if want_persona else ("", "")
    context_text = str(body.get("context") or "").strip()[:200]
    try:
        outcome = await plugin.pipeline.process(
            text,
            opts,
            context_text=context_text,
            persona=persona,
            default_provider_id=_default_provider_id(plugin),
            dry_run=True,
            source="preview",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[fish_guard] 试跑失败：{exc}")
        return _err(f"试跑失败：{exc}")
    payload = outcome.to_dict()
    payload["observe_only"] = False
    return _ok(payload)


# ------------------------------------------------------------------- logs
async def api_logs(plugin, **kwargs):
    if request is not None and request.method == "POST":
        body = await _body()
        if str(body.get("action")) == "clear":
            plugin.logs.clear()
            return _ok({"cleared": True})
    limit = max(1, min(500, _query_int("limit", 50)))
    return _ok({"entries": plugin.logs.recent(limit)})


async def api_stats(plugin, **kwargs):
    return _ok(plugin.stats.summary())


# ------------------------------------------------------- 面板静态文件兜底
PANEL_DIR = Path(__file__).resolve().parent / "pages" / "panel"
_STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
}


def _serve_panel_file(filename: str):
    """把面板当成普通网页直接提供：面板页挂掉时还能开这个 URL 救急。

    访问 /api/v1/plugins/extensions/<plugin>/panel 即可（需已登录面板）。
    """
    path = (PANEL_DIR / filename).resolve()
    try:
        path.relative_to(PANEL_DIR)
    except ValueError:
        return _err("非法路径")
    if not path.is_file():
        return _err(f"面板文件不存在：{filename}")
    body = path.read_text(encoding="utf-8")
    content_type = _STATIC_TYPES.get(path.suffix, "text/plain; charset=utf-8")
    try:
        from quart import Response

        return Response(body, content_type=content_type)
    except Exception:  # pragma: no cover - 没有 quart 时退回元组形式
        return body, 200, {"content-type": content_type}


async def api_panel(plugin, **kwargs):
    return _serve_panel_file("index.html")


async def api_panel_style(plugin, **kwargs):
    return _serve_panel_file("style.css")


async def api_panel_script(plugin, **kwargs):
    return _serve_panel_file("app.js")




# ---------------------------------------------------------------- 诊断包
async def api_diagnostics(plugin, **kwargs):
    """一次性打包：版本、脱敏配置、词库概况、统计、最近日志。给用户发问题时用。"""
    body = await _body() if request is not None and request.method == "POST" else {}
    lexicons = plugin.store.snapshot()
    libs = {}
    for key, payload in lexicons.items():
        if key == "version" or not isinstance(payload, dict):
            continue
        items = payload.get("items") or []
        libs[key] = {
            "title": payload.get("title") or key,
            "enabled": payload.get("enabled", True),
            "items": len(items),
            "enabled_items": len([it for it in items if it.get("enabled", True)]),
            "examples": sum(len(it.get("examples") or []) for it in items),
            "trigger_min_matches": payload.get("trigger_min_matches"),
        }

    raw_settings = {key: plugin.cfg(key, None) for key in SETTING_KEYS}
    redacted = {}
    for key, value in raw_settings.items():
        text = str(value or "")
        if "provider" in key or "fallback" in key:
            redacted[key] = text
        elif "prompt" in key:
            redacted[key] = text[:200]
        else:
            redacted[key] = value

    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        "plugin_version": "1.0.0",
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "counts": {
            "libraries": len(libs),
            "items": sum(v["items"] for v in libs.values()),
            "examples": sum(v["examples"] for v in libs.values()),
        },
        "libraries": libs,
        "settings": redacted,
        "stats": plugin.stats.summary().get("totals", {}),
        "recent_logs": plugin.logs.recent(20),
    }
    note = ""
    try:
        path = plugin.archives.dir / ("diagnostics-" + time.strftime("%Y%m%d-%H%M%S") + ".json")
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        note = str(path)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[fish_guard] 诊断包写文件失败：{exc}")
    return _ok({"payload": payload, "saved_to": note, "note": str(body.get("note") or "")})


# ---------------------------------------------------------------- 风格档案
DISTILL_SYSTEM = """你是角色语言风格分析师。用户会给你两类材料：

【正面样本】用户认为"贴合角色/够有趣"的真实回复，以及每条的备注
【负面样本】用户认为"太 AI/脱离角色"的回复，以及备注

请提炼一份**可直接注入重写模型**的中文提示词，要求：
1. 先写她怎么说话：句式长短与节奏、常用语气词、自称、情绪外化方式、对话题的反应模式（先接梗还是先解释）
2. 再写必须避免的表达：从负面样本里归纳具体句式（不要写"要有感情"这种空话）
3. 最后写改写取舍原则：保留信息与情绪、不改立场
4. 400~700 字，具体可执行，不要口号和排比

【硬性禁止】不要建议使用以下词汇或句式（它们本身就是这个角色要避开的口头禅）：
{forbidden_words}

【必须避开】不要把"短句"写成"分行/诗体"，真实聊天是自然成段。

只输出 JSON：
{"voice": ["…"], "ai_patterns": ["…"], "prompt": "…"}"""


async def api_style(plugin, **kwargs):
    store = plugin.style
    if request is None or request.method == "GET":
        return _ok(
            {
                "summary": store.summary(),
                "profiles": store.profiles(),
                "active": store.get(),
                "kinds": KIND_LABELS,
            }
        )

    body = await _body()
    action = str(body.get("action") or "").strip()
    try:
        if action == "list":
            return _ok({"summary": store.summary(), "active": store.get(), "profiles": store.profiles()})
        if action == "create":
            profile = store.create(str(body.get("name") or ""))
            return _ok({"profile": profile, "summary": store.summary()})
        if action == "update":
            pid = str(body.get("id") or "")
            ok = store.update(
                pid,
                name=body.get("name") if "name" in body else None,
                prompt=body.get("prompt") if "prompt" in body else None,
                enabled=body.get("enabled") if "enabled" in body else None,
            )
            return _ok({"updated": ok, "summary": store.summary()})
        if action == "activate":
            return _ok({"activated": store.activate(str(body.get("id") or "")), "summary": store.summary()})
        if action == "delete":
            return _ok({"deleted": store.delete(str(body.get("id") or "")), "summary": store.summary()})
        if action == "add_sample":
            pid = str(body.get("id") or "")
            item = store.add_sample(
                pid,
                str(body.get("text") or ""),
                str(body.get("kind") or ""),
                note=str(body.get("note") or ""),
                source=str(body.get("source") or "log"),
            )
            return _ok({"sample": item, "summary": store.summary()})
        if action == "remove_sample":
            ok = store.remove_sample(str(body.get("id") or ""), str(body.get("sample_id") or ""))
            return _ok({"removed": ok, "summary": store.summary()})
        if action == "distill":
            pid = str(body.get("id") or "")
            profile = store.get(pid)
            if not profile:
                return _err("还没有风格档案，请先新建一个")
            groups = store.samples_grouped(pid)
            good = [s for kind in ("good_character", "good_funny") for s in groups.get(kind, [])]
            bad_ai = groups.get("bad_ai", [])
            bad_role = groups.get("bad_offrole", [])
            if len(good) + len(bad_ai) + len(bad_role) < 5:
                return _err("样本太少：至少需要 5 条（好/太AI/脱离角色 合计）")
            # 从鱼言鱼语库里取词，避免提炼出来的提示词又推荐这些口头禅
            words: list[str] = []
            for lib in ("fish",) + tuple(k for k in plugin.store.library_ids() if k not in ("fish", "forbidden", "positive")):
                payload = (plugin.store._raw() or {}).get(lib) or {}
                for item in payload.get("items") or []:
                    for word in item.get("words") or []:
                        if word and len(str(word)) <= 6:
                            words.append(str(word))
            forbidden_words = "、".join(dict.fromkeys(words))[:600] or "（无）"

            def block(title: str, rows: list[dict]) -> str:
                if not rows:
                    return f"【{title}】\n（无）"
                lines = [f"【{title}】"]
                for row in rows[:40]:
                    note = ("｜备注：" + row["note"]) if row.get("note") else ""
                    lines.append("· " + str(row.get("text") or "")[:200] + note)
                return "\n".join(lines)

            user = "\n\n".join(
                [
                    block("正面样本", good),
                    block("负面样本（太 AI）", bad_ai),
                    block("负面样本（脱离角色）", bad_role),
                ]
            )
            completion = await plugin.client.complete(
                "",
                system_prompt=DISTILL_SYSTEM.replace("{forbidden_words}", forbidden_words),
                prompt=user,
                max_tokens=2000,
                timeout=180,
                purpose="提炼风格",
                default_provider_id=str(plugin.cfg("rewrite_provider_id", "") or ""),
            )
            data = None
            try:
                text = completion.text
                data = json.loads(text[text.find("{"): text.rfind("}") + 1])
            except Exception:
                data = None
            if not isinstance(data, dict) or not data.get("prompt"):
                return _err("提炼失败：模型没有返回可用结果，可重试或换模型")
            store.update(pid, prompt=str(data["prompt"]))
            # 记录提炼元信息
            current = store.load()
            for prof in current.get("profiles") or []:
                if prof.get("id") == pid:
                    prof["distilled_at"] = time.strftime("%Y-%m-%d %H:%M")
                    prof["source_count"] = len(good) + len(bad_ai) + len(bad_role)
            store.save(current)
            return _ok(
                {
                    "voice": data.get("voice") or [],
                    "ai_patterns": data.get("ai_patterns") or [],
                    "prompt": str(data["prompt"]),
                    "summary": store.summary(),
                }
            )
        if action == "ab_test":
            profile = store.get(str(body.get("id") or ""))
            if not profile:
                return _err("还没有风格档案")
            prompt = str(profile.get("prompt") or "").strip()
            if not prompt:
                return _err("提示词为空，先提炼或手写一段再自检")
            try:
                count = max(1, min(5, int(body.get("count") or 2)))
            except (TypeError, ValueError):
                count = 2

            # 候选文本：优先用「差评样本」（本来就是有问题的文本），其次日志里改写过/命中过的
            groups = store.samples_grouped(str(profile.get("id") or ""))
            texts = [
                str(x.get("text") or "")
                for x in (groups.get("bad_ai") or []) + (groups.get("bad_offrole") or [])
            ]
            texts = [t for t in texts if 20 <= len(t) <= 600][:count]

            if len(texts) < count:
                entries = plugin.logs.recent(200)

                def pick(predicate) -> list[str]:
                    out: list[str] = []
                    for entry in reversed(entries):
                        if not predicate(entry):
                            continue
                        text = str(entry.get("text") or "").strip()
                        if 20 <= len(text) <= 600 and text not in out:
                            out.append(text)
                        if len(out) >= count:
                            break
                    return out

                for predicate in (
                    lambda e: bool(e.get("changed")),
                    lambda e: bool(e.get("hits")),
                    lambda e: True,
                ):
                    if len(texts) >= count:
                        break
                    texts += [t for t in pick(predicate) if t not in texts][: count - len(texts)]

            if not texts:
                return _err("没有可用文本：先在「观察日志」标几条差评，或正常聊几句")

            opts = plugin.options()
            persona = ""
            if opts.rewrite_persona:
                try:
                    persona = await plugin._persona_text()
                except Exception:
                    persona = ""
            provider = str(plugin.cfg("rewrite_provider_id", "") or "")

            # 直接对比重写结果：不受"判定为正常表达"影响
            from .core.rewriter import Rewriter

            def build(style: str) -> Rewriter:
                return Rewriter(
                    plugin.client,
                    extra_prompt=opts.rewrite_extra_prompt,
                    minimal_change=False,
                    enhance=opts.rewrite_enhance,
                    style_prompt=style,
                )

            rw_off = build("")
            rw_on = build(prompt)

            async def rewrite(rewriter, text: str):
                return await rewriter.run(
                    text,
                    [],
                    marked_sentences=[{"text": text}],
                    provider_id=provider,
                    timeout=float(opts.rewrite_timeout),
                    persona=persona,
                    default_provider_id=provider,
                    min_ratio=opts.min_len_ratio,
                    max_ratio=opts.max_len_ratio,
                )

            results = []
            skipped = 0
            for text in texts:
                try:
                    off = await rewrite(rw_off, text)
                    off_err = ""
                except Exception as exc:  # noqa: BLE001
                    off = None
                    off_err = str(exc)
                try:
                    on = await rewrite(rw_on, text)
                    on_err = ""
                except Exception as exc:  # noqa: BLE001
                    on = None
                    on_err = str(exc)

                off_ok = bool(off and off.text)
                on_ok = bool(on and on.text)
                if not off_ok:
                    off_err = off_err or (getattr(off, "rejected", "") or "未返回结果")
                if not on_ok:
                    on_err = on_err or (getattr(on, "rejected", "") or "未返回结果")
                if not (off_ok and on_ok):
                    skipped += 1
                results.append(
                    {
                        "text": text,
                        "off": (off.text if off_ok else text),
                        "on": (on.text if on_ok else text),
                        "off_ok": off_ok,
                        "on_ok": on_ok,
                        "off_note": "" if off_ok else ("没通过校验，已回退原文：" + str(off_err)[:120]),
                        "on_note": "" if on_ok else ("没通过校验，已回退原文：" + str(on_err)[:120]),
                    }
                )
            return _ok(
                {
                    "results": results,
                    "total": len(results),
                    "skipped": skipped,
                    "mode": "compare_only",
                }
            )

        if action == "export":
            return _ok({"payload": store.export_payload()})
        if action == "import":
            store.import_payload(body.get("data") or {})
            return _ok({"imported": True, "summary": store.summary()})
        return _err(f"未知操作：{action}")
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[fish_guard] style 失败：{exc}")
        return _err(f"操作失败：{exc}")


# ---------------------------------------------------------------- 存档
async def api_archives(plugin, **kwargs):
    """GET 列表；POST 保存 / 应用 / 覆写 / 删除 / 导出 / 导入。"""
    store: ArchiveStore = plugin.archives
    if request is None or request.method == "GET":
        return _ok({"slots": store.list(), "last_applied": store.last_applied()})

    body = await _body()
    action = str(body.get("action") or "").strip()

    def current_settings() -> dict:
        return {key: plugin.cfg(key, None) for key in ARCHIVED_SETTINGS}

    def current_style() -> dict:
        try:
            return plugin.style.export_payload()
        except Exception:
            return {"profiles": [], "active": ""}

    try:
        if action == "list":
            return _ok({"slots": store.list(), "last_applied": store.last_applied()})
        if action == "save":
            lexicons = plugin.store._raw()
            settings = current_settings()
            # 手动存档也查重：和已有手动/备份存档完全一致就提示，不再新建
            same = store.find_same(lexicons, settings)
            if same is not None:
                return _ok(
                    {
                        "duplicate": True,
                        "duplicate_name": same["name"],
                        "slots": store.list(),
                    }
                )
            name = str(body.get("name") or "").strip()
            if not name:
                name = time.strftime("%Y-%m-%d %H:%M", time.localtime())
            slot = store.save(name, lexicons, settings, style=current_style())
            return _ok({"slot": slot, "duplicate": False, "slots": store.list()})
        if action == "rename":
            ok = store.rename(str(body.get("id") or ""), str(body.get("name") or ""))
            return _ok({"renamed": ok, "slots": store.list()})
        if action == "apply":
            slot_id = str(body.get("id") or "")
            data = store.load(slot_id)
            if not data:
                return _err("找不到这个存档")
            if slot_id == LIVE_SLOT_ID:
                return _err("实时自动存档始终等于当前设置，不需要应用")
            settings = current_settings()
            if store.same_as(data, plugin.store._raw(), settings):
                return _ok({"applied": False, "same": True, "slots": store.list()})
            # 先把"当前未保存的设置"备份下来（已有完全相同的就跳过）
            try:
                backup = store.save_backup(
                    plugin.store._raw(), settings, force=bool(body.get("force_backup"))
                )
            except BackupLimitReached as exc:
                return _ok(
                    {
                        "applied": False,
                        "needs_backup_confirm": True,
                        "oldest_backup": exc.oldest.get("name") or exc.oldest.get("id"),
                        "backup_limit": 20,
                        "slots": store.list(),
                    }
                )
            plugin.store.import_data(data.get("lexicons") or {})
            if isinstance(data.get("style"), dict) and data["style"].get("profiles") is not None:
                try:
                    plugin.style.import_payload(data["style"])
                except Exception:
                    pass
            applied = data.get("settings") or {}
            if isinstance(applied, dict) and applied:
                plugin.config.update(applied)
                try:
                    plugin.config.save_config()
                except Exception:
                    pass
            store._set_last_applied(slot_id)
            plugin.autosave()
            return _ok(
                {
                    "applied": True,
                    "same": False,
                    "backup": backup,
                    "lexicons": plugin.store.snapshot(),
                    "slots": store.list(),
                    "last_applied": slot_id,
                }
            )
        if action == "overwrite":
            slot_id = str(body.get("id") or "")
            if slot_id == LIVE_SLOT_ID:
                return _err("实时自动存档会自动跟进，不需要覆写")
            ok = store.overwrite(slot_id, plugin.store._raw(), current_settings())
            return _ok({"overwritten": ok, "slots": store.list()})
        if action == "delete":
            ok = store.delete(str(body.get("id") or ""))
            return _ok({"deleted": ok, "slots": store.list()})
        if action == "export":
            data = store.load(str(body.get("id") or ""))
            if not data:
                return _err("找不到这个存档")
            return _ok({"payload": data})
        if action == "export_current":
            return _ok(
                {
                    "payload": {
                        "name": str(body.get("name") or "当前配置 " + time.strftime("%m-%d %H:%M")),
                        "created_at": time.strftime("%Y-%m-%d %H:%M", time.localtime()),
                        "version": 3,
                        "lexicons": plugin.store._raw(),
                        "settings": current_settings(),
                        "style": current_style(),
                    }
                }
            )
        if action == "import":
            clean = store.normalize_import(body.get("data") or {})
            try:
                store.save_backup(
                    plugin.store._raw(), current_settings(), force=bool(body.get("force_backup"))
                )
            except BackupLimitReached as exc:
                return _ok(
                    {
                        "imported": False,
                        "needs_backup_confirm": True,
                        "oldest_backup": exc.oldest.get("name") or exc.oldest.get("id"),
                        "backup_limit": 20,
                        "slots": store.list(),
                    }
                )
            plugin.store.import_data(clean["lexicons"])
            if clean.get("settings"):
                plugin.config.update(clean["settings"])
                try:
                    plugin.config.save_config()
                except Exception:
                    pass
            plugin.autosave()
            return _ok({"imported": True, "lexicons": plugin.store.snapshot(), "slots": store.list()})
        return _err(f"未知操作：{action}")
    except ValueError as exc:
        return _err(str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[fish_guard] archives 失败：{exc}")
        return _err(f"操作失败：{exc}")


ROUTES = (
    ("/{plugin}/state", api_state, ["GET"], "鱼言鱼语面板状态"),
    ("/{plugin}/settings", api_settings, ["POST"], "保存鱼言鱼语设置"),
    ("/{plugin}/lexicon", api_lexicon, ["POST"], "词库增删改"),
    ("/{plugin}/generate_examples", api_generate_examples, ["POST"], "批量生成示例用语"),
    ("/{plugin}/preview", api_preview, ["POST"], "试跑自检流程"),
    ("/{plugin}/logs", api_logs, ["GET", "POST"], "观察日志"),
    ("/{plugin}/stats", api_stats, ["GET"], "token 统计"),
    ("/{plugin}/style", api_style, ["GET", "POST"], "风格档案：反馈采集/提炼/导入导出"),
    ("/{plugin}/archives", api_archives, ["GET", "POST"], "存档：保存/应用/导出/导入"),
    ("/{plugin}/diagnostics", api_diagnostics, ["POST"], "诊断包"),
    ("/{plugin}/panel", api_panel, ["GET"], "面板页（可直接打开）"),
    ("/{plugin}/style.css", api_panel_style, ["GET"], "面板样式"),
    ("/{plugin}/app.js", api_panel_script, ["GET"], "面板脚本"),
)
