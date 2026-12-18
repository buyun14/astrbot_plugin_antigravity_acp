"""AstrBot 请求标准化、取消包装与内置工具拒绝文案。"""

import asyncio
import inspect
from collections.abc import AsyncIterator
from dataclasses import dataclass

from .builtin_tools import builtin_tools_configured
from .config import AdminBuiltins, VALID_THOUGHT_LEVELS
from .errors import AgyError
from .failure_guard import ProbeLease
from .host_compat import current_admin_sender, max_steps_notice
from .media import DeferredHistory, prepare_media
from .messages import (
    ConversationInput,
    digest,
    has_tool_image_markers,
    tool_continuation_tail,
)
from .messages import is_temporary as _is_temporary
from .models import split_model_effort
from .process import _join_owned
from .system_prompt import filter_host_capabilities
from .telemetry import TurnMeter
from .tools import ToolSnapshot


@dataclass
class PreparedHostTurn:
    """携带宿主标准化完成后供入口排队与事件交付使用的上下文。"""

    key: str | None
    signal: asyncio.Event | None
    approver: object
    logical_request_id: str | None
    selected: str
    diagnostic_model: str
    effort: str
    snapshot: ToolSnapshot
    allow_builtins: bool | AdminBuiltins
    request: ConversationInput
    request_fingerprint: str
    continuation: bool
    finalizing: bool
    finalization_has_results: bool
    prior_delivery: bool
    existing_turn: object
    owns_existing_turn: bool
    is_existing_turn: bool
    meter: TurnMeter
    claimed_half_open: ProbeLease | None
    queue_deadline: float


def _field(obj, name):
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _part_key(part):
    """只比较实际输入内容，不要求序列化保留私有属性。"""
    if hasattr(part, "model_dump"):
        part = part.model_dump()
    kind = _field(part, "type")
    if kind == "text":
        value = _field(part, "text")
        return (kind, value) if isinstance(value, str) else None
    if kind == "image_url":
        url = _field(_field(part, "image_url"), "url")
        return (kind, url) if isinstance(url, str) else None
    if kind == "image":
        mime, data = _field(part, "mimeType"), _field(part, "data")
        if isinstance(mime, str) and isinstance(data, str):
            return kind, mime, data
    return None


def _temporary_extra_indices(content, extras):
    """从两端按顺序精确匹配附加块，不猜测有歧义的回放内容。"""
    if not isinstance(extras, (list, tuple)) or not any(_is_temporary(p) for p in extras):
        return []
    keys = [_part_key(p) for p in content]
    targets = [(_part_key(p), _is_temporary(p)) for p in extras]
    if any(key is None for key, _ in targets):
        return []

    def match(indices, blocks):
        positions = []
        for key, temporary in blocks:
            index = next((i for i in indices if keys[i] == key), None)
            if index is None:
                return []
            if temporary:
                positions.append(index)
        return positions

    indices = range(len(keys))
    first = match(iter(indices), targets)
    last = match(reversed(indices), reversed(targets))
    # 紧邻的同文块留下的内容完全相同，沿用 4.29.4 的追加顺序，保留前面的原文。
    return [
        j for i, j in zip(first, reversed(last))
        if i == j or (j == i + 1 and keys[i][0] == "text" and not _is_temporary(content[i]))
    ]


def _restore_user_text_markers(message, original, extras):
    """优先核验原消息上的标记，重建的 Message 和字典均可从附加块补全。"""
    content = message.get("content")
    if (
        message.get("role") != "user" or _field(original, "role") != "user"
        or not isinstance(content, list)
    ):
        return message

    parts = _field(original, "content")
    restored = list(content)
    if parts is not content and isinstance(parts, list) and len(parts) == len(content):
        for i, part in enumerate(parts):
            if not _is_temporary(part) or not isinstance(content[i], dict):
                continue
            key = _part_key(part)
            if key is not None and key == _part_key(content[i]):
                restored[i] = {**content[i], "_no_save": True}

    for index in _temporary_extra_indices(restored, extras):
        part = restored[index]
        if hasattr(part, "model_dump"):
            part = part.model_dump()
        if isinstance(part, dict):
            restored[index] = {**part, "_no_save": True}
    return {**message, "content": restored}


