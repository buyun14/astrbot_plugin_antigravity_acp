"""单会话管理契约。并发顺序由事件与池锁确定，所有会话与工具数据均为合成夹具。"""

import asyncio
import copy
import importlib
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from tests import astrbot_stub  # noqa: F401
from tests.test_onboarding import FakeManager
from tests.test_tools_mode import _load_provider_module
from agy_provider import telemetry
from agy_provider.config import Settings
from agy_provider.context_usage import ContextUsage
from agy_provider.errors import AgyError
from agy_provider.messages import normalize
from agy_provider.monitoring import Monitoring
from agy_provider.onboarding import Onboarding
from agy_provider.process import LaunchInfo
from agy_provider.sessions import Session, TimedOutTool
from agy_provider.tool_turn import ToolTurn, chat_events
from agy_provider.tools import ToolSnapshot
from agy_provider.transport import Event


class MemoryClient:
    """只替换进程边界，保留正常开会话、模型选择、租约、prompt 和结算路径。"""
    def __init__(self, prompts):
        self.prompts = prompts
        self.close = AsyncMock()
        self.start = AsyncMock()
        self.new_session = AsyncMock(return_value={"models": {
            "currentModelId": "gemini-test", "availableModels": [{"modelId": "gemini-test"}],
        }})
        self.alive = True
        self.session_id = "native-private-id"
        self.capabilities = {}
        self.context_usage = ContextUsage()
        self.wait_for_available_commands = AsyncMock()

    async def generate(self, prompt):
        self.prompts.append(copy.deepcopy(prompt))
        self.prompt_sent = True
        yield Event("text", "reply")
        yield Event("done", result={"stopReason": "end_turn"})


class SessionRebuildTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(tempfile.gettempdir()) / ("session-diag-" + uuid.uuid4().hex)
        self.root.mkdir(mode=0o750)
        self.addCleanup(shutil.rmtree, self.root)
        self.request = SimpleNamespace(username="admin", content_type="application/json")
        modules = _load_provider_module(self.root)
        modules["astrbot.api.web"] = SimpleNamespace(
            request=self.request,
            json_response=lambda data, **kw: dict(data=data, status_code=200, **kw),
            error_response=lambda message, **kw: dict(message=message, **kw),
        )
        self.enterContext(patch.dict(sys.modules, modules))
        sys.modules.pop("agy_provider.provider", None)
        self.module = importlib.import_module("agy_provider.provider")
        settings = Settings(auth_bridge=False, max_sessions=2, max_concurrent=2, cost_log_enabled=True)
        self.module.configure(settings)
        self.manager = FakeManager()
        self.manager.acm.default_conf["dashboard"] = {"username": "admin"}
        self.context = SimpleNamespace(provider_manager=self.manager, registered_web_apis=[])
        self.context.register_web_api = lambda *args: self.context.registered_web_apis.append(args)
        self.setup = Onboarding(self.context, settings)
        self.monitor = Monitoring(self.context, session_scope=self.setup.csrf)
        self.setup.register()
        self.monitor.register()
        self.addAsyncCleanup(self.setup.close)
        self.addAsyncCleanup(self.monitor.close)
        self.routes = {path.rsplit("/", 1)[1]: handler for path, handler, _, _ in self.context.registered_web_apis}
        self.instance = self.add_instance("one")
        self.runtime = self.instance.runtime
        self.now = 100.0
        self.runtime.clock = lambda: self.now
        self.key = "synthetic-private-conversation"
        self.session = self.add_session(self.key)

    def add_instance(self, name, *, replace=False):
        config = {"id": name, "type": "agy_acp", "enable": True, "model": "gemini-test"}
        if not replace:
            self.manager.providers_config.append(config)
        inst = self.module.AgyProvider(config, {})
        self.manager.inst_map[name] = inst
        self.addAsyncCleanup(inst.terminate)
        return inst

    def add_session(self, key):
        client = SimpleNamespace(alive=True, close=AsyncMock(), confirmed_model="gemini-test",
                                 context_usage=ContextUsage(), session_id="private-native-id")
        session = Session(client=client, used_at=self.now, model="gemini-test")
        self.runtime.sessions[key] = session
        return session

    async def get(self, *ids, extra=False):
        self.request.query = SimpleNamespace(
            keys=lambda: ["instance", "force"] if extra else ["instance"],
            getlist=lambda name: list(ids),
        )
        return await self.routes["sessions"]()

    async def row(self, instance_id=None):
        response = await self.get(instance_id or self.instance.admin_id)
        self.assertEqual(response["status_code"], 200)
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")
        return response["data"]["sessions"][0]

    def body(self, handle, **changes):
        return {"csrf": self.setup.csrf, "instance": self.instance.admin_id, "session_handle": handle, "confirm": True, **changes}

    async def post(self, handle="", *, raw=None, **changes):
        self.request.body = AsyncMock(return_value=raw if raw is not None else json.dumps(self.body(handle, **changes)).encode())
        return await self.routes["session-rebuild"]()

    def error(self, response, status, code):
        self.assertEqual((response["status_code"], response["data"]), (status, {"code": code}))
        self.assertTrue(response["message"].startswith(f"[AGY:{code}] "))
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")

    async def test_busy_guards_and_snapshot(self):
        handle = (await self.row())["session_handle"]
        runtime, key, session = self.runtime, self.key, self.session
        session.busy = True
        self.error(await self.post(handle), 409, "BUSY")
        session.busy = False
        client = session.client
        runtime.tool_outcomes["private-tool-id"] = "unknown"
        turn = Mock(spec=ToolTurn)
        for slots, value, flag in ((runtime.turns, turn, "active_tool_turn"),
                                   (runtime.entry_locks, True, "entry_locked"),
                                   (runtime.reservations, None, "reserved")):
            with self.subTest(flag=flag), patch.dict(slots, {key: value}):
                row = await self.row()
                self.assertTrue(row[flag])
                self.assertFalse(row["busy"] or row["can_rebuild"])
                self.assertEqual((row["state"], row["idle_seconds"]), ("busy", None))
                self.error(await self.post(handle), 409, "BUSY")
        self.assertFalse(turn.mock_calls)
        self.assertIs(session.client, client)
        client.close.assert_not_awaited()
        self.assertEqual(runtime.tool_outcomes, {"private-tool-id": "unknown"})
        self.assertFalse(runtime.telemetry.history)

    async def test_normal_prompt_finishes_after_conflicting_post(self):
        self.runtime.sessions.clear()
        clients, prompts = self.memory_cli()
        entered, release = asyncio.Event(), asyncio.Event()
        generate = MemoryClient.generate
        async def blocked(client, prompt):
            entered.set()
            await release.wait()
            async for event in generate(client, prompt):
                yield event
        with patch.object(MemoryClient, "generate", blocked):
            running = asyncio.create_task(self.instance.text_chat(prompt="synthetic", session_id=self.key))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                row = await self.row()
                client = next(iter(self.runtime.sessions.values())).client
                self.assertTrue(row["busy"])
                self.assertTrue(row["entry_locked"])
                self.assertFalse(row["active_tool_turn"])
                self.error(await self.post(row["session_handle"]), 409, "BUSY")
                client.close.assert_not_awaited()
                self.assertFalse(running.done())
            finally:
                release.set()
            self.assertEqual((await running).completion_text, "reply")
        self.assertEqual((clients.call_count, len(prompts)), (1, 1))
        self.assertIs(next(iter(self.runtime.sessions.values())).client, client)

    async def test_recovery_markers_survive_signal_and_expiry(self):
        self.enterContext(patch("agy_provider.sessions.time", SimpleNamespace(monotonic=lambda: self.now)))
        signal = asyncio.Event()
        marker = TimedOutTool(signal, self.now, [], None, "")
        handle = (await self.row())["session_handle"]
        for already_set in (False, True):
            if already_set:
                signal.set()
            for attr, value, code in (("timed_out_tool", marker, "TOOL_RESULT_PENDING"),
                                      ("finalization_signal", signal, "FINALIZATION_PENDING")):
                with patch.object(self.session, attr, value):
                    self.assertEqual((await self.row())["block_code"], code)
                    self.error(await self.post(handle), 409, code)
                    self.assertIs(getattr(self.session, attr), value)
            self.now += 1

    async def test_concurrent_posts_and_waiters(self):
        runtime = self.runtime
        other = self.add_session("other")
        entered, release, queued = (asyncio.Event() for _ in range(3))
        async def slow_close():
            entered.set()
            await release.wait()

        handle = (await self.row())["session_handle"]
        async def next_request():
            async with runtime.lease(self.key, False) as session:
                self.assertIsNot(session, self.session)
                session.client = SimpleNamespace(alive=True, close=AsyncMock())
                self.assertLessEqual(runtime.pool_stats()["active_sessions"], 2)

        wait = runtime.pool.wait
        async def observe_wait():
            queued.set()
            return await wait()

        with (patch.object(self.session.client, "close", side_effect=slow_close) as close,
              patch.object(runtime, "_retire", wraps=runtime._retire) as retire,
              patch.object(runtime.pool, "wait", side_effect=observe_wait)):
            first = asyncio.create_task(self.post(handle))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                retiring = next(row for row in (await self.get(self.instance.admin_id))["data"]["sessions"] if row["state"] == "retiring")
                self.assertEqual((retiring["block_code"], retiring["idle_seconds"]), ("BUSY", None))
                self.error(await self.post(handle), 409, "BUSY")
                waiting = asyncio.create_task(next_request())
                await asyncio.wait_for(queued.wait(), 2)
                async with runtime.lease("other", False) as leased:
                    self.assertIs(leased, other)
                    self.assertFalse(waiting.done())
                    self.assertEqual(runtime.pool_stats()["active_sessions"], 2)
            finally:
                release.set()
            self.assertEqual((await first)["data"], {"state": "retired", "next_open": "on_request"})
            await asyncio.wait_for(waiting, 2)
            retire.assert_called_once_with(self.key, self.session, "manual_rebuild")
            close.assert_awaited_once()
        self.error(await self.post(handle), 404, "SESSION_NOT_FOUND")

    async def test_http_cancellation_and_shutdown_join(self):
        entered, release, shutdown = (asyncio.Event() for _ in range(3))
        async def close():
            entered.set()
            await release.wait()
        original = self.runtime._shutdown
        async def observe_shutdown():
            shutdown.set()
            await original()
        handle = (await self.row())["session_handle"]
        with (patch.object(self.session.client, "close", side_effect=close) as cleanup,
              patch.object(self.runtime, "_shutdown", side_effect=observe_shutdown)):
            request = asyncio.create_task(self.post(handle))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                closer = self.runtime.retiring[self.key][1]
                request.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await request
                stop = asyncio.create_task(self.runtime.close())
                await asyncio.wait_for(shutdown.wait(), 2)
                self.error(await self.post(handle), 503, "CLOSED")
                self.assertFalse(closer.done())
            finally:
                release.set()
            await stop
            cleanup.assert_awaited_once()
            self.assertFalse(closer.cancelled() or self.runtime.retiring)

    async def test_failed_cleanup_stays_owned_until_sweep(self):
        handle = (await self.row())["session_handle"]
        self.session.client.close.side_effect = [OSError("private-file-path"), None]
        close = self.session.client.close
        self.error(await self.post(handle), 503, "CLEANUP_PENDING")
        row = await self.row()
        self.assertEqual((row["state"], row["block_code"]), ("cleanup_failed", "CLEANUP_PENDING"))
        self.error(await self.post(handle), 409, "BUSY")
        self.assertEqual(self.runtime.pool_stats()["active_sessions"], 1)
        # 第一次唤醒执行一轮 sweep，第二次等待由测试显式取消。
        swept = asyncio.Event()
        async def tick(_):
            if close.await_count == 1 and self.runtime.retiring[self.key][1].done():
                return
            swept.set()
            await asyncio.Event().wait()
        with patch("agy_provider.sessions.asyncio.sleep", new=tick):
            sweep = asyncio.create_task(self.runtime._sweep())
            try:
                await asyncio.wait_for(swept.wait(), 2)
                await self.runtime.retiring[self.key][1]
            finally:
                sweep.cancel()
                await asyncio.gather(sweep, return_exceptions=True)
        self.assertEqual(close.await_count, 2)
        self.assertEqual(self.runtime.pool_stats()["active_sessions"], 0)

    async def test_reopen_replacement_reload_and_generation_uniqueness(self):
        handle = (await self.row())["session_handle"]
        entered, release = asyncio.Event(), asyncio.Event()
        async def close():
            entered.set()
            await release.wait()
        self.session.last_turn = {"reused": True}
        with (patch.object(self.session, "close_unlocked", side_effect=close),
              patch.object(self.runtime, "launch_info", side_effect=AgyError("LAUNCH", "合成错误"))):
            reopen = asyncio.create_task(self.runtime.open(self.session, ""))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                row = await self.row()
                self.assertIsNone(row["last_turn"])
                self.assertFalse(row["client_alive"])
                self.error(await self.post(handle), 404, "SESSION_NOT_FOUND")
            finally:
                release.set()
            with self.assertRaises(AgyError):
                await reopen
        handle = (await self.row())["session_handle"]
        other = self.add_session("other")
        with patch.object(other, "generation", self.session.generation):
            self.error(await self.post(handle), 404, "SESSION_NOT_FOUND")
        with patch.object(self.setup, "csrf", "new-load"):
            self.error(await self.post(handle), 404, "SESSION_NOT_FOUND")
        replacement = self.add_instance("one", replace=True)
        replacement.runtime.sessions[self.key] = Session(generation=self.session.generation)
        self.error(await self.post(handle), 404, "SESSION_NOT_FOUND")

    async def test_revalidate_after_waiting_for_pool(self):
        handle = (await self.row())["session_handle"]
        for change, status, code in (
            ("instance", 404, "SESSION_NOT_FOUND"), ("expiry", 404, "SESSION_NOT_FOUND"),
            ("duplicate", 404, "SESSION_NOT_FOUND"), ("type", 404, "SESSION_NOT_FOUND"),
            ("disabled", 409, "PROVIDER_INACTIVE"), ("closed", 503, "CLOSED"), ("stopped", 503, "CLOSED"),
        ):
            with self.subTest(change=change):
                waiting = asyncio.Event()
                resolve = self.module.session_admin_instance
                def observe(*args, **kwargs):
                    waiting.set()
                    return resolve(*args, **kwargs)
                config = self.manager.providers_config[0]
                with patch("agy_provider.session_admin.session_admin_instance", side_effect=observe):
                    async with self.runtime.pool:
                        task = asyncio.create_task(self.post(handle))
                        await asyncio.wait_for(waiting.wait(), 2)
                        if change == "instance":
                            self.add_instance("one", replace=True)
                        elif change == "expiry":
                            self.now += 60
                        elif change == "duplicate":
                            self.manager.providers_config.append(config.copy())
                        elif change == "type":
                            config["type"] = "other"
                        elif change == "disabled":
                            config["enable"] = False
                        elif change == "closed":
                            self.setup.closed = True
                        else:
                            self.runtime.stopped = True
                    self.error(await task, status, code)
                self.manager.providers_config[:] = [config]
                config.update(type="agy_acp", enable=True)
                self.manager.inst_map["one"] = self.instance
                self.setup.closed = self.runtime.stopped = False
                self.now = 100
                self.assertIs(self.runtime.sessions[self.key], self.session)

    async def test_plugin_terminate_closes_admission_before_waiting_for_cleanup(self):
        from tests.test_main_init import MainInitializeTests

        module, _ = MainInitializeTests._load_main_module(self)
        plugin = module.AgyProviderPlugin(self.context)
        plugin.setup_service, plugin.monitor_service = self.setup, self.monitor
        started, cancelling, finish = (asyncio.Event() for _ in range(3))
        async def cleanup():
            started.set()
            await asyncio.to_thread(plugin.cleanup_stop.wait)
            cancelling.set()
            await finish.wait()
        plugin.cleanup_task = asyncio.create_task(cleanup())
        await asyncio.wait_for(started.wait(), 2)
        stop = asyncio.create_task(plugin.terminate())
        try:
            await asyncio.wait_for(cancelling.wait(), 2)
            self.assertTrue(self.setup.closed and self.monitor.closed)
            self.assertFalse(stop.done())
        finally:
            finish.set()
            await stop
        self.assertIs(self.runtime.sessions[self.key], self.session)

    async def test_http_input_identity_and_privacy(self):
        handle = (await self.row())["session_handle"]
        for username, status, code in (("", 401, "UNAUTHENTICATED"), ("user", 403, "FORBIDDEN"),
                                       ("api_key:fake", 403, "FORBIDDEN")):
            with patch.object(self.request, "username", username):
                self.error(await self.get(self.instance.admin_id), status, code)
                self.error(await self.post(handle), status, code)
        for args in ((), (self.instance.admin_id, self.instance.admin_id), ("",), ("one",), ("x" * 32,)):
            self.error(await self.get(*args), 400, "CONFIG")
        self.error(await self.get(self.instance.admin_id, extra=True), 400, "CONFIG")
        self.error(await self.get("f" * 32), 404, "PROVIDER_NOT_FOUND")
        self.error(await self.post(handle, csrf="expired"), 403, "CSRF_EXPIRED")
        with patch.object(self.request, "content_type", "text/plain"):
            self.error(await self.post(handle), 400, "CONFIG")
        for raw in (b"[]", b"{", b"{}", b" " * 16385, json.dumps(self.body(handle)).replace(
                '"confirm": true', '"confirm": false, "confirm": true').encode()):
            self.error(await self.post(raw=raw), 400, "CONFIG")
        for changes in ({"confirm": 1}, {"confirm": False}, {"force": True}, {"instance": [self.instance.admin_id]}):
            self.error(await self.post(handle, **changes), 400, "CONFIG")
        self.error(await self.post(["batch"]), 400, "CONFIG")
        foreign = self.add_instance("two")
        # 即便测试人为复用密钥、代次和时钟，HMAC 的实例绑定仍应阻止跨实例操作。
        foreign.runtime.admin_secret = self.runtime.admin_secret
        foreign.runtime.clock = self.runtime.clock
        foreign.runtime.sessions["foreign"] = Session(generation=self.session.generation)
        for invalid in (handle[:-1] + ("0" if handle[-1] != "0" else "1"), "unknown", handle.upper()):
            result = await self.post(invalid)
            self.error(result, 404, "SESSION_NOT_FOUND")
            self.assertNotIn(invalid, str(result))
        self.error(await self.post(handle, instance=foreign.admin_id), 404, "SESSION_NOT_FOUND")
        self.now += 60
        self.error(await self.post(handle), 404, "SESSION_NOT_FOUND")
        with patch.object(self.runtime, "clock", side_effect=RuntimeError(self.key)):
            result = await self.get(self.instance.admin_id)
            self.error(result, 500, "INTERNAL")
            self.assertNotIn(self.key, str(result))

    async def test_anonymous_and_catalogue_hidden_even_while_retiring(self):
        for mode in ("chat", "models"):
            opened, release, closing, finish = (asyncio.Event() for _ in range(4))
            async def close():
                closing.set()
                await finish.wait()
            async def open_session(session, *args):
                self.assertTrue(session.temporary)
                session.client = SimpleNamespace(alive=True, close=close)
                opened.set()
                await release.wait()
                raise AgyError("LAUNCH", "合成错误")
            with patch.object(self.runtime, "open", side_effect=open_session):
                operation = self.instance.get_models() if mode == "models" else self.instance.text_chat(prompt="anonymous")
                task = asyncio.create_task(operation)
                try:
                    await asyncio.wait_for(opened.wait(), 2)
                    self.assertEqual(len((await self.get(self.instance.admin_id))["data"]["sessions"]), 1)
                    release.set()
                    await asyncio.wait_for(closing.wait(), 2)
                    self.assertEqual(len((await self.get(self.instance.admin_id))["data"]["sessions"]), 1)
                finally:
                    release.set()
                    finish.set()
                with self.assertRaises(AgyError):
                    await task

    def memory_cli(self):
        prompts = []
        self.enterContext(patch.object(self.runtime, "launch_info", return_value=LaunchInfo("fake", "1.5.2", False)))
        self.enterContext(patch("agy_provider.sessions.allocate_home", return_value=self.root / "private-home"))
        self.enterContext(patch("agy_provider.sessions.populate_home"))
        clients = self.enterContext(patch("agy_provider.sessions.AcpClient", side_effect=lambda _: MemoryClient(prompts)))
        return clients, prompts

    async def test_rejected_rebuild_preserves_one_late_tool_result(self):
        from agy_provider.tools import result_text_bytes

        clients, prompts = self.memory_cli()
        messages = [{"role": "user", "content": "synthetic"},
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "call-1", "function": {"name": "echo", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "call-1", "content": "completed-result"}]
        req = normalize(messages, None, None, None, 8192, tools=True, continuation=True)
        session, signal = self.session, asyncio.Event()
        session.system_hash, session.effort = req.system_hash, "default"
        session.system_structured = req.system_structured
        session.timed_out_tool = TimedOutTool(
            signal, asyncio.get_running_loop().time() + 60, req.hashes[:2], req.source_revision, req.transient_hash)
        session.broker = SimpleNamespace(result_bytes=0, close=AsyncMock())
        self.runtime.tool_timeouts["call-1"] = None
        self.runtime.tool_outcomes["call-1"] = "unknown"
        check_bytes = self.enterContext(patch("agy_provider.sessions.result_text_bytes", wraps=result_text_bytes))
        execute = self.enterContext(patch("agy_provider.tools.ToolBroker.handoff"))
        handle = (await self.row())["session_handle"]
        self.error(await self.post(handle), 409, "TOOL_RESULT_PENDING")
        check_bytes.assert_not_called()
        clients.assert_not_called()
        async def supply():
            events = chat_events(self.runtime, req, self.key, "gemini-test", "default", ToolSnapshot(None), signal)
            return [event async for event in events]
        self.assertEqual((await supply())[-1].text, "reply")
        check_bytes.assert_called_once()
        self.assertEqual(check_bytes.call_args.args[0], "completed-result")
        self.assertIsNone(session.broker)
        with self.assertRaises(AgyError) as caught:
            await supply()
        self.assertEqual(caught.exception.code, "TOOL_TIMEOUT")
        self.assertTrue(caught.exception.no_retry and caught.exception.no_fallback)
        self.assertEqual((clients.call_count, len(prompts)), (1, 1))
        self.assertIn("completed-result", str(prompts[0]))
        execute.assert_not_called()

    async def test_manage_then_normal_message_replays_host_history_once(self):
        clients, prompts = self.memory_cli()
        handoff = self.enterContext(patch("agy_provider.tools.ToolBroker.handoff"))
        self.enterContext(patch.object(self.manager, "reload", side_effect=AssertionError))
        config = copy.deepcopy(self.manager.providers_config)
        telemetry.start_diagnostics(self.root)
        self.addCleanup(telemetry.stop_diagnostics)
        self.runtime.telemetry.restore_history("a" * 32)
        self.runtime.sessions.pop(self.key)
        host_id, private_prompt = "private-conversation-699", "synthetic-private-prompt"
        history = [{"role": "user", "content": private_prompt}, {"role": "assistant", "content": "reply"}]
        retained = copy.deepcopy(history)
        log = self.enterContext(patch("agy_provider.sessions.logger.info"))
        await self.instance.text_chat(prompt=private_prompt, session_id=host_id)
        key, session = next(iter(self.runtime.sessions.items()))
        client = session.client
        other = self.add_session("other")
        self.runtime.tool_outcomes["private-tool"] = "unknown"
        self.runtime.tool_timeouts["private-tool"] = None
        guard = self.runtime.failure_guard
        guard.record_failure(("one", "other-model"), None, "QUOTA", origin_turn_id="known")
        row = await self.row()
        self.assertEqual(row["last_turn"]["primary_reason"], "cold_start")
        handle = row.pop("session_handle")
        self.assertEqual(len(self.runtime.admin_secret), 32)
        self.assertEqual((row["negotiated_model"], row["reuse_count"]), ("gemini-test", 0))
        with (patch.object(self.runtime, "lease", side_effect=AssertionError),
              patch.object(self.runtime, "_claim_retiring_slot", side_effect=AssertionError),
              patch.object(self.instance, "get_models", side_effect=AssertionError)):
            result = await self.post(handle)
        self.assertEqual(result["data"], {"state": "retired", "next_open": "on_request"})
        self.assertEqual((clients.call_count, len(prompts)), (1, 1))
        handoff.assert_not_called()
        self.assertIsNone(session.last_turn)
        client.close.assert_awaited_once()
        self.assertIs(self.runtime.sessions["other"], other)
        self.assertEqual(self.runtime.tool_outcomes, {"private-tool": "unknown"})
        self.assertEqual(self.runtime.tool_timeouts, {"private-tool": None})
        self.assertFalse((await guard.check(("one", "other-model"), None, None)).allowed)
        self.assertEqual(self.manager.providers_config, config)
        self.assertEqual(history, retained)
        await self.instance.text_chat(contexts=history, prompt="next", session_id=host_id)
        self.assertEqual((clients.call_count, len(prompts)), (2, 2))
        self.assertIn(private_prompt, str(prompts[-1]))
        self.assertEqual(history, retained)
        self.assertEqual(self.runtime.sessions[key].last_turn["primary_reason"], "manual_rebuild")
        self.error(await self.post(handle), 404, "SESSION_NOT_FOUND")
        self.assertIs(self.runtime.sessions["other"], other)
        with closing(sqlite3.connect(self.root / "turn-history-v1.sqlite3")) as db:
            saved = db.execute("SELECT stats FROM turns").fetchall()
            self.assertEqual(len(saved), 2)
        surfaces = str((row, result, saved, telemetry.failure_snapshot(), log.call_args_list))
        for secret in (host_id, private_prompt, key, client.session_id, str(self.root), handle, "private-tool"):
            self.assertNotIn(secret, surfaces)
        self.assertNotIn("last_turn", str(saved))

    async def test_snapshot_whitelist_and_settlement_scoped_to_generation(self):
        session = self.session
        session.client.context_usage.observe({"used": 19, "size": 200})
        session.turn_counter = 4
        self.now += 9
        row = await self.row()
        self.assertEqual((row["idle_seconds"], row["completed_turns"], row["reuse_count"]), (9, 4, 3))
        self.assertEqual(row["context"]["context_used"], 19)
        self.assertIsNone(row["last_turn"])
        session.model = session.client.confirmed_model = str(self.root)
        session.client.context_usage.model_known = False
        row = await self.row()
        self.assertIsNone(row["selected_model"])
        self.assertIsNone(row["negotiated_model"])
        self.assertIsNone(row["context"]["context_used"])
        for field, reason in (("body_seen", "visible_prefix"), ("builtin_used", "builtin_grant"),
                              ("tool_handed_off", "tool_handoff"), ("tool_result_supplied", "tool_continuation")):
            meter = self.runtime.telemetry.start_turn(provider="one", session_key_raw=self.key,
                                                       model="gemini-test", mode="tools", effort="default")
            meter.bind_session(session)
            setattr(meter, field, True)
            meter.set_decision(reused=False, reasons=["private-reason", "cold_start"], history_relation="private")
            self.assertTrue(meter.replay_blocked)
            meter.finish(status="error", error_code="UPSTREAM")
            last = (await self.row())["last_turn"]
            self.assertEqual(set(last), {"reused", "primary_reason", "rebuild_reasons", "history_relation",
                                         "tool_handed_off", "tool_result_supplied", "fallback_allowed", "fallback_reason"})
            self.assertEqual((last["fallback_allowed"], last["fallback_reason"]), (False, reason))
            self.assertNotIn("private", str(last))
        meter = self.runtime.telemetry.start_turn(provider="one", session_key_raw=self.key,
                                                   model="", mode="chat", effort="default")
        meter.bind_session(session)
        with patch.object(self.runtime, "launch_info", side_effect=AgyError("LAUNCH", "合成错误")):
            with self.assertRaises(AgyError):
                await self.runtime.open(session, "")
        meter.finish(status="cancelled")
        self.assertIsNone((await self.row())["last_turn"])
        meter = self.runtime.telemetry.start_turn(provider="one", session_key_raw=self.key,
                                                   model="", mode="chat", effort="default")
        meter.bind_session(session)
        await session.close()
        meter.finish(status="cancelled")
        self.assertIsNone(session.last_turn)

    async def test_review_shutdown_retries_mid_shutdown_manual_rebuild_failure(self):
        """复审回归：手动重建清理任务在 _shutdown() 收集后才首次失败，停机须做一次有界重试并释放槽位。"""
        entered, fail_now = asyncio.Event(), asyncio.Event()
        attempts = 0

        async def flaky_close():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                entered.set()
                await fail_now.wait()
                raise OSError("first close failed during shutdown")

        handle = (await self.row())["session_handle"]
        with patch.object(self.session.client, "close", side_effect=flaky_close):
            rebuild_task = asyncio.create_task(self.post(handle))
            await asyncio.wait_for(entered.wait(), 2)
            # 在第一次关闭尚未结束时启动 _shutdown()，此时 _shutdown 会收集该运行中的清理任务
            stop_task = asyncio.create_task(self.runtime.close())
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            fail_now.set()
            res = await rebuild_task
            self.error(res, 503, "CLEANUP_PENDING")
            # 停机必须在汇合后自动做一次有界重试并成功清空 retiring
            await stop_task
        self.assertEqual(attempts, 2)
        self.assertFalse(self.runtime.retiring)

    async def test_review_truthy_enable_opaque_instance_id_and_process_liveness(self):
        """复审回归：enable=1 真值一致、monitor/status 保持截断与不透明 instance_id、client_alive 按子进程退出状态报活。"""
        # 1) enable: 1（与 AstrBot 4.29.4 真值加载一致）允许查看与重建
        self.manager.providers_config[0]["enable"] = 1
        row = await self.row()
        self.assertTrue(row["can_rebuild"])

        # 2) monitor/status 对超长 provider_id 维持 safe_label 256 截断，同时提供 32 位不透明 instance_id
        long_id = "prov-" + ("x" * 400)
        long_inst = self.add_instance(long_id)
        snaps = self.module.instance_monitor_snapshots(self.manager)
        long_snap = next(item for item in snaps if item["instance_id"] == long_inst.admin_id)
        self.assertLessEqual(len(long_snap["provider_id"]), 256)
        self.assertRegex(long_snap["instance_id"], r"^[0-9a-f]{32}$")
        self.assertNotIn(long_id, long_snap["instance_id"])

        # 3) 连接已标关闭但子进程尚未退出时：client_alive 仍为 True，但上下文采样不采用失效连接
        self.session.client.alive = False
        self.session.client.proc = SimpleNamespace(returncode=None)
        self.session.client.context_usage.observe({"used": 42, "size": 200})
        row_closing = await self.row()
        self.assertTrue(row_closing["client_alive"])
        self.assertIsNone(row_closing["context"]["context_used"])

        self.session.client.proc.returncode = 0
        row_exited = await self.row()
        self.assertFalse(row_exited["client_alive"])
