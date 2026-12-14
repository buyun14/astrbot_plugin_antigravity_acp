"""Retain one native ACP prompt across the host runner's tool-response turns."""

import asyncio
import copy

from .config import AdminBuiltins
from .errors import AgyError
from .messages import tool_continuation_tail
from .transport import Event, image_capability


def _continuation_exchange(messages, baseline, call, text):
    """Authenticate the pending exchange independently of host history rewrites.

    Only the located result is sent to the retained ACP prompt. Older prose may
    change or disappear, but tool records must belong to the original history
    or an exchange already accepted by this turn; foreign results are rejected.
    Inputs have already been normalized and checked for closed, unique IDs.
    """
    calls_at, results_at = [], []
    for index, message in enumerate(messages):
        calls_at.extend(
            index for item in message.get("tool_calls", []) if item["id"] == call.id
        )
        if message.get("role") == "tool" and message.get("tool_call_id") == call.id:
            results_at.append(index)
    tail = tool_continuation_tail(messages)
    if (
        tail is None
        or tail.tool_index < 1
        or calls_at != [tail.tool_index - 1]
        or results_at != [tail.tool_index]
        or messages[tail.tool_index - 1] != call.assistant_message(text)
    ):
        raise AgyError(
            "TOOL_HISTORY", "工具续轮缺少唯一、完整且匹配的已审计调用/结果。"
        )

    known_calls = {
        item["id"]: item
        for message in baseline
        for item in message.get("tool_calls", [])
    }
    known_results = {
        message["tool_call_id"]: message
        for message in baseline
        if message["role"] == "tool"
    }
    exchange_start = tail.tool_index - 1
    for message in messages[:exchange_start]:
        if any(
            item != known_calls.get(item["id"])
            for item in message.get("tool_calls", [])
        ) or (
            message["role"] == "tool"
            and message != known_results.get(message.get("tool_call_id"))
        ):
            raise AgyError("TOOL_HISTORY", "工具续轮混入了未审计或被改写的工具记录。")
    return messages[exchange_start:]