def resolve_tools_mode(
    plugin_enabled: bool, provider_mode: str, tool_choice: str
) -> bool:
    """解析当前工具模式，插件 enable_tools 为总开关。"""
    if not isinstance(provider_mode, str) or provider_mode not in {
        "inherit",
        "chat",
        "tools",
    }:
        raise AgyError("CONFIG", "agy_tools_mode 必须为 inherit/chat/tools。")
    if not plugin_enabled or provider_mode == "chat" or tool_choice == "none":
        return False
    return True


async def _close_children(tasks, source=None):
    for child in tasks:
        if child is not None and not child.done():
            child.cancel()
    await asyncio.gather(*(child for child in tasks if child is not None), return_exceptions=True)
    if source is not None:
        await source.aclose()


async def abortable(source: AsyncIterator, signal: asyncio.Event | None):
    stop = asyncio.create_task(signal.wait()) if signal is not None else None
    next_item = None
    try:
        while True:
            if signal is not None and signal.is_set():
                raise asyncio.CancelledError
            next_item = asyncio.create_task(anext(source))
            if stop is not None:
                done, _ = await asyncio.wait(
                    (next_item, stop), return_when=asyncio.FIRST_COMPLETED
                )
                if stop in done:
                    raise asyncio.CancelledError
            try:
                item = await asyncio.shield(next_item)
            except StopAsyncIteration:
                return
            finally:
                if next_item.done():
                    next_item = None
            yield item
    finally:
        await _join_owned(asyncio.create_task(_close_children((stop, next_item), source)))


async def await_or_abort(operation, signal):
    task = asyncio.create_task(operation)
    stop = asyncio.create_task(signal.wait()) if signal is not None else None
    try:
        if signal is not None and signal.is_set():
            raise asyncio.CancelledError
        if stop is not None:
            done, _ = await asyncio.wait(
                (task, stop), return_when=asyncio.FIRST_COMPLETED
            )
            if stop in done:
                raise asyncio.CancelledError
        return await asyncio.shield(task)
    finally:
        await _join_owned(asyncio.create_task(_close_children((task, stop))))


