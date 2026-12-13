"""AstrBot chat provider adapter. All model traffic stays on local stdio."""

import asyncio
import copy
import inspect
import secrets
from collections.abc import AsyncIterator
from pathlib import Path

from astrbot.api import logger
from astrbot.api.provider import LLMResponse, Provider
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from . import host_registry
from .host_registry import (
    DEFAULT_CONFIG,
    OWNER,
    PROVIDER_TYPE,
    _iter_acp_instance_states,
    active_instances,
    instance_cost_snapshots,
    instance_monitor_snapshots,
    instance_turn_history_snapshots,
    session_admin_instance,
    terminate_all,
)
from .builtin_tools import BuiltinDenied, builtin_tools_configured
from .config import Settings, VALID_THOUGHT_LEVELS
from .errors import AgyError
from .host_compat import max_steps_notice
from .host_turn import (
    PreparedHostTurn,
    _close_children,
    _is_temporary,
    _restore_user_text_markers,
    _temporary_extra_indices,
    abortable,
    acquire_turn_entry,
    await_or_abort,
    format_builtin_denied_notice,
    prepare_host_turn,
    resolve_tools_mode,
)
from .media import ImageFingerprints, prepare_media
from .messages import digest, has_tool_image_markers, normalize, tool_continuation_tail
from .models import split_model_effort
from .paths import plugin_data_root
from .failure_guard import ProbeLease
from .process import _join_owned
from .sessions import BACKGROUND_RUNTIMES, Runtime
from .system_prompt import filter_host_capabilities
from .telemetry import MAX_HISTORY_TURNS, TurnMeter, provider_tag, safe_context, safe_label
from .turn_history import HISTORY_ID, instance_tag
from .tool_turn import chat_events
from .tools import ToolSnapshot

_instances = host_registry._instances


def __getattr__(name: str):
    """兼容旧测试通过 `provider._settings` 读取注册表当前共享配置。"""
    if name == "_settings":
        return host_registry.current_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def configure(settings: Settings) -> None:
    host_registry.configure(settings)


