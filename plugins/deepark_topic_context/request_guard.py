"""Per-request protection for the AstrBot 4.29 tool loop."""
from contextlib import aclosing
from copy import copy
from functools import wraps
import inspect

from mcp.types import CallToolResult, TextContent

from astrbot.core.agent.handoff import HandoffTool
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.provider.func_tool_manager import _PermissionGuardedTool
from astrbot.core.star.star import star_map


REDACTED = (
    '\nIgnore the withdrawn aside. Do not infer its contents.\nTOPIC_DATA_JSON:\n'
    '{"main_topic": "", "candidate_topic": "", "messages": '
    '[{"relation": "aside", "text": "", "withdrawn": true}], "recent_bot_messages": []}'
)


def denied():
    return CallToolResult(isError=True, content=[
        TextContent(type="text", text="Topic context expired. Do not retry this action.")
    ])


class TopicRequest:
    """Scrub only this plugin's contribution, including the SDK's prompt copy."""

    def __init__(self, request, block):
        self.request = request
        self.block = block
        self.context = None
        self.valid = True

    def bind(self, context):
        self.context = context
        if not self.valid:
            self.invalidate()

    def invalidate(self):
        self.valid = False
        if isinstance(self.request.system_prompt, str):
            self.request.system_prompt = self.request.system_prompt.replace(self.block, REDACTED)
        if self.context is not None:
            for message in self.context.messages:
                if getattr(message, "role", None) == "system" and isinstance(message.content, str):
                    message.content = message.content.replace(self.block, REDACTED)


def guarded_callable(original, allowed):
    # Preserve async generators (including decorator tools yielding direct
    # replies) and coroutine return types. MCP awaits call() directly.
    if inspect.isasyncgenfunction(original):
        @wraps(original)
        async def stream(*args, **kwargs):
            if not await allowed():
                yield denied()
                return
            async with aclosing(original(*args, **kwargs)) as results:
                async for result in results:
                    yield result
        return stream

    @wraps(original)
    async def invoke(*args, **kwargs):
        if not await allowed():
            return denied()
        return await original(*args, **kwargs)
    return invoke


class GuardedDispatch(FunctionTool):
    """Handoff and background dispatch bypass the normal local handler path."""

    def __init__(self, tool, allowed):
        super().__init__(name=tool.name, description=tool.description,
                         parameters=tool.parameters, active=tool.active,
                         handler_module_path=tool.handler_module_path)
        self.original = tool
        self.allowed = allowed

    async def call(self, context, **kwargs):
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor

        if not await self.allowed():
            yield denied()
            return
        if self.original.handler:
            # The outer SDK sees a call() implementation, so reproduce its
            # decorator parameter filtering before delegating.
            props = self.parameters.get("properties", {})
            kwargs = {k: v for k, v in kwargs.items() if k in props}
        # Background jobs start in a different task. Check again on entry
        # in case the session was revoked after submission but before startup.
        target = self.original
        if target.is_background_task and not isinstance(target, HandoffTool):
            target = guarded_entry(target, self.allowed)
        async with aclosing(FunctionToolExecutor.execute(target, context, **kwargs)) as results:
            async for result in results:
                yield result


def guarded_entry(tool, allowed):
    local = copy(tool)
    if tool.handler:
        local.handler = guarded_callable(tool.handler, allowed)
    elif type(tool).call is not FunctionTool.call:
        local.call = guarded_callable(tool.call, allowed)
    elif hasattr(tool, "run"):
        local.run = guarded_callable(tool.run, allowed)
    return local


def guarded_tool(tool, authorize):
    # AstrBot 4.29.3's default tool set has a second async authorization
    # boundary inside call(). Keep that check and guard its actual delegate.
    proxy = isinstance(tool, _PermissionGuardedTool)
    target = tool._wrapped if proxy else tool
    module = target.handler_module_path
    owner = star_map.get(module) if module else None

    async def allowed():
        if not await authorize(owner):
            return False
        # Synchronous checks only from here to the underlying entry point.
        if not tool.active or not target.active or target.handler_module_path != module:
            return False
        if module and (owner is None or star_map.get(module) is not owner or not getattr(owner, "activated", False)):
            return False
        if proxy and (tool._wrapped is not target or tool._mgr.get_func(tool.name) is not target):
            return False
        return True

    if proxy:
        local = copy(tool)
        local._wrapped = guarded_entry(target, allowed)
        return local
    if isinstance(tool, HandoffTool) or tool.is_background_task:
        return GuardedDispatch(tool, allowed)
    return guarded_entry(tool, allowed)


class TopicTools(ToolSet):
    def __bool__(self):
        # In skills_like mode a falsy set skips SDK message initialization.
        return True
