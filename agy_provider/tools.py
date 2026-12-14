"""Host-owned pending calls. No tool handlers execute in this module or MCP child.

AstrBot v4.29.4 ToolSet / LLMResponse contract, pinned to 6133541.
The host runner remains responsible for approval, hooks, execution and audit.
"""

import asyncio
import copy
import json
import os
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .builtin_tools import (
    SEARCH_ABORTED_NOTICE,
    BuiltinDenied,
    is_known_builtin,
    read_args_digest,
    read_target,
)
from .config import Settings
from .bridge_transport import BridgeTransport, TOKEN_ENV
from .errors import AgyError
from .messages import canonical_calls, digest
from .paths import remove_tree_robust
from .tool_schema import (
    _ALLOWED_SCHEMA_KEYWORDS,
    _SCHEMA_BOOL_KEYWORDS,
    _SCHEMA_INT_KEYWORDS,
    _SCHEMA_STR_KEYWORDS,
    _SCHEMA_SUBSCHEMA_KEYWORDS,
    _VALID_SCHEMA_TYPES,
    _safe_diag_path,
    _safe_diag_token,
    _sanitize_for_gemini,
    _schema_error,
    _schema_key,
    _validate_node,
    _validate_schema_node,
    reject_constant,
    validate,
    validate_json,
    validate_schema,
)
from .tool_snapshot import (
    CALL_MCP_TOOL_NAME,
    FRAME_LIMIT,
    MAX_SESSION_CALLS,
    MAX_TOOL_COUNT,
    MAX_TOOL_SCHEMA_BYTES,
    SERVER_NAME,
    ToolSnapshot,
    _args_key,
    _safe_diag_name,
    result_text_bytes,
)


@dataclass
class PendingCall:
    id: str
    name: str
    arguments: dict
    future: asyncio.Future
    state: str = "not_executed"
    delivered: bool = False
    created_at: float = 0
    handed_off: asyncio.Event = field(default_factory=asyncio.Event)
    execution_timed_out: bool = False
    invalidated: bool = False
    receipt: asyncio.Event | None = None

    def wire(self):
        return {"id": self.id, "name": self.name, "arguments": self.arguments}

    def assistant_message(self, text):
        calls = canonical_calls([
            {"id": self.id, "function": {"name": self.name, "arguments": self.arguments}},
        ])
        return {"role": "assistant", "content": text, "tool_calls": calls}


@dataclass
class _NativeCall:
    name: str
    args_hash: str
    status: str
    decision: bool | None = None