class AgyProvider(Provider):
    agy_plugin_owner = OWNER

    def __init__(self, provider_config: dict, provider_settings: dict):
        super().__init__(provider_config, provider_settings)
        self.settings = host_registry.current_settings()
        self.provider_id = str(provider_config.get("id", PROVIDER_TYPE))
        self.admin_id = secrets.token_hex(16)
        self.set_model(
            str(
                provider_config.get("model")
                or (provider_config.get("model_config") or {}).get("model", "")
            )
        )
        namespace = digest(self.provider_id)[:16]
        root = plugin_data_root(Path(get_astrbot_plugin_data_path())) / namespace
        self.runtime = Runtime(self.settings, root)
        self.runtime.telemetry.restore_history(
            instance_tag(provider_config.get("id"), provider_config.get(HISTORY_ID))
        )
        self.image_fingerprints = ImageFingerprints()
        self.warned_tools = False
        host_registry.register_instance(self)

    def get_current_key(self) -> str:
        return ""

    def get_keys(self) -> list[str]:
        return [""]

    def set_key(self, key: str) -> None:
        if key:
            raise AgyError("CONFIG", "AGY 使用官方 CLI 登录态，不接受 API Key。")

    async def initialize(self) -> None:
        # Lazy launch: a missing CLI must not prevent AstrBot from starting.
        pass

    async def get_models(self) -> list[str]:
        return await self.runtime.get_models()

    async def test(self) -> None:
        # Explicit WebUI connectivity test includes a real, small generation.
        await self.text_chat(prompt="Reply PONG only.")

    async def terminate(self) -> None:
        await self.runtime.close()

    def _warn_host_turn(self, message, *args):
        """沿用当前 Provider 日志入口，保留宿主替换和测试注入行为。"""
        logger.warning(message, *args)

    def _normalize_host_turn(self, *args, **kwargs):
        """沿用原模块的标准化注入点，供宿主适配层调用。"""
        return normalize(*args, **kwargs)

    async def text_chat(
        self,
        prompt=None,
        session_id=None,
        image_urls=None,
        audio_urls=None,
        func_tool=None,
        contexts=None,
        system_prompt=None,
        tool_calls_result=None,
        model=None,
        extra_user_content_parts=None,
        tool_choice="auto",
        request_max_retries=None,
        **kwargs,
    ) -> LLMResponse:
        final = None
        stream = self._chat_responses(
            False,
            prompt=prompt,
            session_id=session_id,
            image_urls=image_urls,
            audio_urls=audio_urls,
            func_tool=func_tool,
            contexts=contexts,
            system_prompt=system_prompt,
            tool_calls_result=tool_calls_result,
            model=model,
            extra_user_content_parts=extra_user_content_parts,
            tool_choice=tool_choice,
            request_max_retries=request_max_retries,
            **kwargs,
        )
        try:
            async for response in stream:
                if not response.is_chunk:
                    final = response
        finally:
            await stream.aclose()
        if final is None:
            raise AgyError("EMPTY", "AGY 未返回最终响应。")
        return final

    async def text_chat_stream(
        self,
        prompt=None,
        session_id=None,
        image_urls=None,
        audio_urls=None,
        func_tool=None,
        contexts=None,
        system_prompt=None,
        tool_calls_result=None,
        model=None,
        extra_user_content_parts=None,
        tool_choice="auto",
        request_max_retries=None,
        **kwargs,
    ) -> AsyncIterator[LLMResponse]:
        responses = self._chat_responses(
            True, prompt, session_id, image_urls, audio_urls, func_tool, contexts,
            system_prompt, tool_calls_result, model, extra_user_content_parts,
            tool_choice, request_max_retries, **kwargs,
        )
        try:
            async for response in responses:
                yield response
        finally:
            await responses.aclose()

    async def _chat_responses(
        self,
        streaming,
        prompt=None,
        session_id=None,
        image_urls=None,
        audio_urls=None,
        func_tool=None,
        contexts=None,
        system_prompt=None,
        tool_calls_result=None,
        model=None,
        extra_user_content_parts=None,
        tool_choice="auto",
        request_max_retries=None,
        **kwargs,
    ) -> AsyncIterator[LLMResponse]:
        turn_ctx = await prepare_host_turn(
            self,
            prompt=prompt,
            session_id=session_id,
            image_urls=image_urls,
            audio_urls=audio_urls,
            func_tool=func_tool,
            contexts=contexts,
            system_prompt=system_prompt,
            tool_calls_result=tool_calls_result,
            model=model,
            extra_user_content_parts=extra_user_content_parts,
            tool_choice=tool_choice,
            kwargs=kwargs,
        )
        entry_owner = await acquire_turn_entry(self, turn_ctx)
        meter, signal = turn_ctx.meter, turn_ctx.signal

        if (
            turn_ctx.snapshot.tools or turn_ctx.owns_existing_turn
            or turn_ctx.continuation or turn_ctx.finalizing
        ):
            source = chat_events(
                self.runtime,
                turn_ctx.request,
                turn_ctx.key,
                turn_ctx.selected,
                turn_ctx.effort,
                turn_ctx.snapshot,
                signal,
                turn_ctx.approver,
                meter=meter,
                provider_id=self.provider_id,
                logical_request_id=turn_ctx.logical_request_id,
                request_fingerprint=turn_ctx.request_fingerprint,
                claimed_half_open=turn_ctx.claimed_half_open,
                allow_builtins=turn_ctx.allow_builtins,
                queue_deadline=turn_ctx.queue_deadline,
                finalizing=turn_ctx.finalizing,
                entry_owner=entry_owner,
            )
        else:
            source = self.runtime.stream(
                turn_ctx.request,
                turn_ctx.key,
                turn_ctx.selected,
                turn_ctx.effort,
                turn_ctx.snapshot,
                meter=meter,
                provider_id=self.provider_id,
                logical_request_id=turn_ctx.logical_request_id,
                request_fingerprint=turn_ctx.request_fingerprint,
                continuation=False,
                claimed_half_open=turn_ctx.claimed_half_open,
                allow_builtins=turn_ctx.allow_builtins,
                queue_deadline=turn_ctx.queue_deadline,
            )
        events = abortable(source, signal)
        text_parts, thoughts = [], []
        handed_off = False
        done_seen = False
        exit_status = "cancelled"
        exit_code: str | None = "CANCELLED"
        try:
            async for event in events:
                if event.kind == "text":
                    meter.observe_chunk(event.kind, event.text, streaming=streaming)
                    if signal is not None and meter.replay_blocked:
                        self.runtime.delivered_signals.add(signal)
                    text_parts.append(event.text)
                    yield LLMResponse(
                        role="assistant", completion_text=event.text, is_chunk=True
                    )
                elif event.kind == "thought":
                    meter.observe_chunk(event.kind, event.text, streaming=streaming)
                    thoughts.append(event.text)
                    yield LLMResponse(
                        role="assistant",
                        completion_text="",
                        reasoning_content=event.text,
                        is_chunk=True,
                    )
                elif event.kind == "history_trimmed":
                    logger.warning(
                        "AGY 历史重建省略了 %s 条较旧记录（字节预算）。",
                        (event.result or {}).get("omitted_messages", 0),
                    )
                elif event.kind == "tools":
                    handed_off = meter.tool_handed_off = True
                    if signal is not None:
                        self.runtime.delivered_signals.add(signal)
                    call = event.result["call"]
                    yield LLMResponse(
                        role="assistant",
                        completion_text="".join(text_parts),
                        reasoning_content="".join(thoughts) or None,
                        tools_call_name=[call.name],
                        tools_call_args=[copy.deepcopy(call.arguments)],
                        tools_call_ids=[call.id],
                        is_chunk=False,
                    )
                elif event.kind == "done":
                    done_seen = True
                    exit_status = "ok"
                    exit_code = None
                    if signal is not None:
                        self.runtime.delivered_signals.add(signal)
                    result = event.result or {}
                    if result.get("stopReason") == "max_tokens":
                        logger.warning(
                            "AGY 达到输出上限，本轮返回已有内容，未自动续写。"
                        )
                    # 运行时记录 ACP 累计用量；AstrBot 4.29.4 将响应用量视为保留上下文大小。
                    yield LLMResponse(
                        role="assistant",
                        completion_text=event.text or "".join(text_parts),
                        reasoning_content="".join(thoughts) or None,
                        is_chunk=False,
                    )
            if not done_seen and not handed_off:
                raise AgyError("EMPTY", "AGY 未返回最终响应。")
        except BuiltinDenied as exc:
            exit_status, exit_code = "error", exc.code
            # 仅在已有正文、交接、工具回填或先前已放行内置工具时禁止改写为本地提示；
            # 单纯由本次被拒自动内置工具通知触发的 auto_builtin_possible 仍正常交付终态提示，
            # 以免触发宿主重放同时给予用户清晰反馈。
            prior_side_effect = (
                meter.body_seen
                or meter.tool_handed_off
                or meter.tool_result_supplied
                or meter.builtin_used
                or turn_ctx.prior_delivery
            )
            if prior_side_effect:
                exc.no_retry = exc.no_fallback = True
                raise
            # 运行时已退休失败会话并记录用量，交付本地终态提示后允许用户继续提问。
            notice = format_builtin_denied_notice(
                exc, has_tools=bool(turn_ctx.snapshot.tools or turn_ctx.allow_builtins),
            )
            done_seen = True
            if streaming:
                yield LLMResponse(role="assistant", completion_text=notice, is_chunk=True)
            yield LLMResponse(role="assistant", completion_text=notice, is_chunk=False)
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                exit_status = "cancelled"
                exit_code = "CANCELLED"
            elif isinstance(exc, AgyError):
                exit_status = "error"
                exit_code = exc.code
                if exc.code in {"POLICY", "REGION"}:
                    exc.no_retry = True
                if exc.code == "POLICY":
                    exc.no_fallback = True
                # 部分交付后明确报错，并禁止本 Provider 及遵守 no_retry 的调用方重放。
                if meter.replay_blocked or turn_ctx.prior_delivery:
                    exc.no_retry = True
                    exc.no_fallback = True
            else:
                exit_status = "error"
                exit_code = "UPSTREAM"
                if isinstance(exc, Exception) and (meter.replay_blocked or turn_ctx.prior_delivery):
                    raise AgyError(
                        "UPSTREAM", "本轮已输出内容或交接工具后失败；已停止，禁止自动重放。",
                        no_retry=True, no_fallback=True,
                    ) from None
            raise
        finally:
            try:
                await events.aclose()
            except Exception as exc:
                if meter.replay_blocked or turn_ctx.prior_delivery or done_seen:
                    if isinstance(exc, AgyError):
                        exc.no_retry = exc.no_fallback = True
                        raise
                    raise AgyError("UPSTREAM", "结束已交付回合时失败。", no_retry=True, no_fallback=True) from None
                raise
            finally:
                if entry_owner is not None:
                    self.runtime.release_entry(turn_ctx.key, entry_owner)
                if not handed_off and turn_ctx.claimed_half_open:
                    turn_ctx.claimed_half_open.release()
                if signal is not None and meter.replay_blocked:
                    self.runtime.delivered_signals.add(signal)
            if not handed_off and not done_seen and not meter.finished:
                meter.finish(status=exit_status, error_code=exit_code)


host_registry.register_provider_class(AgyProvider)
