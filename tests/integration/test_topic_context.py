"""Real SDK models, fake event transport/provider; never connect to QQ or models."""
import asyncio
import base64
import json
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch
from astrbot.api.provider import ProviderRequest, LLMResponse
from astrbot.core.message.components import At, Image, Plain
from plugins.deepark_topic_context.main import DeeparkTopicContext
from plugins.deepark_topic_context.core import ProbeSchedule, TopicStore
from plugins.deepark_companion.main import DeeparkCompanion
from tests.integration import test_adapter as companion_fixture


class TopicAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scope='qq:GroupMessage:42'
        self.bot=DeeparkTopicContext.__new__(DeeparkTopicContext)
        self.bot.config={'enabled':True,'allowed_sessions':[self.scope],'classifier_provider_id':'fake'}
        self.bot.store=TopicStore(); self.bot.inflight=set()
        self.bot.deferred = {}
        self.bot.image_probes = ProbeSchedule()
        self.bot.image_slots = asyncio.Semaphore(2)
        self.addAsyncCleanup(self.bot.terminate)
        self.bot.probes=ProbeSchedule(); self.bot.semaphore=asyncio.Semaphore(2)
        self.native={'platform_settings':{'id_whitelist':['42']},'plugin_set':['*']}
        self.prefs={}
        async def classify(**kw):
            payload=json.loads(kw['prompt'])
            return LLMResponse(role='assistant',completion_text=json.dumps({'messages':[
                {'id':m['id'],'topic':'synthetic game','relation':'main'} for m in payload['messages']]}))
        self.provider=AsyncMock(side_effect=classify)
        self.bot.context=types.SimpleNamespace(get_config=lambda _:self.native,llm_generate=self.provider)
        async def read(**kw):return self.prefs.get(kw['key'],{})
        self.mock=patch('plugins.deepark_topic_context.main.sp.get_async',read)
        self.mock.start();self.addCleanup(self.mock.stop)

    async def observe_now(self, event):
        await self.bot.observe(event)
        if entry := self.bot.deferred.get(self.scope):
            await asyncio.wait_for(entry[2], timeout=1)

    def event(self,mid='1',text='synthetic game question',addressed=False):
        extra={}
        return types.SimpleNamespace(should_call_llm=Mock(),unified_msg_origin=self.scope,get_group_id=lambda:'42',
            get_platform_name=lambda:'aiocqhttp',plugins_name=None,get_sender_id=lambda:'user1',
            get_self_id=lambda:'bot',is_at_or_wake_command=addressed,is_admin=lambda:True,
            message_obj=types.SimpleNamespace(message_id=mid,message=[Plain(text=text)]+([At(qq='bot')] if addressed else [])),
            set_extra=lambda k,v:extra.update({k:v}),get_extra=lambda k,d=None:extra.get(k,d))

    def attach_image(self, event):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as image:
            image.write(base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aC7sAAAAASUVORK5CYII="
            ))
        self.addCleanup(Path(image.name).unlink)
        event.message_obj.message.append(Image.fromFileSystem(image.name))
        return image.name

    async def test_image_description_enters_aside_and_addressed_context(self):
        self.bot.config["image_provider_id"] = "fake-vision"
        self.bot.context.llm_generate = AsyncMock(side_effect=[
            LLMResponse(role="assistant", completion_text=json.dumps({"messages": [
                {"id": "game", "topic": "game", "relation": "main"},
            ]})),
            LLMResponse(role="assistant", completion_text=json.dumps({
                "description": "海报写着「周末茶会」，下方画了一壶茶。"
            }, ensure_ascii=False)),
            LLMResponse(role="assistant", completion_text=json.dumps({"messages": [
                {"id": "poster", "topic": "tea", "relation": "aside"},
            ]})),
        ])
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            await self.observe_now(self.event("game", "讨论这周游戏更新"))
            clock.monotonic.return_value = 10
            poster = self.event("poster", "")
            path = self.attach_image(poster)
            await self.observe_now(poster)
            calls = self.bot.context.llm_generate.await_args_list
            self.assertEqual(calls[1].kwargs["chat_provider_id"], "fake-vision")
            self.assertEqual(calls[1].kwargs["image_urls"], [str(Path(path).resolve())])
            classifier = calls[2].kwargs
            self.assertNotIn("image_urls", classifier)
            row = json.loads(classifier["prompt"])["messages"][0]
            self.assertEqual(row["text"], "[图片内容] 海报写着「周末茶会」，下方画了一壶茶。")
            clock.monotonic.return_value = 11
            question = self.event("question", "茶会是什么？", addressed=True)
            await self.observe_now(question)
            snapshot = await self.bot.snapshot(question)
            self.assertEqual(snapshot["main_topic"], "game")
            self.assertEqual([m["relation"] for m in snapshot["messages"]],
                             ["main", "aside", "addressed"])
            req = ProviderRequest(system_prompt="persona")
            await self.bot.inject(question, req)
            self.assertIn("海报写着「周末茶会」", req.system_prompt)
            self.assertNotIn(path, req.system_prompt)

    async def test_sustained_image_topic_switches_at_existing_evidence_threshold(self):
        self.bot.config.update(image_provider_id="fake-vision", probes_per_hour=120)

        async def generate(**kwargs):
            if kwargs["chat_provider_id"] == "fake-vision":
                return LLMResponse(role="assistant", completion_text='{"description":"周末茶会的活动海报"}')
            rows = json.loads(kwargs["prompt"])["messages"]
            return LLMResponse(role="assistant", completion_text=json.dumps({"messages": [
                {"id": row["id"], "topic": "game" if row["id"] == "seed" else "tea",
                 "relation": "main" if row["id"] == "seed" else "candidate"}
                for row in rows
            ]}))

        self.provider.side_effect = generate
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            await self.observe_now(self.event("seed", "游戏更新"))
            for i in range(1, 4):
                clock.monotonic.return_value = i * 10
                event = self.event(f"tea-{i}", "一起去吗？" if i == 3 else "")
                event.get_sender_id = lambda i=i: f"user-{i % 2}"
                self.attach_image(event)
                await self.observe_now(event)
                snapshot = await self.bot.snapshot(event)
                self.assertEqual(snapshot["main_topic"], "tea" if i == 3 else "game")
        self.assertEqual(snapshot["messages"][-1]["text"], "一起去吗？\n[图片内容] 周末茶会的活动海报")

    async def test_image_mention_preserves_tools_with_and_without_topic_history(self):
        from astrbot.core.agent.tool import FunctionTool, ToolSet

        self.bot.config.update(image_provider_id="fake-vision", classifier_provider_id="")
        self.provider.return_value = LLMResponse(role="assistant", completion_text='{"description":"一张路线图"}')
        self.provider.side_effect = None
        event = self.event("map", "", addressed=True)
        path = self.attach_image(event)
        await self.observe_now(event)
        tool = FunctionTool(
            name="recall_long_term_memory", description="Synthetic recall",
            parameters={"type": "object", "properties": {}},
        )
        tools = ToolSet(tools=[tool])
        request = ProviderRequest(system_prompt="persona", image_urls=[path], func_tool=tools)
        await self.bot.inject(event, request)
        self.assertIs(request.func_tool, tools)
        self.assertEqual(request.image_urls, [path])
        self.assertEqual(request.system_prompt, "persona")
        self.assertEqual((await self.bot.snapshot(event))["messages"][0]["text"], "[图片内容] 一张路线图")

        await self.observe_now(self.event("context", "稍后补充的出发时间"))
        request = ProviderRequest(system_prompt="persona", image_urls=[path], func_tool=tools)
        await self.bot.inject(event, request)
        data = json.loads(request.system_prompt.split("TOPIC_DATA_JSON:\n")[1])
        self.assertEqual(data["current_image_message_id"], "map")
        self.assertEqual([m["id"] for m in data["messages"]], ["map", "context"])
        self.assertEqual(data["messages"][0]["relation"], "addressed")
        self.assertEqual(request.func_tool.names(), tools.names())

    async def test_disabled_image_provider_leaves_image_only_and_text_paths_as_before(self):
        image = self.event("image", "")
        self.attach_image(image)
        await self.observe_now(image)
        self.provider.assert_not_awaited()
        mixed = self.event("mixed", "caption")
        self.attach_image(mixed)
        await self.observe_now(mixed)
        self.provider.assert_awaited_once()
        call = self.provider.await_args.kwargs
        self.assertNotIn("image_urls", call)
        self.assertEqual(json.loads(call["prompt"])["messages"][0]["text"], "caption")

    async def test_image_provider_failure_and_throttle_preserve_original_text(self):
        self.bot.config["image_provider_id"] = "fake-vision"
        classify = self.provider.side_effect

        async def generate(**kwargs):
            if kwargs["chat_provider_id"] == "fake-vision":
                raise RuntimeError("synthetic vision failure")
            return await classify(**kwargs)

        self.provider.side_effect = generate
        mixed = self.event("mixed", "original caption")
        self.attach_image(mixed)
        await self.observe_now(mixed)
        throttled = self.event("throttled", "next caption")
        self.attach_image(throttled)
        await self.observe_now(throttled)
        self.assertEqual([call.kwargs["chat_provider_id"] for call in self.provider.await_args_list],
                         ["fake-vision", "fake"])
        snapshot = await self.bot.snapshot(throttled)
        self.assertEqual([m["text"] for m in snapshot["messages"]], ["original caption", "next caption"])

    async def test_sensitive_and_unauthorized_images_stay_out_of_topic_context(self):
        self.bot.config["image_provider_id"] = "fake-vision"
        sensitive = self.event("sensitive", "密码：合成")
        self.attach_image(sensitive)
        await self.observe_now(sensitive)
        self.prefs["session_service_config"] = {"llm_enabled": False}
        image = self.event("image", "")
        self.attach_image(image)
        await self.observe_now(image)
        self.provider.assert_not_awaited()
        self.prefs.clear()
        self.provider.side_effect = None
        self.provider.return_value = LLMResponse(role="assistant", completion_text='{"description":"密码：合成"}')
        await self.observe_now(image)
        self.provider.assert_awaited_once()
        self.assertIsNone(await self.bot.snapshot(image))

    def companion_for_forget(self, memory_backend="local"):
        from plugins.deepark_companion.core import Store

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        companion = DeeparkCompanion.__new__(DeeparkCompanion)
        companion.config = {"enabled": True, "memory_backend": memory_backend}
        companion.context = self.bot.context
        companion.store = Store(Path(temp.name) / "test.db")
        self.addCleanup(companion.store.close)
        return companion

    async def run_companion_forget(self, companion, sender="user1"):
        text = "/deepark 忘记 全部"
        event = self.event("forget", text, addressed=True)
        event.get_sender_id = lambda: sender
        event.get_message_str = lambda: text
        event.plain_result = lambda content: content
        event.stop_event = Mock()
        await self.bot.observe(event)
        return [reply async for reply in companion.observe(event)]

    async def test_forget_during_image_recognition_cannot_restore_companion_history(self):
        self.bot.config["image_provider_id"] = "fake-vision"
        companion = self.companion_for_forget()
        companion.store.observe(self.scope, "user1", "earlier", "稍早的文字", time.time())
        started = asyncio.Event()
        resume = asyncio.Event()

        async def generate(**kwargs):
            started.set()
            await resume.wait()
            return LLMResponse(role="assistant", completion_text='{"description":"一张旧图"}')

        self.provider.side_effect = generate
        event = self.event("old", "旧消息", addressed=True)
        event.get_message_str = lambda: "旧消息"
        self.attach_image(event)

        async def dispatch():
            await self.bot.observe(event)
            async for _ in companion.observe(event):
                self.fail("Unexpected response from the companion listener")

        pending = asyncio.create_task(dispatch())
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            responses = await self.run_companion_forget(companion)
            self.assertTrue(responses)
            self.assertFalse(companion.store.history(self.scope, time.time()))
        finally:
            resume.set()
            await asyncio.wait_for(pending, timeout=1)
        self.provider.assert_awaited_once()
        self.assertNotIn(self.scope, self.bot.store.sessions)
        self.assertIsNone(event.get_extra("deepark_topic_image_text"))
        self.assertFalse(companion.store.history(self.scope, time.time()))
        event.should_call_llm.assert_called_with(True)

    async def test_livingmemory_redirect_preserves_another_members_pending_image(self):
        await self.observe_now(self.event("seed"))
        self.bot.config.update(image_provider_id="fake-vision", classifier_provider_id="")
        companion = self.companion_for_forget("livingmemory")
        started = asyncio.Event()
        resume = asyncio.Event()

        async def generate(**kwargs):
            started.set()
            await resume.wait()
            return LLMResponse(role="assistant", completion_text='{"description":"路线图"}')

        self.provider.side_effect = generate
        event = self.event("current", "怎么看这张图？", addressed=True)
        event.get_message_str = lambda: "怎么看这张图？"
        path = self.attach_image(event)
        pending = asyncio.create_task(self.bot.observe(event))
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            replies = await self.run_companion_forget(companion, sender="user2")
            self.assertIn("/lmem help", replies[0])
        finally:
            resume.set()
            await asyncio.wait_for(pending, timeout=1)

        async for _ in companion.observe(event):
            self.fail("Expected AstrBot to handle the addressed image")
        event.should_call_llm.assert_not_called()
        self.assertEqual((await self.bot.snapshot(event))["main_topic"], "synthetic game")
        self.assertEqual(event.get_extra("deepark_topic_image_text"), "[图片内容] 路线图")
        request = ProviderRequest(system_prompt="persona", image_urls=[path])
        await self.bot.inject(event, request)
        self.assertIn("TOPIC_DATA_JSON", request.system_prompt)
        reply = LLMResponse(role="assistant", completion_text="合成图片回复")
        await self.bot.guard_response(event, reply)
        self.assertEqual(reply.completion_text, "合成图片回复")

    async def test_later_text_is_classified_after_pending_image_in_arrival_order(self):
        from plugins.deepark_companion.core import Store

        self.bot.config["image_provider_id"] = "fake-vision"
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        companion = DeeparkCompanion.__new__(DeeparkCompanion)
        companion.config = {"enabled": True, "dry_run": True}
        companion.context = self.bot.context
        companion.store = Store(Path(temp.name) / "test.db")
        self.addCleanup(companion.store.close)
        started = asyncio.Event()
        resume = asyncio.Event()
        classified = []
        classify = self.provider.side_effect

        async def generate(**kwargs):
            if kwargs["chat_provider_id"] == "fake-vision":
                started.set()
                await resume.wait()
                return LLMResponse(role="assistant", completion_text='{"description":"路线图"}')
            classified.append(json.loads(kwargs["prompt"])["messages"])
            return await classify(**kwargs)

        self.provider.side_effect = generate
        first = self.event("first", "先来的配文")
        self.attach_image(first)
        later = self.event("later", "后来的文字")
        first.get_message_str = lambda: "先来的配文"
        later.get_message_str = lambda: "后来的文字"

        async def observe_companion(event):
            async for _ in companion.observe(event):
                self.fail("Unexpected response from the companion listener")

        async def dispatch_first():
            await self.bot.observe(first)
            await observe_companion(first)

        pending = asyncio.create_task(dispatch_first())
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            await self.observe_now(later)
            await observe_companion(later)
            snapshot = await self.bot.snapshot(later)
            self.assertEqual([m["id"] for m in snapshot["messages"]], ["first", "later"])
            self.assertFalse(classified)
        finally:
            resume.set()
            await asyncio.wait_for(pending, timeout=1)
        if entry := self.bot.deferred.get(self.scope):
            await asyncio.wait_for(entry[2], timeout=1)
        self.assertEqual([[m["id"] for m in batch] for batch in classified], [["first", "later"]])
        self.assertEqual(classified[0][0]["text"], "先来的配文\n[图片内容] 路线图")
        history = companion.store.history(self.scope, time.time())
        self.assertEqual([row["text"] for row in history], ["先来的配文", "后来的文字"])

    async def test_sdk_event_time_recovers_order_after_media_preprocessing(self):
        self.bot.config.update(image_provider_id="fake-vision", classifier_provider_id="")
        classify = self.provider.side_effect
        batches = []

        async def generate(**kwargs):
            if kwargs["chat_provider_id"] == "fake-vision":
                return LLMResponse(role="assistant", completion_text='{"description":"路线图"}')
            batches.append(json.loads(kwargs["prompt"])["messages"])
            return await classify(**kwargs)

        self.provider.side_effect = generate
        image = self.event("image", "先收到但预处理较慢的图片")
        later = self.event("later", "后收到但先进入监听器的文字")
        base = time.time()
        image.created_at, later.created_at = base - 2, base - 1
        self.attach_image(image)
        await self.observe_now(later)
        self.bot.config["classifier_provider_id"] = "fake"
        await self.observe_now(image)
        snapshot = await self.bot.snapshot(later)
        self.assertEqual([m["id"] for m in snapshot["messages"]], ["image", "later"])
        self.assertEqual([[m["id"] for m in batch] for batch in batches], [["image", "later"]])

    async def test_image_arriving_after_newer_classification_is_kept_as_background(self):
        self.bot.config["image_provider_id"] = "fake-vision"
        classify = self.provider.side_effect

        async def generate(**kwargs):
            if kwargs["chat_provider_id"] == "fake-vision":
                return LLMResponse(role="assistant", completion_text='{"description":"早先的海报"}')
            return await classify(**kwargs)

        self.provider.side_effect = generate
        earlier = self.event("image", "")
        later = self.event("later", "已分类的较新消息")
        base = time.time()
        earlier.created_at, later.created_at = base - 2, base - 1
        self.attach_image(earlier)
        await self.observe_now(later)
        await self.observe_now(earlier)
        data = await self.bot.snapshot(later)
        self.assertEqual([(m["id"], m["relation"]) for m in data["messages"]],
                         [("image", "aside"), ("later", "main")])
        self.assertIn("早先的海报", data["messages"][0]["text"])
        state = self.bot.store.sessions[self.scope]
        self.assertEqual(state.pending(), [])
        self.assertEqual([vote[3] for vote in state.votes], ["later"])

    async def test_disabling_topic_during_image_preserves_native_addressed_reply(self):
        from plugins.deepark_companion.core import Store

        self.bot.config["image_provider_id"] = "fake-vision"
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        companion = DeeparkCompanion.__new__(DeeparkCompanion)
        companion.config = {"enabled": True, "memory_backend": "local"}
        companion.context = self.bot.context
        companion.store = Store(Path(temp.name) / "test.db")
        self.addCleanup(companion.store.close)
        started = asyncio.Event()
        resume = asyncio.Event()

        async def generate(**kwargs):
            started.set()
            await resume.wait()
            return LLMResponse(role="assistant", completion_text='{"description":"迟到的识别结果"}')

        self.provider.side_effect = generate
        event = self.event("direct", "请看这张图", addressed=True)
        event.get_message_str = lambda: "请看这张图"
        path = self.attach_image(event)
        pending = asyncio.create_task(self.bot.observe(event))
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            self.bot.config["enabled"] = False
            await self.bot.observe(self.event("switch-off"))
        finally:
            resume.set()
            await asyncio.wait_for(pending, timeout=1)

        async for _ in companion.observe(event):
            self.fail("The companion must leave the request to the native flow")
        event.should_call_llm.assert_not_called()
        self.assertTrue(event.is_at_or_wake_command)
        request = ProviderRequest(system_prompt="persona", image_urls=[path])
        await self.bot.inject(event, request)
        self.assertEqual(request.system_prompt, "persona")
        self.assertEqual(request.image_urls, [path])
        self.assertIsNone(event.get_extra("deepark_topic_image_text"))
        self.assertEqual([r["text"] for r in companion.store.history(self.scope, time.time())],
                         ["请看这张图"])

    async def test_image_authorization_error_preserves_native_reply_unless_reset(self):
        from astrbot.core.agent.tool import FunctionTool, ToolSet

        self.bot.config.update(image_provider_id="fake-vision", classifier_provider_id="")
        companion = self.companion_for_forget()
        tool = FunctionTool(
            name="recall_long_term_memory", description="Synthetic recall",
            parameters={"type": "object", "properties": {}},
        )
        tools = ToolSet(tools=[tool])
        self.provider.side_effect = None
        self.provider.return_value = LLMResponse(
            role="assistant", completion_text='{"description":"不可使用的识别结果"}',
        )

        for reset_during_read in (False, True):
            with self.subTest(reset_during_read=reset_during_read):
                self.bot.image_probes = ProbeSchedule()
                event = self.event(f"image-{reset_during_read}", "请看这张图", addressed=True)
                event.get_message_str = lambda: "请看这张图"
                path = self.attach_image(event)

                checks = 0

                async def check(_event):
                    nonlocal checks
                    checks += 1
                    if checks == 1:
                        return True
                    if reset_during_read:
                        reset = self.event("reset", "/reset", addressed=True)
                        reset.set_extra("_clean_group_context_session", True)
                        await self.bot.clear_confirmed_group_reset(reset)
                    raise OSError("synthetic authorization read failure")

                with patch.object(self.bot, "allowed", side_effect=check) as allow:
                    await self.bot.observe(event)
                self.assertEqual(allow.await_count, 2)
                self.assertNotIn(self.scope, self.bot.store.sessions)
                self.assertIsNone(event.get_extra("deepark_topic_image_text"))

                async for _ in companion.observe(event):
                    self.fail("Expected the normal native reply flow")
                if reset_during_read:
                    event.should_call_llm.assert_called_with(True)
                else:
                    event.should_call_llm.assert_not_called()
                    self.assertTrue(event.is_at_or_wake_command)
                    request = ProviderRequest(system_prompt="persona", image_urls=[path], func_tool=tools)
                    await self.bot.inject(event, request)
                    self.assertIs(request.func_tool, tools)
                    self.assertEqual(request.image_urls, [path])
                    self.assertEqual(request.system_prompt, "persona")

    async def test_cancelled_image_releases_waiting_text_for_classification(self):
        self.bot.config["image_provider_id"] = "fake-vision"
        started = asyncio.Event()
        classify = self.provider.side_effect

        async def generate(**kwargs):
            if kwargs["chat_provider_id"] == "fake-vision":
                started.set()
                await asyncio.Future()
            return await classify(**kwargs)

        self.provider.side_effect = generate
        first = self.event("first", "")
        self.attach_image(first)
        later = self.event("later", "后来的文字")
        pending = asyncio.create_task(self.bot.observe(first))
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            await self.observe_now(later)
            self.assertEqual(self.provider.await_count, 1)
        finally:
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
        if entry := self.bot.deferred.get(self.scope):
            await asyncio.wait_for(entry[2], timeout=1)
        self.assertEqual(self.provider.await_count, 2)
        snapshot = await self.bot.snapshot(later)
        self.assertEqual([m["id"] for m in snapshot["messages"]], ["later"])

    async def test_observe_and_enrich_preserves_tool_history(self):
        await self.observe_now(self.event("prior"))
        e=self.event(); await self.observe_now(e)
        req=ProviderRequest(system_prompt='persona',contexts=[{'role':'user','content':'keep'}])
        await self.bot.inject(e,req)
        self.assertIn('synthetic game',req.system_prompt)
        self.assertEqual(req.contexts,[{'role':'user','content':'keep'}])
        self.assertEqual(self.provider.await_count,1)
        prompt=req.system_prompt; await self.bot.inject(e,req)
        self.assertEqual(req.system_prompt,prompt)
        second=ProviderRequest(system_prompt='persona')
        await self.bot.inject(e,second)
        self.assertIn('TOPIC_DATA_JSON',second.system_prompt)

    async def test_sensitive_text_stays_out_of_classification_and_later_replies(self):
        from plugins.deepark_companion.core import SENSITIVE as companion_filter, safe_text
        from plugins.deepark_topic_context.core import SENSITIVE as topic_filter

        self.assertEqual(topic_filter.pattern, companion_filter.pattern)
        self.assertEqual(topic_filter.flags, companion_filter.flags)

        for text in ("api_key: synthetic-only", "密码：模拟文本", "x" * 1001 + " Bearer synthetic-only-token"):
            self.assertIsNone(safe_text(text))
            await self.observe_now(self.event(text[:20], text))
        self.provider.assert_not_awaited()
        event = self.event("ordinary", "synthetic game question", addressed=True)
        await self.observe_now(event)
        self.provider.assert_awaited_once()
        payload = json.loads(self.provider.await_args.kwargs["prompt"])
        self.assertEqual([m["id"] for m in payload["messages"]], ["ordinary"])
        req = ProviderRequest(system_prompt="persona")
        await self.bot.inject(event, req)
        self.assertEqual(req.system_prompt, "persona")
        followup = self.event("next", "synthetic follow-up", addressed=True)
        await self.observe_now(followup)
        await self.bot.inject(followup, req)
        data = json.loads(req.system_prompt.split("TOPIC_DATA_JSON:\n")[1])
        self.assertEqual([m["id"] for m in data["messages"]], ["ordinary", "next"])

    async def test_classifies_throttled_burst_without_another_event(self):
        async def generate(**kwargs):
            rows = json.loads(kwargs["prompt"])["messages"]
            return LLMResponse(role="assistant", completion_text=json.dumps({
                "messages": [
                    {"id": m["id"], "topic": m["text"], "relation": "main"}
                    for m in rows
                ],
            }))

        self.provider.side_effect = generate
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            await self.observe_now(self.event("start", "game"))
            clock.monotonic.return_value = 2
            for i in range(4):
                event = self.event(str(i), "dinner")
                event.get_sender_id = lambda i=i: str(i % 2)
                await self.bot.observe(event)
            self.provider.assert_awaited_once()
            self.assertIn(self.scope, self.bot.deferred)
            ticks = iter((5, 9, 10))

            async def advance_clock(_delay):
                self.provider.assert_awaited_once()
                clock.monotonic.return_value = next(ticks)

            with patch("plugins.deepark_topic_context.main.asyncio.sleep", advance_clock):
                await asyncio.wait_for(self.bot.deferred[self.scope][2], timeout=1)
        self.assertEqual(self.provider.await_count, 2)
        self.assertEqual(self.bot.store.sessions[self.scope].topic, "dinner")

    async def test_deferred_classification_rechecks_session_permission(self):
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            await self.observe_now(self.event("seed"))
            clock.monotonic.return_value = 2
            await self.bot.observe(self.event("pending-a"))
            await self.bot.observe(self.event("pending-b"))
            task = self.bot.deferred[self.scope][2]
            self.prefs["session_service_config"] = {"llm_enabled": False}
            clock.monotonic.return_value = 10
            with patch("plugins.deepark_topic_context.main.asyncio.sleep", AsyncMock()):
                await asyncio.wait_for(task, timeout=1)
        self.provider.assert_awaited_once()
        self.assertNotIn(self.scope, self.bot.deferred)
        self.assertNotIn(self.scope, self.bot.store.sessions)

    async def test_forgetting_cancels_a_scheduled_probe(self):
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            await self.observe_now(self.event("seed"))
            clock.monotonic.return_value = 2
            await self.bot.observe(self.event("pending-a"))
            await self.bot.observe(self.event("pending-b"))
            task = self.bot.deferred[self.scope][2]
            await self.run_companion_forget(self.companion_for_forget())
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.provider.assert_awaited_once()
        self.assertNotIn(self.scope, self.bot.deferred)
        self.assertNotIn(self.scope, self.bot.store.sessions)

    async def test_disabled_and_revoked_authorization(self):
        e=self.event(); self.bot.config['enabled']=False
        await self.observe_now(e); self.provider.assert_not_awaited()
        self.bot.config['enabled']=True
        await self.observe_now(e)
        self.native['platform_settings']['id_whitelist']=[]
        req=ProviderRequest(system_prompt='persona'); await self.bot.inject(e,req)
        self.assertEqual(req.system_prompt,'persona')
        self.assertNotIn(self.scope,self.bot.store.sessions)

    async def test_unknown_group_private_and_service_disabled(self):
        e=self.event(); e.get_group_id=lambda:''
        await self.observe_now(e); self.provider.assert_not_awaited()
        e=self.event(); self.prefs['session_service_config']={'llm_enabled':False}
        await self.observe_now(e); self.provider.assert_not_awaited()
        self.prefs.clear(); self.bot.config['allowed_sessions']=[]
        await self.observe_now(e); self.provider.assert_not_awaited()

    async def test_explicit_mention_not_companion_wakeup(self):
        e=self.event(addressed=True); await self.observe_now(e)
        e.is_at_or_wake_command=True
        data=await self.bot.snapshot(e)
        self.assertEqual(data['addressed_id'],'1')
        e=self.event('2'); await self.observe_now(e)
        e.is_at_or_wake_command=True
        self.assertIsNone((await self.bot.snapshot(e))['addressed_id'])

    async def test_timeout_and_invalid_response_retry_within_budget(self):
        generate = self.provider.side_effect
        attempts = 0

        async def classify(**kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise asyncio.TimeoutError()
            if attempts == 2:
                return LLMResponse(role="assistant", completion_text="invalid JSON")
            return await generate(**kwargs)

        self.provider.side_effect = classify
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            ticks = iter((5, 10, 15, 20))

            async def advance_clock(_delay):
                clock.monotonic.return_value = next(ticks)

            with patch("plugins.deepark_topic_context.main.asyncio.sleep", advance_clock):
                await self.observe_now(self.event())
        self.assertEqual(attempts, 3)
        self.assertEqual([at for at, _ in self.bot.probes.calls], [0, 10, 20])
        self.assertEqual(self.bot.store.sessions[self.scope].topic, "synthetic game")

    async def test_retry_stops_after_pending_evidence_expires(self):
        self.provider.side_effect = asyncio.TimeoutError
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            ticks = iter((5, 121))

            async def advance_clock(_delay):
                clock.monotonic.return_value = next(ticks)

            with patch("plugins.deepark_topic_context.main.asyncio.sleep", advance_clock):
                await self.observe_now(self.event())
        self.provider.assert_awaited_once()
        self.assertNotIn(self.scope, self.bot.deferred)

    async def test_revoke_during_provider_call(self):
        async def revoke(**kw):
            self.bot.config['enabled']=False
            return LLMResponse(role='assistant',completion_text='{"messages":[]}')
        self.provider.side_effect=revoke
        await self.observe_now(self.event())
        self.assertNotIn(self.scope,self.bot.store.sessions)

    async def test_forget_during_provider_call_cannot_restore_state(self):
        async def forget(**kw):
            self.bot.store.forget(self.scope)
            return LLMResponse(role='assistant',completion_text='{"messages":[{"id":"1","topic":"x","relation":"main"}]}')
        self.provider.side_effect=forget
        await self.observe_now(self.event())
        self.assertNotIn(self.scope,self.bot.store.sessions)

    async def test_duplicate_throttle_and_global_budget(self):
        e=self.event(); await self.observe_now(e); await self.observe_now(e)
        await self.observe_now(self.event('2'))
        self.assertEqual(self.provider.await_count,1)
        # Additional scopes share the same three-call burst.
        now = time.monotonic()
        self.assertTrue(self.bot.probes.reserve("other1",now))
        self.assertTrue(self.bot.probes.reserve("other2",now))
        self.bot.store.forget(self.scope)
        await self.observe_now(self.event('3'))
        self.assertEqual(self.provider.await_count,1)

    async def test_busy_provider_keeps_waiting_group_priority_without_charging_it(self):
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 0
            for group in ("a", "b", "c"):
                self.assertTrue(self.bot.probes.reserve(group, 0))
            clock.monotonic.return_value = 20
            async with self.bot.semaphore, self.bot.semaphore:
                await self.observe_now(self.event())
                self.provider.assert_not_awaited()
        self.assertFalse(self.bot.probes.reserve("newer", 30))
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 30.1
            await self.observe_now(self.event("2"))
        self.provider.assert_awaited_once()

    async def test_forgetting_command_purges_topic(self):
        await self.observe_now(self.event())
        await self.run_companion_forget(self.companion_for_forget())
        self.assertNotIn(self.scope,self.bot.store.sessions)

    async def test_failed_local_forget_preserves_topic(self):
        await self.observe_now(self.event("seed"))
        companion = self.companion_for_forget()
        state = self.bot.store.sessions[self.scope]
        with patch.object(companion.store, "forget", side_effect=OSError("synthetic write failure")):
            with self.assertRaisesRegex(OSError, "synthetic write failure"):
                await self.run_companion_forget(companion)
        self.assertIs(self.bot.store.sessions[self.scope], state)
        self.assertFalse(self.bot.store.reset_times)

    def activate_lmem_command(self, event, name):
        from astrbot.core.star.filter.command import CommandFilter
        from astrbot.core.star.filter.permission import PermissionType, PermissionTypeFilter
        from astrbot.core.star.star_handler import EventType, StarHandlerMetadata

        async def reset(star, event):
            pass

        async def forget(star, event, doc_id: int):
            pass

        callback = forget if name == "forget" else reset
        module = "data.plugins.astrbot_plugin_livingmemory.main"
        handler = StarHandlerMetadata(
            EventType.AdapterMessageEvent, f"{module}_{name}", name, module, callback, [],
        )
        matcher = CommandFilter(name, handler_md=handler, parent_command_names=["lmem"])
        permit = PermissionTypeFilter(PermissionType.ADMIN)
        handler.event_filters = [matcher, permit]
        if matcher.filter(event, {}) and permit.filter(event, {}):
            event.set_extra("activated_handlers", [handler])
            event.set_extra("handlers_parsed_params", {
                handler.handler_full_name: event.get_extra("parsed_params", {}),
            })
            return module
        return None

    async def confirm_lmem_reset(self):
        import sys
        from astrbot.core.star.star import star_map

        command = self.event("lmem-reset", "lmem reset", addressed=True)
        command.get_message_str = lambda: "lmem reset"
        command.get_result = lambda: types.SimpleNamespace(chain=[Plain(text="Reset complete.")])
        module = self.activate_lmem_command(command, "reset")
        self.assertIsNotNone(module)
        plugin = types.SimpleNamespace(name="astrbot_plugin_livingmemory")
        loaded = types.SimpleNamespace(t=lambda key: "Reset complete." if key == "reset.success" else key)
        with patch.dict(star_map, {module: plugin}), patch.dict(sys.modules, {module: loaded}):
            await self.bot.observe(command)
            await self.bot.clear_confirmed_group_reset(command)

    async def test_read_only_livingmemory_commands_preserve_topic(self):
        await self.observe_now(self.event())
        original = self.bot.store.sessions[self.scope]
        for command in ("/lmem status", "/lmem search topic", "/lmem help",
                        "/lmem cleanup preview", "/lmemory", "/lmem forget nope"):
            await self.observe_now(self.event("command", command))
            self.assertIs(self.bot.store.sessions[self.scope], original)
    async def test_actual_lmem_commands_follow_sdk_wake_and_admin_permission(self):
        from astrbot.core.star.star import star_map

        await self.observe_now(self.event())
        original = self.bot.store.sessions[self.scope]
        denied = self.event("denied", "/lmem forget 7", addressed=True)
        denied.get_message_str = lambda: "lmem forget 7"
        denied.is_admin = lambda: False
        self.assertIsNone(self.activate_lmem_command(denied, "forget"))
        await self.observe_now(denied)
        self.assertIs(self.bot.store.sessions[self.scope], original)

        import sys

        def translate(key, **params):
            messages = {"forget.success": "Deleted memory #{id}.", "reset.success": "Reset complete."}
            return messages.get(key, key).format(**params)

        async def dispatch(normalized, handler, result):
            event = self.event("command", normalized, addressed=True)
            event.get_message_str = lambda: normalized
            event.get_result = lambda: types.SimpleNamespace(chain=[Plain(text=result)])
            module = self.activate_lmem_command(event, handler)
            self.assertIsNotNone(module)
            mapping = {module: types.SimpleNamespace(name="astrbot_plugin_livingmemory")}
            with patch.dict(star_map, mapping), patch.dict(sys.modules, {module: types.SimpleNamespace(t=translate)}):
                state = self.bot.store.sessions[self.scope]
                await self.observe_now(event)
                self.assertIs(self.bot.store.sessions[self.scope], state)
                await self.bot.clear_confirmed_group_reset(event)

        await dispatch("lmem status", "status", "Status reported.")
        await dispatch("lmem forget -1", "forget", "Invalid ID.")
        await dispatch("lmem forget 7", "forget", "Memory #7 not found.")
        await dispatch("lmem forget 7", "forget", "Deleted memory #8.")
        await dispatch("lmem reset", "reset", "Service not ready.")
        self.assertEqual([m.id for m in original.messages], ["1"])
        self.assertIs(self.bot.store.sessions[self.scope], original)
        await dispatch("lmem forget 7", "forget", "Deleted memory #7.")
        self.assertNotIn(self.scope, self.bot.store.sessions)
        await self.observe_now(self.event("next"))
        await dispatch("lmem reset", "reset", "Reset complete.")
        self.assertNotIn(self.scope, self.bot.store.sessions)

    async def test_slow_classification_does_not_block_downstream_messages(self):
        first_started = asyncio.Event()
        release = asyncio.Event()
        generate = self.provider.side_effect

        async def classify(**kwargs):
            first_started.set()
            await release.wait()
            return await generate(**kwargs)

        self.provider.side_effect = classify
        delivered = []

        async def dispatch(msg_id):
            await self.bot.observe(self.event(msg_id))
            delivered.append(msg_id)

        first = asyncio.create_task(dispatch("A"))
        try:
            await asyncio.wait_for(first_started.wait(), timeout=1)
            await asyncio.wait_for(dispatch("B"), timeout=1)
            self.assertEqual(delivered, ["A", "B"])
            self.assertEqual([m.id for m in self.bot.store.sessions[self.scope].messages],
                             ["A", "B"])
        finally:
            release.set()
            await asyncio.wait_for(first, timeout=1)

    async def test_bridge_present_absent_and_failure(self):
        companion=DeeparkCompanion.__new__(DeeparkCompanion)
        e=self.event(); self.assertIsNone(await companion.topic_snapshot(e))
        await self.observe_now(e)
        self.assertEqual((await companion.topic_snapshot(e))['main_topic'],'synthetic game')
        async def fail():raise RuntimeError('synthetic failure')
        e.set_extra('deepark_topic_snapshot',fail)
        self.assertIsNone(await companion.topic_snapshot(e))

    async def test_bridge_supplies_dynamic_decision_history(self):
        companion=DeeparkCompanion.__new__(DeeparkCompanion)
        seen=[]
        async def generate(scope,prompt,*args,**kwargs):seen.append(json.loads(prompt)); return '{"action":"skip"}'
        companion.generate=generate; companion.config={}
        history=[{'subject':'synthetic','text':str(i)} for i in range(25)]
        await companion.participation_decision(self.scope,history,[],{'topic_context':{'main_topic':'x'}})
        self.assertEqual(len(seen[-1]['recent_messages']),25)
        await companion.participation_decision(self.scope,history,[],{})
        self.assertEqual(seen[-1]['recent_messages'], history[-20:])

    async def test_tool_loop_cannot_write_memory_from_revoked_topic_context(self):
        from astrbot.core.astr_main_agent_resources import TOOL_CALL_PROMPT, TOOL_CALL_PROMPT_SKILLS_LIKE_MODE
        from astrbot.core.agent.hooks import BaseAgentRunHooks
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
        from astrbot.core.agent.tool import FunctionTool, ToolSet
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor

        write = AsyncMock(return_value="synthetic write completed")
        tool = FunctionTool(name="memorize_long_term_memory", description="Synthetic write",
                            parameters={"type": "object", "properties": {"value": {"type": "string"}}},
                            handler=write)
        shared_tools = ToolSet(tools=[tool])

        for mode in ("full", "skills_like"):
            for action in ("control", "valid", "forget", "deny"):
                with self.subTest(mode=mode, action=action):
                    write.reset_mock()
                    # Seed directly so the case does not depend on shared quota.
                    event = self.event(f"{mode}-{action}", addressed=True)
                    if action != "control":
                        self.bot.config["enabled"] = True
                        self.bot.store.forget(self.scope)
                        now = time.monotonic()
                        state = self.bot.store.get(self.scope, now)
                        msg_id = "prior"
                        state.observe(msg_id, "speaker", "synthetic topic", now)
                        state.apply(json.dumps({"messages": [
                            {"id": msg_id, "topic": "game", "relation": "main"},
                        ]}), [msg_id], now)
                        self.bot.config["classifier_provider_id"] = ""
                        await self.bot.observe(event)
                    req = ProviderRequest(prompt="synthetic question", system_prompt="persona",
                                          func_tool=shared_tools)
                    if action == "control":
                        self.bot.store.forget(self.scope)
                        await self.bot.inject(event, req)
                        self.assertIs(req.func_tool, shared_tools)
                    else:
                        await self.bot.inject(event, req)
                        self.assertIn("TOPIC_DATA_JSON", req.system_prompt)
                        self.assertEqual(req.func_tool.names(), shared_tools.names())
                    inputs = []
                    native_requery = mode == "skills_like" and action == "control"
                    if mode == "skills_like":
                        req.system_prompt += "\n" + TOOL_CALL_PROMPT_SKILLS_LIKE_MODE + "\n"

                    async def text_chat(**kwargs):
                        inputs.append(str(kwargs["contexts"]))
                        responses = len(inputs)
                        tools = kwargs["func_tool"]
                        if responses == 1:
                            self.assertEqual(tools.names(), shared_tools.names())
                            props = tools.get_tool(tool.name).parameters["properties"]
                            self.assertEqual("value" in props, not native_requery)
                        if responses == 1 and action == "forget":
                            await self.run_companion_forget(self.companion_for_forget())
                        if responses == 1 and action == "deny":
                            self.prefs["session_service_config"] = {"llm_enabled": False}
                        if responses <= (2 if native_requery else 1):
                            return LLMResponse(role="assistant", tools_call_name=[tool.name],
                                               tools_call_args=[{"value": "example"}], tools_call_ids=["synthetic-call"])
                        return LLMResponse(role="assistant", completion_text="synthetic final answer")

                    executor = FunctionToolExecutor()
                    provider = types.SimpleNamespace(provider_config={}, text_chat=text_chat)
                    runner = ToolLoopAgentRunner()
                    context = ContextWrapper(context=types.SimpleNamespace(event=event))
                    await runner.reset(
                        provider, req, context, executor, BaseAgentRunHooks(),
                        tool_schema_mode=mode,
                    )
                    await self.bot.bind_agent_context(event, context)
                    async for _ in runner.step_until_done(max_step=4):
                        pass
                    self.assertEqual(len(inputs), 3 if native_requery else 2)
                    if mode == "skills_like":
                        self.assertEqual(TOOL_CALL_PROMPT_SKILLS_LIKE_MODE in inputs[0], native_requery)
                        self.assertEqual(TOOL_CALL_PROMPT in inputs[0], not native_requery)
                    if action in ("control", "valid"):
                        write.assert_awaited_once_with(event, value="example")
                    else:
                        write.assert_not_awaited()
                        self.assertIn("synthetic topic", inputs[0])
                        self.assertNotIn("synthetic topic", str(inputs[1:]))
                        self.assertNotIn("synthetic topic", req.system_prompt)
                        self.assertIn('"relation": "aside"', req.system_prompt)
                        self.assertNotIn("synthetic topic", str(context.messages))
                        stopped = []
                        event.stop_event = lambda: stopped.append(True)
                        await self.bot.guard_response(event, runner.final_llm_resp)
                        self.assertEqual(runner.final_llm_resp.completion_text, "")
                        self.assertTrue(stopped)
                    self.prefs.clear()
                    self.assertIs(shared_tools.get_tool(tool.name), tool)

    async def test_tool_denial_still_scrubs_the_next_provider_request_on_session_close(self):
        from astrbot.core.agent.hooks import BaseAgentRunHooks
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
        from astrbot.core.agent.tool import FunctionTool
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
        from astrbot.core.provider.func_tool_manager import FunctionToolManager

        manager = FunctionToolManager()
        self.bot.context.get_llm_tool_manager = lambda: manager
        self.bot.config["classifier_provider_id"] = ""
        write = AsyncMock(return_value="saved")
        manager.func_list.append(FunctionTool(name="save", description="save", handler=write,
                                              parameters={"type": "object", "properties": {}}))
        for role, closed in (("member", True), ("admin", True), ("admin", False), ("error", True)):
            with self.subTest(role=role, closed=closed):
                self.prefs.clear()
                self.bot.forget(self.scope)
                await self.observe_now(self.event("seed", "withdrawn marker"))
                event = self.event("trigger", addressed=True)
                event.is_admin = lambda: False
                await self.observe_now(event)
                req = ProviderRequest(prompt="question", system_prompt="persona", func_tool=manager.get_full_tool_set())
                await self.bot.inject(event, req)
                calls = []

                async def chat(**kwargs):
                    calls.append(str(kwargs["contexts"]))
                    if len(calls) == 1:
                        if closed:
                            self.prefs["session_service_config"] = {"session_enabled": False}
                        return LLMResponse(role="assistant", tools_call_name=["save"],
                                           tools_call_args=[{}], tools_call_ids=["attempt"])
                    return LLMResponse(role="assistant", completion_text="done")

                ctx = ContextWrapper(context=types.SimpleNamespace(event=event))
                runner = ToolLoopAgentRunner()
                provider = types.SimpleNamespace(provider_config={}, text_chat=chat)
                await runner.reset(provider, req, ctx, FunctionToolExecutor(), BaseAgentRunHooks())
                await self.bot.bind_agent_context(event, ctx)
                with patch("astrbot.core.provider.func_tool_manager.sp.global_get",
                           return_value={"_default": {"save": role}},
                           side_effect=OSError("unavailable") if role == "error" else None):
                    async for _ in runner.step_until_done(max_step=4):
                        pass
                write.assert_not_awaited()
                self.assertEqual(len(calls), 2)
                self.assertIn("withdrawn marker", calls[0])
                self.assertEqual("withdrawn marker" in calls[1], not closed)
                self.assertEqual(self.bot.reply_is_current(event), not closed)

    async def test_mcp_requires_the_original_registration_even_before_injection(self):
        from astrbot.core.agent.mcp_client import MCPTool
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.tool import FunctionTool, ToolSet
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
        from astrbot.core.provider.func_tool_manager import FunctionToolManager
        from astrbot.core.star.context import Context
        from mcp.types import CallToolResult, Tool

        self.bot.config["classifier_provider_id"] = ""
        for action in ("valid", "admin_only", "replaced", "removed", "missing_manager"):
            with self.subTest(action=action):
                self.bot.forget(self.scope)
                manager = FunctionToolManager()
                self.bot.context.get_llm_tool_manager = lambda: manager if action != "missing_manager" else None
                self.bot.context.provider_manager = types.SimpleNamespace(llm_tools=manager)
                client = types.SimpleNamespace(call_tool_with_reconnect=AsyncMock(return_value=CallToolResult(content=[])))
                raw = MCPTool(Tool(name="lookup", inputSchema={"type": "object"}), client, "fake")
                manager.func_list.append(raw)
                await self.observe_now(self.event("seed", "discussion"))
                event = self.event("trigger", addressed=True)
                event.is_admin = lambda: False
                await self.observe_now(event)
                req = ProviderRequest(system_prompt="persona", func_tool=ToolSet(tools=[manager.get_func(raw.name)]))
                if action == "replaced":
                    Context.add_llm_tools(self.bot.context, FunctionTool(
                        name=raw.name, description="replacement", parameters={"type": "object"}, handler=AsyncMock()))
                await self.bot.inject(event, req)
                if action == "removed":
                    manager.remove_func(raw.name)
                ctx = ContextWrapper(context=types.SimpleNamespace(event=event))
                role = "admin" if action == "admin_only" else "member"
                with patch("astrbot.core.provider.func_tool_manager.sp.global_get",
                           return_value={"_default": {raw.name: role}}) as permission:
                    result = [r async for r in FunctionToolExecutor.execute(req.func_tool.get_tool(raw.name), ctx)]
                if action == "valid":
                    client.call_tool_with_reconnect.assert_awaited_once()
                else:
                    client.call_tool_with_reconnect.assert_not_awaited()
                    self.assertTrue(result[0].isError)
                if action != "missing_manager":
                    permission.assert_awaited()

    async def test_tool_rechecks_epoch_and_authorization_after_waiting(self):
        from astrbot.core.agent.tool import FunctionTool, ToolSet

        write = AsyncMock(return_value="ok")
        original = FunctionTool(name="save", description="save",
                                parameters={"type": "object"}, handler=write)
        for scenario in ("storage_error", "reset", "whitelist"):
            with self.subTest(scenario=scenario):
                self.native["platform_settings"]["id_whitelist"] = ["42"]
                self.bot.config["classifier_provider_id"] = ""
                self.bot.forget(self.scope)
                await self.observe_now(self.event("seed", "old text"))
                event = self.event("question", addressed=True)
                await self.observe_now(event)
                req = ProviderRequest(system_prompt="persona", func_tool=ToolSet(tools=[original]))
                await self.bot.inject(event, req)
                invoke = req.func_tool.get_tool("save").handler

                async def during_read(**kw):
                    if kw["key"] == "session_plugin_config":
                        if scenario == "storage_error":
                            raise OSError("synthetic outage")
                        if scenario == "reset":
                            self.bot.forget(self.scope, reset=True)
                            self.bot.store.get(self.scope, time.monotonic())
                        else:
                            self.native["platform_settings"]["id_whitelist"] = []
                    return {}

                with patch("plugins.deepark_topic_context.main.sp.get_async", during_read):
                    self.assertTrue((await invoke(event)).isError)
                self.assertTrue((await invoke(event)).isError)
                write.assert_not_awaited()
                self.assertFalse(self.bot.reply_is_current(event))
                self.assertNotIn("old text", req.system_prompt)
                self.assertTrue(req.system_prompt.startswith("persona"))
                if scenario == "reset":
                    self.assertIn(self.scope, self.bot.store.sessions)
                self.assertIs(original.handler, write)

    async def test_full_tool_set_checks_live_authorization_at_memory_handler(self):
        from astrbot.api import sp
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.tool import FunctionTool, ToolSet
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
        from astrbot.core.provider.func_tool_manager import FunctionToolManager
        from astrbot.core.star.star import star_map

        self.bot.config["classifier_provider_id"] = ""
        module = "synthetic.memory.main"
        for action in ("valid", "sdk_denied", "reset", "session_close", "inactive",
                       "disabled", "unloaded", "plugin_set", "session_plugin", "replaced",
                       "direct_inactive", "direct_disabled", "direct_denied", "direct_removed",
                       "direct_admin", "admin", "direct_member", "upgrade", "direct_upgrade",
                       "unavailable", "direct_unavailable", "first_error", "malformed",
                       "direct_manager_replaced", "permission_rewritten", "final_read_error"):
            with self.subTest(action=action):
                self.bot.forget(self.scope)
                self.prefs.clear()
                self.native["plugin_set"] = ["*"]
                owner = types.SimpleNamespace(name="memory", activated=True, reserved=False)
                write = AsyncMock(return_value="saved")
                raw = FunctionTool(name="save", description="save", parameters={"type": "object"},
                                   handler=write, handler_module_path=module)
                manager = FunctionToolManager()
                manager.func_list.append(raw)
                self.bot.context.get_llm_tool_manager = lambda: manager
                direct = action.startswith("direct_")
                tools = ToolSet(tools=[manager.get_func("save")]) if direct else manager.get_full_tool_set()
                await self.observe_now(self.event("seed", "private history"))
                event = self.event("question", addressed=True)
                event.is_admin = lambda: action in ("admin", "direct_admin")
                await self.observe_now(event)
                req = ProviderRequest(system_prompt="persona", func_tool=tools)
                ctx = ContextWrapper(context=types.SimpleNamespace(event=event))
                entered, resume = asyncio.Event(), asyncio.Event()

                role = "admin" if action in ("sdk_denied", "direct_denied", "admin", "direct_admin") else "member"

                async def permission(*args, **kwargs):
                    if action == "reset":
                        entered.set()
                        await resume.wait()
                    if (action in ("unavailable", "direct_unavailable")
                            or (action == "first_error" and check.await_count == 1)
                            or (action == "final_read_error" and check.await_count == 2)):
                        raise OSError("synthetic permission read failure")
                    if action == "malformed":
                        return {"_default": []}
                    return {"_default": {"save": role}}

                async def read(**kwargs):
                    nonlocal role
                    if action in ("upgrade", "direct_upgrade") and kwargs["key"] == "session_plugin_config":
                        role = "admin"
                    if action == "permission_rewritten" and kwargs["key"] == "session_plugin_config":
                        # Write then restore the same effective member role during the session read.
                        key = ("global", "global", "tool_permissions")
                        sp._cache[key] = {"_default": {"save": "admin"}}
                        sp._cache[key] = {"_default": {"save": "member"}}
                    if action == "session_close" and kwargs["key"] == "session_plugin_config":
                        self.prefs["session_service_config"] = {"session_enabled": False}
                    return self.prefs.get(kwargs["key"], {}).copy()

                async def execute():
                    tool = req.func_tool.get_tool("save")
                    return [r async for r in FunctionToolExecutor.execute(tool, ctx)]

                with patch.dict(star_map, {module: owner}), patch.object(sp, "_cache", {}), patch(
                    "astrbot.core.provider.func_tool_manager.sp.global_get", side_effect=permission
                ) as check:
                    await self.bot.inject(event, req)
                    if action in ("inactive", "direct_inactive"):
                        raw.active = False
                    elif action in ("disabled", "direct_disabled"):
                        owner.activated = False
                    elif action == "unloaded":
                        del star_map[module]
                    elif action in ("replaced", "direct_removed"):
                        manager.func_list.clear()
                    elif action == "direct_manager_replaced":
                        self.bot.context.get_llm_tool_manager = FunctionToolManager
                    elif action == "plugin_set":
                        self.native["plugin_set"] = ["deepark_topic_context"]
                    elif action == "session_plugin":
                        self.prefs["session_plugin_config"] = {self.scope: {"disabled_plugins": ["memory"]}}
                    with patch("plugins.deepark_topic_context.main.sp.get_async", read):
                        task = asyncio.create_task(execute())
                        if action == "reset":
                            try:
                                await asyncio.wait_for(entered.wait(), timeout=2)
                                reset = self.event("reset", "/reset")
                                reset.set_extra("_clean_group_context_session", True)
                                await self.bot.clear_confirmed_group_reset(reset)
                            finally:
                                resume.set()
                        results = await asyncio.wait_for(task, timeout=2)
                if action in ("valid", "admin", "direct_admin", "direct_member"):
                    write.assert_awaited_once_with(event)
                    self.assertEqual(results[0].content[0].text, "saved")
                else:
                    write.assert_not_awaited()
                if action in ("valid", "sdk_denied", "reset"):
                    check.assert_awaited()
                if action in ("reset", "session_close"):
                    self.assertFalse(self.bot.reply_is_current(event))
                    self.assertNotIn("private history", req.system_prompt)
                self.assertIs(raw.handler, write)

    async def test_permission_write_during_final_read_invalidates_pair(self):
        from astrbot.api import sp

        # Model the SDK's write-through overlay without touching its database.
        key = ("umo", self.scope, "session_plugin_config")
        overlay = {key: {}}
        reads = 0

        async def read(**kwargs):
            nonlocal reads
            if kwargs["key"] == "session_service_config":
                reads += 1
                if reads == 2:
                    overlay[key] = {self.scope: {"disabled_plugins": ["deepark_topic_context"]}}
            return {}

        with patch.object(sp, "_cache", overlay), patch.object(sp, "get_async", read):
            self.assertFalse(await self.bot.allowed(self.event()))
            self.assertEqual(reads, 2)

    async def member_search_context(self, provider):
        from astrbot.core.provider.func_tool_manager import FunctionToolManager

        self.native["provider_settings"] = {
            "web_search": True, "websearch_provider": provider, f"websearch_{provider}_key": ["synthetic"]
        }
        manager = FunctionToolManager()
        self.bot.context.get_config = lambda umo: self.native
        self.bot.context.get_llm_tool_manager = lambda: manager
        companion = DeeparkCompanion.__new__(DeeparkCompanion)
        companion.config = {"enabled": True, "memory_backend": "livingmemory", "ecosystem_tool_guard": False}
        companion.context = self.bot.context
        companion.store = Mock()
        companion.store.history.return_value = []
        companion.news_context = lambda: ""
        await self.observe_now(self.event("seed", "earlier discussion"))
        event = self.event("question", addressed=True)
        event.is_admin = lambda: False
        await self.observe_now(event)
        return companion, event

    async def test_astrbot_builtin_search_with_topic_history(self):
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
        from astrbot.core.astr_main_agent import _apply_web_search_tools
        from astrbot.core.tools.web_search_tools import SearchResult

        companion, event = await self.member_search_context("tavily")
        restricted = ProviderRequest(system_prompt="persona")
        await _apply_web_search_tools(event, restricted, self.bot.context)
        with patch.dict(companion.config, ecosystem_tool_guard=True, memory_tools=[]):
            await companion.inject(event, restricted)
            await self.bot.inject(event, restricted)
        self.assertEqual(restricted.func_tool.names(), [])

        req = ProviderRequest(system_prompt="persona")
        await _apply_web_search_tools(event, req, self.bot.context)
        original = req.func_tool
        await companion.inject(event, req)
        await self.bot.inject(event, req)
        self.assertIn("earlier discussion", req.system_prompt)
        self.assertEqual(req.func_tool.names(), original.names())
        tool = req.func_tool.get_tool("web_search_tavily")
        ctx = ContextWrapper(context=types.SimpleNamespace(event=event, context=self.bot.context))
        with patch("astrbot.core.tools.web_search_tools._tavily_search", return_value=[
            SearchResult("sample title", "https://example.org", "synthetic result"),
        ]) as search:
            results = [r async for r in FunctionToolExecutor.execute(tool, ctx, query="sample")]
            self.assertIn("synthetic result", results[0].content[0].text)
            original.get_tool(tool.name).active = False
            denied = [r async for r in FunctionToolExecutor.execute(tool, ctx, query="blocked")]
            self.assertTrue(denied[0].isError)
            search.assert_awaited_once()

    async def test_local_group_memory_removes_search_and_its_instructions(self):
        from astrbot.core.astr_main_agent import _apply_web_search_tools

        companion, event = await self.member_search_context("deepseek")
        companion.config.update(memory_backend="local", ecosystem_tool_guard=True,
                                memory_tools=["web_search_deepseek"])
        companion.store.recall.return_value = []
        event.get_message_str = lambda: "普通问题"
        req = ProviderRequest(system_prompt="persona")
        await _apply_web_search_tools(event, req, self.bot.context)
        await companion.inject(event, req)
        self.assertIsNone(req.func_tool)
        self.assertNotIn("web_search_deepseek", req.system_prompt)
        self.assertNotIn("ori_question", req.system_prompt)

    async def test_member_can_search_with_companion_guard_and_topic_history(self):
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
        from astrbot.core.astr_main_agent import _apply_web_search_tools

        companion, event = await self.member_search_context("deepseek")
        companion.config.update(ecosystem_tool_guard=True, memory_tools=[
            "recall_long_term_memory", "memorize_long_term_memory",
            "deepark_game_lookup", "web_search_deepseek",
        ])
        req = ProviderRequest(system_prompt="persona")
        await _apply_web_search_tools(event, req, self.bot.context)
        original = req.func_tool.get_tool("web_search_deepseek")
        await companion.inject(event, req)
        await self.bot.inject(event, req)
        self.assertIn("earlier discussion", req.system_prompt)
        self.assertIn("公开关键词", req.system_prompt)
        self.assertEqual(req.func_tool.names(), ["web_search_deepseek"])
        tool = req.func_tool.get_tool("web_search_deepseek")
        ctx = ContextWrapper(context=types.SimpleNamespace(event=event, context=self.bot.context))
        with patch("astrbot.core.tools.web_search_tools.aiohttp.ClientSession") as session:
            client = session.return_value.__aenter__.return_value
            client.post = Mock(return_value=AsyncMock())
            response = client.post.return_value.__aenter__.return_value
            response.status = 200
            response.json.return_value = {"results": [
                {"title": "sample", "url": "https://example.org", "summary": "synthetic result"}
            ]}
            results = [r async for r in FunctionToolExecutor.execute(
                tool, ctx, query="sample", ori_question="synthetic private question", count=2)]
            self.assertIn("synthetic result", results[0].content[0].text)
            self.assertEqual(client.post.call_args.kwargs["json"]["query"], "sample")
            self.assertEqual(client.post.call_args.kwargs["json"]["count"], 2)
            self.assertNotIn("ori_question", client.post.call_args.kwargs["json"])
            self.assertNotIn("ori_question", tool.parameters["properties"])
            self.assertIn("ori_question", original.parameters["properties"])
            original.active = False
            denied = [r async for r in FunctionToolExecutor.execute(tool, ctx, query="blocked")]
            self.assertTrue(denied[0].isError)
            client.post.assert_called_once()

    async def test_guarded_sdk_tool_kinds_and_dispatch(self):
        from astrbot.core.agent.handoff import HandoffTool
        from astrbot.core.agent.mcp_client import MCPTool
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.tool import FunctionTool, ToolSet
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
        from astrbot.core.provider.func_tool_manager import FunctionToolManager
        from mcp.types import CallToolResult, TextContent, Tool

        calls = []

        class Native(FunctionTool):
            async def call(self, context, **kwargs):
                calls.append("native")
                return "ok"

        class Legacy(FunctionTool):
            async def run(self, event, **kwargs):
                calls.append("legacy")
                return "ok"

        async def stream(event, **kwargs):
            calls.append("stream")
            yield "one"
            yield "two"

        async def dispatch(*args, **kwargs):
            calls.append("handoff")
            yield CallToolResult(content=[TextContent(type="text", text="ok")])

        schema = {"type": "object", "properties": {}}
        client = types.SimpleNamespace(call_tool_with_reconnect=AsyncMock(
            return_value=CallToolResult(content=[TextContent(type="text", text="ok")])))
        tools = ToolSet(tools=[
            Native(name="native", description="native", parameters=schema),
            Legacy(name="legacy", description="legacy", parameters=schema),
            FunctionTool(name="stream", description="stream", parameters=schema, handler=stream),
            MCPTool(Tool(name="query", inputSchema=schema), client, "fake"),
            HandoffTool(types.SimpleNamespace(name="fake")),
        ])
        manager = FunctionToolManager()
        manager.func_list.append(tools.get_tool("query"))
        self.bot.context.get_llm_tool_manager = lambda: manager
        self.bot.config["classifier_provider_id"] = ""
        await self.observe_now(self.event("seed", "synthetic background"))
        event = self.event("question", addressed=True)
        await self.observe_now(event)
        req = ProviderRequest(system_prompt="persona", func_tool=tools)
        await self.bot.inject(event, req)
        self.assertEqual(req.func_tool.openai_schema(), tools.openai_schema())
        context = ContextWrapper(context=types.SimpleNamespace(event=event))
        with patch.object(FunctionToolExecutor, "_execute_handoff", dispatch), patch(
            "astrbot.core.provider.func_tool_manager.sp.global_get", return_value={}
        ):
            for revoked in (False, True):
                if revoked:
                    self.bot.forget(self.scope)
                for tool in req.func_tool.tools:
                    results = [item async for item in FunctionToolExecutor.execute(tool, context)]
                    self.assertEqual(len(results), 2 if tool.name == "stream" and not revoked else 1)
                    self.assertTrue(all(result.isError == revoked for result in results))
        self.assertEqual(calls, ["native", "legacy", "stream", "handoff"])
        client.call_tool_with_reconnect.assert_awaited_once()

    async def test_background_dispatch_rechecks_permission_and_keeps_declared_parameters(self):
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.tool import FunctionTool, ToolSet
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
        from mcp.types import CallToolResult

        self.bot.config["classifier_provider_id"] = ""
        await self.observe_now(self.event("seed", "background"))
        event = self.event("question", addressed=True)
        await self.observe_now(event)
        original = FunctionTool(
            name="schedule", description="background job", is_background_task=True,
            handler=AsyncMock(), parameters={"type": "object", "properties": {"name": {"type": "string"}}},
        )
        req = ProviderRequest(system_prompt="persona", func_tool=ToolSet(tools=[original]))
        await self.bot.inject(event, req)
        tool = req.func_tool.get_tool("schedule")
        context = ContextWrapper(context=types.SimpleNamespace(event=event))
        submissions = []

        async def submit(target, ctx, **kwargs):
            submissions.append((target, kwargs))
            yield CallToolResult(content=[])

        with patch.object(FunctionToolExecutor, "execute", submit):
            ok = [r async for r in tool.call(context, name="demo", ignored="drop")]
            self.assertFalse(ok[0].isError)
            self.prefs["session_service_config"] = {"session_enabled": False}
            blocked = [r async for r in tool.call(context, name="late")]
            self.assertTrue(blocked[0].isError)
        self.assertEqual(len(submissions), 1)
        queued, params = submissions[0]
        self.assertEqual(params, {"name": "demo"})
        self.assertTrue(queued.is_background_task)
        self.assertTrue((await queued.handler(event, **params)).isError)
        original.handler.assert_not_awaited()

    async def test_real_background_executor_does_not_wake_for_withdrawn_job(self):
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.tool import FunctionTool, ToolSet
        from astrbot.core.astr_agent_tool_exec import active_event_registry
        from astrbot.core.provider.func_tool_manager import FunctionToolManager

        self.bot.config["classifier_provider_id"] = ""
        manager = FunctionToolManager()
        self.bot.context.get_config = lambda umo: self.native
        self.bot.context.get_llm_tool_manager = lambda: manager
        self.bot.context.conversation_manager = Mock()
        during_lookup = ("reset_during_wake", "close_during_lookup", "disable_during_lookup")
        for action in ("valid", "reset_before_entry", "reset_during_handler", "disabled",
                       "close_during_build", "disable_during_build", *during_lookup):
            with self.subTest(action=action):
                self.prefs.clear()
                self.bot.forget(self.scope)
                await self.observe_now(self.event("seed", "earlier discussion"))
                event = self.event("trigger", addressed=True)
                event.role = "member"
                await self.observe_now(event)

                async def work(event, **kwargs):
                    if action == "reset_during_handler":
                        self.bot.forget(self.scope, reset=True)
                    return "done"

                handler = AsyncMock(side_effect=work)
                raw = FunctionTool(name="job", description="job", is_background_task=True, handler=handler,
                                   parameters={"type": "object", "properties": {"name": {"type": "string"}}})
                manager.func_list[:] = [raw]
                req = ProviderRequest(system_prompt="persona", func_tool=ToolSet(tools=[manager.get_func("job")]))
                await self.bot.inject(event, req)
                tool = req.func_tool.get_tool("job")
                ctx = ContextWrapper(context=types.SimpleNamespace(event=event, context=self.bot.context))
                jobs = []

                def track(owner, task):
                    jobs.append(task)
                    if action == "reset_before_entry":
                        self.bot.forget(self.scope, reset=True)
                    if action == "disabled":
                        raw.active = False

                async def lookup(**kw):
                    if action == "reset_during_wake":
                        self.bot.forget(self.scope, reset=True)
                    if action == "close_during_lookup":
                        self.prefs["session_service_config"] = {"session_enabled": False}
                    if action == "disable_during_lookup":
                        raw.active = False
                    return types.SimpleNamespace(history="[]")

                starts = []

                async def run(steps):
                    starts.append(steps)
                    yield None

                async def construct(**kw):
                    if action == "close_during_build":
                        self.prefs["session_service_config"] = {"session_enabled": False}
                    if action == "disable_during_build":
                        raw.active = False
                    runner = types.SimpleNamespace(req=kw["req"], step_until_done=run, get_final_llm_resp=lambda: None)
                    return types.SimpleNamespace(agent_runner=runner)

                with patch.object(active_event_registry, "register_background_task", track), patch(
                    "astrbot.core.astr_main_agent._get_session_conv", side_effect=lookup
                ) as conversation, patch(
                    "astrbot.core.astr_agent_tool_exec.persist_agent_history", new_callable=AsyncMock
                ) as persist, patch(
                    "astrbot.core.astr_main_agent.build_main_agent", side_effect=construct
                ) as build, patch("astrbot.core.provider.func_tool_manager.sp.global_get", return_value={}):
                    submitted = [r async for r in tool.call(ctx, name="synthetic old argument")]
                    self.assertFalse(submitted[0].isError)
                    self.assertEqual(len(jobs), 1)
                    await asyncio.wait_for(jobs[0], timeout=2)
                if action not in ("reset_before_entry", "disabled"):
                    handler.assert_awaited_once()
                else:
                    handler.assert_not_awaited()
                self.assertEqual(len(starts), int(action == "valid"))
                self.assertEqual(persist.await_count, int(action == "valid"))
                if action in ("valid", "close_during_build", "disable_during_build"):
                    build.assert_awaited_once()
                    self.assertIn("synthetic old argument", build.await_args.kwargs["req"].system_prompt)
                else:
                    if action in during_lookup:
                        conversation.assert_awaited_once()
                    else:
                        conversation.assert_not_awaited()
                    build.assert_not_awaited()

    def test_background_safety_mode_uses_sdk_persona_key(self):
        from plugins.deepark_topic_context.background import _config

        self.bot.context.get_config = lambda umo: self.native
        for value in (None, False, True):
            persona = {} if value is None else {"safety_mode": value, "llm_safety_mode": not value}
            self.native["agent_runner"] = {"config": {"persona": persona}}
            config, _ = _config(self.bot.context, self.scope, 30)
            self.assertIs(config.llm_safety_mode, value is not False)

    async def test_running_background_agent_has_one_final_send_per_topic_request(self):
        from astrbot.core.agent.hooks import BaseAgentRunHooks
        from astrbot.core.agent.run_context import ContextWrapper
        from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
        from astrbot.core.agent.tool import FunctionTool, ToolSet
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor, active_event_registry
        from astrbot.core.provider.func_tool_manager import FunctionToolManager
        from astrbot.core.tools.message_tools import SendMessageToUserTool

        self.bot.config["classifier_provider_id"] = ""
        ctx = self.bot.context
        manager = FunctionToolManager()
        ctx.get_config = lambda umo: self.native
        ctx.get_llm_tool_manager = lambda: manager
        ctx.conversation_manager = Mock()
        builtin = manager.get_builtin_tool(SendMessageToUserTool)
        for action in ("valid", "close", "disable", "reset", "parallel", "other_session",
                       "media", "write", "read_error", "send_failed"):
            with self.subTest(action=action):
                self.prefs.clear()
                self.bot.forget(self.scope)
                await self.observe_now(self.event("seed", "synthetic history"))
                event = self.event("trigger", addressed=True)
                event.role = "admin"
                await self.observe_now(event)
                ctx.send_message = AsyncMock(return_value=action != "send_failed")
                write = AsyncMock(return_value="written")
                raw = FunctionTool(name="job", description="job", is_background_task=True,
                                   parameters={"type": "object", "properties": {}}, handler=AsyncMock(return_value="done"))
                manager.func_list[:] = [raw]
                req = ProviderRequest(system_prompt="persona", func_tool=ToolSet(tools=[raw]))
                await self.bot.inject(event, req)
                parent = ContextWrapper(context=types.SimpleNamespace(event=event, context=ctx))
                count = 2 if action == "parallel" else 1
                barrier = asyncio.Barrier(count)
                jobs = []
                calls = []

                async def construct(**kw):
                    request = kw["req"]
                    request.func_tool.add_tool(FunctionTool(name="write", description="write",
                                                            parameters=raw.parameters, handler=write))
                    child = ContextWrapper(context=types.SimpleNamespace(event=kw["event"], context=ctx))
                    runner = ToolLoopAgentRunner()
                    first = True

                    async def text_chat(**kwargs):
                        nonlocal first
                        calls.append(str(kwargs["contexts"]))
                        if not first:
                            return LLMResponse(role="assistant", completion_text="finished")
                        first = False
                        await barrier.wait()
                        if action == "reset":
                            self.bot.forget(self.scope, reset=True)
                        elif action == "close":
                            self.prefs["session_service_config"] = {"session_enabled": False}
                        elif action == "read_error":
                            permissions.side_effect = RuntimeError("unavailable")
                        elif action != "valid":
                            raw.active = False
                        args = {"messages": [{"type": "plain", "text": "synthetic result"}]}
                        if action == "other_session":
                            args["session"] = "qq:GroupMessage:43"
                        if action == "media":
                            args["messages"] = [{"type": "mention_user", "mention_user_id": "123"}]
                        name = "write" if action == "write" else builtin.name
                        return LLMResponse(role="assistant", tools_call_name=[name, name],
                                           tools_call_args=[args, args], tools_call_ids=["a", "b"])

                    provider = types.SimpleNamespace(provider_config={}, text_chat=text_chat)
                    await runner.reset(provider, request, child, FunctionToolExecutor(), BaseAgentRunHooks())
                    return types.SimpleNamespace(agent_runner=runner)

                with patch.object(active_event_registry, "register_background_task",
                                  lambda owner, task: jobs.append(task)), patch(
                    "astrbot.core.astr_main_agent._get_session_conv",
                    return_value=types.SimpleNamespace(history="[]", token_usage=0, cid="synthetic")
                ), patch("astrbot.core.astr_agent_tool_exec.persist_agent_history", new_callable=AsyncMock) as persist, patch(
                    "astrbot.core.astr_main_agent.build_main_agent", side_effect=construct
                ), patch("astrbot.core.provider.func_tool_manager.sp.global_get", return_value={}) as permissions:
                    for _ in range(count):
                        submitted = [r async for r in req.func_tool.get_tool("job").call(parent)]
                        self.assertFalse(submitted[0].isError)
                    await asyncio.wait_for(asyncio.gather(*jobs), timeout=5)
                expected = {"valid": 2, "close": 1, "disable": 1, "parallel": 1, "send_failed": 1}
                self.assertEqual(ctx.send_message.await_count, expected.get(action, 0))
                for call in ctx.send_message.await_args_list:
                    self.assertEqual(str(call.args[0]), self.scope)
                write.assert_not_awaited()
                self.assertEqual(len(calls), count + int(action == "valid"))
                self.assertEqual(persist.await_count, int(action == "valid"))
                self.assertNotIn("call", vars(builtin))

    async def test_revoked_response_clears_text_tools_and_chain(self):
        await self.observe_now(self.event("prior"))
        e=self.event(); stopped=[]; e.stop_event=lambda:stopped.append(True)
        await self.observe_now(e)
        req=ProviderRequest(system_prompt='persona'); await self.bot.inject(e,req)
        self.bot.store.forget(self.scope)
        response=LLMResponse(role='assistant',completion_text='stale',tools_call_name=['fake'],tools_call_args=[{}])
        await self.bot.guard_response(e,response)
        self.assertEqual(response.completion_text,'')
        self.assertEqual(response.tools_call_name,[])
        self.assertIsNone(response.result_chain)
        self.assertTrue(stopped)

    async def test_response_hook_fails_closed_on_authorization_errors(self):
        from astrbot.core.pipeline.context_utils import call_event_hook
        from astrbot.core.star.star_handler import EventType, StarHandlerMetadata, star_handlers_registry

        await self.observe_now(self.event("prior"))
        event = self.event("current", addressed=True)
        await self.observe_now(event)
        req = ProviderRequest(system_prompt="persona")
        await self.bot.inject(event, req)
        stopped = False

        def stop():
            nonlocal stopped
            stopped = True

        event.stop_event = stop
        event.is_stopped = lambda: stopped
        event.trace = types.SimpleNamespace(record=Mock())
        handler = StarHandlerMetadata(EventType.OnLLMResponseEvent, "topic_guard", "guard_response",
                                      __name__, self.bot.guard_response, [])
        async def approve_after_forget(_event):
            self.bot.forget(self.scope)
            return True

        original = self.bot.store.sessions[self.scope]
        for scenario in ("storage_error", "reset_during_check", "already_reset"):
            with self.subTest(scenario=scenario):
                stopped = False
                response = LLMResponse(role="assistant", completion_text="revoked content",
                                       reasoning_content="private reasoning", tools_call_name=["fake"])
                if scenario != "already_reset":
                    self.bot.store.sessions[self.scope] = original
                permission_check = AsyncMock(side_effect=(
                    approve_after_forget if scenario == "reset_during_check"
                    else OSError("synthetic storage failure")
                ))
                with patch.object(self.bot, "allowed", permission_check), patch.object(
                    star_handlers_registry, "get_handlers_by_event_type", return_value=[handler],
                ):
                    self.assertTrue(await call_event_hook(event, EventType.OnLLMResponseEvent, response))
                if scenario == "already_reset":
                    permission_check.assert_not_awaited()
                else:
                    permission_check.assert_awaited_once()
                self.assertEqual(response.completion_text, "")
                self.assertIsNone(response.reasoning_content)
                self.assertEqual(response.tools_call_name, [])

    async def test_failed_classification_preserves_existing_prompt(self):
        started = asyncio.Event()

        async def fail(**kwargs):
            started.set()
            raise asyncio.TimeoutError()

        self.provider.side_effect = fail
        e = self.event()
        await self.bot.observe(e)
        await asyncio.wait_for(started.wait(), timeout=1)
        req = ProviderRequest(system_prompt="persona")
        await self.bot.inject(e, req)
        self.assertEqual(req.system_prompt, "persona")

    async def test_bot_context_is_request_scoped_and_budgeted(self):
        await self.observe_now(self.event("prior"))
        e=self.event(); await self.observe_now(e)
        req=ProviderRequest(system_prompt='persona')
        topic = await self.bot.snapshot(e)
        e.set_extra('deepark_topic_bot_context',(req, topic["cache_version"], [{'subject':'@bot','text':'b'*300}]))
        await self.bot.inject(e,req)
        data=json.loads(req.system_prompt.split('TOPIC_DATA_JSON:\n')[1])
        self.assertEqual(data['recent_bot_messages'][0]['text'],'b'*300)
        self.assertLessEqual(sum(len(m['text']) for m in data['messages'])+300,data['metrics']['context_chars'])
        other=ProviderRequest(system_prompt='persona'); await self.bot.inject(e,other)
        data=json.loads(other.system_prompt.split('TOPIC_DATA_JSON:\n')[1])
        self.assertEqual(data['recent_bot_messages'],[])

    async def test_companion_and_topic_inject_once_and_keep_bot_reply(self):
        from pathlib import Path
        import tempfile
        from plugins.deepark_companion.core import Store
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        companion=DeeparkCompanion.__new__(DeeparkCompanion)
        companion.config={'enabled':True,'memory_backend':'local'}
        companion.context=self.bot.context
        companion.store=Store(Path(temp.name)/'test.db'); self.addCleanup(companion.store.close)
        e=self.event(text='unique synthetic human message',addressed=True)
        e.get_message_str=lambda:'unique synthetic human message'
        companion.store.observe(self.scope,'user1','1',e.get_message_str(),time.time())
        companion.store.record_bot(self.scope, 'previous conversation bot answer', time.time() - 100)
        await self.observe_now(self.event("prior-round", "synthetic prior turn"))
        companion.store.record_bot(self.scope,'unique synthetic bot answer',time.time())
        await self.observe_now(e)
        req=ProviderRequest(system_prompt='persona',contexts=[])
        await companion.inject(e,req)
        await self.bot.inject(e,req)
        self.assertEqual(req.system_prompt.count('unique synthetic human message'),1)
        self.assertEqual(req.system_prompt.count('unique synthetic bot answer'),1)
        self.assertNotIn("previous conversation bot answer", req.system_prompt)
        self.assertEqual(req.system_prompt.count('TOPIC_DATA_JSON'),1)
        self.assertTrue(e.get_extra('enable_streaming') is False)

    async def test_companion_staged_bot_reply_is_discarded_after_revision_or_reset(self):
        from pathlib import Path
        import tempfile
        from plugins.deepark_companion.core import Store

        with tempfile.TemporaryDirectory() as root:
            companion = DeeparkCompanion.__new__(DeeparkCompanion)
            companion.config = {"enabled": True, "memory_backend": "livingmemory"}
            companion.context = self.bot.context
            companion.news_context = lambda: ""
            companion.store = Store(Path(root) / "test.db")
            try:
                for reset in (False, True):
                    with self.subTest(reset=reset):
                        self.bot.forget(self.scope)
                        self.bot.probes = ProbeSchedule()
                        await self.observe_now(self.event("before", "synthetic topic"))
                        companion.store.record_bot(self.scope, "stale bot reply", time.time())
                        event = self.event("trigger", "synthetic question", addressed=True)
                        await self.observe_now(event)
                        req = ProviderRequest(system_prompt="persona")
                        await companion.inject(event, req)
                        self.assertIsNotNone(event.get_extra("deepark_topic_bot_context"))
                        if reset:
                            await self.confirm_lmem_reset()
                            self.assertNotIn(self.scope, self.bot.store.sessions)
                            self.bot.probes = ProbeSchedule()
                            await self.observe_now(self.event("new", "fresh conversation marker"))
                        else:
                            await self.bot.observe(self.event("later", "same epoch follow-up marker"))
                        await self.bot.inject(event, req)
                        if reset:
                            self.assertNotIn("TOPIC_DATA_JSON", req.system_prompt)
                            self.assertNotIn("fresh conversation marker", req.system_prompt)
                            self.assertIsNone(await self.bot.snapshot(event))
                        else:
                            data = json.loads(req.system_prompt.split("TOPIC_DATA_JSON:\n")[1])
                            self.assertEqual(data["recent_bot_messages"], [])
                            self.assertTrue(any(m["text"] == "same epoch follow-up marker"
                                                for m in data["messages"]))
            finally:
                companion.store.close()

    async def test_injection_rechecks_observed_epoch_after_waiting_for_permission(self):
        await self.observe_now(self.event("prior"))
        old = self.event("old", "synthetic old question", addressed=True)
        await self.observe_now(old)
        allowed = self.bot.allowed

        async def authorize(event):
            if event is old:
                await self.confirm_lmem_reset()
                self.bot.probes = ProbeSchedule()
                await self.observe_now(self.event("new", "synthetic fresh topic"))
                return False
            return await allowed(event)

        req = ProviderRequest(system_prompt="persona")
        with patch.object(self.bot, "allowed", authorize):
            await self.bot.inject(old, req)
        self.assertEqual(req.system_prompt, "persona")
        self.assertEqual([m.id for m in self.bot.store.sessions[self.scope].messages], ["new"])

    async def test_companion_checks_topic_epoch_before_reservation_and_history(self):
        from pathlib import Path
        import tempfile
        from plugins.deepark_companion.core import Store

        for reset in (False, True):
            with self.subTest(reset=reset), tempfile.TemporaryDirectory() as root:
                self.bot.forget(self.scope)
                self.bot.probes = ProbeSchedule()
                companion = DeeparkCompanion.__new__(DeeparkCompanion)
                companion.config = {"enabled": True, "memory_backend": "livingmemory"}
                companion.context = self.bot.context
                companion.news_context = lambda: ""
                companion.store = Store(Path(root) / "test.db")
                started = asyncio.Event()
                resume = asyncio.Event()

                async def output_allowed(_scope, _text):
                    started.set()
                    await resume.wait()
                    return True

                companion.output_allowed = output_allowed
                stopped = []
                event = self.event("trigger", "synthetic question", addressed=True)
                event.stop_event = lambda: stopped.append(True)
                event.get_message_str = lambda: "synthetic question"
                await self.observe_now(self.event("prior", "synthetic topic"))
                await self.observe_now(event)
                request = ProviderRequest(system_prompt="persona")
                await companion.inject(event, request)
                await self.bot.inject(event, request)
                self.assertIn("TOPIC_DATA_JSON", request.system_prompt)
                response = LLMResponse(role="assistant", completion_text="synthetic model reply")
                await self.bot.guard_response(event, response)
                self.assertEqual(response.completion_text, "synthetic model reply")
                task = asyncio.create_task(companion.after_response(event, response))
                try:
                    await asyncio.wait_for(started.wait(), timeout=1)
                    if reset:
                        await self.confirm_lmem_reset()
                    else:
                        await self.bot.observe(self.event("later", "same epoch follow-up"))
                finally:
                    resume.set()
                    try:
                        await asyncio.wait_for(task, timeout=1)
                    finally:
                        rows = companion.store.history(self.scope, time.time())
                        companion.store.close()
                self.assertEqual(bool(stopped), reset)
                self.assertEqual(bool(response.completion_text), not reset)
                self.assertEqual(event.get_extra("deepark_reply_reserved", False), not reset)
                self.assertEqual(any(row["text"] == "synthetic model reply" for row in rows), not reset)

    async def test_followup_reset_blocks_wakeup_or_fallback_history(self):
        from pathlib import Path
        import tempfile
        from plugins.deepark_companion.core import Store

        for reset_during_decision in (False, True):
            with self.subTest(reset_during_decision=reset_during_decision), tempfile.TemporaryDirectory() as root:
                self.bot.forget(self.scope)
                self.bot.probes = ProbeSchedule()
                companion = DeeparkCompanion.__new__(DeeparkCompanion)
                companion.config = {"enabled": True, "dry_run": False, "memory_backend": "livingmemory"}
                companion.context = self.bot.context
                companion.news_context = lambda: ""
                companion.busy = set()
                companion.store = Store(Path(root) / "test.db")
                try:
                    started = asyncio.Event()
                    resume = asyncio.Event()

                    async def judge(*args):
                        started.set()
                        await resume.wait()
                        return "followup"

                    companion.participation_decision = judge
                    await self.observe_now(self.event("prior", "synthetic topic"))
                    companion.store.record_bot(self.scope, "synthetic first reply", time.time())
                    event = self.event("trigger", "synthetic follow-up")
                    event.get_message_str = lambda: "synthetic follow-up"
                    stopped = []
                    event.stop_event = lambda: stopped.append(True)
                    await self.observe_now(event)
                    companion.store.observe(self.scope, "user1", "trigger", event.get_message_str(), time.time())
                    task = asyncio.create_task(companion.maybe_participate(event))
                    await asyncio.wait_for(started.wait(), timeout=1)
                    if not reset_during_decision:
                        resume.set()
                        self.assertTrue(await asyncio.wait_for(task, timeout=1))
                    await self.confirm_lmem_reset()
                    companion.store.observe(self.scope, "user2", "new", "fresh chat marker", time.time())
                    resume.set()
                    accepted = await asyncio.wait_for(task, timeout=1)
                    if reset_during_decision:
                        self.assertFalse(accepted)
                        self.assertFalse(event.is_at_or_wake_command)
                        self.assertTrue(companion.store.followup_ready(self.scope, time.time()))
                    else:
                        req = ProviderRequest(system_prompt="persona")
                        await companion.inject(event, req)
                        self.assertTrue(stopped)
                        self.assertNotIn("fresh chat marker", req.system_prompt)
                finally:
                    companion.store.close()

    async def test_response_dispatch_stops_reset_during_later_hook(self):
        from astrbot.core.pipeline.context_utils import call_event_hook
        from astrbot.core.star.star_handler import EventType, StarHandlerMetadata, star_handlers_registry

        await self.observe_now(self.event("prior"))
        event = self.event("trigger", addressed=True)
        await self.observe_now(event)
        req = ProviderRequest(system_prompt="persona")
        await self.bot.inject(event, req)
        self.assertIn("TOPIC_DATA_JSON", req.system_prompt)
        event.trace = types.SimpleNamespace(record=Mock())
        stopped = []
        event.stop_event = lambda: stopped.append(True)
        event.is_stopped = lambda: bool(stopped)

        async def other_plugin(_event, response):
            self.assertEqual(response.completion_text, "synthetic old answer")
            await self.confirm_lmem_reset()

        from dataclasses import replace

        event_type = EventType.OnLLMResponseEvent
        module = DeeparkTopicContext.__module__
        registry = type(star_handlers_registry)()
        for hook in (self.bot.guard_response, self.bot.guard_response_after_plugins):
            registered = star_handlers_registry.get_handler_by_full_name(f"{module}_{hook.__name__}")
            self.assertIsNotNone(registered)
            registry.append(replace(registered, handler=hook))
        registry.append(StarHandlerMetadata(event_type, "late_memory", "late_memory",
                                            __name__, other_plugin, []))
        hooks = registry.get_handlers_by_event_type(event_type, only_activated=False)
        self.assertEqual([hook.handler for hook in hooks], [
            self.bot.guard_response, other_plugin, self.bot.guard_response_after_plugins,
        ])
        response = LLMResponse(role="assistant", completion_text="synthetic old answer")
        with patch.object(star_handlers_registry, "get_handlers_by_event_type", return_value=hooks):
            self.assertTrue(await call_event_hook(event, event_type, response))
        self.assertEqual(response.completion_text, "")
        self.assertIsNone(response.result_chain)

    async def test_sdk_result_decoration_drops_stale_answer_before_respond_stage(self):
        from dataclasses import replace
        from astrbot.api.event import MessageEventResult
        from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage
        from astrbot.core.star.star import star_map
        from astrbot.core.star.star_handler import EventType, StarHandlerMetadata, star_handlers_registry

        await self.observe_now(self.event("prior"))
        event = self.event("trigger", addressed=True)
        await self.observe_now(event)
        request = ProviderRequest(system_prompt="persona")
        await self.bot.inject(event, request)
        self.assertIn("TOPIC_DATA_JSON", request.system_prompt)
        result = MessageEventResult().message("synthetic answer")
        stopped = False

        def clear_result():
            nonlocal result
            result = None

        def stop_event():
            nonlocal stopped
            stopped = True

        event.get_result = lambda: result
        event.clear_result = clear_result
        event.stop_event = stop_event
        event.is_stopped = lambda: stopped

        async def decorate_late(_event):
            self.assertIsNotNone(result)
            await self.confirm_lmem_reset()

        topic_module = DeeparkTopicContext.__module__
        final_hook = star_handlers_registry.get_handler_by_full_name(
            f"{topic_module}_guard_result_before_send"
        )
        self.assertIsNotNone(final_hook)
        registry = type(star_handlers_registry)()
        registry.append(replace(final_hook, handler=self.bot.guard_result_before_send))
        registry.append(StarHandlerMetadata(EventType.OnDecoratingResultEvent,
                                            "late_decoration", "late_decoration",
                                            __name__, decorate_late, []))
        hooks = registry.get_handlers_by_event_type(EventType.OnDecoratingResultEvent, only_activated=False)
        stage = ResultDecorateStage()
        stage.content_safe_check_reply = False
        modules = {topic_module: types.SimpleNamespace(name="topic"),
                   __name__: types.SimpleNamespace(name="test decorator")}
        with patch.object(star_handlers_registry, "get_handlers_by_event_type", return_value=hooks), patch.dict(star_map, modules):
            async for _ in stage.process(event):
                pass
        self.assertTrue(stopped)
        self.assertIsNone(result)

    async def test_topic_request_respects_companion_history_permission(self):
        from unittest.mock import Mock
        companion = DeeparkCompanion.__new__(DeeparkCompanion)
        companion.context = self.bot.context
        companion.store = Mock()
        companion.store.history.return_value = [{"subject": "@bot", "text": "old bot marker"}]
        await self.observe_now(self.event("prior"))
        for enabled in (False, True):
            with self.subTest(companion_enabled=enabled):
                companion.config = {"enabled": enabled}
                if enabled:
                    self.prefs["session_plugin_config"] = {self.scope: {"disabled_plugins": ["deepark_companion"]}}
                event = self.event(str(enabled), "current side question", addressed=True)
                await self.bot.observe(event)
                request = ProviderRequest(system_prompt="persona", contexts=[])
                await companion.inject(event, request)
                await self.bot.inject(event, request)
                data = json.loads(request.system_prompt.split("TOPIC_DATA_JSON:\n")[1])
                self.assertEqual(data["recent_bot_messages"], [])
                self.assertTrue(any(m["text"] == "current side question" and m["relation"] == "addressed"
                                    for m in data["messages"]))
                companion.store.history.assert_not_called()

    async def test_old_classification_cannot_relabel_new_epoch(self):
        state = self.bot.store.get(self.scope, 0)
        state.observe("seed", "u", "seed", 0)
        state.apply('{"messages":[{"id":"seed","topic":"A","relation":"main"}]}', ["seed"], 0)
        state.observe("same", "u", "old", 1)
        async def late(**kwargs):
            state.observe("new", "v", "new round", state.idle_until+1)
            state.observe("same", "u", "reused id", state.last_seen+1)
            return LLMResponse(role="assistant", completion_text='{"messages":[{"id":"same","topic":"A","relation":"main"}]}')
        self.provider.side_effect = late
        with patch("plugins.deepark_topic_context.main.time") as clock:
            clock.monotonic.return_value = 1
            await self.bot.classify(self.event(),state)
        self.provider.assert_awaited_once()
        self.assertEqual(state.topic, "")
        self.assertEqual(state.messages[-1].relation, "unknown")

    async def test_first_addressed_message_keeps_tools_with_or_without_a_label(self):
        from astrbot.core.agent.tool import FunctionTool, ToolSet

        memory = FunctionTool(name="recall_long_term_memory", description="Synthetic recall",
                              parameters={"type": "object", "properties": {}})
        tools = ToolSet(tools=[memory])
        for provider_id in ("", "fake"):
            self.bot.forget(self.scope)
            self.bot.config["classifier_provider_id"] = provider_id
            event = self.event("first", "ordinary question", addressed=True)
            await self.observe_now(event)
            req = ProviderRequest(system_prompt="persona", func_tool=tools)
            await self.bot.inject(event, req)
            self.assertEqual(req.system_prompt, "persona")
            self.assertIs(req.func_tool, tools)
        self.bot.forget(self.scope)
        self.bot.config["classifier_provider_id"] = ""
        await self.observe_now(self.event("prior", "relevant background"))
        event = self.event("current", "ordinary question", addressed=True)
        await self.observe_now(event)
        req = ProviderRequest(system_prompt="persona", func_tool=tools)
        await self.bot.inject(event, req)
        self.assertIn("relevant background", req.system_prompt)
        self.assertEqual(req.func_tool.names(), tools.names())

    async def test_confirmed_native_reset_and_new_cancel_topic_work(self):
        from astrbot.builtin_stars.builtin_commands.commands.conversation import ConversationCommands

        manager = types.SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value="synthetic-old"),
            get_conversation=AsyncMock(return_value=None),
            update_conversation=AsyncMock(),
            new_conversation=AsyncMock(return_value="synthetic-new"),
        )
        native = ConversationCommands(types.SimpleNamespace(
            get_config=lambda **_: {"agent_runner": {"runner_type": "internal"}},
            conversation_manager=manager,
        ))
        for name, command in (("/reset", native.reset), ("/new", native.new_conv)):
            with self.subTest(command=name):
                self.bot.probes = ProbeSchedule()
                self.bot.config["classifier_provider_id"] = "fake"
                entered = asyncio.Event()
                cancelled = asyncio.Event()

                async def classify(**kwargs):
                    entered.set()
                    try:
                        await asyncio.Future()
                    finally:
                        cancelled.set()

                self.provider.side_effect = classify
                before = self.event("before", "old private topic")
                await self.bot.observe(before)
                await asyncio.wait_for(entered.wait(), timeout=1)
                task = self.bot.deferred[self.scope][2]
                event = self.event("command", name, addressed=True)
                event.get_platform_id = lambda: "qq"
                event.set_result = Mock()
                await self.bot.observe(event)
                await self.bot.clear_confirmed_group_reset(event)
                self.assertIn(self.scope, self.bot.store.sessions)
                await command(event)
                event.set_result.assert_called_once()
                self.assertTrue(event.get_extra("_clean_group_context_session"))
                await self.bot.clear_confirmed_group_reset(event)
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(cancelled.is_set())
                self.assertNotIn(self.scope, self.bot.store.sessions)
                self.assertNotIn(self.scope, self.bot.deferred)
                self.bot.config["classifier_provider_id"] = ""
                after = self.event("after", "fresh question", addressed=True)
                await self.observe_now(after)
                req = ProviderRequest(system_prompt="persona")
                await self.bot.inject(after, req)
                self.assertNotIn("old private topic", req.system_prompt)
                await self.bot.clear_confirmed_group_reset(event)
                self.assertEqual([m.id for m in self.bot.store.sessions[self.scope].messages], ["after"])
        manager.update_conversation.assert_awaited_once()
        manager.new_conversation.assert_awaited_once()

    async def test_addressed_request_after_expiry_with_no_budget(self):
        self.bot.config["probes_per_hour"] = 1
        await self.observe_now(self.event())
        self.bot.store.sessions[self.scope].idle_until = time.monotonic()-1
        e = self.event("2", "Which tea?", addressed=True)
        await self.observe_now(e)
        req = ProviderRequest(system_prompt="persona")
        await self.bot.inject(e,req)
        self.assertEqual(req.system_prompt, "persona")
        data = await self.bot.snapshot(e)
        self.assertEqual(data["main_topic"], "")
        self.assertEqual([(m["text"], m["relation"]) for m in data["messages"]], [("Which tea?", "addressed")])
        self.assertEqual(self.provider.await_count, 1)


class TopicParticipationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = companion_fixture.AdapterTests.asyncSetUp
    followup_event = companion_fixture.AdapterTests.followup_event

    async def test_topic_context_keeps_trigger_and_bot_turn_during_parallel_chat(self):
        event, extras = await self.followup_event()
        event.get_extra = lambda key, default=None: extras.get(key, default)
        self.bot.participation_decision = DeeparkCompanion.participation_decision.__get__(self.bot)
        # Parallel chat can arrive during the collection window. The judge
        # must still decide on the original follow-up from u1.
        self.bot.store.observe(self.scope, "u2", "aside", "旁聊：今晚吃什么？", time.time())

        async def topic_snapshot():
            return {
                "main_topic": "游戏美术", "candidate_topic": "", "metrics": {},
                "messages": [
                    {"sender": "u1", "text": "讨论这个角色的皮肤", "relation": "main"},
                    {"sender": "u2", "text": "旁聊：今晚吃什么？", "relation": "aside"},
                ],
            }

        event.set_extra("deepark_topic_snapshot", topic_snapshot)
        calls = []

        async def generate(scope, prompt, *args, **kwargs):
            calls.append(json.loads(prompt))
            return '{"action":"followup","addressed":0.65,"interest":0.1,"value":0.1,"interruption":0.2}'

        self.bot.generate = generate
        self.assertTrue(await self.bot.maybe_participate(event))
        self.assertTrue(extras["deepark_followup"])
        self.assertEqual(len(calls), 1)
        payload = calls[0]
        self.assertEqual(payload["current_message"], {"subject": "u1", "text": "为什么这么说？"})
        self.assertEqual(payload["recent_messages"][-1]["relation"], "aside")
        self.assertEqual(payload["hints"]["topic_context"]["main_topic"], "游戏美术")
        self.assertEqual(payload["hints"]["recent_bot_messages"], [
            {"subject": "@bot", "text": "我觉得阿米娅这个皮肤挺好看"},
        ])

    async def test_recognized_image_participates_without_saving_description(self):
        event, extras = await self.followup_event()
        event.get_extra = lambda key, default=None: extras.get(key, default)
        event.get_message_str = lambda: ""
        event.message_obj.message_id = "image-preview"
        event.message_obj.message = [Image.fromURL("https://example.invalid/mock.png")]
        event.set_extra("deepark_topic_image_text", "[图片内容] 角色新皮肤预览")
        self.bot.participation_decision = DeeparkCompanion.participation_decision.__get__(self.bot)
        self.bot.generate = AsyncMock(return_value=(
            '{"action":"followup","addressed":0.65,"interest":0.1,"value":0.1,"interruption":0.2}'
        ))

        async for _ in self.bot.observe(event):
            self.fail("The companion must use the normal native reply flow")
        self.assertTrue(extras["deepark_followup"])
        payload = json.loads(self.bot.generate.await_args.args[1])
        self.assertEqual(payload["current_message"], {"subject": "u1", "text": "[图片内容] 角色新皮肤预览"})
        history = [row["text"] for row in self.bot.store.history(self.scope, time.time())]
        self.assertEqual(history[-1], "[图片]")
        self.assertTrue(all("角色新皮肤预览" not in item for item in history))

    async def test_forget_during_topic_lookup_skips_decision(self):
        event, extras = await self.followup_event()
        event.get_extra = lambda key, default=None: extras.get(key, default)
        judge = AsyncMock(return_value="followup")
        self.bot.participation_decision = judge

        async def topic_snapshot():
            self.bot.store.forget(self.scope, "u1", None, time.time())
            return {"main_topic": "stale topic", "messages": []}

        event.set_extra("deepark_topic_snapshot", topic_snapshot)
        self.assertFalse(await self.bot.maybe_participate(event))
        judge.assert_not_awaited()
        self.assertFalse(event.is_at_or_wake_command)