class ToolTurn:
    def __init__(
        self,
        runtime,
        request,
        key,
        model,
        effort,
        snapshot,
        signal,
        approver=None,
        *,
        meter=None,
        provider_id="",
        logical_request_id=None,
        request_fingerprint=None,
        claimed_half_open=None,
        allow_builtins: bool | AdminBuiltins = False,
        queue_deadline: float | None = None,
    ):
        self.runtime, self.request, self.key = runtime, request, key
        self.model, self.effort, self.snapshot, self.signal = (
            model,
            effort,
            snapshot,
            signal,
        )
        self.queue_deadline = queue_deadline
        self.meter = meter
        self.provider_id = provider_id
        self.logical_request_id = logical_request_id
        self.request_fingerprint = request_fingerprint
        self.claimed_half_open = claimed_half_open
        self.allow_builtins = allow_builtins
        self.queue = asyncio.Queue(maxsize=128)
        self.resume = asyncio.Event()
        self.done_event = asyncio.Event()
        self.waiting = None
        self.segment = []
        self.finished = False
        self.approver = approver
        self.task = asyncio.create_task(self._run(), name="agy:tool-turn")
        self.watcher = asyncio.create_task(self._watch(), name="agy:tool-abort")

    async def _watch(self):
        if self.signal is not None:
            await self.signal.wait()
            self.task.cancel()

    async def _put(self, item):
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            raise AgyError("BACKPRESSURE", "工具轮消费者过慢。") from None

    async def _approve(self, call, broker, client):
        approval = asyncio.create_task(
            self.approver(call.name, copy.deepcopy(call.arguments), call.id)
        )
        failed = asyncio.create_task(client.failure_event.wait())
        try:
            try:
                async with asyncio.timeout_at(
                    call.created_at + self.runtime.settings.tool_approval_timeout
                ):
                    done, _ = await asyncio.wait(
                        (approval, failed, call.future),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
            except TimeoutError:
                broker.reject(call, "TOOL_APPROVAL_TIMEOUT")
                return False
            if failed in done:
                raise client.failed
            if call.future.done():
                if call.future.cancelled():
                    raise AgyError("TOOL_CANCELLED", "审批中的 MCP 调用已取消。")
                return False
            try:
                approved = approval.result()
            except Exception:
                approved = False
            if approved is not True:
                broker.reject(call, "TOOL_APPROVAL_DENIED")
                return False
            return True
        finally:
            approval.cancel()
            failed.cancel()
            await asyncio.gather(approval, failed, return_exceptions=True)

    async def _run(self):
        source = self.runtime.stream(
            self.request,
            self.key,
            self.model,
            self.effort,
            self.snapshot,
            meter=self.meter,
            provider_id=self.provider_id,
            logical_request_id=self.logical_request_id,
            request_fingerprint=self.request_fingerprint,
            claimed_half_open=self.claimed_half_open,
            allow_builtins=self.allow_builtins,
            host_signal=self.signal,
            queue_deadline=self.queue_deadline,
        )
        final_status = "error"
        final_code = "TOOL_PROTOCOL"
        try:
            async for event in source:
                if event.kind == "text":
                    self.segment.append(event.text)
                if event.kind == "tools":
                    call, broker = event.result["call"], event.result["broker"]
                    if self.approver is not None and not await self._approve(
                        call, broker, event.result["client"]
                    ):
                        continue
                    self.waiting = event.result
                    self.resume.clear()
                    await self._put(
                        Event("tools", result=event.result, text="".join(self.segment))
                    )
                    # EOF, host cancellation and deadlines all end retained waits.
                    resumed = asyncio.create_task(self.resume.wait())
                    failed = asyncio.create_task(
                        event.result["client"].failure_event.wait()
                    )
                    try:
                        async with asyncio.timeout(
                            self.runtime.settings.tool_approval_timeout
                            + self.runtime.settings.tool_execution_timeout
                        ):
                            done, _ = await asyncio.wait(
                                (resumed, failed, call.future),
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if call.execution_timed_out:
                                raise AgyError(
                                    "TOOL_TIMEOUT", "宿主工具执行超时；不会自动重放。",
                                    no_retry=True, no_fallback=True,
                                )
                            if failed in done:
                                raise event.result["client"].failed
                            if not self.resume.is_set():
                                raise AgyError(
                                    "TOOL_TIMEOUT", "工具已取消或超时；不会重放。"
                                )
                    finally:
                        resumed.cancel()
                        failed.cancel()
                        await asyncio.gather(resumed, failed, return_exceptions=True)
                    if call.receipt is not None:
                        await call.receipt.wait()
                        if broker.delivery_uncertain:
                            raise broker.delivery_error()
                    self.segment.clear()
                    self.waiting = None
                else:
                    if event.kind == "done":
                        final_status = "ok"
                        final_code = None
                    await self._put(event)
        except TimeoutError:
            final_code = "TOOL_TIMEOUT"
            await self._error(AgyError("TOOL_TIMEOUT", "宿主审批/执行未在期限内回填。"))
        except asyncio.CancelledError:
            final_status = "cancelled"
            final_code = "CANCELLED"
            await self._error(
                AgyError("CANCELLED", "工具轮已取消；已交接调用状态未知。")
            )
        except AgyError as exc:
            final_code = exc.code
            await self._error(exc)
        except Exception:
            final_code = "TOOL_PROTOCOL"
            await self._error(AgyError("TOOL_PROTOCOL", "工具轮异常。"))
        finally:
            try:
                await source.aclose()
            finally:
                if self.claimed_half_open:
                    self.claimed_half_open.release()
                if self.meter is not None:
                    self.meter.finish(status=final_status, error_code=final_code)
                self.finished = True
                self.watcher.cancel()
                if self.runtime.turns.get(self.key) is self:
                    del self.runtime.turns[self.key]
                self.done_event.set()
                self.runtime.notify_entries()

    async def _error(self, exc):
        if (
            self.meter is not None
            and self.meter.replay_blocked
            and isinstance(exc, AgyError)
            and exc.code != "BUILTIN_DENIED"
        ):
            exc.no_retry = True
            exc.no_fallback = True
        # Discard stale queued tool handoffs, never dispatch after a terminal error.
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(exc)

    def accept(
        self, request, model, effort, snapshot, signal, approver=None, *, allow_builtins=False
    ):
        if self.finished or not self.waiting:
            raise AgyError("TOOL_STALE", "没有可续接的工具请求。")
        client = self.waiting["client"]
        if (
            self.task.cancelling()
            or (self.signal is not None and self.signal.is_set())
            or not client.alive
            or client.prompt_terminal
            or asyncio.get_running_loop().time() >= client.prompt_deadline
        ):
            raise AgyError("TOOL_STALE", "原 ACP prompt 已结束，拒绝迟到结果。")
        if (
            signal is not self.signal
            or approver is not self.approver
            or model != self.model
            or effort != self.effort
            or allow_builtins != self.allow_builtins
            or request.system_hash != self.request.system_hash
            or getattr(request, "system_structured", False)
            != getattr(self.request, "system_structured", False)
            or getattr(request, "source_revision", None)
            != getattr(self.request, "source_revision", None)
            or getattr(request, "transient_hash", "")
            != getattr(self.request, "transient_hash", "")
        ):
            raise AgyError(
                "TOOL_CONTEXT", "工具续轮身份、人格、上下文版本、模型或许可发生变化。"
            )
        snapshot.check_continuation(self.snapshot)
        call = self.waiting["call"]
        exchange = _continuation_exchange(
            request.messages, self.request.messages, call, "".join(self.segment)
        )
        broker = self.waiting["broker"]
        if len(exchange) == 3:
            attachments = exchange[2]["content"]
            if not image_capability(client.capabilities):
                attachments = [part for part in attachments if part["type"] == "text"]
            broker.resolve(call.id, exchange[1]["content"], attachments=attachments)
        else:
            broker.resolve(call.id, exchange[1]["content"])
        # No await between resolving the authenticated result and revoking
        # removed tools, including calls queued while the host was executing.
        if snapshot.fingerprint != self.snapshot.fingerprint:
            broker.narrow(snapshot)
            self.snapshot = snapshot
        self.request.consumed_text += "".join(self.segment)
        # Record the full host exchange including image identities. Host prefix
        # changes still require a rebuild on the next user turn.
        self.request.messages.extend(copy.deepcopy(exchange))
        self.resume.set()

    async def events(self, entry_owner=None):
        keep = completed = False
        try:
            while True:
                item = await self.queue.get()
                if isinstance(item, BaseException):
                    raise item
                if item.kind == "tools":
                    if self.finished:
                        raise AgyError("TOOL_STALE", "工具请求已失效。")
                    item.result["broker"].handoff(item.result["call"], item.result["client"])
                    if self.meter is not None:
                        self.meter.tool_handed_off = True
                    if entry_owner is not None:
                        self.runtime.release_entry(self.key, entry_owner)
                    keep = True
                    yield item
                    return
                if item.kind == "done":
                    completed = True
                yield item
                if completed:
                    await self.task
                    return
        finally:
            if not keep:
                await self.close()
                if self.runtime.turns.get(self.key) is self:
                    del self.runtime.turns[self.key]

    async def close(self):
        if not self.task.cancelling():
            self.task.cancel()
        self.watcher.cancel()
        cleanup = asyncio.gather(self.task, self.watcher, return_exceptions=True)
        cancelled = None
        while True:
            try:
                await asyncio.shield(cleanup)
                break
            except asyncio.CancelledError as exc:
                cancelled = cancelled or exc
                if cleanup.done():
                    break
        if not self.finished and self.task.cancelled():
            # Shutdown may cancel the newly registered task before _run enters
            # its try/finally. Wake both the host consumer and same-key waiters.
            await self._error(AgyError("CANCELLED", "工具轮已取消。"))
            self.finished = True
            if self.claimed_half_open:
                self.claimed_half_open.release()
            if self.meter is not None:
                self.meter.finish(status="cancelled", error_code="CANCELLED")
            if self.runtime.turns.get(self.key) is self:
                del self.runtime.turns[self.key]
            self.done_event.set()
            self.runtime.notify_entries()
        if cancelled:
            raise cancelled


async def chat_events(
    runtime,
    request,
    key,
    model,
    effort,
    snapshot,
    signal,
    approver=None,
    *,
    meter=None,
    provider_id="",
    logical_request_id=None,
    request_fingerprint=None,
    claimed_half_open=None,
    allow_builtins: bool | AdminBuiltins = False,
    finalizing: bool = False,
    entry_owner=None,
    queue_deadline: float | None = None,
):
    """Per-entry lock releases on host handoff; retained job owns original lease."""
    if runtime.stopped:
        raise AgyError("CLOSED", "插件已停用或重新加载。")
    tail = tool_continuation_tail(request.messages)
    result_tail = tail is not None
    session = runtime.sessions.get(key)
    late_tool_result = result_tail and (
        tail.call_id in runtime.tool_timeouts
        or (session is not None and session.timed_out_tool is not None)
    )
    if late_tool_result and (
        key in runtime.entry_locks or key in runtime.turns
        or session is None or session.timed_out_tool is None
    ):
        raise AgyError(
            "TOOL_TIMEOUT", "原工具执行已超时，迟到结果无法回填或已在处理。",
            no_retry=True, no_fallback=True,
        )
    if key in runtime.entry_locks and runtime.entry_locks[key] is not entry_owner:
        raise AgyError("BUSY", "同一聊天入口正在处理。")
    if entry_owner is None:
        entry_owner = runtime.entry_locks[key] = object()
    turn = runtime.turns.get(key)
    try:
        if finalizing or late_tool_result:
            if result_tail and not late_tool_result and (turn or session is None):
                raise AgyError("TOOL_STALE", "没有可重建的无工具收尾会话，拒绝旧工具结果。")
            if turn:
                if signal is not turn.signal:
                    raise AgyError("BUSY", "当前会话存在进行中的工具轮，请稍后再试。")
                await turn.close()
            source = runtime.stream(
                request,
                key,
                model,
                effort,
                meter=meter,
                provider_id=provider_id,
                logical_request_id=logical_request_id,
                request_fingerprint=request_fingerprint,
                continuation=result_tail or (meter is not None and meter.tool_result_supplied),
                claimed_half_open=claimed_half_open,
                host_signal=signal,
                finalizing=finalizing,
                late_tool_result=late_tool_result,
                queue_deadline=queue_deadline,
            )
        elif turn:
            if signal is None or signal is not turn.signal:
                if result_tail:
                    raise AgyError(
                        "TOOL_STALE", "原工具轮已结束或不属于当前调用，拒绝回填旧工具结果。"
                    )
                raise AgyError("BUSY", "当前会话存在进行中的工具轮，请稍后再试。")
            try:
                turn.accept(
                    request, model, effort, snapshot, signal, approver,
                    allow_builtins=allow_builtins,
                )
            except BaseException as exc:
                if turn.meter is not None:
                    code = exc.code if isinstance(exc, AgyError) else "TOOL_CONTEXT"
                    turn.meter.finish(status="error", error_code=code)
                await turn.close()
                if runtime.turns.get(key) is turn:
                    runtime.turns.pop(key, None)
                raise
            source = turn.events(entry_owner)
        else:
            if result_tail:
                raise AgyError("TOOL_STALE", "进程重载或会话结束后不能回填旧工具结果。")
            turn = ToolTurn(
                runtime,
                request,
                key,
                model,
                effort,
                snapshot,
                signal,
                approver,
                meter=meter,
                provider_id=provider_id,
                logical_request_id=logical_request_id,
                request_fingerprint=request_fingerprint,
                claimed_half_open=claimed_half_open,
                allow_builtins=allow_builtins,
                queue_deadline=queue_deadline,
            )
            runtime.turns[key] = turn
            source = turn.events(entry_owner)
        try:
            async for event in source:
                yield event
        finally:
            await source.aclose()
    finally:
        runtime.release_entry(key, entry_owner)
