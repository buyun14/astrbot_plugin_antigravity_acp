"""Bounded native process pool; AstrBot history is the source of truth."""

import asyncio
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, contextmanager
from weakref import WeakSet
from dataclasses import dataclass, field
from pathlib import Path

from astrbot.api import logger

from .builtin_tools import BuiltinDenied, is_known_builtin, supports_read
from .config import AdminBuiltins, Settings
from .errors import AgyError, classified_error
from .failure_guard import FailureGuard, ProbeLease
from .messages import (
    TRANSIENT_SYSTEM_NOTICE,
    ConversationInput,
    attach_transient_data,
    digest,
    neutralize_slash_commands,
    prompt_blocks,
    tool_continuation_tail,
)
from .models import catalog, select
from .paths import remove_tree_robust, windows_long_path
from .process import (
    LaunchInfo,
    _join_owned,
    allocate_home,
    cli_changed,
    configured_binary_identity,
    discover,
    launch_args,
    populate_home,
)
from .session_policy import (
    ReuseDecision,
    SentWindow,
    _UNSET,
    _UPSTREAM_CAPACITY_NOTICE_RE,
    classify_rebuild,
    compare_history,
    decide_reuse,
    strip_upstream_capacity_notices,
)
from .telemetry import TelemetryTracker, TurnMeter
from .tools import ToolBroker, ToolSnapshot, result_text_bytes
from .transport import AcpClient, Event, image_capability
from .turn_runner import (
    _MAX_LATE_TOOL_RESULT_AGE,
    TimedOutTool,
    TurnHooks,
    run_stream_turn,
    tool_events,
)

@dataclass
class Session:
    client: AcpClient | None = None
    broker: ToolBroker | None = None
    tool_hash: str = ""
    allow_builtins: bool | AdminBuiltins = False
    home: Path | None = None
    system_hash: str = ""
    system_structured: bool = False
    had_transient: bool = False
    turn_counter: int = 0
    model: str = ""
    effort: str = ""
    host_expected: list[str] = field(default_factory=list)
    sent_window: SentWindow | None = None
    busy: bool = False
    retire_on_release: bool = False
    used_at: float = field(default_factory=time.monotonic)
    lifecycle: asyncio.Lock = field(default_factory=asyncio.Lock)
    finalization_signal: asyncio.Event | None = None
    timed_out_tool: TimedOutTool | None = None
    cli_identity: tuple | None = None
    temporary: bool = False
    catalog_probe: bool = False
    closing_previous_client: bool = False
    generation: str = field(default_factory=lambda: secrets.token_hex(16), repr=False)
    last_turn: dict | None = None
    settling_meter: TurnMeter | None = field(default=None, repr=False, compare=False)

    @property
    def expected(self) -> list[str]:
        return self.host_expected

    @expected.setter
    def expected(self, value: list[str]) -> None:
        self.host_expected = list(value)

    def matches_live_context(
        self, request: ConversationInput, model: str, effort: str
    ) -> bool:
        return (
            self.client is not None
            and self.client.alive
            and self.system_hash == request.system_hash
            and self.system_structured == request.system_structured
            and self.model == model
            and self.effort == effort
        )

    async def close(self) -> None:
        async with self.lifecycle:
            await self.close_unlocked()

    async def close_unlocked(self) -> None:
        await _join_owned(asyncio.create_task(self._cleanup()))

    async def _cleanup(self) -> None:
        self.settling_meter = None
        self.last_turn = None
        try:
            try:
                if self.broker:
                    await self.broker.close()
                    self.broker = None
            finally:
                if self.client:
                    await self.client.close()
                    self.client = None
        finally:
            if self.home and self.client is None:
                await asyncio.to_thread(remove_tree_robust, self.home, strict=True)
                self.home = None
            self.host_expected.clear()
            self.sent_window = None
            self.system_hash = ""
            self.system_structured = False
            self.had_transient = False
            self.turn_counter = 0
            self.model = ""
            self.effort = ""
            self.tool_hash = ""
            self.finalization_signal = None
            self.timed_out_tool = None
            self.cli_identity = None


BACKGROUND_RUNTIMES = set()


