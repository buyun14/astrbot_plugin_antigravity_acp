"""单轮 ACP 执行编排，通过显式状态和依赖注入保持会话池边界。"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

from .builtin_tools import BuiltinDenied, is_known_builtin
from .config import AdminBuiltins
from .errors import AgyError, classified_error
from .failure_guard import ProbeLease
from .messages import (
    TRANSIENT_SYSTEM_NOTICE,
    ConversationInput,
    PromptContext,
    ToolContinuationTail,
    digest,
    history_image_blocks,
    plan_prompt,
    text_bytes,
    tool_continuation_tail,
)
from .session_policy import (
    ReuseDecision,
    SentWindow,
    decide_reuse,
    strip_upstream_capacity_notices,
)
from .telemetry import TurnMeter
from .tools import PendingCall, ToolBroker, ToolSnapshot
from .transport import AcpClient, Event, image_capability

_MAX_LATE_TOOL_RESULT_AGE = 3600


@dataclass
class TimedOutTool:
    """保留迟到工具结果单次重建所需的会话凭据。"""

    signal: asyncio.Event
    expires_at: float
    history_hashes: list[str]
    source_revision: str | None
    transient_hash: str


@dataclass
class TurnHooks:
    """每次从原入口绑定依赖，保留宿主和测试的替换位置。"""

    select: Callable[..., Awaitable[object]]
    tool_events: Callable[..., AsyncIterator[Event]]
    result_text_bytes: Callable[..., int]
    monotonic: Callable[[], float]
    warn: Callable[..., object]


@dataclass
class TurnExecutionState:
    """保存本轮输入与可变执行状态，各阶段共享同一份结算事实。"""

    request: ConversationInput
    key: str | None
    model: str
    effort: str
    snapshot: ToolSnapshot | None
    local_meter: TurnMeter
    temporary: bool = False
    provider_id: str = ""
    logical_request_id: str | None = None
    request_fingerprint: str | None = None
    continuation: bool = False
    claimed_half_open: ProbeLease | None = None
    allow_builtins: bool | AdminBuiltins = False
    host_signal: asyncio.Event | None = None
    finalizing: bool = False
    late_tool_result: bool = False
    tail: ToolContinuationTail | None = None
    protected_tail: ToolContinuationTail | None = None
    completed: bool = False
    output_seen: bool = False
    failure_exc: BaseException | None = None
    cancelled: bool = False
    generation_started: bool = False
    last_tool: PendingCall | None = None
    text_parts: list[str] = field(default_factory=list)
    turn_index: int = 0
    sent_start: int = 0
    omitted: int = 0
    decision: ReuseDecision | None = None
    context: PromptContext | None = None
    client: AcpClient | None = None
    broker: ToolBroker | None = None
    retain_for_late_result: bool = False
    prompt: list[dict] = field(default_factory=list)


def validate_recovery_gate(runtime, session, state: TurnExecutionState, hooks: TurnHooks):
    """验证迟到结果和无工具收尾，预算通过后才消耗恢复标记。"""
    state.tail = tool_continuation_tail(state.request.messages)
    if state.late_tool_result:
        timed_out_tool = session.timed_out_tool
        if (
            state.tail is None
            or timed_out_tool is None
            or timed_out_tool.signal is not state.host_signal
            or timed_out_tool.signal.is_set()
            or hooks.monotonic() >= timed_out_tool.expires_at
            or not session.matches_live_context(state.request, state.model, state.effort)
            or state.request.source_revision != timed_out_tool.source_revision
            or state.request.transient_hash != timed_out_tool.transient_hash
            or state.request.hashes[:state.tail.tool_index] != timed_out_tool.history_hashes
            or session.broker is None
        ):
            raise AgyError(
                "TOOL_TIMEOUT", "原工具执行已超时，迟到结果已失效或与原工具轮不匹配。",
                no_retry=True, no_fallback=True,
            )
    elif state.finalizing and state.host_signal is not None and state.tail is not None:
        # 仅将当前宿主运行已完成的无工具收尾后追加的一组闭合交换作为引用历史。
        if (
            session.finalization_signal is not state.host_signal
            or not session.matches_live_context(state.request, state.model, state.effort)
            or state.tail.tool_index < 1
            or not state.request.messages[state.tail.tool_index - 1].get("tool_calls")
            or state.request.hashes[:state.tail.tool_index - 1] != session.host_expected[:-1]
            or state.tail.call_id in runtime.tool_outcomes
        ):
            raise AgyError("TOOL_STALE", "无工具收尾已过期或历史不匹配，拒绝旧工具结果。")
    state.protected_tail = state.tail
    if state.finalizing and state.tail is None:
        state.protected_tail = tool_continuation_tail(
            state.request.messages[:-1], allow_historical=True,
        )
    if (state.late_tool_result or state.finalizing) and state.protected_tail is not None:
        index = state.protected_tail.tool_index
        annotations = (
            state.request.messages[index + 1]["content"]
            if state.protected_tail.has_images else None
        )
        hooks.result_text_bytes(
            state.request.messages[index]["content"], annotations,
            session.broker.result_bytes if state.late_tool_result else 0,
            runtime.settings.tool_result_bytes,
        )
    session.finalization_signal = None
    session.timed_out_tool = None


async def recheck_failures(runtime, state: TurnExecutionState):
    """排队期间同模型可能进入冷却。不要重复领取半开资格或阻塞工具结果。"""
    if state.continuation or not state.provider_id:
        return
    meter = state.local_meter
    owns_probe = state.claimed_half_open and state.claimed_half_open.current
    check = await runtime.failure_guard.check(
        (state.provider_id, state.model),
        state.request_fingerprint,
        state.logical_request_id,
        session_key=state.key,
        empty_ttl=runtime.settings.empty_dedupe_ttl,
        quota_ttl=0 if owns_probe or meter.tool_result_supplied else runtime.settings.quota_cooldown,
    )
    if not check.allowed:
        error = check.rejection()
        meter.origin_turn_id = error.origin_turn_id
        meter.no_fallback |= error.no_fallback
        meter.finish(status="short_circuited", error_code=error.code)
        raise error
    if check.half_open_scope:
        state.claimed_half_open = ProbeLease(runtime.failure_guard, check.half_open_scope)


async def prepare_turn_prompt(runtime, session, state: TurnExecutionState, hooks: TurnHooks):
    """决定复用或重建，准备图片、临时数据和受控斜杠命令提示词。"""
    tombstone = None if state.temporary else runtime.telemetry.consume_tombstone(state.key)
    state.decision = decide_reuse(
        session,
        state.request,
        state.model,
        state.effort,
        state.snapshot,
        temporary=state.temporary,
        tombstone=tombstone,
        allow_builtins=state.allow_builtins,
    )
    state.local_meter.set_decision(
        reused=state.decision.reuse, reasons=state.decision.reasons,
        history_relation=state.decision.history_relation,
    )
    state.context = state.request.prompt_context
    reuse = state.decision.reuse
    state.turn_index = session.turn_counter + 1 if reuse else 1
    protected = (
        state.protected_tail.tool_index
        if state.protected_tail and (state.late_tool_result or state.finalizing)
        else None
    )
    messages = state.request.messages[-1:] if reuse else state.request.messages
    budget = runtime.settings.history_bytes

    def prepare(commands):
        return plan_prompt(
            messages, budget, protected_tool=protected,
            keep_recent_image_turns=runtime.settings.keep_recent_image_turns,
            context=state.context, turn_index=state.turn_index,
            had_transient=reuse and session.had_transient, extra_commands=commands,
        )

    plan = prepare(getattr(session.client, "available_commands", ()) if reuse else ())
    if not reuse:
        system_for_home = (
            (
                f"{state.context.stable_system}\n\n{TRANSIENT_SYSTEM_NOTICE}"
                if state.context.stable_system
                else TRANSIENT_SYSTEM_NOTICE
            )
            if state.context.structured
            else state.request.system
        )
        try:
            if state.allow_builtins:
                result = await runtime.open(
                    session, system_for_home, state.snapshot, allow_builtins=state.allow_builtins,
                )
            else:
                result = await runtime.open(session, system_for_home, state.snapshot)
        finally:
            state.local_meter.bind_session(session)
        assert session.client
        await hooks.select(
            session.client, result, state.model, state.effort,
            fallback_effort=runtime.settings.thought_level,
        )
        session.system_hash = state.request.system_hash
        session.system_structured = state.request.system_structured
        session.model, session.effort = state.model, state.effort
        session.had_transient = False

    assert session.client
    if not reuse and any(p["type"] == "text" and "/" in p["text"] for p in plan.current):
        await session.client.wait_for_available_commands()
        if runtime.stopped:
            raise AgyError("CLOSED", "插件已停用。")
        commands = getattr(session.client, "available_commands", ())
        if commands:
            # Late command metadata can expand the current text. Repack from the original
            # messages rather than truncating an already quoted turn.
            plan = prepare(commands)

    load_images = state.request.load_history_images
    state.request.load_history_images = None
    images = []
    current_has_image = any(p["type"] == "image" for p in plan.current)
    if current_has_image or plan.image_turns:
        if image_capability(getattr(session.client, "capabilities", {})):
            loaded = None
            if load_images and plan.image_turns:
                loaded = await load_images(plan.image_turns, plan.image_slots)
                if runtime.stopped:
                    raise AgyError("CLOSED", "插件已停用。")
            images = history_image_blocks(plan, loaded)
        elif current_has_image:
            raise AgyError("IMAGE_CAPABILITY", "当前 CLI/model 没有声明图片输入能力。")
    state.prompt = plan.render(images)
    prompt_bytes = text_bytes(state.prompt)
    if prompt_bytes > budget:
        raise AgyError("INPUT_LIMIT", "最终发送文本超过字节预算，请缩短输入。")
    state.omitted = plan.omitted
    state.sent_start = len(state.request.messages) - 1 if reuse else state.omitted

    state.local_meter.mode = "tools" if session.broker is not None else "chat"

    # 模型已按 CLI 目录校验；复用会话也已在初始协商时完成校验。
    state.local_meter.model = state.model
    selection = getattr(session.client, "model_selection", None)
    if selection is not None:
        state.local_meter.effort = selection.effective_effort
    state.local_meter.set_decision(
        reused=state.decision.reuse,
        reasons=state.decision.reasons,
        history_relation=state.decision.history_relation,
        prompt_bytes=prompt_bytes,
        current_bytes=plan.current_bytes,
        transient_wire_bytes=plan.transient_bytes,
        replay_bytes=prompt_bytes - plan.current_bytes - plan.transient_bytes,
        omitted_messages=state.omitted,
        native_session_id=getattr(session.client, "session_id", None),
    )


def finalize_turn_done(runtime, session, state: TurnExecutionState, hooks: TurnHooks, event):
    """校验终态并归因空响应，成功后提交历史、守卫和用量。"""
    result = event.result or {}
    state.local_meter.observe_usage(result, source="acp_terminal")
    reason = result.get("stopReason")
    if reason == "cancelled":
        raise AgyError("CANCELLED", "AGY 取消了本轮请求。")
    if not isinstance(reason, str):
        raise AgyError("PROTOCOL", "ACP 终态原因类型无效。")
    if reason not in {"end_turn", "max_tokens"}:
        raise AgyError(
            "STOP",
            "AGY 未正常结束本轮，请在 CLI 检查限制或拒绝原因。",
        )
    raw_answer = "".join(state.text_parts)[len(state.request.consumed_text) :]
    answer, stripped_notices = strip_upstream_capacity_notices(
        raw_answer
    )
    if not answer.strip():
        if result.get("agy_retry_error"):
            raise classified_error(result["agy_retry_error"])
        if stripped_notices:
            hooks.warn(
                "AGY 丢弃了 %s 条上游容量告警，剩余正文为空。",
                stripped_notices,
            )
            raise AgyError(
                "RATE_LIMIT",
                "AGY 上游容量不可用，请稍后重试。",
            )
        if reason == "end_turn" and getattr(session.client, "permission_errors", None):
            if any(is_known_builtin(d.tool_name) for d in session.client.permission_errors):
                raise BuiltinDenied()
            if session.broker is None:
                raise AgyError(
                    "TOOL_PERMISSION",
                    "AGY 工具权限请求被安全策略拒绝，随后 CLI 结束了本轮且未返回正文。"
                    "当前会话未启用工具，请继续正常提问。",
                )
            raise AgyError(
                "TOOL_PERMISSION",
                "AGY 工具权限请求被安全策略拒绝，随后 CLI 结束了本轮且未返回正文。"
                "可能是内置工具被拒后 CLI 未将拒绝结果回喂模型；"
                "请使用已暴露的 AstrBot MCP 工具，或改用纯聊天模式。",
            )
        raise AgyError("EMPTY", "AGY 没有返回正文。")
    if stripped_notices:
        hooks.warn(
            "AGY 已过滤 %s 条上游容量告警，仅保留正文。",
            stripped_notices,
        )
    assistant_hash = digest(
        {"role": "assistant", "content": answer}
    )
    sent_hashes = state.request.hashes
    session.host_expected = sent_hashes + [assistant_hash]
    if state.finalizing and state.tail is None:
        session.finalization_signal = state.host_signal
    if state.request.persisted_user is not None:
        index, persisted_hash = state.request.persisted_user
        session.host_expected[index] = persisted_hash
    # 纳入提示词执行期间追加的工具交换。
    window_tail = sent_hashes[state.sent_start:] + [assistant_hash]
    if state.decision.reuse and session.sent_window is not None:
        session.sent_window.hashes.extend(window_tail)
        session.sent_window.window_hash = digest(
            session.sent_window.hashes
        )
    else:
        session.sent_window = SentWindow(
            hashes=window_tail,
            omitted_messages=state.omitted,
            window_hash=digest(window_tail),
        )
    session.turn_counter = state.turn_index
    session.had_transient = bool(
        state.context.structured
        and state.context.transient_data not in (None, "")
        and not state.context.clear_transient
    )
    # A concurrent success must not clear a newer restriction.
    if state.claimed_half_open and state.claimed_half_open.current:
        runtime.failure_guard.record_success((state.provider_id, state.model))
        state.claimed_half_open.consume()
    state.completed = True
    state.local_meter.finish(status="ok")
    event = Event("done", text=answer, result=result)
    return event


def settle_turn_exit(runtime, session, state: TurnExecutionState, hooks: TurnHooks):
    """结束工具授权并结算退出，保留一次迟到回填或安排会话退休。"""
    if state.generation_started:
        state.client.on_auto_builtin = None
        state.local_meter.observe_client(state.client)
        state.local_meter.auto_builtin_possible |= getattr(state.client, "auto_builtin_possible", False)
        if state.broker:
            state.broker.end_turn()
    # 部分输出或取消的轮次不能成为可复用的历史前缀。
    short_circuited = (
        isinstance(state.failure_exc, AgyError) and state.failure_exc.no_retry
        and state.local_meter.finished and not state.local_meter.request_sent
    )
    if short_circuited:
        if state.claimed_half_open:
            state.claimed_half_open.release()
    elif not state.completed:
        latest_usage = (
            getattr(state.client, "latest_usage", None)
            if state.generation_started and state.local_meter.request_sent else None
        )
        if latest_usage is not None:
            latest_source = (
                getattr(state.client, "latest_usage_source", None)
                or "acp_error"
            )
            state.local_meter.observe_usage(
                {"usage": latest_usage},
                source=latest_source,
            )
        state.retain_for_late_result = False
        if state.last_tool is not None and state.last_tool.execution_timed_out:
            error_code = "TOOL_TIMEOUT"
            state.cancelled = False
            runtime.tool_timeouts[state.last_tool.id] = None
            if len(runtime.tool_timeouts) > 256:
                del runtime.tool_timeouts[next(iter(runtime.tool_timeouts))]
            if (
                state.host_signal is not None
                and not state.host_signal.is_set()
                and not runtime.stopped
                and session.client is not None
                and session.client.alive
            ):
                # 保留存活会话作为单次历史重建的凭据，禁止复用已中断的原生提示词。
                text = "".join(state.text_parts)[len(state.request.consumed_text):]
                session.timed_out_tool = TimedOutTool(
                    state.host_signal,
                    hooks.monotonic()
                    + min(runtime.settings.idle_ttl, _MAX_LATE_TOOL_RESULT_AGE),
                    state.request.hashes + [digest(state.last_tool.assistant_message(text))],
                    state.request.source_revision,
                    state.request.transient_hash,
                )
                session.host_expected.clear()
                state.retain_for_late_result = True
        else:
            error_code = (
                state.failure_exc.code if isinstance(state.failure_exc, AgyError)
                else "CANCELLED" if state.cancelled else "UPSTREAM"
            )
        if not state.temporary and not runtime.stopped:
            if state.cancelled or error_code == "CANCELLED":
                tombstone_reason = "abort"
            elif error_code in {"TRANSPORT", "STARTUP_EXIT"} or (
                session.client is not None
                and not getattr(session.client, "alive", True)
            ):
                tombstone_reason = "process_dead"
            else:
                tombstone_reason = "previous_error"
            runtime.telemetry.record_eviction(state.key, tombstone_reason)
        if state.provider_id and not state.cancelled:
            runtime.failure_guard.record_failure(
                (state.provider_id, state.model),
                state.request_fingerprint,
                error_code,
                origin_turn_id=state.local_meter.turn_id,
                retry_after=getattr(state.failure_exc, "retry_after", None),
                logical_request_id=state.logical_request_id,
                session_key=state.key,
                empty_ttl=runtime.settings.empty_dedupe_ttl,
                quota_ttl=runtime.settings.quota_cooldown,
                continuation=state.continuation,
            )
            if state.claimed_half_open:
                state.claimed_half_open.consume()
        elif state.claimed_half_open:
            state.claimed_half_open.release()
        state.local_meter.observe_output(
            has_output=state.output_seen or state.local_meter.tool_calls > 0
        )
        state.local_meter.no_fallback |= getattr(state.failure_exc, "no_fallback", False)
        state.local_meter.finish(
            status="cancelled" if state.cancelled else "error",
            error_code=error_code,
        )
        session.retire_on_release = not state.retain_for_late_result
    elif state.local_meter.context["upstream_compaction_detected"]:
        # 交付和宿主工具续轮均已终结，仅在工具副作用完成后退休。
        if not state.temporary and not runtime.stopped:
            runtime.telemetry.record_eviction(state.key, "upstream_compaction_detected")
        session.retire_on_release = True


async def run_stream_turn(
    runtime,
    request: ConversationInput,
    key: str | None,
    model: str,
    effort: str,
    snapshot: ToolSnapshot | None = None,
    *,
    hooks: TurnHooks | Callable[[], TurnHooks],
    meter: TurnMeter | None = None,
    provider_id: str = "",
    logical_request_id: str | None = None,
    request_fingerprint: str | None = None,
    continuation: bool = False,
    claimed_half_open: ProbeLease | None = None,
    allow_builtins: bool | AdminBuiltins = False,
    host_signal: asyncio.Event | None = None,
    finalizing: bool = False,
    late_tool_result: bool = False,
    queue_deadline: float | None = None,
) -> AsyncIterator[Event]:
    """在租约内执行一轮，按原有边界关闭事件源和结算取消。"""
    if callable(hooks):
        hooks = hooks()
    temporary = key is None
    local_meter = meter
    if local_meter is None:
        local_meter = runtime.telemetry.start_turn(
            provider=provider_id,
            session_key_raw=key,
            mode="tools" if ((snapshot and snapshot.tools) or allow_builtins) else "chat",
            model=model if model in runtime.model_cache else "",
            effort=effort,
            system_bytes=request.system_bytes,
            transient_bytes=len((request.transient_data or "").encode()),
            tool_schema_bytes=getattr(snapshot, "schema_bytes", 0) if snapshot else 0,
        )

    state = TurnExecutionState(
        request=request, key=key, model=model, effort=effort, snapshot=snapshot,
        local_meter=local_meter, temporary=temporary, provider_id=provider_id,
        logical_request_id=logical_request_id, request_fingerprint=request_fingerprint,
        continuation=continuation, claimed_half_open=claimed_half_open,
        allow_builtins=allow_builtins, host_signal=host_signal,
        finalizing=finalizing, late_tool_result=late_tool_result,
    )

    async with runtime.lease(key or uuid.uuid4().hex, temporary, deadline=queue_deadline) as session:
        validate_recovery_gate(runtime, session, state, hooks)
        local_meter.bind_session(session)
        try:
            await recheck_failures(runtime, state)
            await prepare_turn_prompt(runtime, session, state, hooks)
            if state.omitted:
                yield Event("history_trimmed", result={"omitted_messages": state.omitted})
                if runtime.stopped:
                    raise AgyError("CLOSED", "插件已停用。")
            state.client, state.broker = session.client, session.broker
            state.client.on_auto_builtin = state.local_meter.mark_auto_builtin_possible
            if state.broker:
                state.broker.begin_turn(on_builtin_call=state.local_meter.record_builtin_call)
            state.text_parts = []
            # 复用客户端在下一轮开始前重置，涵盖生成器尚未写出提示词时的错误。
            session.client.prompt_sent = False
            state.generation_started = True
            turn = hooks.tool_events(session.client, state.prompt, session.broker)
            try:
                async for event in turn:
                    state.local_meter.observe_client(state.client)
                    if event.kind == "usage":
                        payload = event.result or {}
                        state.local_meter.observe_usage(
                            payload, source=payload.get("source", "acp_update")
                        )
                        continue
                    if event.kind == "tools":
                        state.local_meter.record_tool_call()
                        state.last_tool = event.result["call"]
                    if event.kind == "thought":
                        state.output_seen = True
                    if event.kind == "text":
                        state.text_parts.append(event.text)
                        if event.text.strip():
                            state.output_seen = True
                    if event.kind == "done":
                        event = finalize_turn_done(runtime, session, state, hooks, event)
                    yield event
            finally:
                await turn.aclose()
        except (asyncio.CancelledError, GeneratorExit) as exc:
            state.cancelled = True
            state.failure_exc = exc
            raise
        except BaseException as exc:
            state.failure_exc = exc
            if isinstance(exc, AgyError) and exc.rpc_stage != "idle":
                state.local_meter.rpc_stage = exc.rpc_stage
            raise
        finally:
            settle_turn_exit(runtime, session, state, hooks)


async def tool_events(client, prompt, broker):
    """合并 MCP 待处理调用与 ACP 事件，避免阻塞标准输出读取。"""
    source = client.generate(prompt)
    next_event = next_call = None
    try:
        next_event = asyncio.create_task(anext(source))
        if broker:
            next_call = asyncio.create_task(broker.ready.get())
        while True:
            tasks = [t for t in (next_event, next_call) if t]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if next_event.done():
                try:
                    event = next_event.result()
                except StopAsyncIteration:
                    return
                yield event
                next_event = asyncio.create_task(anext(source))
            elif next_call and next_call.done():
                call = next_call.result()
                if call.id in broker.pending and not call.future.done():
                    yield Event(
                        "tools",
                        result={"call": call, "broker": broker, "client": client},
                    )
                next_call = asyncio.create_task(broker.ready.get())
    finally:
        tasks = [t for t in (next_event, next_call) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await source.aclose()
