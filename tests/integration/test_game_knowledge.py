import asyncio
from copy import copy
from functools import partial
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from astrbot.api.provider import LLMResponse, ProviderRequest
from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
from astrbot.core.astr_agent_run_util import run_agent
from astrbot.core.astr_main_agent import _apply_web_search_tools
from astrbot.core.message.message_event_result import MessageEventResult, ResultContentType
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.provider.register import llm_tools
from astrbot.core.star.star import star_map

from plugins.deepark_game_knowledge import main
from plugins.deepark_game_knowledge.catalog import Catalog, Entry
from plugins.deepark_topic_context.main import DeeparkTopicContext


class GameToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.scope = "qq:GroupMessage:42"
        self.manager = FunctionToolManager()
        self.native = {"platform_settings": {"id_whitelist": ["42"]}, "provider_settings": {
            "web_search": True, "websearch_provider": "tavily", "websearch_tavily_key": ["synthetic"]}}
        self.ctx = SimpleNamespace(get_config=lambda umo: self.native, get_llm_tool_manager=lambda: self.manager)
        self.cfg = {"enabled": True, "allowed_sessions": [self.scope]}
        self.game = main.GameKnowledge(self.ctx, self.cfg)
        self.addAsyncCleanup(self.game.terminate)
        self.game.catalog = Catalog(self.path / "game.db")
        self.game.catalog.publish("arknights_data", "sample", [Entry("甲 档案", "模拟资料", "synthetic")])
        self.tool = copy(llm_tools.get_func(main.TOOL))
        self.tool.handler_module_path = main.__name__
        self.tool.handler = partial(self.tool.handler, self.game)
        self.manager.func_list.append(self.tool)
        self.enterContext(patch.dict(star_map, {main.__name__: SimpleNamespace(name=main.NAME, activated=True)}))
        self.prefs = {}
        self.enterContext(patch.object(main.sp, "get_async", side_effect=lambda **kw: self.prefs.get(kw["key"], {})))
        self.perms = self.enterContext(patch.object(main.sp, "global_get", return_value={}))
        extras = {}
        self.event = SimpleNamespace(unified_msg_origin=self.scope, plugins_name=None,
                                     get_group_id=lambda: "42", get_platform_name=lambda: "aiocqhttp",
                                     is_admin=lambda: False, message_obj=SimpleNamespace(message_id="current"),
                                     set_extra=extras.__setitem__, get_extra=extras.get)

    async def test_topic_and_native_web_search_coexist(self):
        topic = DeeparkTopicContext(self.ctx, self.cfg)
        self.addAsyncCleanup(topic.terminate)
        state = topic.store.get(self.scope, time.monotonic())
        state.observe("seed", "speaker", "模拟话题", time.monotonic())
        state.apply(json.dumps({"messages": [{"id": "seed", "topic": "游戏", "relation": "main"}]}),
                    ["seed"], time.monotonic())
        self.event.set_extra("deepark_topic_observed", (state, state.epoch))
        request = ProviderRequest(system_prompt="persona", func_tool=self.manager.get_full_tool_set())
        await _apply_web_search_tools(self.event, request, self.ctx)
        await self.game.filter_request(self.event, request)
        await topic.inject(self.event, request)
        self.assertIn("模拟话题", request.system_prompt)
        self.assertIn("web_search_tavily", request.func_tool.names())
        tool = request.func_tool.get_tool(main.TOOL)
        self.assertEqual(set(tool.parameters["properties"]), {"game", "query"})
        context = ContextWrapper(context=SimpleNamespace(event=self.event, context=self.ctx))

        async def invoke():
            return [r async for r in FunctionToolExecutor.execute(tool, context, game="arknights", query="甲")]

        with patch("urllib.request.build_opener", side_effect=AssertionError("unexpected network")):
            results = await invoke()
        self.assertIn("模拟资料", results[0].content[0].text)
        topic.forget(self.scope, reset=True)
        self.assertTrue((await invoke())[0].isError)

    async def test_disabled_filter_does_not_change_shared_tools(self):
        shared = self.manager.get_full_tool_set()
        request = ProviderRequest(func_tool=shared)
        self.cfg["enabled"] = False
        await self.game.filter_request(self.event, request)
        self.assertNotIn(main.TOOL, request.func_tool.names())
        self.assertIn(main.TOOL, shared.names())
        other = ProviderRequest(func_tool=None)
        await self.game.filter_request(self.event, other)
        self.assertIsNone(other.func_tool)

    async def test_lookup_only_sends_answer(self):
        for buffered in (False, True):
            for wait in ("让我查一下甲的档案。", "让我查一下 甲的档案。", "让我查一下"):
                with self.subTest(buffered=buffered, wait=wait):
                    await self.check_lookup_reply(wait, buffered)

    async def check_lookup_reply(self, wait, buffered):
        inputs = []

        async def chat(**kwargs):
            inputs.append(str(kwargs["contexts"]))
            if len(inputs) == 1:
                return LLMResponse(role="assistant", completion_text=wait, tools_call_name=[main.TOOL],
                                   tools_call_args=[{"game": "arknights", "query": "甲 档案"}],
                                   tools_call_ids=["game-call"])
            return LLMResponse(role="assistant", completion_text="我再查一下…模拟回复")

        request = ProviderRequest(prompt="查询甲的档案", func_tool=self.manager.get_full_tool_set())
        await self.game.filter_request(self.event, request)
        self.assertIn("查完直接回答", request.system_prompt)
        self.assertNotIn("web_search_deepseek", request.system_prompt)
        provider = SimpleNamespace(provider_config={}, text_chat=chat)
        runner = ToolLoopAgentRunner()
        context = ContextWrapper(context=SimpleNamespace(event=self.event, context=self.ctx))
        hooks = BaseAgentRunHooks()
        hooks.on_agent_done = lambda ctx, resp: self.game.finish_reply(ctx.context.event, resp)
        await runner.reset(provider, request, context, FunctionToolExecutor(), hooks)
        event = self.event
        event.trace = Mock()
        event.get_platform_id = lambda: "qq"
        event.is_stopped = lambda: False
        event.get_result = lambda: event.get_extra("result")
        event.set_result = lambda result: event.set_extra("result", result)
        event.clear_result = lambda: event.set_result(None)
        sent = []
        async for _ in run_agent(runner, max_step=3, show_tool_use=False,
                                 buffer_intermediate_messages=buffered):
            await self.game.remove_lookup_preamble(event)
            if event.get_result():
                sent.append(event.get_result().get_plain_text())
        self.assertEqual(sent, ["模拟回复"])
        self.assertEqual(len(inputs), 2)
        self.assertNotIn("模拟资料", inputs[0])
        self.assertIn("模拟资料", inputs[1])
        self.assertIn("synthetic", inputs[1])

    async def test_merged_wait_messages_preserve_answer_and_following_components(self):
        self.event.set_extra(main.REPLY_MODE, "final")
        result = MessageEventResult(result_content_type=ResultContentType.LLM_RESULT)
        result.message("让我查一下 甲的档案。").message("我再搜一下公告。")
        result.message("让我查一下...甲的档案如下。").message("资料来源")
        self.event.get_result = lambda: result
        await self.game.remove_lookup_preamble(self.event)
        self.assertEqual(result.get_plain_text(), "甲的档案如下。 资料来源")

    async def test_wait_message_does_not_replace_unrelated_results(self):
        request = ProviderRequest(func_tool=self.manager.get_full_tool_set())
        await self.game.filter_request(self.event, request)
        result = MessageEventResult().message("让我查一下")
        self.event.get_result = lambda: result
        self.event.clear_result = Mock()
        await self.game.remove_lookup_preamble(self.event)
        self.event.clear_result.assert_not_called()
        result.result_content_type = ResultContentType.LLM_RESULT
        await self.game.remove_lookup_preamble(self.event)
        self.event.clear_result.assert_called_once()
        self.event.clear_result.reset_mock()
        self.cfg["enabled"] = False
        await self.game.filter_request(self.event, request)
        await self.game.remove_lookup_preamble(self.event)
        self.event.clear_result.assert_not_called()

    async def test_game_prompt_respects_available_search_and_preserves_unrelated_text(self):
        request = ProviderRequest(system_prompt="persona", func_tool=self.manager.get_full_tool_set())
        self.native["provider_settings"]["websearch_provider"] = "deepseek"
        await _apply_web_search_tools(self.event, request, self.ctx)
        await self.game.filter_request(self.event, request)
        self.assertIn("本地资料无匹配", request.system_prompt)
        self.assertIn("web_search_deepseek", request.system_prompt)
        result = MessageEventResult(result_content_type=ResultContentType.LLM_RESULT).message("让我查一下。")
        self.event.get_result = lambda: result
        self.event.clear_result = Mock()
        await self.game.finish_reply(self.event, LLMResponse(role="assistant", completion_text="让我查一下。"))
        await self.game.remove_lookup_preamble(self.event)
        self.event.clear_result.assert_not_called()
        self.assertEqual(result.get_plain_text(), "让我查一下。")
        await self.game.lookup(self.event, "arknights", "甲")
        result.chain[0].text = "台词是“让我查一下”。"
        await self.game.remove_lookup_preamble(self.event)
        self.assertEqual(result.get_plain_text(), "台词是“让我查一下”。")
        self.event.clear_result.assert_not_called()

    async def test_permissions_before_and_after_local_read(self):
        async def query():
            return await self.game.lookup(self.event, "arknights", "甲")

        self.assertIn("模拟资料", await query())
        self.prefs["session_plugin_config"] = {self.scope: {"disabled_plugins": [main.NAME]}}
        self.assertNotIn("模拟资料", await query())
        self.prefs.clear()
        self.perms.return_value = {"_default": {main.TOOL: "admin"}}
        self.assertNotIn("模拟资料", await query())
        self.perms.return_value = {}
        self.native["platform_settings"]["id_whitelist"] = []
        self.assertNotIn("模拟资料", await query())
        self.native["platform_settings"]["id_whitelist"] = ["42"]
        self.tool.active = False
        self.assertNotIn("模拟资料", await query())
        self.tool.active = True

        def withdraw(*args):
            self.prefs["session_service_config"] = {"session_enabled": False}
            return "模拟资料"

        with patch.object(self.game.catalog, "search", side_effect=withdraw) as search:
            self.assertNotIn("模拟资料", await query())
            search.assert_called_once()

    async def test_revocation_during_final_permission_read(self):
        for key, cache_key in (
            ("tool_permissions", ("global", "global", "tool_permissions")),
            ("session_plugin_config", ("umo", self.scope, "session_plugin_config")),
            ("session_service_config", ("umo", self.scope, "session_service_config")),
        ):
            with self.subTest(key=key), patch.dict(main.sp._cache, {cache_key: {}}):
                pending = asyncio.Event()
                resume = asyncio.Event()
                reads = 0

                async def read(**kw):
                    nonlocal reads
                    if kw["key"] == "session_service_config":
                        reads += 1
                        if reads == 2:
                            pending.set()
                            await resume.wait()
                    return {}

                with patch.object(main.sp, "get_async", side_effect=read):
                    task = asyncio.create_task(self.game.lookup(self.event, "arknights", "甲"))
                    try:
                        await asyncio.wait_for(pending.wait(), timeout=3)
                        # 模拟 SDK 在数据库写入前替换缓存，撤销后恢复也必须丢弃旧查询。
                        with main.sp._cache_lock:
                            main.sp._cache[cache_key] = {
                                "tool_permissions": {"_default": {main.TOOL: "admin"}},
                                "session_plugin_config": {self.scope: {"disabled_plugins": [main.NAME]}},
                                "session_service_config": {"session_enabled": False},
                            }[key]
                            if key == "session_service_config":
                                main.sp._cache[cache_key] = {}
                    finally:
                        resume.set()
                    self.assertIn("无游戏资料查询权限", await task)
                    with main.sp._cache_lock:
                        main.sp._cache[cache_key] = {}
                    self.assertIn("模拟资料", await self.game.lookup(self.event, "arknights", "甲"))

    async def test_reauthorization_during_search_does_not_revalidate_old_request(self):
        key = ("global", "global", "tool_permissions")

        def search(*args):
            with main.sp._cache_lock:
                main.sp._cache[key] = {"_default": {main.TOOL: "admin"}}
                main.sp._cache[key] = {}
            return "模拟资料"

        with patch.dict(main.sp._cache, {key: {}}), patch.object(self.game.catalog, "search", search):
            self.assertIn("无游戏资料查询权限", await self.game.lookup(self.event, "arknights", "甲"))

    async def test_scheduler_is_opt_in_and_stops(self):
        instance = main.GameKnowledge(self.ctx, {"enabled": False})
        self.addAsyncCleanup(instance.terminate)
        with patch.object(main.StarTools, "get_data_dir", return_value=self.path) as path:
            await instance.initialize()
            path.assert_not_called()
            instance.config.update(self.cfg)
            loop = asyncio.get_running_loop()
            ran = asyncio.Event()
            sync = Mock(side_effect=lambda *args: loop.call_soon_threadsafe(ran.set))
            with patch.object(main, "refresh", sync):
                await instance.initialize()
                await instance.initialize()
                await asyncio.wait_for(ran.wait(), timeout=3)
                await instance.terminate()
                self.assertTrue(instance.task.done())
                self.assertTrue(instance.stop.is_set())
                sync.assert_called_once()
