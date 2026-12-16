"""Topic-only adapter for the AstrBot 4.29.3 background completion path.

The SDK wake method checks its stop signal across awaits, but has no
authorization callback between history lookup, agent build and execution.
Use the same SDK services locally so other plugins keep their own executor.
"""
import json
from contextlib import aclosing
from copy import copy

from astrbot.core import astr_agent_tool_exec as sdk
from astrbot.core import astr_main_agent

from .request_guard import denied, guarded_tool


def _config(ctx, scope, timeout):
    cfg = ctx.get_config(umo=scope) or {}
    provider = cfg.get("provider_settings") or {}
    agent = cfg.get("agent_runner", {}).get("config", {})
    persona = agent.get("persona", {})
    steps = sdk.coerce_int_config(
        agent.get("misc", {}).get("max_steps", 128), default=128, min_value=1,
        field_name="agent_runner.config.misc.max_steps",
    )
    config = astr_main_agent.MainAgentBuildConfig(
        tool_call_timeout=timeout,
        fallback_provider_ids=agent.get("model", {}).get("fallback_provider_ids", []),
        **sdk.resolve_context_compression_config(agent.get("compression", {})),
        streaming_response=provider.get("stream", False),
        llm_safety_mode=persona.get("safety_mode", True),
        safety_mode_strategy=persona.get("safety_mode_strategy", "system_prompt"),
        computer_use_runtime=provider.get("computer_use_runtime", "none"),
        sandbox_cfg=provider.get("sandbox", {}),
        provider_settings=provider,
    )
    return config, steps


def _send_tool(tool, scope, current, stop, snapshot):
    local = copy(tool)

    async def send(context, **kwargs):
        if stop.is_set() or context.context.event.unified_msg_origin != scope:
            return denied()
        authorized = await current()
        if not tool.active:
            return denied()
        if not authorized:
            # Reset/deletion and explicit cancellation have no grace period.
            if not snapshot.session_revoked and (stop.is_set() or not snapshot.valid):
                return denied()
            messages = kwargs.get("messages")
            if ((kwargs.get("session") or scope) != scope
                    or not isinstance(messages, list) or not messages
                    or not all(isinstance(m, dict) and m.get("type") == "plain" for m in messages)):
                return denied()
            # Shared by concurrent jobs from this request. No await between
            # checking and consuming the single attempt, even on send failure.
            if not snapshot.final_send_available:
                return denied()
            snapshot.final_send_available = False
        return await tool.call(context, **kwargs)

    local.call = send
    return local


async def wake_if_authorized(permitted, snapshot, authorize, run_context, *, task_id, tool_name, result_text,
                             tool_args, note, summary_name, extra_result_fields=None):
    origin = run_context.context.event
    ctx = run_context.context.context
    stop = sdk.active_event_registry.get_background_stop_signal(origin)

    async def current():
        return not stop.is_set() and await permitted() and not stop.is_set()

    if not await current():
        return
    scope = origin.unified_msg_origin
    session = sdk.MessageSession.from_str(scope)
    event = sdk.CronMessageEvent(
        context=ctx, session=session, message=note, message_type=session.message_type,
        extras={"_background_stop_signal": stop},
    )
    event.role = origin.role
    conversation = await astr_main_agent._get_session_conv(event=event, plugin_context=ctx)
    if not await current():
        return

    # Only expose arguments and the send tool after the history read is authorized.
    result = dict(task_id=task_id, tool_name=tool_name, result=result_text, tool_args=tool_args)
    result.update(extra_result_fields or {})
    event.set_extra("background_task_result", result)
    manager = ctx.get_llm_tool_manager()
    sender = manager.get_builtin_tool(sdk.SendMessageToUserTool)
    request = sdk.ProviderRequest(
        conversation=conversation, contexts=json.loads(conversation.history),
        system_prompt=sdk.BACKGROUND_TASK_RESULT_WOKE_SYSTEM_PROMPT.format(
            background_task_result=json.dumps(result, ensure_ascii=False)
        ),
        # Preserve the SDK 4.29.3 wake prompt for authorized jobs.
        prompt=(
            "Proceed according to your system instructions. "
            "Output using same language as previous conversation. "
            "If you need to deliver the result to the user immediately, "
            "you MUST use `send_message_to_user` tool to send the message directly to the user, "
            "otherwise the user will not see the result. "
            "After completing your task, summarize and output your actions and results."
        ),
        func_tool=sdk.ToolSet(tools=[sender]),
    )
    config, steps = _config(ctx, scope, run_context.tool_call_timeout)
    built = await astr_main_agent.build_main_agent(
        event=event, plugin_context=ctx, config=config, req=request,
    )
    if not built:
        sdk.logger.warning("topic background agent unavailable")
        return
    if not await current():
        return
    runner = built.agent_runner

    async def background_access(owner, registry, name):
        return await authorize(owner, registry, name) and await current()

    # The builder can add tools. Protect the actual set used by this runner
    # without changing cached builtins or another request's tool instances.
    if runner.req.func_tool is not None:
        runner.req.func_tool = sdk.ToolSet(tools=[
            _send_tool(tool, scope, current, stop, snapshot)
            if tool is sender and type(tool) is sdk.SendMessageToUserTool
            else guarded_tool(tool, background_access, manager, snapshot)
            for tool in runner.req.func_tool.tools
        ])
    async with aclosing(runner.step_until_done(steps)) as responses:
        async for response in responses:
            if getattr(response, "type", None) == "tool_call_result" and not await current():
                return
    if not await current():
        return
    response = runner.get_final_llm_resp()
    summary = f"[BackgroundTask] {summary_name} (task_id={task_id}) finished. Result: {result_text or 'no content'}"
    if response and response.completion_text:
        summary += f"\nI finished the task, here is the result: {response.completion_text}"
    await sdk.persist_agent_history(
        ctx.conversation_manager, event=event, req=request, summary_note=summary,
    )