class ToolBroker:
    def __init__(self, snapshot: ToolSnapshot, settings: Settings, *, admin_tools=False):
        self.admin_tools = admin_tools and settings.enable_tools
        self.native_calls: dict[str, _NativeCall] = {}
        self.native_seen: set[str] = set()
        self.snapshot, self.settings = snapshot, settings
        self.active_snapshot = snapshot
        self.session_id = None
        self.turn_active = False
        self.pending: dict[str, PendingCall] = {}
        self.audit: dict[str, str] = {}
        self.seen = set()
        self.count = 0
        self.result_bytes = 0
        self.ready = asyncio.Queue(maxsize=settings.tool_max_concurrent)
        self.server = None
        self.directory = None
        self.path = None
        self.closed = False
        self.tasks = set()
        self.notifications = {}
        self.read_workspace = None
        self.read_calls = {}
        self.read_args = {}
        self.read_decisions = {}
        self.search_calls = {}
        self.search_seen = set()
        self.search_args = {}
        self.on_builtin_call = None
        self.close_task = None
        self.client = None
        self.delivery_uncertain = False
        self.audit_sink = None
        self.transport = BridgeTransport(tcp=os.name == "nt")

    def authorize_permission(self, call: dict, *, verified_read: bool) -> bool:
        """核验已观察调用的状态、参数、当前工具集合与读取预算。"""
        ident = call.get("toolCallId")
        if self.admin_tools and is_known_builtin(call.get("name")):
            native = self.native_calls.get(ident)
            return bool(
                self.turn_active and not self.closed and native
                and native.name == call["name"] and native.decision is None
                and native.status == call.get("status") == "pending"
                and isinstance(call.get("rawInput", call.get("args")), dict)
                and all(digest(call[k]) == native.args_hash for k in ("rawInput", "args") if k in call)
            )
        if call.get("name") == "read_file":
            observed = self.read_calls.get(ident)
            args_key = read_args_digest(call.get("rawInput"))
            if (not verified_read or not observed or observed[1] != "pending"
                    or call.get("status") != "pending"
                    or not self.settings.enable_tools or self.settings.builtin_read_file != "allow_once"
                    or read_target(call, self.read_workspace) != observed[0]
                    or (ident in self.read_args and args_key != self.read_args[ident])
                    or ident in self.read_decisions or self.read_ledger_full
                    or self.count >= self.settings.tool_max_calls):
                return False
        else:
            call_name = call.get("name")
            name = self.active_snapshot.notification_name(call_name, call)
            observed = self.notifications.get(ident)
            observed_wrapped = bool(observed[3]) if observed and len(observed) >= 4 else False
            if (
                name is None
                and call_name == CALL_MCP_TOOL_NAME
                and observed_wrapped
                and "args" not in call
                and "rawInput" not in call
                and observed[0] in self.active_snapshot.to_wire
            ):
                name = observed[0]
            if (name is None or not observed or observed[0] != name
                    or (call_name == CALL_MCP_TOOL_NAME) != observed_wrapped
                    or observed[1] not in ("pending", "in_progress")
                    or not self.permission_args_match(ident, call)):
                return False
        return True

    def record_permission_grant(self, call: dict) -> None:
        """Record a one-time grant. Scoped native calls already reserved their budget."""
        if self.admin_tools and is_known_builtin(call.get("name")):
            self.native_calls[call["toolCallId"]].decision = True
        elif call.get("name") == "read_file":
            ident = call.get("toolCallId")
            self.read_decisions[ident] = True
            self.count += 1
            if self.on_builtin_call:
                self.on_builtin_call()

    def record_permission_denial(self, call: dict) -> None:
        """Keep denials final for observed native calls."""
        ident = call.get("toolCallId")
        if isinstance(ident, str) and ident in self.native_calls:
            native = self.native_calls[ident]
            if native.decision is None:
                native.decision = False
        if isinstance(ident, str) and ident in self.read_calls and not self.read_ledger_full:
            self.read_decisions.setdefault(ident, False)

    def is_search_call(self, update: dict) -> bool:
        """识别搜索初始通知及省略名称的后续通知。"""
        ident = update.get("toolCallId")
        return update.get("name") == "search_web" or (
            isinstance(ident, str) and ident in self.search_seen
        )

    def begin_turn(self, *, on_builtin_call=None) -> None:
        """重置单轮观察与预算，保留会话级防重放账本。"""
        self.count = 0
        self.result_bytes = 0
        self.notifications.clear()
        self.native_calls.clear()
        self.read_calls.clear()
        self.read_args.clear()
        self.search_calls.clear()
        self.search_args.clear()
        self.on_builtin_call = on_builtin_call

    def end_turn(self) -> None:
        """结束单轮观察并恢复会话工具快照。"""
        self.active_snapshot = self.snapshot
        self.on_builtin_call = None
        self.native_calls.clear()
        self.read_calls.clear()
        self.read_args.clear()
        self.search_calls.clear()
        self.search_args.clear()

    def ledger_near_limit(self, limit: int = 4000) -> bool:
        """判断会话级防重放账本是否达到重建阈值。"""
        return max(len(self.seen), len(self.read_decisions), len(self.search_seen), len(self.native_seen)) >= limit

    def record_outcome(self, call):
        self.audit[call.id] = call.state
        if self.audit_sink is not None:
            self.audit_sink(call.id, call.state)

    async def start(self):
        if os.name not in {"posix", "nt"}:
            raise AgyError("UNSUPPORTED", "当前平台没有可用的本地工具桥。")
        try:
            if self.transport.tcp:
                self.server = await asyncio.start_server(
                    self._connection, host="127.0.0.1", port=0, limit=FRAME_LIMIT,
                )
                endpoint = f"tcp:{self.server.sockets[0].getsockname()[1]}"
            else:
                self.directory = Path(tempfile.mkdtemp(prefix="agy-mcp-"))
                self.path = self.directory / "bridge.sock"
                self.server = await asyncio.start_unix_server(
                    self._connection, path=self.path, limit=FRAME_LIMIT
                )
                self.path.chmod(0o600)
                endpoint = str(self.path)
        except BaseException:
            await self.close()
            raise
        return {
            "name": SERVER_NAME,
            "type": "stdio",
            "command": sys.executable,
            "args": [str(Path(__file__).with_name("mcp_bridge.py")), endpoint],
            "env": {TOKEN_ENV: self.transport.token} if self.transport.tcp else {},
        }

    async def _connection(self, reader, writer):
        task = asyncio.current_task()
        if self.closed or len(self.tasks) >= self.settings.tool_max_concurrent + 4:
            writer.close()
            return
        self.tasks.add(task)
        work = eof = call = None
        confirmed = False

        def registered(pending):
            nonlocal call
            call = pending
            call.receipt = asyncio.Event()

        try:
            async with asyncio.timeout(self.settings.tool_approval_timeout):
                request = await self.transport.receive(reader, writer)
            work = asyncio.create_task(self.dispatch(request, registered))
            eof = asyncio.create_task(reader.read(1))
            await asyncio.wait((work, eof), return_when=asyncio.FIRST_COMPLETED)
            if work.done() and not eof.done():
                try:
                    reply = {"result": await work}
                except AgyError as exc:
                    reply = {"error": {"code": -32001, "message": exc.code}}
                writer.write((json.dumps(reply, ensure_ascii=False) + "\n").encode())
                await asyncio.wait_for(writer.drain(), 2)
                if call is not None and call.delivered and self.client is not None:
                    # relay 将完整应答写入 stdout 后才确认，EOF 仍表示交付未知。
                    confirmed = await asyncio.wait_for(eof, 2) == b"1"
                else:
                    confirmed = True
        except (ValueError, OSError, TimeoutError, RecursionError, asyncio.LimitOverrunError):
            pass
        finally:
            if call is not None:
                # 在任何 await 之前同步使未确认调用失效，消除连接断开与 dispatch 清理间的交接竞态窗口。
                if not confirmed:
                    call.invalidated = True
                    if not call.delivered:
                        self.pending.pop(call.id, None)
                        if not call.future.done():
                            call.future.cancel()
                if call.delivered and not confirmed:
                    self.delivery_uncertain = True
                    if self.client is not None:
                        self.client._fail(self.delivery_error())
                call.receipt.set()
            try:
                for child in (work, eof):
                    if child:
                        child.cancel()
                # Broker shutdown can cancel this task while it joins its children.
                writer.close()
                await asyncio.gather(
                    *(t for t in (work, eof) if t), return_exceptions=True
                )
                try:
                    await asyncio.wait_for(writer.wait_closed(), 2)
                except (OSError, TimeoutError):
                    pass
            finally:
                self.tasks.discard(task)

    @staticmethod
    def delivery_error():
        return AgyError("TOOL_DELIVERY", "已交接工具的回执送达未知。",
                        no_retry=True, no_fallback=True)

    async def dispatch(self, request, registered=None):
        if self.delivery_uncertain:
            raise self.delivery_error()
        if self.closed:
            raise AgyError("CLOSED", "工具会话已结束。")
        if not isinstance(request, dict):
            raise AgyError("TOOL_PROTOCOL", "无效工具请求。")
        if request.get("method") == "tools/list":
            eager = self.settings.eager_mcp_tools
            if not eager:
                return {"tools": self.active_snapshot.tools}
            eager_set = set(eager)
            eager_all = "*" in eager_set
            tools = []
            for item in self.active_snapshot.tools:
                host_name = self.active_snapshot.to_host.get(item["name"], item["name"])
                if eager_all or item["name"] in eager_set or host_name in eager_set:
                    tools.append({**item, "_meta": {"antigravity/alwaysLoad": True}})
                else:
                    tools.append(item)
            return {"tools": tools}
        if request.get("method") != "tools/call":
            raise AgyError("TOOL_PROTOCOL", "未知工具请求。")
        if not self.turn_active:
            raise AgyError("TOOL_STALE", "当前没有活跃工具轮，拒绝过期调用。")
        params = request.get("params")
        if not isinstance(params, dict):
            raise AgyError("TOOL_PROTOCOL", "工具参数无效。")
        meta = params.get("_meta", {})
        if (
            not isinstance(meta, dict)
            or not self.session_id
            or any(
                meta.get(key) != self.session_id
                for key in (
                    "antigravity.google/conversation_id",
                    "antigravity.google/root_conversation_id",
                )
            )
        ):
            raise AgyError("TOOL_SESSION", "工具调用不属于当前会话。")
        request_id = request.get("id")
        if type(request_id) not in (str, int) or not str(request_id):
            raise AgyError("TOOL_ID", "工具调用 ID 无效。")
        identity = (type(request_id).__name__, request_id)
        if identity in self.seen:
            raise AgyError("TOOL_DUPLICATE", "工具调用 ID 已使用。")
        # Count invalid attempts too: a bad model must not grow memory forever.
        if (
            self.count >= self.settings.tool_max_calls
            or len(self.seen) >= MAX_SESSION_CALLS
        ):
            raise AgyError("TOOL_BUDGET", "工具次数超过单轮或会话预算。")
        self.seen.add(identity)
        self.count += 1
        name = params.get("name")
        if not isinstance(name, str) or name not in self.active_snapshot.to_host:
            raise AgyError("TOOL_UNKNOWN", "工具不在当前宿主许可集合。")
        arguments = params.get("arguments", {})
        if arguments is None:
            # AGY forwards Arguments: null from a lazy call as an empty argument map.
            arguments = {}
        if not isinstance(arguments, dict):
            raise AgyError("TOOL_ARGUMENTS", "工具参数必须为对象。")
        validate_json(arguments, "TOOL_ARGUMENTS")
        raw_arg_bytes = len(json.dumps(arguments, allow_nan=False).encode())
        if raw_arg_bytes > FRAME_LIMIT // 2:
            raise AgyError("TOOL_ARGUMENTS", "工具参数超过预算。")
        host_name = self.active_snapshot.to_host[name]
        target_schema = self.active_snapshot.to_host_schema[name]
        if raw_arg_bytes > 16384:
            prompt_id = getattr(self.client, "prompt_request_id", None)
            await asyncio.to_thread(validate, arguments, target_schema)
            if not self.turn_active or (
                getattr(self.client, "prompt_request_id", None) != prompt_id
            ):
                raise AgyError("TOOL_STALE", "工具参数校验期间原 ACP prompt 已结束。")
            if name not in self.active_snapshot.to_host:
                raise AgyError("TOOL_UNKNOWN", "工具不在当前宿主许可集合。")
        else:
            validate(arguments, target_schema)
        if len(self.pending) >= self.settings.tool_max_concurrent:
            raise AgyError("TOOL_CONCURRENCY", "待处理工具数超过并发预算。")
        call = PendingCall(
            "agy_" + uuid.uuid4().hex,
            host_name,
            copy.deepcopy(arguments),
            asyncio.get_running_loop().create_future(),
        )
        if registered is not None:
            registered(call)
        self.pending[call.id] = call
        call.created_at = asyncio.get_running_loop().time()
        delivered = asyncio.create_task(call.handed_off.wait())
        try:
            try:
                self.ready.put_nowait(call)
            except asyncio.QueueFull:
                raise AgyError("TOOL_CONCURRENCY", "工具交接队列已满。") from None
            async with asyncio.timeout(self.settings.tool_approval_timeout):
                await asyncio.wait(
                    (delivered, call.future), return_when=asyncio.FIRST_COMPLETED
                )
                if call.future.done():
                    return await call.future
            async with asyncio.timeout(self.settings.tool_execution_timeout):
                return await call.future
        except TimeoutError:
            if not call.delivered:
                self.reject(call, "TOOL_APPROVAL_TIMEOUT")
                return call.future.result()
            call.execution_timed_out = True
            raise AgyError(
                "TOOL_TIMEOUT", "宿主审批或工具执行超时；不会自动重放。"
            ) from None
        finally:
            # 在首个 await 之前同步标记失效并移除 pending，避免清理期间仍通过 handoff 校验。
            call.invalidated = True
            self.pending.pop(call.id, None)
            if not call.future.done():
                call.future.cancel()
            delivered.cancel()
            await asyncio.gather(delivered, return_exceptions=True)
            self.record_outcome(call)
            # Atomic on this event loop: remove only this call, preserving
            # other pending calls and their order after cancellation/timeout.
            retained = []
            while not self.ready.empty():
                queued = self.ready.get_nowait()
                if queued is not call:
                    retained.append(queued)
            for queued in retained:
                self.ready.put_nowait(queued)

    def narrow(self, snapshot):
        """Apply a verified subset and answer removed calls still in the queue."""
        self.active_snapshot = snapshot
        for call in self.pending.values():
            if not call.delivered and call.name not in snapshot.to_wire:
                self.reject(call, "TOOL_UNKNOWN")

    def handoff(self, call, client=None):
        if self.delivery_uncertain:
            raise self.delivery_error()
        client = client if client is not None else self.client
        if client is not None and (not client.alive or not client.active or client.prompt_terminal
                                   or asyncio.get_running_loop().time() >= client.prompt_deadline):
            raise AgyError("TOOL_STALE", "原 ACP prompt 已结束，拒绝交接。")
        if (
            self.closed
            or not self.turn_active
            or call.invalidated
            or self.pending.get(call.id) is not call
            or call.future.done()
            or call.delivered
            or call.name not in self.active_snapshot.to_wire
        ):
            raise AgyError("TOOL_STALE", "工具交接已失效。")
        call.delivered = True
        call.handed_off.set()
        # Native runner has no execute-start callback. After handoff, cancellation
        # MUST conservatively record unknown, never claim not-executed.
        call.state = "unknown"

    def reject(self, call, code):
        if not call.future.done():
            call.future.set_result(
                {"content": [{"type": "text", "text": code}], "isError": True}
            )

    def resolve(self, call_id, content, *, attachments: list[dict] | None = None):
        call = self.pending.get(call_id)
        if self.closed or call is None or not call.delivered or call.future.done():
            raise AgyError("TOOL_STALE", "工具结果迟到或重复。")
        blocks, text_size = self.build_result_blocks(content, attachments=attachments)
        self.result_bytes += text_size
        call.state = "completed"
        call.future.set_result({"content": blocks, "isError": False})

    def build_result_blocks(self, content, *, attachments: list[dict] | None = None):
        blocks = [{"type": "text", "text": content}]
        if attachments is not None and not isinstance(attachments, list):
            raise AgyError("TOOL_RESULT", "工具附件必须为内容块列表。")
        for part in attachments or []:
            if not isinstance(part, dict):
                raise AgyError("TOOL_RESULT", "工具附件块无效。")
            if part.get("type") == "text" and isinstance(part.get("text"), str):
                text = part["text"]
                validate_json(text, "TOOL_RESULT")
                blocks.append({"type": "text", "text": text})
            elif (
                part.get("type") == "image"
                and set(part) == {"type", "mimeType", "data"}
                and part["mimeType"] in ("image/png", "image/jpeg")
                and isinstance(part["data"], str)
                and part["data"]
            ):
                validate_json(part["data"], "TOOL_RESULT")
                blocks.append(dict(part))
            else:
                raise AgyError("TOOL_RESULT", "工具附件块格式无效。")
        text_size = result_text_bytes(content, attachments, self.result_bytes, self.settings.tool_result_bytes)
        # Match the socket reply encoding and reserve space for the MCP envelope.
        wire = json.dumps({"result": {"content": blocks, "isError": False}}, ensure_ascii=False)
        if len(wire.encode()) + 1 > 15 * FRAME_LIMIT:
            raise AgyError("TOOL_RESULT_LIMIT", "工具结果超过本地桥单帧上限；不会截断。")
        return blocks, text_size

    def check_result(self, content):
        return result_text_bytes(content, None, self.result_bytes, self.settings.tool_result_bytes)

    @property
    def read_ledger_full(self):
        return len(self.read_decisions) >= MAX_SESSION_CALLS

    @property
    def observed_count(self):
        return len(self.notifications) + len(self.read_calls) + len(self.search_calls) + len(self.native_calls)

    def observe_read(self, update, ident, raw_name):
        if not self.read_workspace:
            raise BuiltinDenied()
        previous = self.read_calls.get(ident)
        if not ident or len(ident) > 256 or ident in self.notifications or raw_name not in ("read_file", None):
            raise BuiltinDenied()
        if previous is None and (
            update.get("sessionUpdate") != "tool_call" or raw_name != "read_file"
            or ident in self.read_decisions or self.read_ledger_full
            or self.observed_count >= self.settings.tool_max_calls
        ):
            raise BuiltinDenied()
        status = update.get("status")
        if status not in ("in_progress", "pending", "completed", "failed"):
            raise BuiltinDenied()
        if previous and previous[1] in ("completed", "failed"):
            raise BuiltinDenied()
        if status == "completed" and not self.read_decisions.get(ident):
            raise BuiltinDenied()
        target = read_target(update, self.read_workspace)
        args_key = read_args_digest(update.get("rawInput"))
        if previous and not any(k in update for k in ("rawInput", "args", "locations")):
            target = previous[0]
            args_key = self.read_args.get(ident)
        if target is None or (previous and previous[0] != target):
            raise BuiltinDenied()
        if previous and ident in self.read_args and args_key != self.read_args[ident]:
            raise BuiltinDenied()
        self.read_calls[ident] = (target, status)
        if args_key is not None:
            self.read_args[ident] = args_key

    def observe_search(self, update, ident):
        if (not self.turn_active or self.closed or not self.settings.enable_tools
                or self.settings.builtin_search_web != "allow"
                or not ident or len(ident) > 256 or ident in self.notifications
                or ident in self.read_calls or ident in self.read_decisions):
            raise BuiltinDenied(message=SEARCH_ABORTED_NOTICE, user_notice=SEARCH_ABORTED_NOTICE)
        status = update.get("status")
        if ident in self.search_calls:
            if (update.get("sessionUpdate") != "tool_call_update"
                    or update.get("name", "search_web") != "search_web"
                    or update.get("kind", "search") != "search"
                    or self.search_calls[ident] != "in_progress"
                    or status not in ("in_progress", "completed", "failed")
                    or ("rawInput" in update and digest(update["rawInput"]) != self.search_args[ident])
                    or ("args" in update and digest(update["args"]) != self.search_args[ident])):
                raise BuiltinDenied(message=SEARCH_ABORTED_NOTICE)
            self.search_calls[ident] = status
            return

        args = update.get("rawInput")
        if (update.get("sessionUpdate") != "tool_call" or update.get("kind") != "search"
                or status != "in_progress" or ident in self.search_seen
                or not isinstance(args, dict) or set(args) != {"query"}
                or not isinstance(args["query"], str) or update.get("args", args) != args):
            raise BuiltinDenied()
        over_budget = (max(self.count, self.observed_count) >= self.settings.tool_max_calls
                       or len(self.search_seen) >= MAX_SESSION_CALLS)
        # The CLI can send the request before this notification, even over budget.
        self.count += 1
        if self.on_builtin_call:
            self.on_builtin_call(observed=True)
        self.search_args[ident] = digest(args)
        if over_budget:
            raise BuiltinDenied("TOOL_BUDGET", "检测到超预算的 CLI 联网搜索，已中止本轮；搜索请求可能已经发出。",
                                user_notice=SEARCH_ABORTED_NOTICE)
        self.search_seen.add(ident)
        self.search_calls[ident] = status

    def _observe_native(self, update, ident):
        status = update.get("status")
        if (not self.turn_active or self.closed or not ident or len(ident) > 256
                or ident in self.notifications or status not in ("pending", "in_progress", "completed", "failed")):
            raise BuiltinDenied()
        previous = self.native_calls.get(ident)
        if previous:
            if (update.get("sessionUpdate") != "tool_call_update"
                    or update.get("name", previous.name) != previous.name
                    or previous.status in ("completed", "failed")
                    or (previous.decision is False and status != "failed")
                    or any(digest(update[k]) != previous.args_hash for k in ("rawInput", "args") if k in update)
                    or (previous.status == "pending" and status in ("in_progress", "completed")
                        and previous.decision is not True)):
                raise BuiltinDenied()
            previous.status = status
            return

        args = update.get("rawInput", update.get("args"))
        if (update.get("sessionUpdate") != "tool_call" or ident in self.native_seen
                or len(self.native_seen) >= MAX_SESSION_CALLS or not isinstance(args, dict)
                or status not in ("pending", "in_progress")):
            raise BuiltinDenied()
        args_hash = digest(args)
        if "args" in update and digest(update["args"]) != args_hash:
            raise BuiltinDenied()
        # Some CLI tools start before requesting permission. Reserve once at observation.
        if max(self.count, self.observed_count) >= self.settings.tool_max_calls:
            raise BuiltinDenied("TOOL_BUDGET", "CLI 原生工具调用超过本轮预算。")
        self.native_seen.add(ident)
        self.native_calls[ident] = _NativeCall(update["name"], args_hash, status)
        self.count += 1
        if self.on_builtin_call:
            self.on_builtin_call(observed=True)

    def observe(self, update):
        ident = update.get("toolCallId")
        if not isinstance(ident, str):
            raise AgyError("TOOL_PROTOCOL", "工具通知缺少 ID。")
        raw_name = update.get("name")
        if self.admin_tools and (is_known_builtin(raw_name) or ident in self.native_seen):
            self._observe_native(update, ident)
            return
        if raw_name == "search_web" or ident in self.search_seen:
            self.observe_search(update, ident)
            return
        if ident in self.read_calls or raw_name == "read_file":
            self.observe_read(update, ident, raw_name)
            return
        if is_known_builtin(raw_name):
            raise BuiltinDenied()
        previous = self.notifications.get(ident)
        previous_wrapped = bool(previous[3]) if previous and len(previous) >= 4 else False
        if previous and raw_name is not None and (raw_name == CALL_MCP_TOOL_NAME) != previous_wrapped:
            raise AgyError("TOOL_PROTOCOL", "工具通知包装形式发生变化。")
        name = self.snapshot.notification_name(raw_name, update)
        if (
            name is None
            and raw_name == CALL_MCP_TOOL_NAME
            and previous_wrapped
            and "args" not in update
            and "rawInput" not in update
        ):
            name = previous[0]
        if name is None and ("name" in update or previous is None):
            raise AgyError("TOOL_PERMISSION", "AGY 尝试调用未授权的工具。",
                           no_retry=True, no_fallback=True)
        if previous and name and previous[0] != name:
            raise AgyError("TOOL_PROTOCOL", "工具通知 ID 名称发生变化。")
        if not previous and self.observed_count >= self.settings.tool_max_calls:
            raise AgyError("TOOL_BUDGET", "工具通知超过本轮预算。")
        if previous is None and update.get("sessionUpdate") != "tool_call":
            raise AgyError("TOOL_PROTOCOL", "缺少初始工具通知。")
        args_key = _args_key(update)
        if previous:
            if update.get("sessionUpdate") == "tool_call":
                raise AgyError("TOOL_PROTOCOL", "工具通知 ID 重复。")
            if args_key is not None and previous[2] not in (None, args_key):
                raise AgyError("TOOL_PROTOCOL", "工具通知参数发生变化。")
        status = update.get("status", previous[1] if previous else "in_progress")
        if status not in ("pending", "in_progress", "completed", "failed"):
            raise AgyError("TOOL_PROTOCOL", "工具通知状态无效。")
        if previous and previous[1] in {"completed", "failed"}:
            return
        wrapped = previous_wrapped if previous else (raw_name == CALL_MCP_TOOL_NAME)
        self.notifications[ident] = (name or previous[0], status, args_key or (previous[2] if previous else None), wrapped)

    def permission_args_match(self, ident, call):
        observed = self.notifications[ident]
        try:
            supplied = _args_key(call)
        except AgyError:
            return False
        observed_args = observed[2] if len(observed) >= 3 else None
        return supplied is None or observed_args is None or observed_args == supplied

    async def close(self):
        if self.close_task is not None and self.close_task.done():
            if self.close_task.cancelled() or self.close_task.exception() is not None:
                self.close_task = None
        if self.close_task is None:
            self.closed = True
            self.close_task = asyncio.create_task(
                self._close(), name="agy:broker-close"
            )
        closing = self.close_task
        cancelled = None
        while True:
            try:
                await asyncio.shield(closing)
                break
            except asyncio.CancelledError as exc:
                cancelled = cancelled or exc
                if closing.done():
                    break
        closing.result()
        if cancelled:
            raise cancelled

    async def _close(self):
        if self.server:
            self.server.close()
        # Python 3.12+ 的 wait_closed() 会阻塞等待已建立的客户端连接退出；
        # 必须先取消待处理调用与连接协程，再等待 server 完全关闭以避免死锁。
        for call in list(self.pending.values()):
            self.record_outcome(call)
            if not call.future.done():
                call.future.cancel()
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.server:
            await self.server.wait_closed()
            self.server = None
        self.transport.token = ""
        if self.directory:
            await asyncio.to_thread(remove_tree_robust, self.directory, strict=True)
            self.directory = self.path = None
