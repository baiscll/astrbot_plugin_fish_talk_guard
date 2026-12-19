"""告别鱼言鱼语 · 输出前自检测

在消息真正发出去之前自检一次：正则预筛（零成本）→ 判定模型（定不定罪）→ 重写模型（改回角色口吻）。
挂在 ``on_decorating_result`` 上，早于 T2I 与分段发送，所以改的是最终要发出去的文本。

安全边界（每条都对应一个踩过的坑）：
- 预筛没命中就完全不花钱
- 每轮最多重写 1 次，重写结果不再复检
- 判定/重写超时、报错、解析失败 → 直接发原文
- 观察模式下只记录不改写
- 只处理 LLM 产出的文本结果，命令回执、流式结果一律不碰
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

try:  # 正常环境都有；万一版本变动也不至于起不来
    from astrbot.core.message.components import Plain as _Plain
except Exception:  # pragma: no cover
    _Plain = None

from .core.examples import ExampleGenerator
from .core.llm import ModelClient
from .core.pipeline import Pipeline, RunOptions
from .core.archive import ARCHIVED_SETTINGS, ArchiveStore
from .core.style import StyleStore
from .core.blacklist import match_blacklist
from .core.store import LexiconStore, LogStore, StatsStore

PLUGIN_NAME = "astrbot_plugin_fish_talk_guard"
#: 插件代码与只读资源所在目录（tone_table.json / _conf_schema.json / pages/）
PLUGIN_DIR = Path(os.path.dirname(os.path.abspath(__file__)))
#: 运行期数据目录（词库 / 日志 / 统计 / 风格档案 / 存档）。由 __init__ 解析；
#: 测试可以在实例化前把它设成临时目录。None＝自动解析。
DATA_DIR: Path | None = None


def resolve_data_dir() -> Path:
    """运行期数据放在 AstrBot 的 data/plugin_data/<plugin_name>。

    不写插件自身目录：升级覆盖插件文件夹时不会连带用户数据一起被覆盖，也符合插件市场要求。
    """
    try:
        from astrbot.api.star import StarTools

        data_dir = Path(StarTools.get_data_dir(PLUGIN_NAME))
        data_dir.mkdir(parents=True, exist_ok=True)
        return data_dir
    except Exception:
        pass
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

        data_dir = Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME
        data_dir.mkdir(parents=True, exist_ok=True)
        return data_dir
    except Exception:
        # 最后兜底：插件目录（只用于测试/异常环境）
        return PLUGIN_DIR


def _migrate_legacy_data(data_dir: Path) -> None:
    """老版本把数据写在插件目录下：首次启动时复制到新目录（只搬一次，不覆盖已有文件）。"""
    try:
        if data_dir.resolve() == PLUGIN_DIR.resolve():
            return
        if (data_dir / "lexicons.json").exists():
            return
        if not (PLUGIN_DIR / "lexicons.json").exists():
            return
        for name in ("lexicons.json", "logs.json", "stats.json", "style.json"):
            src_file = PLUGIN_DIR / name
            dst = data_dir / name
            if src_file.is_file() and not dst.exists():
                shutil.copy2(src_file, dst)
        old_archives = PLUGIN_DIR / "archives"
        if old_archives.is_dir():
            new_archives = data_dir / "archives"
            new_archives.mkdir(parents=True, exist_ok=True)
            for item in old_archives.glob("*.json"):
                dst = new_archives / item.name
                if not dst.exists():
                    shutil.copy2(item, dst)
    except Exception as exc:  # noqa: BLE001 - 迁移失败不影响运行
        try:
            logger.warning(f"[fish_guard] 旧数据迁移失败（不影响使用）：{exc}")
        except Exception:
            pass


def _is_plain(component) -> bool:
    """判断是不是"纯文本组件"。

    不能只看有没有 ``.text`` 属性：``Reply``（群聊引用回复）也有一个废弃的 ``text`` 字段，
    早期版本把它当成 Plain，结果把整段回复写进了 Reply.text、真正的 Plain 被清空，
    群里看到的是一条空消息（后台却显示"已改写"）。
    """
    if _Plain is not None:
        return isinstance(component, _Plain)
    return type(component).__name__ == "Plain"

#: on_decorating_result 的执行顺序（AstrBot 里 priority 越大越先跑）
#: style_guard -350000 / scene_mode -350001 都排在我们前面，这里取更小的值，保证最后出手。
DECORATE_PRIORITY = -350500


@register(
    PLUGIN_NAME,
    "local",
    "发送前自检测：正则预筛 → 模型判定 → 模型重写（每轮最多一次）",
    "0.1.0",
)
class FishTalkGuard(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config if config is not None else {}
        global DATA_DIR
        if DATA_DIR is None:
            DATA_DIR = resolve_data_dir()
        self.data_dir = Path(DATA_DIR)
        _migrate_legacy_data(self.data_dir)
        self.store = LexiconStore(self.data_dir)
        self.logs = LogStore(self.data_dir)
        self.stats = StatsStore(self.data_dir)
        self.archives = ArchiveStore(self.data_dir)
        self.style = StyleStore(self.data_dir)
        self.client = ModelClient(
            context,
            fallback_ids=self._fallback_ids(),
            logger=logger,
        )
        self.pipeline = Pipeline(
            store=self.store,
            logs=self.logs,
            stats=self.stats,
            client=self.client,
            logger=logger,
        )
        self.examples = ExampleGenerator(self.client, self.store)
        self._register_web_apis()
        snap = self.store.snapshot()
        logger.info(
            "[fish_guard] 已加载：禁止词 %s 条 / 正向词 %s 条 / 鱼言鱼语 %s 条，观察模式=%s",
            len(snap["forbidden"]["items"]),
            len(snap["positive"]["items"]),
            len(snap["fish"]["items"]),
            self.cfg("observe_only", True),
        )

    # ---------------- 配置 ----------------
    def cfg(self, key: str, default=None):
        try:
            value = self.config.get(key, default)
        except AttributeError:
            return default
        return default if value is None else value

    def _fallback_ids(self) -> list[str]:
        raw = self.cfg("fallback_provider_ids", "")
        if isinstance(raw, (list, tuple)):
            return [str(x).strip() for x in raw if str(x).strip()]
        return [part.strip() for part in str(raw or "").replace("，", ",").split(",") if part.strip()]

    def options(self) -> RunOptions:
        opts = RunOptions.from_config(dict(self.config) if self.config else {})
        # 风格档案：空串＝不注入（没有档案 / 停用 / 提示词为空）
        try:
            opts.style_prompt = self.style.active_prompt()
        except Exception:
            opts.style_prompt = ""
        # 兜底列表可能被面板改过，这里同步一次
        self.client.fallback_ids = self._fallback_ids()
        return opts

    def _is_blacklisted(self, event) -> bool:
        """黑名单：命中的会话/用户直接放行，不做任何判断与改写。"""
        return match_blacklist(
            str(self.cfg("blacklist", "") or ""),
            [
                getattr(event, "unified_msg_origin", ""),
                getattr(event, "session_id", ""),
                getattr(event, "sender_id", ""),
                getattr(event, "group_id", ""),
            ],
        ) is not None

    def autosave(self) -> None:
        """实时自动存档：改完词库/设置后把它覆盖成最新状态。"""
        try:
            settings = {key: self.cfg(key, None) for key in ARCHIVED_SETTINGS}
            self.archives.save_live(self.store._raw(), settings, self.style.export_payload())
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[fish_guard] 自动存档失败：{exc}")

    async def _persona_text(self) -> str:
        """取当前人设的摘要给模型看（截断 600 字，5 分钟缓存，别每次调用都去读）。"""
        import time

        cached = getattr(self, "_persona_cache", None)
        if cached and time.time() - cached[1] < 300:
            return cached[0]
        text = ""
        try:
            manager = getattr(self.context, "persona_manager", None)
            if manager is not None:
                persona = await manager.get_default_persona_v3()
                text = str(getattr(persona, "system_prompt", "") or "").strip()[:600]
        except Exception:
            text = ""
        self._persona_cache = (text, time.time())
        return text

    async def _current_provider_id(self, event: AstrMessageEvent) -> str:
        """用户没选模型时，回落到这条会话正在用的模型。"""
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        try:
            return str(await self.context.get_current_chat_provider_id(umo) or "")
        except Exception:
            try:
                provider = self.context.get_using_provider(umo or None)
                meta = provider.meta() if provider is not None else None
                return str(getattr(meta, "id", "") or "")
            except Exception:
                return ""

    # ---------------- 主钩子 ----------------
    @filter.on_decorating_result(priority=DECORATE_PRIORITY)
    async def decorate(self, event: AstrMessageEvent) -> None:
        opts = self.options()
        if not opts.enabled:
            return
        # 钩子可能对同一条消息重复触发：按文本去重（而不是按 event 一刀切）。
        # 原因：调用工具时一条回复会分几次发（先一句"我去查一下"，再发正式结果），
        # 如果按 event 布尔去重，第二条正式输出会被直接放过去——那恰恰是最需要检查的一条。
        text_key = ""
        try:
            res = event.get_result()
            plains = [c for c in (getattr(res, "chain", None) or []) if _is_plain(c)]
            text_key = "".join(str(getattr(c, "text", "") or "") for c in plains).strip()
        except Exception:
            text_key = ""
        seen = getattr(event, "_fish_guard_seen", None)
        if seen is None:
            seen = set()
            setattr(event, "_fish_guard_seen", seen)
        key = text_key[:200] or repr(id(event.get_result()))
        if key in seen:
            return
        seen.add(key)
        try:
            await self._process_event(event, opts)
        except Exception as exc:  # noqa: BLE001 - 任何异常都不能挡住消息
            logger.warning(f"[fish_guard] 处理失败，放行原文：{exc}")
        finally:
            # 改写后文本变了，把"改写后的文本"也记进去，防止重复触发时把它当成新消息再处理一次
            try:
                res = event.get_result()
                after = "".join(
                    str(getattr(c, "text", "") or "")
                    for c in (getattr(res, "chain", None) or [])
                    if _is_plain(c)
                ).strip()
                if after:
                    seen.add(after[:200])
            except Exception:
                pass

    async def _process_event(self, event: AstrMessageEvent, opts: RunOptions) -> None:
        result = event.get_result()
        if result is None:
            return

        content_type = getattr(result, "result_content_type", None)
        type_name = getattr(content_type, "name", "")
        # 只处理 LLM 产出的结果：命令回执（GENERAL_RESULT）、流式结果都不碰
        if type_name and type_name not in ("LLM_RESULT",):
            logger.debug(f"[fish_guard] 跳过非 LLM 结果：{type_name}")
            return
        if type_name == "STREAMING_RESULT":
            return

        # 多个 Plain 先合并到第一个，避免丢内容
        try:
            result.squash_plain()
        except Exception:
            pass

        plains = [comp for comp in (getattr(result, "chain", None) or []) if _is_plain(comp)]
        if not plains:
            return
        if self._is_blacklisted(event):
            return
        full = "".join(str(getattr(comp, "text", "") or "") for comp in plains).strip()
        if not full:
            return

        default_provider = await self._current_provider_id(event)
        # 这条回复是在回哪句话：让判定/重写知道语境，成本只有几十 token
        context_text = ""
        if opts.read_context:
            context_text = str(getattr(event, "message_str", "") or "").strip()[:200]
        # 角色人格摘要：判定"像不像这个人说的话"要靠它（截断，别把整份人设塞进每次调用）
        persona = ""
        if opts.judge_persona or opts.rewrite_persona:
            persona = await self._persona_text()
        # 全局判断按"轮"抽样：同一轮的第一条输出抽到后，后面的输出沿用同一决定
        turn_global = getattr(event, "_fish_guard_global_turn", None)
        if turn_global is None:
            turn_global = self.pipeline.pick_global_turn(opts)
            setattr(event, "_fish_guard_global_turn", turn_global)
        outcome = await self.pipeline.process(
            full,
            opts,
            context_text=context_text,
            persona=persona,
            default_provider_id=default_provider,
            source="hook",
        )
        if not outcome.changed:
            return

        plains[0].text = outcome.final_text
        for comp in plains[1:]:
            comp.text = ""
        logger.debug("[fish_guard] 已改写并写回消息链")

    # ---------------- Web API ----------------
    def _register_web_apis(self) -> None:
        try:
            from .api import ROUTES
        except Exception as exc:  # noqa: BLE001 - 面板挂了不影响主流程
            logger.warning(f"[fish_guard] 面板 API 未注册：{exc}")
            return
        for route, handler, methods, desc in ROUTES:
            try:
                self.context.register_web_api(
                    route.format(plugin=PLUGIN_NAME),
                    self._bind(handler),
                    list(methods),
                    desc,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[fish_guard] 注册 {route} 失败：{exc}")

    def _bind(self, handler):
        async def wrapper(**kwargs):
            return await handler(self, **kwargs)

        return wrapper