class Runtime:
    def __init__(self, settings: Settings, root: Path, *, clock=time.monotonic):
        self.settings = settings
        self.clock = clock
        self.admin_secret = secrets.token_bytes(32)
        self.root = windows_long_path(root / ("runtime-" + uuid.uuid4().hex))
        self.sessions: dict[str, Session] = {}
        self.pool = asyncio.Condition()
        self.retiring: dict[str, tuple[Session, asyncio.Task]] = {}
        # Each cold waiter may claim one retiring slot. None means the close
        # finished and that slot is reserved until admission or cancellation.
        self.reservations: dict[str, str | None] = {}
        self.reservation_owners = {}
        self.active_leases = 0
        self.shutdown: asyncio.Task | None = None
        self.callers = 0
        self.entry_changed = asyncio.Event()
        self.delivered_signals = WeakSet()
        self.stopped = False
        self.info_lock = asyncio.Lock()
        self.model_refresh = None
        self.model_published = None
        self.model_refresh_waiters = 0
        self.model_epoch = 0
        self.model_cache: list[str] = []
        self.model_cache_time = 0.0
        self.model_cache_identity = None
        self.sweeper: asyncio.Task | None = None
        self.turns = {}
        self.entry_locks = {}
        self.tool_outcomes: dict[str, str] = {}
        # Keep timeout attribution even after the pool drops the session or the
        # late result has been consumed. Recovery state lives with the session.
        self.tool_timeouts: dict[str, None] = {}
        self.telemetry = TelemetryTracker(
            cost_log_enabled=settings.cost_log_enabled, clock=clock,
            emit_line=lambda line: logger.info(line),
        )
        self.failure_guard = FailureGuard(clock=clock)

    @contextmanager
    def waiting(self):
        if self.callers >= self.settings.max_pending:
            raise AgyError("BUSY", "AGY 等待队列已满，请稍后再试。")
        self.callers += 1
        try:
            yield
        finally:
            self.callers -= 1

    def notify_entries(self):
        self.entry_changed.set()
        self.entry_changed = asyncio.Event()

    def release_entry(self, key, owner):
        if self.entry_locks.get(key) is owner:
            del self.entry_locks[key]
            self.notify_entries()

    async def acquire_entry(self, key, signal, wait):
        while True:
            if self.stopped:
                raise AgyError("CLOSED", "插件已停用或重新加载。")
            turn = self.turns.get(key)
            if key not in self.entry_locks and (turn is None or turn.signal is signal):
                owner = self.entry_locks[key] = object()
                return owner
            with self.waiting():
                changed = turn.done_event if turn is not None and turn.signal is not signal else self.entry_changed
                await wait(changed.wait(), signal)

    def pool_stats(self) -> dict[str, int]:
        owned = [*self.sessions.values(), *(s for s, _ in self.retiring.values())]
        live_processes = 0
        for session in owned:
            client = session.client
            if client is not None:
                proc = getattr(client, "proc", None)
                live_processes += (proc.returncode is None if proc is not None else client.alive)
        return {
            "active_sessions": len(owned),
            "max_sessions": self.settings.max_sessions,
            "live_processes": live_processes,
            "active_tool_turns": len(self.turns),
            "waiting_callers": self.callers,
            "active_requests": self.active_leases,
            "max_concurrent": self.settings.max_concurrent,
            "max_pending": self.settings.max_pending,
            "queue_timeout": self.settings.queue_timeout,
        }

    def record_tool_outcome(self, call_id, state):
        self.tool_outcomes[call_id] = state
        while len(self.tool_outcomes) > 256:
            del self.tool_outcomes[next(iter(self.tool_outcomes))]

    async def launch_info(self) -> LaunchInfo:
        async with self.info_lock:
            if self.stopped:
                raise AgyError("CLOSED", "插件已停用或重新加载。")
            return await discover(self.settings)

    def _retire(self, key: str, session: Session, reason: str | None = None) -> asyncio.Task:
        """Under the pool condition, transfer the key and its slot to one closer."""
        async def close():
            try:
                await session.close()
            except BaseException:
                async with self.pool:
                    for target, victim in list(self.reservations.items()):
                        if victim == key:
                            del self.reservations[target]
                            self.reservation_owners.pop(target, None)
                    self.pool.notify_all()
                # Keep the slot and path for a later sweep or shutdown retry.
                logger.error("AGY 会话回收失败，将重试。")
                raise
            async with self.pool:
                del self.retiring[key]
                self._unregister_idle_runtime()
                for target, victim in self.reservations.items():
                    if victim == key:
                        self.reservations[target] = None
                        break
                self.pool.notify_all()

        BACKGROUND_RUNTIMES.add(self)
        self.sessions.pop(key, None)
        task = asyncio.create_task(close(), name="agy:retire-session")
        self.retiring[key] = (session, task)
        # An eviction can outlive the requesting waiter.
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        if reason:
            self.telemetry.record_eviction(key, reason)
        return task

    def _claim_retiring_slot(self, key: str) -> bool:
        claimed = self.reservations.values()
        for retiring_key, (_, closer) in self.retiring.items():
            if retiring_key not in claimed and not closer.done():
                self.reservations[key] = retiring_key
                return True
        # 探测会在握手后主动释放槽位，即使最后一个查询者取消也要等到清理完成。
        # 仍在退役的探测可能已被另一名等待者预订，不能借此提前淘汰聊天。
        if (any(s.catalog_probe for s in self.sessions.values())
                or any(s.catalog_probe and not closer.done() for s, closer in self.retiring.values())):
            return False
        idle = ((k, s) for k, s in self.sessions.items() if not s.busy)
        victim = min(idle, key=lambda pair: pair[1].used_at, default=None)
        if victim is None:
            return False
        old_key, session = victim
        self._retire(old_key, session, "pool_evicted")
        self.reservations[key] = old_key
        return True

    async def _reserve(
        self, key: str, deadline: float, temporary=False, *, allow_eviction: bool = True,
    ) -> Session:
        owner = object()
        async with self.pool:
            try:
                while True:
                    if self.stopped:
                        raise AgyError("CLOSED", "插件已停用或重新加载。")
                    if asyncio.get_running_loop().time() >= deadline:
                        raise TimeoutError
                    claimed = self.reservation_owners.get(key) is owner
                    saturated = self.active_leases >= self.settings.max_concurrent
                    session = self.sessions.get(key)
                    if (saturated or key in self.retiring or (not claimed and key in self.reservations)):
                        with self.waiting():
                            # 只有探测占满并发槽时才让出，聊天仍须等待原租约正常释放。
                            if (saturated and allow_eviction and (session is None or not session.busy)
                                    and any(s.catalog_probe for s in self.sessions.values())):
                                self._cancel_model_refresh()
                            await self.pool.wait()
                        continue
                    if session is None:
                        held = len(self.sessions) + len(self.retiring)
                        held += sum(victim is None for victim in self.reservations.values())
                        slot_ready = claimed and self.reservations[key] is None
                        if slot_ready or held < self.settings.max_sessions:
                            session = self.sessions[key] = Session(used_at=self.clock())
                        elif not allow_eviction:
                            raise AgyError("BUSY", "AGY 会话池已满，暂时无法刷新模型目录，请稍后再试。")
                        elif not claimed:
                            if self.callers < self.settings.max_pending and self._claim_retiring_slot(key):
                                self.reservation_owners[key] = owner
                    if session is not None and not session.busy:
                        if not temporary and self.sweeper is None:
                            BACKGROUND_RUNTIMES.add(self)
                            self.sweeper = asyncio.create_task(self._sweep(), name="agy:idle-reaper")
                        self.active_leases += 1
                        session.busy = True
                        return session
                    with self.waiting():
                        await self.pool.wait()
            finally:
                if self.reservation_owners.get(key) is owner:
                    del self.reservation_owners[key]
                    del self.reservations[key]
                    self.pool.notify_all()

    async def _release(self, key: str, session: Session, temporary: bool) -> None:
        async with self.pool:
            self.active_leases -= 1
            session.busy = False
            session.used_at = self.clock()
            cleanup = None
            if self.sessions.get(key) is session:
                dead = session.client is not None and not session.client.alive
                if temporary or self.stopped or session.retire_on_release or session.client is None or dead:
                    reason = ("process_dead" if dead and not temporary and not self.stopped
                              and self.telemetry.peek_tombstone(key) is None else None)
                    cleanup = self._retire(key, session, reason)
            elif key in self.retiring and self.retiring[key][0] is session:
                cleanup = self.retiring[key][1]
            self.pool.notify_all()
        if cleanup:
            await cleanup

    @asynccontextmanager
    async def lease(
        self, key: str, temporary: bool, *, deadline: float | None = None,
        allow_eviction: bool = True,
    ):
        if self.stopped:
            raise AgyError("CLOSED", "插件已停用或重新加载。")
        if deadline is None:
            deadline = asyncio.get_running_loop().time() + self.settings.queue_timeout
        try:
            async with asyncio.timeout_at(deadline):
                if allow_eviction:
                    session = await self._reserve(key, deadline, temporary)
                else:
                    session = await self._reserve(key, deadline, temporary, allow_eviction=False)
                # 获得租约后、首次让出事件循环前标记，目录探测和匿名请求均不可管理。
                session.temporary = temporary
        except TimeoutError:
            raise AgyError("BUSY", "等待 AGY 会话超时，请稍后再试。") from None
        try:
            yield session
        finally:
            await _join_owned(asyncio.create_task(self._release(key, session, temporary)))

    async def open(
        self,
        session: Session,
        system: str,
        snapshot=None,
        *,
        allow_builtins: bool | AdminBuiltins = False,
    ) -> dict:
        async with session.lifecycle:
            return await self._open_unlocked(
                session, system, snapshot, allow_builtins=allow_builtins
            )

    async def _open_unlocked(
        self,
        session: Session,
        system: str,
        snapshot=None,
        *,
        allow_builtins: bool | AdminBuiltins = False,
    ) -> dict:
        start_epoch = self.model_epoch
        # 先使旧句柄和本代结算失效，再等待旧 client 清理。
        session.generation = secrets.token_hex(16)
        session.settling_meter = None
        session.last_turn = None
        session.turn_counter = 0
        session.model = ""
        session.closing_previous_client = True
        await session.close_unlocked()
        session.closing_previous_client = False
        info = await self.launch_info()
        if self.stopped:
            raise AgyError("CLOSED", "插件已停用。")
        has_mcp = bool(snapshot and snapshot.tools)
        read_allowed = bool(
            allow_builtins
            and self.settings.enable_tools
            and self.settings.builtin_read_file == "allow_once"
            and supports_read(info.version)
        )
        search_allowed = bool(
            allow_builtins
            and self.settings.enable_tools
            and self.settings.builtin_search_web == "allow"
        )
        admin_tools = isinstance(allow_builtins, AdminBuiltins) and self.settings.enable_tools
        tools_mode = has_mcp or read_allowed or search_allowed or admin_tools
        def create_home():
            # The lifecycle lock covers the worker until it has stopped writing.
            # Publish ownership immediately after exclusive directory creation.
            session.home = allocate_home(self.root, canonical=tools_mode and read_allowed)
            populate_home(
                session.home, system, tools_mode=tools_mode, settings=self.settings,
                read_allowed=read_allowed, search_allowed=search_allowed, has_mcp=has_mcp,
                admin_tools=admin_tools,
            )

        try:
            await _join_owned(asyncio.create_task(asyncio.to_thread(create_home)))
            if self.stopped:
                raise AgyError("CLOSED", "插件已停用。")
            if info.identity is not None and configured_binary_identity(self.settings) != info.identity:
                raise cli_changed()
            session.client = AcpClient(self.settings)
            await session.client.start(
                launch_args(
                    info,
                    session.home,
                    customizations_mode=self.settings.agy_customizations_mode,
                ),
                session.home / "workspace",
            )
            if info.identity is not None and configured_binary_identity(self.settings) != info.identity:
                raise cli_changed()
            servers = []
            if tools_mode:
                session.broker = ToolBroker(
                    snapshot or ToolSnapshot(None), self.settings, admin_tools=admin_tools,
                )
                if read_allowed and session.client.verified_read:
                    session.broker.read_workspace = session.home / "workspace"
                session.broker.client = session.client
                session.broker.audit_sink = self.record_tool_outcome
                if has_mcp:
                    servers = [await session.broker.start()]
                session.client.tool_broker = session.broker
            result = await session.client.new_session(
                session.home / "workspace", servers
            )
            if info.identity is not None and configured_binary_identity(self.settings) != info.identity:
                raise cli_changed()
            session.cli_identity = info.identity
            if session.broker:
                session.broker.session_id = session.client.session_id
            session.tool_hash = snapshot.fingerprint if has_mcp else ""
            session.allow_builtins = allow_builtins
            if self.stopped:
                raise AgyError("CLOSED", "插件已停用。")
            # 普通聊天的 session/new 已包含目录，避免再分配临时 CLI。
            # 登录切换期间启动的会话不能为新账号填充缓存。
            if not session.temporary and info.identity is not None and start_epoch == self.model_epoch:
                self._remember_models(catalog(result), info.identity)
            return result
        except BaseException:
            await session.close_unlocked()
            raise

    def invalidate_model_cache(self):
        self.model_epoch += 1
        # A new login must not join a refresh already signalled for the previous one.
        self._cancel_model_refresh()
        self.model_cache.clear()
        self.model_cache_time = 0.0
        self.model_cache_identity = None

    def _remember_models(self, models: list[str], identity: tuple) -> None:
        self.model_cache = models
        self.model_cache_identity = identity
        self.model_cache_time = time.monotonic()
        if self.model_published is not None and not self.model_published.done():
            self.model_published.set_result(None)

    def _cached_models(self) -> list[str] | None:
        if not self.model_cache:
            return None
        if (self.model_cache_identity is None
                or configured_binary_identity(self.settings) != self.model_cache_identity
                or time.monotonic() - self.model_cache_time >= 300):
            self.model_cache = []
            self.model_cache_identity = None
            return None
        return list(self.model_cache)

    def _cancel_model_refresh(self):
        task = self.model_refresh
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()

    async def get_models(self) -> list[str]:
        if self.stopped:
            raise AgyError("CLOSED", "插件已停用。")
        if cached := self._cached_models():
            return cached
        epoch = self.model_epoch
        if self.model_refresh is None:
            BACKGROUND_RUNTIMES.add(self)
            self.model_published = asyncio.get_running_loop().create_future()
            self.model_refresh = asyncio.create_task(self._refresh_models(epoch))
            self.model_refresh.add_done_callback(self._models_done)
        refresh_task = self.model_refresh
        if refresh_task.cancelling():
            raise AgyError("BUSY", "模型目录探测正在结束，请稍后重试。")
        self.model_refresh_waiters += 1
        try:
            # 排队截止时间由共享 lease 管理。聊天握手先给出目录时无需再等正文或探测收尾。
            # wait 不向共享任务传播调用者取消，也无需另建、回收每个查询者的等待任务。
            await asyncio.wait((refresh_task, self.model_published), return_when=asyncio.FIRST_COMPLETED)
            if self.stopped:
                if refresh_task.cancelled():
                    raise asyncio.CancelledError
                raise AgyError("CLOSED", "插件已停用。")
            if epoch != self.model_epoch:
                raise AgyError("MODEL", "登录状态已变化，请重新获取模型目录。")
            if cached := self._cached_models():
                return cached
            if not refresh_task.done():
                # 目录已发布，但唤醒查询者前 CLI 身份变化。
                raise cli_changed()
            if refresh_task.cancelled():
                raise AgyError("BUSY", "模型目录探测已让出并发槽，请稍后重试。")
            models, result_identity, result_epoch = refresh_task.result()
            if result_epoch != self.model_epoch:
                raise AgyError("MODEL", "登录状态已变化，请重新获取模型目录。")
            if result_identity is not None and result_identity != configured_binary_identity(self.settings):
                raise cli_changed()
            return list(models)
        finally:
            # 完成回调可能已经清空本轮计数，不能影响下一轮刷新。
            if self.model_refresh is refresh_task:
                self.model_refresh_waiters -= 1
                if not self.model_refresh_waiters:
                    self._cancel_model_refresh()

    def _models_done(self, task):
        if not task.cancelled():
            task.exception()
        if self.model_refresh is task:
            self.model_refresh = None
            self.model_published = None
            self.model_refresh_waiters = 0
        self._unregister_idle_runtime()

    def _unregister_idle_runtime(self):
        if self.sweeper is None and not self.retiring and self.model_refresh is None:
            BACKGROUND_RUNTIMES.discard(self)

    async def _refresh_models(self, start_epoch: int):
        async with self.lease(uuid.uuid4().hex, temporary=True, allow_eviction=False) as session:
            session.catalog_probe = True
            if start_epoch != self.model_epoch:
                raise AgyError("MODEL", "登录状态已变化，请重新获取模型目录。")
            if cached := self._cached_models():
                return cached, self.model_cache_identity, start_epoch
            result = await self.open(session, "")
            if self.stopped:
                raise AgyError("CLOSED", "插件已停用。")
            if start_epoch != self.model_epoch:
                raise AgyError("MODEL", "登录状态已变化，请重新获取模型目录。")
            models = catalog(result)
            identity = session.cli_identity
        if identity is not None and identity != configured_binary_identity(self.settings):
            raise cli_changed()
        if start_epoch != self.model_epoch:
            raise AgyError("MODEL", "登录状态已变化，请重新获取模型目录。")
        if identity is not None:
            self._remember_models(models, identity)
        return models, identity, start_epoch

    def stream(
        self,
        request: ConversationInput,
        key: str | None,
        model: str,
        effort: str,
        snapshot: ToolSnapshot | None = None,
        *,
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
        return run_stream_turn(
            self, request, key, model, effort, snapshot,
            hooks=lambda: TurnHooks(
                select=select,
                tool_events=tool_events,
                result_text_bytes=result_text_bytes,
                monotonic=time.monotonic,
                warn=logger.warning,
            ),
            meter=meter,
            provider_id=provider_id,
            logical_request_id=logical_request_id,
            request_fingerprint=request_fingerprint,
            continuation=continuation,
            claimed_half_open=claimed_half_open,
            allow_builtins=allow_builtins,
            host_signal=host_signal,
            finalizing=finalizing,
            late_tool_result=late_tool_result,
            queue_deadline=queue_deadline,
        )

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(min(30, self.settings.idle_ttl))
            async with self.pool:
                now = self.clock()
                for key, (session, task) in list(self.retiring.items()):
                    if task.done():
                        self._retire(key, session)
                for key, session in list(self.sessions.items()):
                    if not session.busy and now - session.used_at >= self.settings.idle_ttl:
                        self._retire(key, session, "idle_expired")

    async def close(self) -> None:
        self.stopped = True
        self.notify_entries()
        if self.shutdown is not None and self.shutdown.done():
            if self.shutdown.cancelled() or self.shutdown.exception() is not None:
                self.shutdown = None
        if self.shutdown is None:
            self.shutdown = asyncio.create_task(self._shutdown(), name="agy:runtime-close")
        await _join_owned(self.shutdown)

    async def _shutdown(self) -> None:
        async with self.pool:
            self.pool.notify_all()
        if self.model_refresh:
            self._cancel_model_refresh()
            await asyncio.gather(self.model_refresh, return_exceptions=True)
        if self.sweeper:
            self.sweeper.cancel()
            await asyncio.gather(self.sweeper, return_exceptions=True)
        turns = list(self.turns.values())
        turn_results = await asyncio.gather(*(turn.close() for turn in turns), return_exceptions=True)
        self.turns.clear()
        async with self.pool:
            for key, (session, task) in list(self.retiring.items()):
                if task.done():
                    self._retire(key, session)
            for key, session in list(self.sessions.items()):
                self._retire(key, session)
            pending = list(self.retiring.items())
        results = await asyncio.gather(*(task for _, (_, task) in pending), return_exceptions=True)
        # 关闭期间首次失败的退役清理（如手动重建任务在 sweeper 取消后才抛错）做一次有界重试。
        retried = {}
        async with self.pool:
            for key, (session, task) in list(self.retiring.items()):
                if task.done():
                    retried[key] = self._retire(key, session)
        retry_results = (
            await asyncio.gather(*retried.values(), return_exceptions=True)
            if retried else ()
        )
        remaining_errors = [
            result for (key, _), result in zip(pending, results)
            if isinstance(result, BaseException) and key not in retried
        ]
        for result in (*turn_results, *remaining_errors, *retry_results):
            if isinstance(result, BaseException):
                raise result
        BACKGROUND_RUNTIMES.discard(self)
        try:
            self.root.rmdir()
        except OSError:
            pass
