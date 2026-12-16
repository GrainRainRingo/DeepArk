"""Per-request protection for the AstrBot 4.29 tool loop."""
from contextlib import aclosing
from copy import copy
from functools import wraps
import inspect

from mcp.types import CallToolResult, TextContent

from astrbot.core.agent.handoff import HandoffTool
from astrbot.core.agent.mcp_client import MCPTool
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
        TextContent(type="text", text="Tool call not authorized for this request. Do not retry.")
    ])


class TopicRequest:
    """Scrub only this plugin's contribution, including the SDK's prompt copy."""

    def __init__(self, request, block):
        self.request = request
        self.block = block
        self.context = None
        self.valid = True
        self.background_stop = None
        self.session_revoked = False
        self.final_send_available = True

    def bind(self, context):
        self.context = context
        if not self.valid:
            self.invalidate()

    def invalidate(self):
        self.valid = False
        if self.background_stop is not None:
            self.background_stop.set()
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

    def __init__(self, tool, allowed, snapshot, authorize):
        super().__init__(name=tool.name, description=tool.description,
                         parameters=tool.parameters, active=tool.active,
                         handler_module_path=tool.handler_module_path)
        self.original = tool
        self.allowed = allowed
        self.snapshot = snapshot
        self.authorize = authorize

    async def call(self, context, **kwargs):
        from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor, active_event_registry

        if not await self.allowed():
            yield denied()
            return
        if self.original.handler:
            # The outer SDK sees a call() implementation, so reproduce its
            # decorator parameter filtering before delegating.
            props = self.parameters.get("properties", {})
            kwargs = {k: v for k, v in kwargs.items() if k in props}
        target = self.original
        executor = FunctionToolExecutor
        handoff = isinstance(target, HandoffTool)
        background = kwargs.get("background_task") if handoff else target.is_background_task
        if background:
            # SDK 4.29 wakes the main agent even on an error result. Scope the
            # veto to this submission, never patch the shared executor.
            self.snapshot.background_stop = active_event_registry.get_background_stop_signal(
                context.context.event
            )
            rejected = False

            async def permitted():
                nonlocal rejected
                if rejected or not await self.allowed():
                    rejected = True
                return not rejected

            class TopicExecutor(FunctionToolExecutor):
                @classmethod
                async def _wake_main_agent_for_background_result(cls, *args, **params):
                    from .background import wake_if_authorized
                    await wake_if_authorized(permitted, self.snapshot, self.authorize, *args, **params)

                @classmethod
                async def _do_handoff_background(cls, *args, **params):
                    if await permitted():
                        await super()._do_handoff_background(*args, **params)

            executor = TopicExecutor
            if not handoff:
                target = guarded_entry(target, permitted)
        async with aclosing(executor.execute(target, context, **kwargs)) as results:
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


class StrictPermissions:
    """Request-local check for the SDK proxy, whose default reader fails open."""

    def __init__(self, allowed):
        self.allowed = allowed

    async def _check_tool_permission(self, name, context):
        return None if await self.allowed() else denied()


def guarded_tool(tool, authorize, manager, snapshot):
    proxy = isinstance(tool, _PermissionGuardedTool)
    target = tool._wrapped if proxy else tool
    name = target.name
    module = target.handler_module_path
    owner = star_map.get(module) if module else None
    registered = proxy or isinstance(target, MCPTool) or bool(module)
    if proxy:
        manager = tool._mgr
    elif manager is not None and not registered and not any(t is target for t in manager.func_list):
        # Request-local tools and SDK builtins are not plugin registrations.
        manager = None

    async def allowed():
        if not await authorize(owner, manager, name):
            return False
        # Synchronous checks only from here to the underlying entry point.
        if registered and manager is None:
            return False
        if not tool.active or not target.active or target.handler_module_path != module:
            return False
        if module and (owner is None or star_map.get(module) is not owner
                       or not getattr(owner, "activated", False)):
            return False
        if proxy and tool._wrapped is not target:
            return False
        if target.name != name or (manager is not None and manager.get_func(name) is not target):
            return False
        return True

    if proxy:
        local = copy(tool)
        # Retain the SDK's handler/call/run dispatch but do not let a failed
        # global_get silently fall back to member permission.
        local._mgr = StrictPermissions(allowed)
        return local
    if isinstance(tool, HandoffTool) or tool.is_background_task:
        return GuardedDispatch(tool, allowed, snapshot, authorize)
    return guarded_entry(tool, allowed)


class TopicTools(ToolSet):
    def __init__(self, request, tools):
        super().__init__(tools=tools)
        self._request = request

    # SDK 4.29.3 otherwise asks the provider for arguments before any
    # authorization hook. Supply the complete schema on the first call.
    def get_light_tool_set(self):
        from astrbot.core.astr_main_agent_resources import TOOL_CALL_PROMPT, TOOL_CALL_PROMPT_SKILLS_LIKE_MODE

        # build_main_agent appends the two-stage instruction after injection.
        # Runner.reset calls this before copying the prompt to its messages.
        prefix, marker, suffix = self._request.system_prompt.rpartition("\n" + TOOL_CALL_PROMPT_SKILLS_LIKE_MODE)
        if marker:
            self._request.system_prompt = prefix + "\n" + TOOL_CALL_PROMPT + suffix
        return ToolSet(tools=[tool for tool in self.tools if tool.active])

    def get_param_only_tool_set(self):
        return ToolSet()

    def __bool__(self):
        # In skills_like mode a falsy set skips SDK message initialization.
        return True
