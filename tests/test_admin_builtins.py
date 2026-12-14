"""Offline checks for scoped native CLI access."""

import asyncio
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agy_provider.builtin_tools import BuiltinDenied
from agy_provider.config import Settings
from agy_provider.errors import AgyError
from agy_provider.process import LaunchInfo
from agy_provider.tools import ToolBroker, ToolSnapshot
from tests.fixture_env import fake_cli_controls
from tests.test_tools_mode import _load_provider_module

UMO = "qq:GroupMessage:42"


class AdminBuiltinsTests(unittest.IsolatedAsyncioTestCase):
    def test_sessions_require_exact_origins(self):
        for bad in (UMO, ["*"], ["qq:GroupMessage:*"], ["qq::42"], [None]):
            with self.assertRaises(AgyError):
                Settings.from_dict({"admin_builtin_sessions": bad})
        self.assertEqual(Settings().admin_builtin_sessions, ())

    async def test_runner_identity_and_rebuild_with_shared_group_history(self):
        self.enterContext(fake_cli_controls())
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(sys.modules, _load_provider_module(root)))
        sys.modules.pop("agy_provider.provider", None)
        mod = importlib.import_module("agy_provider.provider")
        from agy_provider.host_compat import _replay_scope

        self.addCleanup(mod.configure, Settings())
        mod.configure(
            Settings.from_dict(
                dict(
                    enable_tools=True,
                    admin_builtin_sessions=[UMO],
                    auth_bridge=False,
                    builtin_search_web="allow",
                )
            )
        )
        provider = mod.AgyProvider({"id": "admin-test", "model": "gemini-test"}, {})
        self.addAsyncCleanup(provider.terminate)
        scenario = root / "scenario"
        self.enterContext(patch.dict(os.environ, {"AGY_SCENARIO_FILE": str(scenario)}))
        self.enterContext(
            patch(
                "agy_provider.sessions.discover",
                AsyncMock(return_value=LaunchInfo("fake", "1.5.29", False)),
            )
        )
        self.enterContext(
            patch(
                "agy_provider.sessions.launch_args",
                return_value=[
                    sys.executable,
                    str(Path(__file__).with_name("fake_cli.py")),
                    "echo",
                ],
            )
        )
        sender = "A"
        admin = True
        event = SimpleNamespace(
            unified_msg_origin=UMO, is_admin=lambda: admin, get_sender_id=lambda: sender
        )
        signal = asyncio.Event()
        runner = SimpleNamespace(
            provider=provider,
            req=SimpleNamespace(session_id=UMO),
            _abort_signal=signal,
            run_context=SimpleNamespace(context=SimpleNamespace(event=event)),
        )
        token = _replay_scope.set({"runner": runner})
        self.addCleanup(_replay_scope.reset, token)
        history = []

        async def ask(*, choice="auto", abort=signal, origin=UMO):
            reply = await provider.text_chat(
                prompt="test",
                session_id=origin,
                contexts=history,
                abort_signal=abort,
                tool_choice=choice,
                is_admin=True,
            )
            history.extend(
                [
                    {"role": "user", "content": "test"},
                    {"role": "assistant", "content": reply.completion_text},
                ]
            )
            session = next(reversed(provider.runtime.sessions.values()))
            return session.home, bool(session.broker and session.broker.admin_tools)

        scenario.write_text("admin-native")
        home, enabled = await ask()
        self.assertTrue(enabled)
        self.assertIn(
            "native CLI tools", (home / "workspace" / "AGENTS.md").read_text()
        )
        self.assertEqual(provider.runtime.telemetry.history[-1]["tool_calls"], 1)
        self.assertEqual(await ask(), (home, True))
        sender = "B"
        second, enabled = await ask()
        self.assertTrue(enabled)
        self.assertNotEqual(home, second)
        admin = False
        scenario.write_text("echo")
        ordinary, enabled = await ask()
        self.assertFalse(enabled)
        self.assertNotEqual(second, ordinary)
        self.assertIn(
            "tool_hash_changed",
            provider.runtime.telemetry.history[-1]["rebuild_reasons"],
        )
        admin = True
        self.assertFalse((await ask(choice="none"))[1])
        self.assertFalse((await ask(abort=asyncio.Event()))[1])
        event.event_kind = "agent_wakeup"
        self.assertFalse((await ask())[1])
        event.event_kind = "message"
        runner.run_context.context.permissions = SimpleNamespace(is_admin=False)
        self.assertFalse((await ask())[1])
        runner.run_context.context.permissions.is_admin = True
        event.get_extra = lambda key: False
        self.assertFalse((await ask())[1])
        del event.get_extra
        event.unified_msg_origin = "qq:GroupMessage:43"
        self.assertFalse((await ask())[1])
        runner.req.session_id = event.unified_msg_origin
        self.assertFalse((await ask(origin=event.unified_msg_origin))[1])

    def test_native_permission_requires_matching_pending_call_and_one_budget_slot(self):
        broker = ToolBroker(
            ToolSnapshot(),
            Settings(enable_tools=True, tool_max_calls=1),
            admin_tools=True,
        )
        broker.turn_active = True
        call = dict(
            toolCallId="one",
            name="run_command",
            status="pending",
            rawInput={"command": "synthetic"},
            sessionUpdate="tool_call",
        )
        broker.observe(call)
        for change in (
            dict(name="write_file"),
            dict(rawInput={}),
            dict(args={}),
            dict(toolCallId="other"),
            dict(status="in_progress"),
        ):
            self.assertFalse(
                broker.authorize_permission(call | change, verified_read=False)
            )
        broker.record_permission_denial(call)
        self.assertFalse(broker.authorize_permission(call, verified_read=False))
        with self.assertRaises(BuiltinDenied):
            broker.observe(
                call | dict(status="completed", sessionUpdate="tool_call_update")
            )
        with self.assertRaisesRegex(BuiltinDenied, "TOOL_BUDGET"):
            broker.observe(call | dict(toolCallId="two"))
        broker.begin_turn()
        with self.assertRaises(BuiltinDenied):
            broker.observe(call)
        with self.assertRaises(AgyError):
            broker.observe(call | dict(name="unknown", toolCallId="three"))