async def prepare_host_turn(
    provider,
    *,
    prompt,
    session_id,
    image_urls,
    audio_urls,
    func_tool,
    contexts,
    system_prompt,
    tool_calls_result,
    model,
    extra_user_content_parts,
    tool_choice,
    kwargs,
) -> PreparedHostTurn:
    """标准化宿主请求，前置失败按原工具交接状态结算并阻止重放。"""
    conversation_id = kwargs.get("conversation_id")
    key = (
        digest([session_id, conversation_id])
        if session_id or conversation_id
        else None
    )
    signal = kwargs.get("abort_signal")
    approver = kwargs.get("agy_tool_approver")
    logical_request_id = kwargs.get("agy_request_id") or kwargs.get("request_id")
    if not isinstance(logical_request_id, str) or not logical_request_id:
        logical_request_id = None

    extra = provider.provider_config.get("custom_extra_body") or {}
    provider_mode = extra.get("agy_tools_mode", "inherit")
    selected = str(model or provider.get_model() or "")
    base, suffix = split_model_effort(selected)
    diagnostic_model = next((m for m in (selected, base) if m in provider.runtime.model_cache), "")
    effort = kwargs.get(
        "agy_thought_level", extra.get("agy_thought_level", "default")
    )
    if effort == "default" and not suffix:
        effort = provider.settings.thought_level

    existing_turn = provider.runtime.turns.get(key) if key is not None else None
    owns_existing_turn = (
        existing_turn is not None
        and signal is not None
        and signal is existing_turn.signal
    )
    meter: TurnMeter | None = existing_turn.meter if owns_existing_turn else None
    is_existing_turn = owns_existing_turn
    claimed_half_open: ProbeLease | None = None
    snapshot = ToolSnapshot(None)
    tool_preflight_pending = False
    allow_builtins = False
    request = None
    continuation = bool(tool_calls_result)
    final_notice = max_steps_notice(provider, signal) if func_tool is None else None
    finalizing = finalization_has_results = False
    prior_delivery = final_notice is not None and signal in provider.runtime.delivered_signals
    request_fingerprint: str | None = None

    try:
        raw_contexts = provider._ensure_message_to_dicts(contexts) or []
        raw_tail = tool_continuation_tail(raw_contexts, stage="raw")
        continuation = continuation or bool(
            prompt is None and raw_contexts
            and (raw_tail is not None or raw_contexts[-1].get("role") == "tool")
        )
        if (
            prompt is None and raw_tail is None and len(raw_contexts) >= 2
            and has_tool_image_markers(raw_contexts[-1], raw_contexts[-2])
        ):
            # 即使原工具轮已退休，格式错误的返图仍归为工具结果失败。
            continuation = True
            raise AgyError("TOOL_HISTORY", "工具图片消息未通过原始格式校验。")
        if raw_contexts and raw_tail is None and prompt is None and not tool_calls_result:
            latest = _restore_user_text_markers(
                raw_contexts[-1], contexts[-1], extra_user_content_parts
            )
            if latest is not raw_contexts[-1]:
                raw_contexts = [*raw_contexts[:-1], latest]
        finalization_has_results = final_notice is not None and any(
            message.get("role") == "tool" for message in raw_contexts
        )
        if prompt is None and raw_tail is not None and raw_tail.has_images:
            original_parts = _field(contexts[-1], "content")
            if isinstance(original_parts, list) and any(_is_temporary(p) for p in original_parts):
                raise AgyError("TOOL_HISTORY", "工具图片消息不能包含临时块。")
        if (
            owns_existing_turn and final_notice is None and not tool_calls_result
            and prompt is None and raw_tail is None
        ):
            # 原始交换校验失败时，禁止继续加载 URL 或本地文件。
            raise AgyError("TOOL_HISTORY", "工具续轮缺少唯一、完整且匹配的已审计调用/结果。")
        if approver is not None and not inspect.iscoroutinefunction(approver):
            raise AgyError(
                "TOOL_CONTEXT", "agy_tool_approver 必须为异步宿主审批回调。"
            )
        if audio_urls or kwargs.get("video_urls") or kwargs.get("pdf_urls"):
            raise AgyError("UNSUPPORTED", "音频、视频和 PDF 输入尚未支持。")
        if signal is not None and not isinstance(signal, asyncio.Event):
            raise AgyError("CONFIG", "abort_signal 必须是 asyncio.Event。")
        if tool_choice not in ("auto", "none"):
            raise AgyError(
                "TOOL_CHOICE", "只支持 auto/none；required 和指定函数不可可靠实现。"
            )
        tools_for_prompt = resolve_tools_mode(
            provider.settings.enable_tools, provider_mode, tool_choice
        )
        tools_allowed_in_history = resolve_tools_mode(
            provider.settings.enable_tools, provider_mode, "auto"
        )
        if not tools_allowed_in_history and tool_calls_result:
            raise AgyError("TOOLS_DISABLED", "当前实例或插件未启用工具能力。")
        if func_tool and not provider.settings.enable_tools and not provider.warned_tools:
            provider._warn_host_turn("AGY enable_tools=false，未向 CLI 提供宿主工具。")
            provider.warned_tools = True
        allow_builtins = bool(tools_for_prompt and builtin_tools_configured(provider.settings))
        if tools_for_prompt and session_id in provider.settings.admin_builtin_sessions:
            sender = current_admin_sender(provider, signal, session_id)
            if sender:
                allow_builtins = AdminBuiltins(digest(sender))
        tool_preflight_pending = tools_for_prompt and func_tool is not None
        snapshot = ToolSnapshot(func_tool if tools_for_prompt else None)
        tool_preflight_pending = False
        if snapshot.skipped:
            provider._warn_host_turn(
                f"AGY 工具桥跳过 {len(snapshot.skipped)} 个不兼容工具 schema："
                f"{snapshot.skip_summary()}"
            )
        if snapshot.tools and (key is None or signal is None):
            raise AgyError(
                "TOOL_CONTEXT", "工具调用需要宿主会话身份及 abort_signal 生命周期。"
            )
        deferred = DeferredHistory() if key and not continuation and final_notice is None else None
        raw_contexts, parts = await await_or_abort(
            prepare_media(
                raw_contexts,
                prompt,
                extra_user_content_parts,
                image_urls,
                provider.settings, cache=provider.image_fingerprints, scope=key, deferred=deferred,
            ),
            signal,
        )
        if tool_calls_result:
            results = (
                tool_calls_result
                if isinstance(tool_calls_result, list)
                else [tool_calls_result]
            )
            # 直接调用 Provider 可同时传原提示词和闭合结果；原生 runner 仅传 contexts。
            if prompt is not None:
                base = provider._normalize_host_turn(
                    raw_contexts,
                    prompt,
                    system_prompt,
                    parts,
                    provider.settings.history_bytes,
                    tools=True,
                    images=provider.settings.enable_images,
                    trusted_parts=kwargs.get("agy_context_parts"),
                    reuse_mode=provider.settings.session_reuse_mode,
                )
                raw_contexts = base.messages
                system_prompt = base.system
                prompt = None
                parts = None
            for unit in results:
                if not hasattr(unit, "to_openai_messages"):
                    raise AgyError(
                        "TOOL_HISTORY",
                        "tool_calls_result 必须为宿主 ToolCallsResult。",
                    )
                exchange = unit.to_openai_messages()
                ids = {
                    m.get("tool_call_id")
                    for m in exchange
                    if m.get("role") == "tool"
                }
                if any(
                    m.get("tool_call_id") in ids
                    for m in raw_contexts
                    if m.get("role") == "tool"
                ):
                    raise AgyError(
                        "TOOL_HISTORY", "工具结果已在 contexts 中，不能重复提交。"
                    )
                raw_contexts.extend(exchange)
        tail = tool_continuation_tail(raw_contexts) if prompt is None else None
        if tail is not None and tail.has_images and (
            raw_tail is None or not raw_tail.has_images
        ):
            continuation = True
            raise AgyError("TOOL_HISTORY", "工具图片消息未通过原始格式校验。")
        continuation = tail is not None or continuation
        request = provider._normalize_host_turn(
            raw_contexts,
            prompt,
            system_prompt,
            parts,
            provider.settings.history_bytes,
            tools=tools_allowed_in_history,
            images=provider.settings.enable_images,
            continuation=continuation,
            trusted_parts=kwargs.get("agy_context_parts"),
            reuse_mode=provider.settings.session_reuse_mode,
        )
        if deferred is not None and deferred.sources:
            request.load_history_images = deferred.load
        finalizing = final_notice is not None and (
            continuation or request.messages[-1]["content"] == final_notice
        )
        if finalizing:
            allow_builtins = False
            # 保留中的原提示词在关闭前仍持有自己的计量器。
            prior_delivery |= meter is not None and meter.replay_blocked
            meter = None
        elif owns_existing_turn and not tools_for_prompt:
            raise AgyError("TOOL_CONTEXT", "工具续轮的工具权限模式发生变化。")
        # 先校验可信上下文拆分，之后过滤稳定 system，避免将无效拆分提升为可信数据。
        request.system = filter_host_capabilities(request.system)
        request.system_bytes = len(request.system.encode())
        if not selected:
            raise AgyError(
                "MODEL", "请先获取 Gemini 模型列表并在 AstrBot 中选择具体模型。"
            )
        if not isinstance(effort, str) or effort not in VALID_THOUGHT_LEVELS:
            raise AgyError(
                "CONFIG", "agy_thought_level 必须为 default/low/medium/high/xhigh。"
            )

        request_fingerprint = digest(
            [
                provider.provider_id,
                key or "",
                request.hashes,
                request.system_hash,
                request.system_structured,
                request.transient_hash,
                selected,
                effort,
                snapshot.fingerprint,
            ]
        )
        if meter is None:
            meter = provider.runtime.telemetry.start_turn(
                provider=provider.provider_id,
                session_key_raw=key,
                mode="tools" if (snapshot.tools or allow_builtins) else "chat",
                model=diagnostic_model,
                effort=effort,
                system_bytes=request.system_bytes,
                system_hash8=(request.system_hash or "")[:8],
                transient_bytes=len((request.transient_data or "").encode()),
                tool_schema_bytes=snapshot.schema_bytes,
            )
            meter.no_fallback = prior_delivery

        if logical_request_id and meter.logical_request_tag is None:
            meter.logical_request_tag = provider.runtime.telemetry.opaque_tag(logical_request_id)

        if continuation or (finalizing and finalization_has_results):
            meter.tool_result_supplied = True
        if not meter.tool_result_supplied and not is_existing_turn:
            guard_check = await provider.runtime.failure_guard.check(
                (provider.provider_id, selected),
                request_fingerprint,
                logical_request_id,
                session_key=key,
                empty_ttl=provider.settings.empty_dedupe_ttl,
                quota_ttl=provider.settings.quota_cooldown,
                continuation=False,
            )
            if not guard_check.allowed:
                error = guard_check.rejection()
                meter.origin_turn_id = error.origin_turn_id
                meter.no_fallback |= error.no_fallback
                meter.finish(status="short_circuited", error_code=error.code)
                raise error
            if guard_check.half_open_scope is not None:
                claimed_half_open = ProbeLease(provider.runtime.failure_guard, guard_check.half_open_scope)
    except BaseException as exc:
        if claimed_half_open:
            claimed_half_open.release()
        cancelled = isinstance(exc, asyncio.CancelledError)
        code = exc.code if isinstance(exc, AgyError) else ("CANCELLED" if cancelled else "CONFIG")
        if meter is None:
            meter = provider.runtime.telemetry.start_turn(
                provider=provider.provider_id,
                session_key_raw=key,
                mode="tools" if (snapshot.tools or allow_builtins or tool_preflight_pending) else "chat",
                model=diagnostic_model,
                effort=effort if isinstance(effort, str) and effort in VALID_THOUGHT_LEVELS else "",
            )
        if continuation or finalization_has_results:
            meter.tool_result_supplied = True
        meter.no_fallback |= prior_delivery
        replay_blocked = meter.replay_blocked or prior_delivery
        if replay_blocked and isinstance(exc, AgyError):
            exc.no_retry = exc.no_fallback = True
        if not meter.finished:
            meter.finish(
                status="cancelled" if cancelled else "error", error_code=code
            )
        if owns_existing_turn and provider.runtime.turns.get(key) is existing_turn:
            provider.runtime.turns.pop(key, None)
            await existing_turn.close()
        if replay_blocked and isinstance(exc, Exception) and not isinstance(exc, AgyError):
            raise AgyError("UPSTREAM", "工具交接后失败，已停止本轮。", no_retry=True, no_fallback=True) from None
        raise

    return PreparedHostTurn(
        key=key,
        signal=signal,
        approver=approver,
        logical_request_id=logical_request_id,
        selected=selected,
        diagnostic_model=diagnostic_model,
        effort=effort,
        snapshot=snapshot,
        allow_builtins=allow_builtins,
        request=request,
        request_fingerprint=request_fingerprint,
        continuation=continuation,
        finalizing=finalizing,
        finalization_has_results=finalization_has_results,
        prior_delivery=prior_delivery,
        existing_turn=existing_turn,
        owns_existing_turn=owns_existing_turn,
        is_existing_turn=is_existing_turn,
        meter=meter,
        claimed_half_open=claimed_half_open,
        queue_deadline=asyncio.get_running_loop().time() + provider.settings.queue_timeout,
    )


