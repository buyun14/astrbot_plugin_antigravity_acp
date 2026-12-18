import ast
import asyncio
import hashlib
import json
import os
import sys
import tempfile
import types
import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tests import astrbot_stub  # noqa: F401 -- install the offline host logger

from agy_provider import onboarding as onboarding_module
from agy_provider.config import Settings
from agy_provider.errors import AgyError
from agy_provider.onboarding import Onboarding, ensure_provider_source
from agy_provider.process import LaunchInfo

MISSING = object()


class FakeDefaultConfig(dict):
    """Model AstrBotConfig's dict interface and save_config() persistence."""

    def __init__(self, manager):
        super().__init__(
            provider=[],
            provider_sources=[],
            dashboard={"username": "admin"},
            agent_runner={
                "runner_type": "local",
                "config": {
                    "model": {"provider_id": "original", "fallback_provider_ids": []}
                },
            },
        )
        self._manager = manager

    def save_config(self):
        self._manager.save()


class FakeManager:
    """Model 4.29.4's resource_lock, acm, provider_insts, resolver, and save/reload."""

    def __init__(self):
        self.reload_lock = asyncio.Lock()
        self.resource_lock = asyncio.Lock()
        default_conf = FakeDefaultConfig(self)
        self.acm = types.SimpleNamespace(
            default_conf=default_conf,
            confs={"default": default_conf},
            get_conf=lambda umo=None: default_conf,
        )
        self.providers_config = default_conf["provider"]
        self.provider_sources_config = default_conf["provider_sources"]
        self.persisted = []
        self.persisted_sources = []
        self.persisted_runner = deepcopy(default_conf["agent_runner"])
        self.inst_map = {}
        self.provider_insts = []
        self.curr_provider_inst = None
        self.default = "original"
        self.fail = ""
        self.creates = 0
        self._provider_change_hooks = []

    def register_provider_change_hook(self, hook):
        if hook not in self._provider_change_hooks:
            self._provider_change_hooks.append(hook)

    def get_merged_provider_config(self, config):
        merged = deepcopy(config)
        source_id = merged.get("provider_source_id", "")
        if source_id:
            source = next(
                (
                    row
                    for row in self.provider_sources_config
                    if row.get("id") == source_id
                ),
                None,
            )
            if source:
                merged = {**source, **merged}
                merged["id"] = config["id"]
        return merged

    def save(self):
        if self.fail == "save":
            raise OSError("private host path must not escape")
        default_conf = self.acm.default_conf
        self.persisted = deepcopy(default_conf["provider"])
        self.persisted_sources = deepcopy(default_conf.get("provider_sources", []))
        self.persisted_runner = deepcopy(default_conf.get("agent_runner", {}))

    async def terminate_provider(self, provider_id):
        inst = self.inst_map.pop(provider_id, None)
        if inst in self.provider_insts:
            self.provider_insts.remove(inst)
        if self.curr_provider_inst is inst:
            self.curr_provider_inst = None

    async def load_provider(self, config):
        merged = self.get_merged_provider_config(config)
        if not merged.get("enable"):
            return
        inst = types.SimpleNamespace(provider_config=deepcopy(merged), get_model=lambda: merged.get("model", ""))
        self.inst_map[config["id"]] = inst
        self.provider_insts.append(inst)
        if not self.curr_provider_inst:
            self.curr_provider_inst = inst

    async def create_provider(self, config):
        async with self.resource_lock:
            self.creates += 1
            if self.fail == "create":
                raise ValueError("private details")
            npid = config.get("id")
            if not npid:
                raise ValueError("New provider config must have an 'id' field")
            default_conf = self.acm.default_conf
            if any(row.get("id") == npid for row in default_conf["provider"]):
                raise ValueError(f"Provider ID {npid} already exists")
            stored = deepcopy(config)
            default_conf["provider"].append(stored)
            try:
                await self.load_provider(stored)
            except Exception:
                default_conf["provider"].remove(stored)
                raise
            default_conf.save_config()
            self.providers_config = default_conf["provider"]

    async def update_provider(self, provider_id, config):
        async with self.resource_lock:
            npid = config.get("id")
            if not npid:
                raise ValueError("New provider config must have an 'id' field")
            default_conf = self.acm.default_conf
            for row in default_conf["provider"]:
                if row.get("id") == npid and row.get("id") != provider_id:
                    raise ValueError(f"Provider ID {npid} already exists")
            for idx, row in enumerate(default_conf["provider"]):
                if row.get("id") == provider_id:
                    default_conf["provider"][idx] = deepcopy(config)
                    break
            else:
                raise ValueError(f"Provider ID {provider_id} not found")
            default_conf.save_config()
            await self.reload(config)

    async def reload(self, config):
        async with self.reload_lock:
            if self.fail == "reload":
                raise ValueError("private details")
            await self.terminate_provider(config["id"])
            merged = self.get_merged_provider_config(config)
            if merged.get("enable"):
                await self.load_provider(config)
            self.providers_config = self.acm.default_conf["provider"]
            self.provider_sources_config = self.acm.default_conf.get("provider_sources", [])

    async def set_provider(self, provider_id, provider_type, umo=None):
        if provider_id not in self.inst_map:
            raise ValueError(f"Provider {provider_id} does not exist and cannot be set.")
        if self.fail == "default":
            raise OSError("private details")
        self.curr_provider_inst = self.inst_map[provider_id]
        self.default = provider_id

    def _resolve_using_provider(self, provider_type, umo, provider_id):
        provider = self.inst_map.get(provider_id) if provider_id else None
        if not provider:
            config = self.acm.get_conf(umo)
            agent_runner = config.get("agent_runner", {})
            pid = (
                agent_runner.get("config", {}).get("model", {}).get("provider_id")
                if agent_runner.get("runner_type") == "local"
                else None
            )
            provider = self.inst_map.get(pid)
            if not provider:
                provider = self.provider_insts[0] if self.provider_insts else None
        return provider


class OnboardingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Stub only host imports. Load provider defaults from the shipped source.
        provider = types.ModuleType("agy_provider.provider")
        source = Path(__file__).resolve().parents[1] / "agy_provider/provider.py"
        for node in ast.parse(source.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in {
                        "DEFAULT_CONFIG",
                        "PROVIDER_TYPE",
                    }:
                        exec(
                            compile(
                                ast.Module(body=[node], type_ignores=[]),
                                str(source),
                                "exec",
                            ),
                            provider.__dict__,
                        )
        self.request = types.SimpleNamespace(
            username="admin", content_type="application/json"
        )
        web = types.ModuleType("astrbot.api.web")
        web.request = self.request
        web.json_response = lambda data, **kw: {"data": data, "status_code": 200, **kw}
        web.error_response = lambda message, status_code=400, **kw: {
            "message": message,
            "status_code": status_code,
            **kw,
        }
        entities = types.ModuleType("astrbot.core.provider.entities")
        entities.ProviderType = types.SimpleNamespace(CHAT_COMPLETION="chat_completion")
        modules = {
            "agy_provider.provider": provider,
            "astrbot.api.web": web,
            "astrbot.core.provider.entities": entities,
        }
        module_patch = patch.dict(sys.modules, modules)
        module_patch.start()
        self.addCleanup(module_patch.stop)
        self.manager = FakeManager()
        self.context = types.SimpleNamespace(
            provider_manager=self.manager, registered_web_apis=[]
        )
        self.context.register_web_api = lambda *args: (
            self.context.registered_web_apis.append(args)
        )
        with patch(
            "agy_provider.onboarding.plugin_data_root",
            return_value=Path(self.temp.name),
        ):
            self.service = Onboarding(self.context, Settings())
        self.service.report = {
            "status": "passed",
            "models": [{"id": "gemini-test", "name": "Gemini Test"}],
        }
        self.addAsyncCleanup(self.service.close)
        self.service._check = AsyncMock(return_value={"status": "passed"})

    async def call(self, action, data=MISSING, raw=None):
        payload = {"csrf": self.service.csrf} if data is MISSING else data
        self.request.body = AsyncMock(
            return_value=json.dumps(payload).encode() if raw is None else raw
        )
        self.request.json = AsyncMock(return_value=payload)
        return await self.service.handle(action)

    async def apply(self, effort="default", use_default=False):
        self.service._acknowledge_risk()
        self.service.start_apply("gemini-test", effort, use_default)
        await self.service.job

    async def test_risk_ack_strict_persistent_and_idempotent(self):
        path = self.service.root / "risk-ack.json"
        self.assertFalse(path.exists())
        self.assertEqual((await self.call("status"))["data"]["risk_notice"], {
            "version": 1, "acknowledged": False, "terms_url": "https://antigravity.google/terms"})
        valid = dict(csrf=self.service.csrf, version=1, accepted=True)
        for changes in (dict(version=2), dict(version=True), dict(version=1.0), dict(version="1"),
                        dict(extra=True), dict(accepted=False), dict(accepted=1), dict(csrf=None)):
            self.assert_web_error(await self.call("risk-ack", valid | changes), 400, "CONFIG")
        duplicate = json.dumps(valid).replace('"version": 1', '"version": 2, "version": 1')
        self.assert_web_error(await self.call("risk-ack", raw=duplicate.encode()), 400, "CONFIG")
        self.assert_web_error(await self.call("risk-ack", dict(valid, csrf="wrong")), 403, "CSRF_EXPIRED")
        self.assertFalse(path.exists())
        with patch("agy_provider.onboarding.os.replace", side_effect=OSError("PRIVATE")):
            failure = await self.call("risk-ack", valid)
            self.assert_web_error(failure, 500, "INTERNAL")
            self.assertNotIn("PRIVATE", str(failure))
        self.assertFalse(self.service.snapshot()["risk_notice"]["acknowledged"])
        self.assertFalse(list(path.parent.glob(".risk-ack-*")))
        response = await self.call("risk-ack", valid)
        self.assertTrue(response["data"]["risk_notice"]["acknowledged"])
        data = json.loads(path.read_bytes())
        self.assertEqual(set(data), {"version", "accepted_at"})
        self.assertEqual(data["version"], 1)
        self.assertEqual(datetime.fromisoformat(data["accepted_at"]).utcoffset(), timedelta(0))
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with patch("agy_provider.onboarding.os.replace", side_effect=AssertionError):
            self.assertEqual((await self.call("risk-ack", valid))["status_code"], 200)
        self.assertEqual(json.loads(path.read_bytes()), data)
        for raw, expected in ((json.dumps(data), True), ("{", False),
                              (json.dumps(dict(data, version=2)), False),
                              (json.dumps(dict(data, accepted_at="bad")), False)):
            path.write_text(raw, encoding="utf-8")
            with patch("agy_provider.onboarding.plugin_data_root", return_value=self.service.root):
                restarted = Onboarding(self.context, Settings())
            self.addAsyncCleanup(restarted.close)
            self.assertIs(restarted.snapshot()["risk_notice"]["acknowledged"], expected)

    async def test_risk_gate_only_blocks_creation_and_enabling(self):
        create = dict(csrf=self.service.csrf, model="gemini-test", create_only=True)
        toggle = dict(csrf=self.service.csrf, provider_id="existing", enabled=True, confirm=True)
        for action, data in (("apply", create), ("provider-toggle", toggle)):
            response = await self.call(action, data)
            self.assert_web_error(response, 400, "CONFIG")
            self.assertIn("风险", response["message"])
        self.service._check.assert_not_awaited()
        with patch.object(self.service, "_manage", new_callable=AsyncMock) as manage:
            self.assertEqual((await self.call("provider-toggle", dict(toggle, enabled=False)))["status_code"], 200)
            await self.service.job
            await self.call("risk-ack", dict(csrf=self.service.csrf, version=1, accepted=True))
            self.assertEqual((await self.call("provider-toggle", toggle))["status_code"], 200)
            await self.service.job
            self.assertEqual(manage.await_count, 2)
        self.assertEqual((await self.call("apply", create))["status_code"], 200)
        await self.service.job
        self.assertEqual(self.service.result["provider_state"], "created")

    async def test_unauthorized_read_and_write(self):
        actions = (
            "status",
            "check",
            "login",
            "apply",
            "login-code",
            "login-cancel",
            "provider-impact",
            "provider-default",
            "provider-toggle",
            "provider-delete",
            "provider-update",
            "provider-repair",
            "tool-policy", "quota-refresh", "risk-ack",
        )
        self.request.username = ""
        for action in actions:
            self.assert_web_error(await self.call(action), 401, "UNAUTHENTICATED")
        for non_admin in ("ordinary-user", "api_key:123"):
            self.request.username = non_admin
            for action in actions:
                self.assert_web_error(await self.call(action), 403, "FORBIDDEN")

    def assert_web_error(self, response, status, code):
        self.assertEqual(response["status_code"], status)
        self.assertEqual(response["data"], {"code": code})
        self.assertTrue(response["message"].startswith(f"[AGY:{code}] "))
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")

    async def test_invalid_nonce_and_payload_types(self):
        for payload in (
            {},
            [],
            None,
            {"csrf": "wrong"},
            {"csrf": "中文"},
            {"csrf": 123},
        ):
            self.assert_web_error(await self.call("check", payload, raw=b"{}"), 403, "CSRF_EXPIRED")

    async def test_content_type_and_body_limit(self):
        self.request.content_type = "text/plain"
        self.assertEqual((await self.call("check"))["status_code"], 400)
        self.request.content_type = "application/json; charset=utf-8"
        self.assertEqual(
            (await self.call("check", raw=b"x" * 16385))["status_code"], 400
        )
        self.assertFalse(self.service.busy)

    async def test_invalid_model_and_apply_fields(self):
        for model in ([], {}, 1, "x" * 1025):
            self.assertEqual(
                (await self.call("check", {"csrf": self.service.csrf, "model": model}))[
                    "status_code"
                ],
                400,
            )
        self.service._acknowledge_risk()
        for effort, default in (
            ([], False),
            ("invalid", False),
            ("high", "true"),
            ("high", 1),
        ):
            with self.assertRaises(AgyError):
                self.service.start_apply("gemini-test", effort, default)
        with self.assertRaises(AgyError):
            self.service.start_apply("not-in-catalog", "default", False)

    async def test_routes_removed_without_touching_other_instances(self):
        self.service.register()
        own = list(self.context.registered_web_apis)
        other = (own[0][0], AsyncMock(), ["GET"], "another instance")
        self.context.registered_web_apis.append(other)
        self.assertEqual(len(own), 16)
        self.assertEqual({row[0].rsplit("/", 1)[-1] for row in own}, {
            "status", "check", "login", "login-cancel", "login-code", "apply", "provider-impact",
            "provider-default", "provider-delete", "provider-toggle", "provider-update",
            "provider-repair", "quota-refresh", "tool-policy", "session-rebuild", "risk-ack"})
        await self.service.close()
        self.assertEqual(self.context.registered_web_apis, [other])
        self.assertEqual((await self.call("status"))["status_code"], 400)

    async def test_nonce_rotates_on_reload(self):
        with patch(
            "agy_provider.onboarding.plugin_data_root",
            return_value=Path(self.temp.name),
        ):
            replacement = Onboarding(self.context, Settings())
        self.assertNotEqual(self.service.csrf, replacement.csrf)
        await replacement.close()

    async def test_tool_policy_saved_separately_and_failure_rolls_back(self):
        from tests.test_main_init import FakePluginConfig
        self.service.config = FakePluginConfig({})
        data = {"csrf": self.service.csrf, "read_file": "allow_once"}
        self.assertEqual((await self.call("tool-policy", data))["status_code"], 400)
        self.service.report.update(cli_version="1.5.17", verified_read=True)
        with patch("agy_provider.onboarding.supports_read", return_value=True):
            result = (await self.call("tool-policy", data))["data"]
        self.assertTrue(result["reload_required"])
        self.assertEqual(self.service.config, {"builtin_read_file": "allow_once"})
        self.assertEqual(self.service.settings.builtin_read_file, "deny")
        self.service.config.save_error = OSError("private")
        data["read_file"] = "deny"
        response = await self.call("tool-policy", data)
        self.assertEqual(response["status_code"], 500)
        self.assertNotIn("private", str(response))
        self.assertEqual(self.service.config["builtin_read_file"], "allow_once")

    async def test_search_policy_is_experimental_and_reload_applies_it(self):
        from tests.test_main_init import FakePluginConfig

        def search(policy):
            return next(tool for tool in policy["tools"] if tool["id"] == "search_web")

        self.service.config = FakePluginConfig({})
        self.service.settings = Settings.from_dict({"enable_tools": True})
        initial = (await self.call("status"))["data"]["tool_policy"]
        self.assertFalse(initial["reload_required"])
        row = search(initial)
        self.assertEqual((row["policy"], row["effective"]), ("deny", False))
        self.assertEqual(row["capability"], "experimental")
        self.assertEqual(row["choices"], ["deny", "allow"])
        self.assertIs(row["pre_execution_approval"], False)
        self.assertEqual(row["enforcement"], "post_observation")
        self.assertIn("可能已发出", row["limitation"])

        data = {"csrf": self.service.csrf, "search_web": "allow"}
        for invalid in ({"read_file": "allow_once"}, {"browser": "deny"}, {"search_web": "allow_once"}):
            self.assert_web_error(await self.call("tool-policy", {**data, **invalid}), 400,
                                  "UNSUPPORTED" if "read_file" in invalid else "CONFIG")
        self.assertEqual(self.service.config.save_calls, 0)

        result = (await self.call("tool-policy", data))["data"]
        self.assertEqual(self.service.config, {"builtin_search_web": "allow"})
        self.assertTrue(result["reload_required"])
        self.assertTrue(search(result)["reload_required"])
        self.assertEqual((search(result)["policy"], search(result)["effective"]), ("allow", False))
        self.service.settings = Settings.from_dict({**self.service.config, "enable_tools": True})
        self.assertFalse(self.service.policy()["reload_required"])
        self.assertFalse(search(self.service.policy())["reload_required"])
        self.assertTrue(search(self.service.policy())["effective"])

        self.service.config.save_error = OSError("private")
        self.assert_web_error(await self.call("tool-policy", {**data, "read_file": "deny", "search_web": "deny"}),
                              500, "INTERNAL")
        self.assertEqual(self.service.config, {"builtin_search_web": "allow"})
        self.service.config.save_error = None
        result = (await self.call("tool-policy", {**data, "read_file": "deny", "search_web": "deny"}))["data"]
        self.assertTrue(result["reload_required"])
        self.assertEqual((search(result)["policy"], search(result)["effective"]), ("deny", True))

    async def test_quota_refresh_requires_nonce_and_only_explicit_action_queries(self):
        self.service.quota.refresh = AsyncMock(return_value={"groups": []})
        self.assertEqual((await self.call("quota-refresh", {"csrf": "expired"}))["status_code"], 403)
        self.assertEqual((await self.call("quota-refresh", {"csrf": self.service.csrf, "model": "x"}))["status_code"], 400)
        self.manager.acm.default_conf["plugin_set"] = ["other"]
        status = (await self.call("status"))["data"]
        self.assertIn("可用插件", status["command_scope_warning"])
        self.service.quota.refresh.assert_not_awaited()
        self.assertEqual((await self.call("quota-refresh"))["data"], {"groups": []})
        self.service.quota.refresh.assert_awaited_once_with(force=True)

    async def test_windows_keyring_quota_survives_both_reads_until_official_login(self):
        from agy_provider.monitoring import Monitoring

        monitor = Monitoring(self.context, self.service.quota)
        self.addAsyncCleanup(monitor.close)
        home = Path(self.temp.name)
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch("agy_provider.quota.os", types.SimpleNamespace(name="nt", environ={})))
        self.enterContext(patch("agy_provider.quota.configured_binary_identity", return_value=("agy.exe",)))
        self.enterContext(patch("agy_provider.quota.resolve_binary", return_value="agy.exe"))
        self.enterContext(patch("agy_provider.quota.capture", return_value="1.5.32"))
        groups = [{"name": name, "buckets": []} for name in ("A", "B")]
        query = self.enterContext(patch("agy_provider.quota._usage", return_value=groups))
        posted = (await self.call("quota-refresh"))["data"]
        self.assertEqual(posted["groups"], groups)
        self.assertTrue(posted["fetched_at"])
        self.assertEqual((await monitor.handle("quota"))["data"], posted)
        diagnostic = (await self.call("status"))["data"]["quota_diagnostic"]
        self.assertEqual(diagnostic["groups_count"], 2)
        self.assertEqual(diagnostic["fetched_at"], posted["fetched_at"])

        info = LaunchInfo("agy.exe", "1.5.32", False, supports_login=True)
        proc = types.SimpleNamespace(stdout=asyncio.StreamReader(), stderr=asyncio.StreamReader(),
                                     wait=AsyncMock(return_value=0))
        proc.stdout.feed_eof()
        proc.stderr.feed_eof()
        with (
            patch("agy_provider.login.discover", return_value=info),
            patch("agy_provider.login.spawn", return_value=proc),
            patch("agy_provider.login.stop_process"),
            patch.object(self.service.login, "verify", return_value={"status": "passed"}),
        ):
            started = (await self.call("login"))["data"]["quota_diagnostic"]
            self.assertIsNone(started["fetched_at"])
            self.assertGreater(started["env_revision"], posted["env_revision"])
            await self.service.login.task
        self.assertEqual(self.service.login.state, "complete")
        finished = (await monitor.handle("quota"))["data"]
        self.assertGreater(finished["env_revision"], started["env_revision"])
        self.assertEqual(finished["groups"], [])
        self.assertIsNone(finished["fetched_at"])
        query.assert_awaited_once()

    async def test_registered_on_demand_quota_route_requires_strict_booleans(self):
        self.service.register()
        route, handler, methods, _ = next(
            row for row in self.context.registered_web_apis if row[0].endswith("/setup/quota-refresh")
        )
        self.assertTrue(route.startswith("/astrbot_plugin_antigravity_acp/"))
        self.assertEqual(methods, ["POST"])
        self.service.quota.refresh = AsyncMock(return_value={"groups": []})
        self.request.body = AsyncMock(return_value=b"{}")
        self.request.json = AsyncMock()
        csrf = self.service.csrf
        for force in (None, 0, 1, "false", [], {}):
            payload = {"csrf": csrf, "force": force}
            self.request.body.return_value = json.dumps(payload).encode()
            self.request.json.return_value = payload
            self.assert_web_error(await handler(), 400, "CONFIG")
        bad_csrf = {"csrf": "expired", "force": False}
        self.request.body.return_value = json.dumps(bad_csrf).encode()
        self.request.json.return_value = bad_csrf
        self.assert_web_error(await handler(), 403, "CSRF_EXPIRED")
        good = {"csrf": csrf, "force": False}
        self.request.body.return_value = json.dumps(good).encode()
        self.request.json.return_value = good
        with patch.object(type(self.service.login), "busy", True):
            self.assert_web_error(await handler(), 409, "LOGIN_BUSY")
        self.service.quota.refresh.assert_not_awaited()
        self.assertEqual((await handler())["data"], {"groups": []})
        self.service.quota.refresh.assert_awaited_once_with(force=False)

    async def test_quota_refresh_distinguishes_login_busy_and_close_race(self):
        self.service.quota.refresh = AsyncMock(side_effect=AgyError("CLOSED", "插件已停用。"))
        with patch.object(type(self.service.login), "busy", True):
            self.assert_web_error(await self.call("quota-refresh"), 409, "LOGIN_BUSY")
        self.service.quota.refresh.assert_not_awaited()
        self.assert_web_error(await self.call("quota-refresh"), 503, "CLOSED")
        await self.service.close()
        self.assert_web_error(await self.call("quota-refresh"), 503, "CLOSED")
        self.assert_web_error(await self.call("status"), 400, "CLOSED")

    async def test_mutual_exclusion_and_duplicate_click(self):
        gate = asyncio.Event()
        self.service._check = AsyncMock(side_effect=gate.wait)
        self.service.start_check()
        for action in ("check", "login", "apply"):
            self.assertEqual((await self.call(action))["status_code"], 409)
        await self.service.close()
        self.assertTrue(self.service.job.cancelled())

    async def test_create_repeat_and_restart_from_host_config(self):
        await self.apply()
        provider_id = self.service.result["provider_id"]
        await self.apply()
        self.assertEqual(self.manager.creates, 1)
        self.assertEqual(self.service.result["provider_id"], provider_id)
        self.assertEqual(self.manager.persisted, self.manager.providers_config)
        self.assertEqual(self.manager.default, "original")
        self.assertEqual(self.service.providers()[0]["id"], provider_id)

    async def test_disabled_existing_reenabled(self):
        self.manager.providers_config.append(
            {
                "id": "existing",
                "type": "agy_acp",
                "model": "gemini-test",
                "enable": False,
            }
        )
        await self.apply()
        self.assertEqual(self.manager.creates, 0)
        self.assertTrue(self.manager.persisted[0]["enable"])
        self.assertIn("existing", self.manager.inst_map)

    async def test_id_collision_does_not_overwrite_other_provider(self):
        suffix = hashlib.sha256(b"gemini-test\0default").hexdigest()[:12]
        original = {
            "id": "agy_setup_" + suffix,
            "type": "other",
            "model": "gemini-test",
            "enable": True,
        }
        self.manager.providers_config.append(deepcopy(original))
        await self.apply()
        self.assertEqual(self.manager.providers_config[0], original)
        self.assertEqual(self.service.result["provider_id"], original["id"] + "_2")

    async def test_thought_default_inherits_global_for_validation(self):
        self.service.settings = Settings(thought_level="high")
        await self.apply()
        self.service._check.assert_awaited_once_with("gemini-test", "default", fallback_effort="high")
        self.assertEqual(
            self.manager.providers_config[0]["custom_extra_body"]["agy_thought_level"],
            "default",
        )

    async def test_explicit_efforts_remain_distinct(self):
        for effort in ("low", "medium", "high", "xhigh"):
            await self.apply(effort)
            self.service._check.assert_awaited_with("gemini-test", effort, fallback_effort="default")
        self.assertEqual(self.manager.creates, 4)

    async def test_apply_and_edit_variant_store_base_and_xhigh(self):
        self.service._acknowledge_risk()
        service = self.service
        service.settings = Settings(auth_bridge=False, thought_level="low")
        service._check = Onboarding._check.__get__(service)
        base, variant = "gemini-4-hydrogen", "gemini-4-hydrogen-xhigh"
        fields = {"csrf": service.csrf, "model": variant, "effort": "default", "tools_mode": "chat"}
        fixture = Path(__file__).with_name("fake_cli.py")
        with (
            patch("agy_provider.probe.plugin_data_root", return_value=service.root),
            patch("agy_provider.probe.discover", AsyncMock(return_value=LaunchInfo("fake", "agy 1.5.25", False))),
            patch("agy_provider.probe.launch_args", return_value=[sys.executable, str(fixture), "variant-catalog"]),
        ):
            service.start_check()
            await service.job
            apply = dict(fields, create_only=True, use_default=False)
            self.assertEqual((await self.call("apply", apply))["status_code"], 200)
            await service.job
            self.assertEqual(service.action_error, "")
            self.assertIn("xhigh", service.efforts_by_model[base])
            row = self.manager.providers_config[0]
            pid, history_id = row["id"], row["agy_history_id"]
            self.assertEqual((row["model"], row["custom_extra_body"]["agy_thought_level"]), (base, "xhigh"))

            self.assertEqual((await self.call("apply", dict(apply, model=base, effort="xhigh")))["status_code"], 200)
            await service.job
            self.assertEqual((service.action_error, self.manager.creates), ("CONFIG", 1))

            row["model"] = variant
            row["custom_extra_body"]["agy_thought_level"] = "default"
            self.assertEqual((await self.call("apply", dict(apply, model=base, effort="xhigh")))["status_code"], 200)
            await service.job
            self.assertEqual((service.action_error, self.manager.creates), ("CONFIG", 1))

            edit = dict(fields, provider_id=pid)
            self.assertEqual((await self.call("provider-update", dict(edit, effort="low")))["status_code"], 200)
            await service.job
            self.assertEqual((service.action_error, row["model"]), ("CONFIG", variant))

            self.assertEqual((await self.call("provider-update", dict(edit, effort="xhigh")))["status_code"], 200)
            await service.job
            self.assertEqual(service.action_error, "")
            self.assertEqual((row["id"], row["agy_history_id"]), (pid, history_id))
            self.assertEqual((row["model"], row["custom_extra_body"]["agy_thought_level"]), (base, "xhigh"))
            self.assertFalse(service.providers()[0]["config_drifted"])

    async def test_recheck_failure_never_creates_provider(self):
        self.service._check.return_value = {"status": "blocked", "error_code": "MODEL"}
        await self.apply()
        self.assertEqual(self.service.action_error, "MODEL")
        self.assertIsNone(self.service.result)
        self.assertEqual(self.manager.creates, 0)

    async def test_create_failure_reported_and_retryable(self):
        self.manager.fail = "create"
        await self.apply()
        self.assertEqual(self.service.action_error, "HOST")
        self.assertIsNone(self.service.result)
        self.manager.fail = ""
        await self.apply()
        self.assertIsNotNone(self.service.result)

    async def test_persistence_failure_retry_really_persists(self):
        self.manager.fail = "save"
        await self.apply()
        self.assertEqual(self.service.action_error, "HOST")
        self.assertIsNone(self.service.result)
        self.manager.fail = ""
        await self.apply()
        self.assertIsNotNone(self.service.result)
        self.assertEqual(self.manager.persisted, self.manager.providers_config)
        self.assertEqual(self.manager.creates, 1)

    async def test_default_failure_retains_provider_and_retry_reuses(self):
        self.manager.fail = "default"
        await self.apply(use_default=True)
        self.assertEqual(self.service.action_error, "HOST")
        self.assertEqual(self.service.result["provider_state"], "created")
        self.assertFalse(self.service.result["default_selected"])
        self.assertEqual(
            self.manager.persisted_runner["config"]["model"]["provider_id"],
            "original",
        )
        self.manager.fail = ""
        await self.apply(use_default=True)
        self.assertTrue(self.service.result["default_selected"])
        self.assertEqual(self.service.result["provider_state"], "existing")
        self.assertEqual(
            self.manager.persisted_runner["config"]["model"]["provider_id"],
            self.service.result["provider_id"],
        )
        self.assertEqual(self.manager.creates, 1)

    async def test_shutdown_waits_for_host_commit(self):
        entered, release = asyncio.Event(), asyncio.Event()
        create = self.manager.create_provider

        async def delayed(config):
            entered.set()
            await release.wait()
            await create(config)

        self.service._acknowledge_risk()
        self.manager.create_provider = delayed
        self.service.start_apply("gemini-test", "default", False)
        await entered.wait()
        closing = asyncio.create_task(self.service.close())
        await asyncio.sleep(0)
        self.assertFalse(closing.done())
        release.set()
        await closing
        self.assertEqual(self.manager.persisted, self.manager.providers_config)
        self.assertEqual(len(self.manager.persisted), 1)
        self.assertEqual(len(self.manager.persisted_sources), 1)
        self.assertEqual(
            self.manager.persisted[0]["provider_source_id"],
            self.manager.persisted_sources[0]["id"],
        )

    async def test_create_save_failure_retains_loaded_and_retry_reuses(self):
        saves = 0
        original_save = self.manager.save

        def fail_second_save():
            nonlocal saves
            saves += 1
            if saves == 2:
                raise OSError("disk full during create save")
            original_save()

        self.manager.save = fail_second_save
        await self.apply()
        self.assertEqual(self.service.action_error, "HOST")
        self.assertIsNone(self.service.result)
        self.assertEqual(self.manager.persisted, [])
        self.assertEqual(len(self.manager.providers_config), 1)

        await self.apply()
        self.assertIsNotNone(self.service.result)
        self.assertEqual(self.manager.persisted, self.manager.providers_config)
        self.assertEqual(self.manager.creates, 1)

    async def test_ensure_provider_source_idempotent(self):
        self.manager.providers_config.append({"id": "legacy", "type": "agy_acp", "model": "gemini-test"})
        first = await ensure_provider_source(self.manager)
        marker = self.manager.persisted[0]["agy_history_id"]
        second = await ensure_provider_source(self.manager)
        self.assertEqual(first, "agy_acp")
        self.assertEqual(second, "agy_acp")
        self.assertRegex(marker, r"^[0-9a-f]{32}$")
        self.assertEqual(self.manager.persisted[0]["agy_history_id"], marker)
        self.assertEqual(len(self.manager.persisted_sources), 1)
        self.assertEqual(len(self.manager.provider_sources_config), 1)

    async def test_recreated_model_gets_new_history_identity(self):
        await self.apply()
        old = self.manager.providers_config[0]
        await self.service._manage("provider-delete", old["id"], migrate_default_to="", force_confirm=True)
        await self.apply()
        new = self.manager.providers_config[0]
        self.assertEqual(new["id"], old["id"])
        self.assertNotEqual(new["agy_history_id"], old["agy_history_id"])

    async def test_ensure_provider_source_preserves_other_sources_and_displaces_collision(self):
        other_same_id = {
            "id": "agy_acp",
            "type": "openai_chat_completion",
            "provider": "openai",
            "provider_type": "chat_completion",
            "enable": True,
        }
        other_provider_type = {
            "id": "agy_acp_2",
            "type": "agy_acp",
            "provider": "agy_acp",
            "provider_type": "embedding",
            "enable": True,
        }
        self.manager.acm.default_conf["provider_sources"].extend(
            [deepcopy(other_same_id), deepcopy(other_provider_type)]
        )
        self.manager.providers_config.append(
            {"id": "legacy_agy", "type": "agy_acp", "model": "gemini-test", "enable": True}
        )

        source_id = await ensure_provider_source(self.manager)
        self.assertEqual(source_id, "agy_acp_3")
        sources = self.manager.persisted_sources
        self.assertEqual(sources[0], other_same_id)
        self.assertEqual(sources[1], other_provider_type)
        self.assertEqual(sources[2]["id"], "agy_acp_3")
        self.assertEqual(self.manager.persisted[0]["provider_source_id"], "agy_acp_3")
        self.assertEqual(self.manager.providers_config, self.manager.persisted)

    async def test_ensure_provider_source_rollback_on_save_failure(self):
        no_source_key = {
            "id": "agy_missing_key",
            "type": "agy_acp",
            "model": "gemini-test",
            "enable": True,
        }
        stale_source = {
            "id": "agy_stale",
            "type": "agy_acp",
            "model": "gemini-test",
            "enable": True,
            "provider_source_id": "deleted_source",
        }
        other_provider = {
            "id": "openai_1",
            "type": "openai",
            "model": "gpt-test",
            "enable": True,
        }
        self.manager.providers_config.extend(
            [no_source_key, stale_source, other_provider]
        )
        self.manager.fail = "save"

        with self.assertRaises(OSError):
            await ensure_provider_source(self.manager)

        self.assertEqual(self.manager.acm.default_conf["provider_sources"], [])
        self.assertNotIn("provider_source_id", no_source_key)
        self.assertEqual(stale_source["provider_source_id"], "deleted_source")
        self.assertNotIn("provider_source_id", other_provider)
        self.assertEqual(self.manager.persisted, [])
        self.assertEqual(self.manager.persisted_sources, [])

    async def test_providers_config_consistent_with_persisted_after_binding(self):
        self.manager.providers_config.append(
            {"id": "agy_existing", "type": "agy_acp", "model": "gemini-other", "enable": True}
        )
        await ensure_provider_source(self.manager)
        self.assertEqual(self.manager.providers_config, self.manager.persisted)
        self.assertEqual(
            self.manager.provider_sources_config, self.manager.persisted_sources
        )
        await self.apply()
        self.assertEqual(self.manager.providers_config, self.manager.persisted)
        self.assertTrue(
            all(row.get("provider_source_id") == "agy_acp" for row in self.manager.persisted)
        )

    async def test_legacy_host_missing_interfaces_skips_source_binding_and_saves(self):
        class LegacyHostManager:
            def __init__(self, *, has_lock=False, default_conf=MISSING):
                if has_lock:
                    self.resource_lock = asyncio.Lock()
                if default_conf is not MISSING:
                    self.acm = types.SimpleNamespace(default_conf=default_conf)
                self.providers_config = []
                self.persisted = []
                self.inst_map = {}

            def get_merged_provider_config(self, config):
                return config

            async def create_provider(self, config):
                self.providers_config.append(deepcopy(config))
                self.inst_map[config["id"]] = object()
                self.persisted = deepcopy(self.providers_config)

            async def update_provider(self, provider_id, config):
                self.providers_config[:] = [
                    deepcopy(config) if row["id"] == provider_id else row
                    for row in self.providers_config
                ]
                self.persisted = deepcopy(self.providers_config)

        bad_conf = types.SimpleNamespace(get=lambda *a: [], save_config=lambda: None)
        no_sources_conf = FakeDefaultConfig(types.SimpleNamespace(save=lambda: None))
        del no_sources_conf["provider_sources"]

        for label, legacy in (
            ("missing_resource_lock", LegacyHostManager(has_lock=False)),
            ("missing_acm", LegacyHostManager(has_lock=True, default_conf=MISSING)),
            ("none_default_conf", LegacyHostManager(has_lock=True, default_conf=None)),
            ("missing_provider_sources_key", LegacyHostManager(has_lock=True, default_conf=no_sources_conf)),
            ("non_dict_default_conf", LegacyHostManager(has_lock=True, default_conf=bad_conf)),
        ):
            with self.subTest(label=label):
                self.context.provider_manager = legacy
                with patch.object(onboarding_module.logger, "warning") as warning:
                    await self.apply()
                self.assertEqual(self.service.action_error, "")
                self.assertIsNotNone(self.service.result)
                self.assertEqual(len(legacy.persisted), 1)
                self.assertNotIn("provider_source_id", legacy.persisted[0])
                warning.assert_called()

    async def test_tools_mode_chat_omits_tool_use_and_allows_separate_tools_instance(self):
        self.service.settings = Settings(enable_tools=True)
        self.service._acknowledge_risk()
        resp_chat = await self.call(
            "apply",
            {
                "csrf": self.service.csrf,
                "model": "gemini-test",
                "effort": "default",
                "tools_mode": "chat",
                "use_default": False,
            },
        )
        self.assertEqual(resp_chat["status_code"], 200)
        await self.service.job
        chat_cfg = self.manager.providers_config[0]
        self.assertEqual(chat_cfg["custom_extra_body"]["agy_tools_mode"], "chat")
        self.assertNotIn("tool_use", chat_cfg["modalities"])

        resp_tools = await self.call(
            "apply",
            {
                "csrf": self.service.csrf,
                "model": "gemini-test",
                "effort": "default",
                "tools_mode": "tools",
                "use_default": False,
            },
        )
        self.assertEqual(resp_tools["status_code"], 200)
        await self.service.job
        self.assertEqual(len(self.manager.providers_config), 2)
        tools_cfg = self.manager.providers_config[1]
        self.assertEqual(tools_cfg["custom_extra_body"]["agy_tools_mode"], "tools")
        self.assertIn("tool_use", tools_cfg["modalities"])
        self.assertNotEqual(chat_cfg["id"], tools_cfg["id"])

        bad = await self.call(
            "apply",
            {
                "csrf": self.service.csrf,
                "model": "gemini-test",
                "effort": "default",
                "tools_mode": "invalid",
                "use_default": False,
            },
        )
        self.assertEqual(bad["status_code"], 400)

    async def test_auth_epoch_discards_catalog_and_unchanged_edit_probes(self):
        await self.apply()
        pid = self.service.result["provider_id"]
        self.service.efforts_by_model["gemini-test"] = ["low"]
        self.service._auth_changed()
        self.assertEqual(self.service.auth_epoch, 1)
        self.assertEqual(self.service._known_models(), [])
        self.assertEqual(self.service.efforts_by_model, {})
        self.service._check.reset_mock()
        self.service._check.return_value = {"status": "failed", "error_code": "MODEL"}
        with self.assertRaises(AgyError):
            await self.service._update_provider(pid, "gemini-test", "default", "tools")
        self.service._check.assert_awaited_once()

    async def test_session_bound_code_cancel_and_invalid_update_types(self):
        req = self.request
        req.session_id = "first-session"
        with patch.object(self.service.login, "_run", side_effect=lambda: None) as run:
            # 保持任务活跃，验证另一个同名管理员会话无法获得 ticket。
            import asyncio
            async def wait():
                await asyncio.Event().wait()
            run.side_effect = wait
            await self.call("login")
            ticket = self.service.login.ticket
            self.assertTrue(ticket)
            self.assertEqual(self.service.auth_epoch, 1)
            req.session_id = "second-session"
            self.assertEqual((await self.call("status"))["data"]["login"]["ticket"], "")
            for action in ("login-code", "login-cancel"):
                response = await self.call(action, {"csrf": self.service.csrf, "ticket": ticket, "code": "sample"})
                self.assertEqual(response["status_code"], 400)
                self.assertTrue(self.service.login.busy)
            req.session_id = "first-session"
            self.assertEqual((await self.call("login-cancel", {"csrf": self.service.csrf, "ticket": ticket}))["status_code"], 200)
            self.assertEqual(self.service.auth_epoch, 2)
        for field in ("model", "tools_mode", "effort"):
            data = dict(csrf=self.service.csrf, provider_id="p", model="m", effort="low", tools_mode="chat")
            data[field] = []
            self.assertEqual((await self.call("provider-update", data))["status_code"], 400)

    async def test_provider_update_preserves_id_recomputes_modalities_and_repair_fixes_drift(self):
        self.service.settings = Settings(enable_tools=True, enable_images=True, thought_level="medium")
        self.service.efforts_by_model["gemini-test"] = ["low", "medium", "high"]
        self.service._acknowledge_risk()
        resp = await self.call(
            "apply",
            {
                "csrf": self.service.csrf,
                "model": "gemini-test",
                "effort": "low",
                "tools_mode": "chat",
                "use_default": False,
            },
        )
        self.assertEqual(resp["status_code"], 200)
        await self.service.job
        pid = self.service.result["provider_id"]
        self.assertEqual(self.manager.providers_config[0]["modalities"], ["text", "image"])

        # create_only=True 拒绝重复创建相同变体
        dup = await self.call(
            "apply",
            {
                "csrf": self.service.csrf,
                "model": "gemini-test",
                "effort": "low",
                "tools_mode": "chat",
                "use_default": False,
                "create_only": True,
            },
        )
        self.assertEqual(dup["status_code"], 200)
        await self.service.job
        self.assertEqual(self.service.action_error, "CONFIG")

        # 就地编辑保留原 provider_id，并重算 modalities
        upd = await self.call(
            "provider-update",
            {
                "csrf": self.service.csrf,
                "provider_id": pid,
                "model": "gemini-test",
                "effort": "high",
                "tools_mode": "tools",
            },
        )
        self.assertEqual(upd["status_code"], 200)
        await self.service.job
        self.assertEqual(self.service.action_error, "")
        self.assertTrue(self.service.result["applied"])
        self.assertFalse(self.service.result["model_changed"])
        cfg = self.manager.providers_config[0]
        self.assertEqual(cfg["id"], pid)
        self.assertEqual(cfg["custom_extra_body"]["agy_thought_level"], "high")
        self.assertEqual(cfg["custom_extra_body"]["agy_tools_mode"], "tools")
        self.assertEqual(cfg["modalities"], ["text", "tool_use", "image"])

        # 模拟原生页面写入 audio 模态与非法 extra 字段，并验证 providers() 检出与修复
        cfg["modalities"] = ["text", "image", "audio", "tool_use"]
        cfg["custom_extra_body"]["agy_thought_level"] = "ultra"
        cfg["custom_extra_body"]["agy_tools_mode"] = "bogus"
        rows = self.service.providers()
        self.assertTrue(rows[0]["config_drifted"])
        self.assertFalse(rows[0]["effective_tools"])
        self.assertIn("UNSUPPORTED_AUDIO_MODALITY", rows[0]["config_errors"])
        self.assertIn("INVALID_THOUGHT_LEVEL", rows[0]["config_errors"])
        self.assertIn("INVALID_TOOLS_MODE", rows[0]["config_errors"])

        rep = await self.call("provider-repair", {"csrf": self.service.csrf, "all": True})
        self.assertEqual(rep["status_code"], 200)
        await self.service.job
        self.assertEqual(self.service.result["repaired_ids"], [pid])
        self.assertEqual(cfg["custom_extra_body"]["agy_thought_level"], "default")
        self.assertEqual(cfg["custom_extra_body"]["agy_tools_mode"], "inherit")
        self.assertEqual(cfg["modalities"], ["text", "tool_use", "image"])
        self.assertFalse(self.service.providers()[0]["config_drifted"])

    async def test_providers_reads_merged_enable_and_caches_catalog_across_pending_reports(self):
        self.manager.provider_sources_config.append(
            {"id": "agy_acp", "type": "agy_acp", "provider_type": "chat_completion", "enable": True}
        )
        self.manager.providers_config.append(
            {"id": "inherited_row", "type": "agy_acp", "provider_source_id": "agy_acp", "model": "gemini-test"}
        )
        self.service.cached_models = [{"id": "gemini-test", "name": "Gemini Test"}]
        self.service.report = {"status": "pending", "stage": "authentication"}
        snap = self.service.snapshot("admin")
        self.assertEqual(snap["cached_models"], [{"id": "gemini-test", "name": "Gemini Test"}])
        self.assertTrue(snap["providers"][0]["enabled"])

    async def test_environment_and_snapshot_include_sanitized_versions_and_read_only_quota_diagnostic(self):
        from agy_provider._version import PLUGIN_VERSION

        self.service.quota.refresh = AsyncMock(side_effect=AssertionError("snapshot must not refresh quota"))
        self.service.quota._sync()
        self.service.quota.data = {
            "cli_version": "1.5.25",
            "capability": "supported",
            "query_method": "usage_subcommand",
            "groups": [{"name": "Gemini", "models_shared": [], "buckets": []}],
            "fetched_at": "2026-12-01T10:00:00+00:00",
        }
        self.service.quota.error = {"code": "TIMEOUT", "message": "raw private detail"}
        fake_default = types.SimpleNamespace(VERSION="v4.29.4")
        with patch.dict(sys.modules, {"astrbot.core.config.default": fake_default}):
            snap = self.service.snapshot("admin")

        from agy_provider.media import local_image_paths_supported
        self.assertIs(snap["environment"]["local_image_paths_supported"], local_image_paths_supported())
        self.assertEqual(snap["environment"]["plugin_version"], PLUGIN_VERSION)
        self.assertEqual(snap["environment"]["host_version"], "4.29.4")
        self.assertNotIn("install_command", snap["environment"])
        self.assertEqual(
            snap["environment"]["install_url"],
            "https://antigravity.google/docs/getting-started/?tab=cli",
        )
        self.assertEqual(
            snap["quota_diagnostic"],
            {
                "cli_revision": self.service.quota.cli_revision,
                "env_revision": self.service.quota.env_revision,
                "capability": "supported",
                "cli_version": "1.5.25",
                "query_method": "usage_subcommand",
                "auto_refresh_supported": True,
                "retry_mode": "cooldown",
                "fetched_at": "2026-12-01T10:00:00+00:00",
                "stale": True,
                "groups_count": 1,
                "error_code": "TIMEOUT",
            },
        )
        self.assertNotIn("login_env", snap["quota_diagnostic"])
        self.assertNotIn("raw private detail", json.dumps(snap, ensure_ascii=False))
        self.service.quota.refresh.assert_not_awaited()

        # 非法或含路径的宿主版本值不得透出，统一回退 None；停用后额度诊断返回 None
        for version in ("/private/path 4.29.4", "D:/private/4.29.4", "192.0.2.172", "123456789", "4.29.4+private"):
            with (
                self.subTest(version=version),
                patch.dict(sys.modules, {"astrbot.core.config.default": types.SimpleNamespace(VERSION=version)}),
                patch.object(onboarding_module.importlib_metadata, "version", side_effect=Exception("missing")),
            ):
                self.assertIsNone(onboarding_module._host_version())

        await self.service.quota.close()
        self.assertIsNone(self.service.snapshot("admin")["quota_diagnostic"])

    async def test_new_cli_discovery_replaces_cached_catalog_efforts_and_read_evidence(self):
        service = self.service
        service.report_identity = ("old",)
        service.cached_models = service.report["models"]
        service.efforts_by_model["gemini-test"] = ["high"]
        service.report.update(cli_version="1.5.18", verified_read=True)

        async def detect(settings, **kwargs):
            current.return_value = ("new",)
            kwargs["on_discovery"](current.return_value)
            return {"status": "passed", "models": [{"id": "new", "name": "New"}]}

        with (
            patch("agy_provider.onboarding.configured_binary_identity", return_value=("old",)) as current,
            patch("agy_provider.onboarding.supports_read", return_value=True),
            patch("agy_provider.onboarding.probe", side_effect=detect),
        ):
            self.assertTrue(service._read_supported())
            report = await Onboarding._check(service)
            self.assertEqual(report["status"], "passed")
            self.assertEqual(service._known_models(), [{"id": "new", "name": "New"}])
            self.assertEqual(service.efforts_by_model, {})
            current.return_value = None
            self.assertFalse(service._read_supported())
            self.assertEqual(service.snapshot()["report"]["error_code"], "CLI_CHANGED")
            self.assertEqual(service._known_models(), [])

    async def test_provider_update_rejects_evidence_replaced_while_preparing_save(self):
        await self.apply(effort="low")
        provider_id = self.service.result["provider_id"]
        self.service.report_identity = ("old",)
        self.service.efforts_by_model["gemini-test"] = ["high"]

        async def prepare_source(manager, **kwargs):
            await ensure_provider_source(manager, **kwargs)
            identities.return_value = ("new",)

        with (
            patch("agy_provider.onboarding.configured_binary_identity", return_value=("old",)) as identities,
            patch("agy_provider.routing.configured_binary_identity", side_effect=identities),
            patch("agy_provider.onboarding.ensure_provider_source", side_effect=prepare_source),
        ):
            response = await self.call("provider-update", {
                "csrf": self.service.csrf, "provider_id": provider_id,
                "model": "gemini-test", "effort": "high", "tools_mode": "chat",
            })
            self.assertEqual(response["status_code"], 200)
            await self.service.job
            self.assertEqual(self.service.action_error, "CLI_CHANGED")
            self.assertEqual(self.service.snapshot()["efforts_by_model"], {})
        self.assertEqual(self.manager.persisted[0]["custom_extra_body"]["agy_thought_level"], "low")

    async def test_quota_diagnostic_checks_login_metadata_and_invalidates_without_querying(self):
        from agy_provider import quota as quota_module

        keyring = ("example", None, None, None, (1, 2, 3, 4, 5))
        quota = self.service.quota
        quota.key = keyring
        quota.data = {"capability": "supported", "fetched_at": "2026-12-01T10:00:00Z", "groups": []}
        changed = (*keyring[:-1], (1, 8, 3, 4, 5))
        with (
            patch.object(quota_module, "_environment", return_value=(changed, True)) as metadata,
            patch.object(quota, "refresh", new_callable=AsyncMock) as refresh,
            patch.object(quota_module, "capture", new_callable=AsyncMock) as capture,
            patch.object(quota_module, "spawn", new_callable=AsyncMock) as spawn,
        ):
            diagnostic = self.service.snapshot("admin")["quota_diagnostic"]
        metadata.assert_called_once_with()
        refresh.assert_not_called()
        capture.assert_not_called()
        spawn.assert_not_called()
        self.assertEqual(quota.key, changed)
        self.assertEqual(diagnostic["capability"], "unknown")
        self.assertEqual(diagnostic["query_method"], "unknown")
        self.assertFalse(diagnostic["auto_refresh_supported"])
        self.assertEqual(diagnostic["retry_mode"], "none")
        self.assertNotIn("login_env", diagnostic)
        self.assertGreater(diagnostic["env_revision"], 0)
        self.assertIsNone(diagnostic["fetched_at"])
        self.assertIsNone(diagnostic["groups_count"])
        self.assertIsNone(diagnostic["error_code"])

    async def test_check_aba_replacement_never_publishes_stale_passed_report(self):
        service = self.service
        service.report_identity = None
        service.cached_models = []
        service.efforts_by_model.clear()
        current_identity = ("cli-a",)

        async def detect(settings, **kwargs):
            nonlocal current_identity
            kwargs["on_discovery"](("cli-a",))
            # 探测期间外部观测到切换为 B，随后又切回 A（A→B→A）
            current_identity = ("cli-b",)
            snap = service.snapshot("admin")
            self.assertEqual(snap["report"]["error_code"], "CLI_CHANGED")
            current_identity = ("cli-a",)
            kwargs["progress"]({"stage": "models", "models": [{"id": "stale-a", "name": "Stale A"}]})
            self.assertEqual(service.report["error_code"], "CLI_CHANGED")
            return {
                "status": "passed",
                "stage": "done",
                "models": [{"id": "stale-a", "name": "Stale A"}],
                "selected_model": "stale-a",
                "efforts": ["high"],
            }

        with (
            patch(
                "agy_provider.onboarding.configured_binary_identity",
                side_effect=lambda _settings: current_identity,
            ),
            patch("agy_provider.onboarding.probe", side_effect=detect),
        ):
            report = await Onboarding._check(service)

        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["error_code"], "CLI_CHANGED")
        self.assertIsNone(service.report_identity)
        self.assertEqual(service._known_models(), [])
        self.assertEqual(service.efforts_by_model, {})

    async def test_save_provider_checks_cli_inside_source_and_enable_locks(self):
        # 场景 1：等待 ensure_provider_source 锁期间 CLI 变化，不得落盘 provider_sources
        self.manager.acm.default_conf["provider_sources"] = []
        self.manager.provider_sources_config = []
        self.manager.providers_config = []
        self.manager.acm.default_conf["provider"] = []
        self.manager.persisted = []
        current_identity = ("cli-a",)
        self.service.report_identity = current_identity

        save_calls = 0
        original_save = self.manager.acm.default_conf.save_config

        def counted_save():
            nonlocal save_calls
            save_calls += 1
            return original_save()

        self.manager.acm.default_conf.save_config = counted_save

        with patch(
            "agy_provider.onboarding.configured_binary_identity",
            side_effect=lambda _settings: current_identity,
        ):
            async with self.manager.resource_lock:
                task = asyncio.create_task(
                    self.service._save_provider(
                        "gemini-test", "low", False, "chat", cli_identity=("cli-a",)
                    )
                )
                await asyncio.sleep(0)
                current_identity = ("cli-b",)
            with self.assertRaises(AgyError) as caught:
                await task
            self.assertEqual(caught.exception.code, "CLI_CHANGED")
        self.assertEqual(save_calls, 0)
        self.assertEqual(self.manager.acm.default_conf["provider_sources"], [])

        # 场景 2：等待 enable_provider 锁期间 CLI 变化，不得启用旧实例或触发 reload
        disabled_row = {
            "id": "agy_disabled",
            "type": "agy_acp",
            "provider_source_id": "agy_acp",
            "model": "gemini-test",
            "enable": False,
            "custom_extra_body": {"agy_thought_level": "low", "agy_tools_mode": "chat"},
            "modalities": ["text", "image"],
        }
        self.manager.acm.default_conf["provider_sources"] = [
            {"id": "agy_acp", "type": "agy_acp", "provider_type": "chat_completion", "enable": True}
        ]
        self.manager.provider_sources_config = self.manager.acm.default_conf["provider_sources"]
        self.manager.acm.default_conf["provider"] = [disabled_row]
        self.manager.providers_config = self.manager.acm.default_conf["provider"]
        current_identity = ("cli-a",)
        self.service.report_identity = current_identity
        reload_mock = AsyncMock(side_effect=self.manager.reload)
        self.manager.reload = reload_mock

        from agy_provider.routing import enable_provider as real_enable

        with patch(
            "agy_provider.onboarding.configured_binary_identity",
            side_effect=lambda _settings: current_identity,
        ):
            # 确认 enable_provider 在等待 resource_lock 期间遇到 CLI 变更时，锁内首写前即拒绝落盘与 reload
            await ensure_provider_source(self.manager)
            save_calls_before = save_calls
            async with self.manager.resource_lock:
                enable_task = asyncio.create_task(
                    real_enable(
                        self.manager,
                        "agy_disabled",
                        expected=disabled_row.copy(),
                        before_write=lambda: self.service._require_cli_identity(("cli-a",)),
                    )
                )
                await asyncio.sleep(0)
                current_identity = ("cli-b",)
            with self.assertRaises(AgyError) as caught:
                await enable_task
            self.assertEqual(caught.exception.code, "CLI_CHANGED")
        self.assertEqual(save_calls, save_calls_before)
        self.assertFalse(disabled_row["enable"])
        reload_mock.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
