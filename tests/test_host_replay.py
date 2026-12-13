"""Exercise the native host's catch-and-fallback contract without AstrBot I/O.

Optionally run the exact official 4.29.4 method via AGY_HOST_RUNNER_SOURCE.
The optional source is read/AST-selected locally; tests never fetch code.
"""

import ast
import asyncio
from contextlib import aclosing
import os
import sys
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from agy_provider.errors import AgyError, remote_error
from agy_provider.host_compat import install_host_compat, uninstall_host_compat


class Response:
    is_chunk = False

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class _Attempt:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _OneAttempt:
    """AgyError is not EmptyModelOutputError, so native retry makes one attempt."""
    def __init__(self, **kwargs):
        pass

    async def __aiter__(self):
        yield _Attempt()


def runner_type(official_source=None, *, legacy_tool_schema=False, native_step_budget=False):
    class Runner:
        async def reset(self, provider, request, tool_schema_mode="full"):
            self.provider = provider

        async def step_until_done(self):
            if False:
                yield

        async def _iter_llm_responses(self, **kwargs):
            provider = self.provider
            provider.calls += 1
            await asyncio.sleep(0)
            if provider.partial:
                yield Response(is_chunk=True, completion_text=provider.partial)
            if provider.error:
                raise provider.error
            yield Response(is_chunk=False, role="assistant", completion_text="success")

        async def _iter_llm_responses_with_fallback(self):
            # Same boundary as 4.29.4: broad Exception fallback, no attribute check.
            for candidate in [self.provider, *self.fallback_providers]:
                self.provider = candidate
                try:
                    async for response in self._iter_llm_responses():
                        yield response
                    return
                except Exception:
                    continue
            yield Response(role="err", completion_text="all failed")

        def _is_stop_requested(self):
            return False

        def _sanitize_malformed_tool_calls(self, response):
            pass

    if official_source:
        module = ast.parse(Path(official_source).read_text(encoding="utf-8"))
        cls = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "ToolLoopAgentRunner")
        targets = {"_iter_llm_responses_with_fallback"}
        if native_step_budget:
            targets.add("step_until_done")
            Runner.MAX_STEPS_REACHED_PROMPT = next(
                ast.literal_eval(node.value) for node in cls.body
                if isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == "MAX_STEPS_REACHED_PROMPT"
                    for target in node.targets
                )
            )
        if legacy_tool_schema:
            targets.update({
                "reset", "_iter_llm_responses", "_func_tool_for_provider",
                "_sanitize_contexts_for_provider",
            })
            async def await_or_stop(self, operation):
                return await operation

            Runner._await_or_stop = await_or_stop
        methods = [node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and node.name in targets]
        if {method.name for method in methods} != targets:
            raise ValueError(f"Missing runner methods in {official_source}")
        for method in methods:
            method.decorator_list = []
        namespace = {"T": types, "LLMResponse": Response, "AsyncRetrying": _OneAttempt,
                     "EmptyModelOutputError": type("EmptyModelOutputError", (Exception,), {}),
                     "retry_if_exception_type": lambda *a, **k: None,
                     "stop_after_attempt": lambda *a, **k: None, "wait_exponential": lambda *a, **k: None,
                     "logger": Mock(), "asyncio": asyncio, "aclosing": aclosing,
                     "_ModelInterruptedBySteering": type("Steering", (Exception,), {}),
                     "ConversationPersistenceError": type("PersistenceError", (Exception,), {}),
                     "time": time, "ContextConfig": SimpleNamespace, "AgentStats": SimpleNamespace,
                     "ContextManager": lambda config: config, "AgentState": SimpleNamespace(IDLE="idle"),
                     "EstimateTokenCounter": Mock, "bind_checkpoint_messages": list,
                     "Message": dict}
        # Deferred annotations avoid importing AstrBot/typing/tenacity modules.
        code = "from __future__ import annotations\n" + "\n".join(ast.unparse(method) for method in methods)
        exec(compile(code, str(official_source), "exec"), namespace)
        for method in methods:
            setattr(Runner, method.name, namespace[method.name])
    return Runner


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, runner, *, partial="", error=None, owned=True):
        one = SimpleNamespace(agy_plugin_owner="test-owner" if owned else "someone-else",
                              provider_config={"id": "primary"}, calls=0, partial=partial, error=error)
        two = SimpleNamespace(provider_config={"id": "fallback"}, calls=0, partial="", error=None)
        instance = runner()
        instance.provider, instance.fallback_providers = one, [two]
        instance.run_context = SimpleNamespace(messages=["hello"])
        instance.EMPTY_OUTPUT_RETRY_ATTEMPTS = 3
        instance.EMPTY_OUTPUT_RETRY_WAIT_MIN_S, instance.EMPTY_OUTPUT_RETRY_WAIT_MAX_S = 1, 4
        entities = SimpleNamespace(LLMResponse=Response)
        with patch.dict(sys.modules, {"astrbot.core.provider.entities": entities}):
            events = [event async for event in instance._iter_llm_responses_with_fallback()]
        return events, one, two, instance

    async def exercise(self, runner):
        install_host_compat(runner, owner="test-owner", logger=Mock())
        try:
            for partial, error in (("partial", AgyError("QUOTA", "safe")),
                                   ("", remote_error("Verification Required")),
                                   ("", remote_error("Account suspended")),
                                   ("", AgyError("UPSTREAM", "after tool", no_retry=True, no_fallback=True))):
                events, one, two, instance = await self.run_case(runner, partial=partial, error=error)
                self.assertEqual((one.calls, two.calls), (1, 0))
                self.assertEqual(events[-1].role, "err")
                self.assertIs(instance.provider, one)
            _, primary, other, _ = await self.run_case(runner, error=remote_error("User location is not supported"))
            self.assertEqual((primary.calls, other.calls), (1, 1))
            # Cooldown is no_retry but permits a different fallback before output.
            events, one, two, _ = await self.run_case(runner, error=AgyError("RATE_LIMIT", "cooldown", no_retry=True))
            self.assertEqual(two.calls, 1)
            events, one, two, _ = await self.run_case(runner, partial="foreign", error=AgyError("QUOTA", "safe"), owned=False)
            self.assertEqual(two.calls, 1)
            results = await asyncio.gather(
                self.run_case(runner, partial="partial", error=AgyError("QUOTA", "safe")),
                self.run_case(runner))
            self.assertEqual([result[2].calls for result in results], [0, 0])
            self.assertEqual(results[1][0][-1].completion_text, "success")
        finally:
            uninstall_host_compat(runner)

    async def test_partial_tool_and_preoutput_fallback_scopes(self):
        await self.exercise(runner_type())

    @unittest.skipUnless(os.environ.get("AGY_HOST_RUNNER_SOURCE"), "Optional official source not supplied")
    async def test_official_4294_fallback_contract(self):
        await self.exercise(runner_type(os.environ["AGY_HOST_RUNNER_SOURCE"]))

    @unittest.skipUnless(os.environ.get("AGY_HOST_RUNNER_SOURCE"), "Optional official source not supplied")
    async def test_official_4294_mixed_fallback_preserves_tools_and_session_identity(self):
        Runner = runner_type(os.environ["AGY_HOST_RUNNER_SOURCE"], legacy_tool_schema=True)
        install_host_compat(Runner, owner="test-owner", logger=Mock())
        self.addCleanup(uninstall_host_compat, Runner)

        handler = Mock(return_value="echo payload")
        parameters = {"type": "object", "properties": {"value": {"type": "string"}}}
        raw = SimpleNamespace(get_tool=lambda _: SimpleNamespace(parameters=parameters, handler=handler))
        light = SimpleNamespace(get_tool=lambda _: SimpleNamespace(parameters={"type": "object", "properties": {}},
                                                                  handler=None))
        param_only = object()
        raw.get_light_tool_set = lambda: light
        raw.get_param_only_tool_set = lambda: param_only

        seen = []

        class Candidate:
            def __init__(self, name, *, acp=False, fails=False):
                self.provider_config = {"id": name}
                self.agy_plugin_owner = "test-owner" if acp else None
                self.fails = fails

            async def text_chat(self, **payload):
                seen.append((self.provider_config["id"], payload["func_tool"], payload["session_id"]))
                if self.fails:
                    raise RuntimeError("failed before output")
                return Response(role="assistant", completion_text="ok")

        generated_ids = set()
        for primary_acp, acp_fails, session_id, clear_tools in (
            (False, False, "", False),
            (False, True, "", False),
            (True, True, "", False),
            (False, False, "host-id", False),
            (False, False, "host-id", True),
        ):
            with self.subTest(primary_acp=primary_acp, acp_fails=acp_fails,
                              session_id=session_id, clear_tools=clear_tools):
                seen.clear()
                first = Candidate("first", fails=True)
                last = Candidate("last")
                acp = Candidate("acp", acp=True, fails=acp_fails)
                primary, fallbacks = (acp, [last]) if primary_acp else (first, [acp, last])
                request = SimpleNamespace(
                    session_id=session_id, conversation=None, model="", func_tool=raw,
                    prompt=None, image_urls=[], audio_urls=[], extra_user_content_parts=[],
                    contexts=[{"role": "user", "content": "hello"}], system_prompt="",
                )
                runner = Runner()
                runner.EMPTY_OUTPUT_RETRY_ATTEMPTS = 1
                runner.EMPTY_OUTPUT_RETRY_WAIT_MIN_S = runner.EMPTY_OUTPUT_RETRY_WAIT_MAX_S = 0
                await runner.reset(primary, request, SimpleNamespace(messages=[]), None, None,
                                   custom_token_counter=Mock(), tool_schema_mode="skills_like",
                                   fallback_providers=fallbacks)
                if clear_tools:
                    runner.req.func_tool = None  # Native max-step finalization clears tools.
                responses = [event async for event in runner._iter_llm_responses_with_fallback()]
                self.assertEqual(responses[-1].completion_text, "ok")
                self.assertEqual([name for name, _, _ in seen],
                                 (["acp"] if primary_acp else ["first", "acp"]) + (["last"] if acp_fails else []))
                self.assertEqual(request.session_id, session_id)
                for name, tools, identity in seen:
                    self.assertIs(tools, None if clear_tools else (raw if name == "acp" else light))
                    if name == "acp" and not session_id:
                        self.assertTrue(identity.startswith("agy-native-run:"))
                        self.assertNotIn(identity, generated_ids)
                        generated_ids.add(identity)
                    else:
                        self.assertEqual(identity, session_id)
                if not acp_fails and not clear_tools:
                    tool = runner.req.func_tool.get_tool("echo")
                    self.assertIs(tool.handler, handler)
                    self.assertEqual(tool.parameters, parameters)
                    acp_identity = seen[-1][2]
                    _ = [event async for event in runner._iter_llm_responses_with_fallback()]
                    self.assertEqual(seen[-1], ("acp", raw, acp_identity))
                if acp_fails:
                    self.assertEqual(runner.tool_schema_mode, "skills_like")
                    self.assertIs(runner._tool_schema_param_set, param_only)

    @unittest.skipUnless(os.environ.get("AGY_HOST_430_RUNNER_SOURCE"), "Optional 4.30 source not supplied")
    async def test_official_430_fallback_contract(self):
        await self.exercise(runner_type(os.environ["AGY_HOST_430_RUNNER_SOURCE"]))

    async def test_430_input_uses_separate_turn_and_preserves_host_conversation_identity(self):
        class Runner(runner_type()):
            def follow_up(self, **kwargs):
                return "native ticket"

            async def reset(self, provider, request, tool_schema_mode="full"):
                self.provider = provider
                self.request = request

        original = Runner.follow_up
        install_host_compat(Runner, owner="test-owner", logger=Mock())
        self.addCleanup(uninstall_host_compat, Runner)
        runner = Runner()
        request = SimpleNamespace(session_id="", conversation=SimpleNamespace(cid="existing"))
        await runner.reset(SimpleNamespace(agy_plugin_owner="test-owner"), request)
        self.assertIs(runner.request, request)
        self.assertEqual(runner.follow_up(message_text="legacy"), "native ticket")
        runner._steering_signal = asyncio.Event()
        self.assertIsNone(runner.follow_up(message_text="new turn"))
        runner.provider = SimpleNamespace()
        self.assertEqual(runner.follow_up(message_text="foreign"), "native ticket")
        uninstall_host_compat(Runner)
        self.assertIs(Runner.follow_up, original)

    async def test_mixed_fallback_selects_schema_per_candidate(self):
        class Runner(runner_type()):
            async def reset(self, provider, request, tool_schema_mode="full", fallback_providers=()):
                self.provider = provider
                self.req = request
                self.fallback_providers = fallback_providers
                self.tool_schema_mode = tool_schema_mode
                self._abort_signal = asyncio.Event()

            async def _iter_llm_responses(self, **kwargs):
                modes.append(self.tool_schema_mode)
                if self.provider is not last:
                    raise AgyError("UPSTREAM", "before output")
                yield Response(role="assistant", completion_text="ok")

        modes = []
        first, last = SimpleNamespace(), SimpleNamespace()
        acp = SimpleNamespace(agy_plugin_owner="test-owner")
        install_host_compat(Runner, owner="test-owner", logger=Mock())
        self.addCleanup(uninstall_host_compat, Runner)
        runner = Runner()
        await runner.reset(first, SimpleNamespace(), "skills_like", [acp, last])
        responses = [item async for item in runner._iter_llm_responses_with_fallback()]
        self.assertEqual(responses[-1].completion_text, "ok")
        self.assertEqual(modes, ["skills_like", "full", "skills_like"])

    async def test_step_and_finish_run_passthrough_and_exact_uninstall(self):
        class Runner(runner_type()):
            def step(self):
                return self.source

            async def _finish_run(self):
                return self.source

        runner = Runner()
        runner.source = runner.step_until_done()
        original = Runner.step
        original_finish = Runner._finish_run
        for third_party in (False, True):
            install_host_compat(Runner, owner="test-owner", logger=Mock())
            self.addCleanup(uninstall_host_compat, Runner)
            ours = Runner.step
            ours_finish = Runner._finish_run
            self.assertIsNot(ours, original)
            self.assertIsNot(ours_finish, original_finish)
            runner.provider = object()
            self.assertIs(runner.step(), runner.source)
            self.assertIs(await runner._finish_run(), runner.source)
            if third_party:
                def later(self):
                    return ours(self)

                async def later_finish(self):
                    return await ours_finish(self)

                Runner.step = later
                Runner._finish_run = later_finish
            uninstall_host_compat(Runner)
            self.assertIs(Runner.step, later if third_party else original)
            self.assertIs(Runner._finish_run, later_finish if third_party else original_finish)
            runner.provider = SimpleNamespace(agy_plugin_owner="test-owner")
            self.assertIs(runner.step(), runner.source)
            self.assertIs(await runner._finish_run(), runner.source)
        await runner.source.aclose()

    async def test_nested_steps_close_fallback_turn_once_even_on_nonterminal_exit(self):
        class Runner(runner_type()):
            async def step(self):
                yield "handoff"

            async def step_until_done(self):
                async for event in self.step():
                    yield event

        install_host_compat(Runner, owner="test-owner", logger=Mock())
        self.addCleanup(uninstall_host_compat, Runner)
        runner = Runner()
        runner.provider = object()
        runner._abort_signal = object()
        turns = {}
        runner.fallback_providers = [SimpleNamespace(
            agy_plugin_owner="test-owner", runtime=SimpleNamespace(turns=turns),
        )]
        for terminal in (True, False):
            runner.done = Mock(return_value=terminal)
            close = AsyncMock(side_effect=lambda: turns.pop("ours"))
            turns["ours"] = SimpleNamespace(signal=runner._abort_signal, close=close)
            self.assertEqual([event async for event in runner.step_until_done()], ["handoff"])
            close.assert_awaited_once()

    async def test_uninstall_preserves_third_party_wrappers(self):
        runner = runner_type()
        original = runner._iter_llm_responses
        install_host_compat(runner, owner="test-owner", logger=Mock())
        ours = runner._iter_llm_responses
        def third_party(self, *args, **kwargs):
            return ours(self, *args, **kwargs)
        runner._iter_llm_responses = third_party
        uninstall_host_compat(runner)
        self.assertIs(runner._iter_llm_responses, third_party)
        self.assertIsNot(runner._iter_llm_responses, original)
        _, _, two, _ = await self.run_case(runner, partial="partial", error=AgyError("QUOTA", "safe"))
        self.assertEqual(two.calls, 1)

    async def test_acp_context_counter_estimates_each_step_and_preserves_other_providers(self):
        class Runner(runner_type()):
            async def reset(
                self, provider, request, tool_schema_mode="full",
                custom_token_counter=None, fallback_providers=None,
            ):
                await super().reset(provider, request, tool_schema_mode)
                self.token_counter = custom_token_counter
                self.fallback_providers = fallback_providers or []

        install_host_compat(Runner, owner="test-owner", logger=Mock())
        self.addCleanup(uninstall_host_compat, Runner)
        acp = SimpleNamespace(agy_plugin_owner="test-owner")
        other = SimpleNamespace()
        request = SimpleNamespace(session_id="conversation")
        counter = Mock()
        counter.count_tokens.side_effect = (
            lambda messages, trusted=0: trusted or sum(map(len, messages))
        )
        stale = 1_200_000
        messages = ["short conversation"]
        runner = Runner()
        await runner.reset(acp, request, custom_token_counter=counter, fallback_providers=[other])

        for _ in range(3):
            messages.append("tool result")
            self.assertEqual(
                runner.token_counter.count_tokens(messages, stale), sum(map(len, messages)),
            )
        messages.append("x" * 200_000)
        self.assertEqual(
            runner.token_counter.count_tokens(messages, stale), sum(map(len, messages)),
        )

        runner.provider = other
        self.assertEqual(runner.token_counter.count_tokens(messages, stale), stale)
        await runner.reset(other, request, custom_token_counter=counter)
        self.assertIs(runner.token_counter, counter)
        await runner.reset(other, request, custom_token_counter=counter, fallback_providers=[acp])
        self.assertEqual(runner.token_counter.count_tokens(messages, stale), stale)
        runner.provider = acp
        self.assertEqual(
            runner.token_counter.count_tokens(messages, stale), sum(map(len, messages)),
        )
        uninstall_host_compat(Runner)
        self.assertEqual(runner.token_counter.count_tokens(messages, stale), stale)