async def acquire_turn_entry(provider, turn_ctx: PreparedHostTurn):
    """在同一绝对截止时间内取得入口，失败时释放探测资格并保留交付保护。"""
    entry_owner = None
    if turn_ctx.key is not None and not turn_ctx.owns_existing_turn and not turn_ctx.meter.tool_result_supplied:
        try:
            async with asyncio.timeout_at(turn_ctx.queue_deadline):
                entry_owner = await provider.runtime.acquire_entry(turn_ctx.key, turn_ctx.signal, await_or_abort)
        except BaseException as exc:
            if turn_ctx.claimed_half_open:
                turn_ctx.claimed_half_open.release()
            cancelled = isinstance(exc, asyncio.CancelledError)
            code = exc.code if isinstance(exc, AgyError) else "CANCELLED" if cancelled else "BUSY"
            turn_ctx.meter.finish(status="cancelled" if cancelled else "error", error_code=code)
            if isinstance(exc, TimeoutError):
                raise AgyError("BUSY", "等待当前会话完成超时。", no_retry=turn_ctx.prior_delivery,
                               no_fallback=turn_ctx.prior_delivery) from None
            if turn_ctx.prior_delivery and isinstance(exc, AgyError):
                exc.no_retry = exc.no_fallback = True
            raise
    return entry_owner


def format_builtin_denied_notice(exc, *, has_tools: bool) -> str:
    """按可用工具能力拼接受限内置工具的本地终态提示。"""
    notice = getattr(exc, "user_notice", None)
    no_tools = exc.code == "TOOLS_DISABLED" or not has_tools
    if notice:
        notice += ("你可以继续提问。" if no_tools
                   else "你可以继续提问，或使用 AstrBot 已启用的工具。")
    else:
        notice = (
            "本轮请求了受限的 CLI 内置工具，无法继续取得结果。你可以继续提问。"
            if no_tools else
            "本轮请求了受限的 CLI 内置工具，无法继续取得结果。你可以继续提问，或使用 AstrBot 已启用的工具。"
        )
    return notice
