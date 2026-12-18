import asyncio
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from tests import astrbot_stub  # noqa: F401

from agy_provider.config import Settings
from agy_provider.errors import AgyError, remote_error
from agy_provider import quota
from agy_provider.process import spawn

SAMPLE = Path(__file__).parent / "fixtures/issue38/quota_usage_sample.json"
OFFICIAL_SAMPLE = SAMPLE.with_name("quota_usage_v1522_sample.json")
SIGN_IN_ERROR = "Error: Please sign in to view account usage. Launch the CLI interactively to sign in."


class QuotaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = quota.QuotaService(Settings())
        self.addAsyncCleanup(self.service.close)
        self.real_environment = quota._environment
        self.environment = self.enterContext(patch.object(quota, "_environment", return_value=(("test",), True)))
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.binary = Path(directory) / "agy"
        self.binary.touch()
        self.enterContext(patch("agy_provider.process.resolve_binary", return_value=str(self.binary)))
        self.enterContext(patch.object(quota, "resolve_binary", return_value=str(self.binary)))
        self.version = self.enterContext(patch.object(quota, "capture", AsyncMock(return_value="1.5.17")))
        self.groups = quota._groups(SAMPLE.read_bytes(), exit_code=0)
        self.usage = quota._usage
        self.query = self.enterContext(patch.object(quota, "_usage", AsyncMock(return_value=self.groups)))

    def use_local_home(self, platform):
        home = self.binary.parent
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.env = {"HOME": str(home)}
        self.enterContext(patch.object(quota, "os", SimpleNamespace(name=platform, environ=self.env)))
        self.environment.side_effect = self.real_environment
        self.version.return_value = "1.5.32"
        return home / ".gemini/antigravity-cli/antigravity-oauth-token"

    async def test_windows_missing_token_caches_only_within_ttl(self):
        self.use_local_home("nt")
        self.assertTrue(quota._environment()[1])
        clock = self.enterContext(patch.object(quota, "time"))
        clock.monotonic.return_value = 100
        result = await self.service.refresh(force=True)
        self.assertEqual(result["groups"], self.groups)
        self.assertTrue(result["fetched_at"])
        self.assertTrue(result["auto_refresh_supported"])
        for now in (100.4, 159.99):
            clock.monotonic.return_value = now
            self.assertEqual(self.service.snapshot(), result)
            self.assertEqual(await self.service.refresh(), result)
        self.query.assert_awaited_once()

        clock.monotonic.return_value = 160
        expired = self.service.snapshot()
        self.assertIsNone(expired["fetched_at"])
        self.assertEqual(expired["groups"], [])
        self.assertEqual(expired["env_revision"], result["env_revision"])
        self.assertTrue(expired["auto_refresh_supported"])
        self.assertEqual((await self.service.refresh())["groups"], self.groups)
        self.assertEqual(self.query.await_count, 2)

    async def test_windows_keyring_expiry_does_not_extend_or_reset_cooldown(self):
        self.use_local_home("nt")
        clock = self.enterContext(patch.object(quota, "time"))
        clock.monotonic.return_value = 100
        await self.service.refresh()
        clock.monotonic.return_value = 150
        self.query.side_effect = AgyError("NETWORK", "offline")
        self.assertEqual((await self.service.refresh(force=True))["retry_mode"], "cooldown")
        clock.monotonic.return_value = 160
        blocked = await self.service.refresh()
        self.assertEqual(blocked["groups"], [])
        self.assertIsNone(blocked["fetched_at"])
        self.assertEqual(blocked["retry_after_seconds"], 50)
        self.assertEqual(self.query.await_count, 2)

    async def test_windows_keyring_profile_changes_and_auth_clear_cache(self):
        self.use_local_home("nt")
        for name in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH", "HOME"):
            with self.subTest(name=name):
                before = await self.service.refresh()
                self.env[name] = "other-profile"
                changed = self.service.snapshot()
                self.assertGreater(changed["env_revision"], before["env_revision"])
                self.assertNotEqual(changed["login_env"], before["login_env"])
                self.assertNotIn("other-profile", str(changed))
                self.assertIsNone(changed["fetched_at"])
                self.assertEqual(changed["groups"], [])
        await self.service.refresh()
        self.query.side_effect = AgyError("AUTH", "expired")
        failed = await self.service.refresh(force=True)
        self.assertEqual(failed["error"]["code"], "AUTH")
        self.assertEqual(failed["retry_mode"], "manual")
        self.assertEqual(failed["groups"], [])
        self.assertIsNone(self.service.snapshot()["fetched_at"])

    async def test_windows_missing_token_distinct_from_errors_and_non_regular_paths(self):
        target = self.use_local_home("nt")
        for error in (PermissionError, NotADirectoryError, OSError):
            with self.subTest(error=error):
                before = await self.service.refresh()
                with patch.object(Path, "lstat", side_effect=error):
                    self.assertFalse(quota._environment()[1])
                    blocked = self.service.snapshot()
                    self.assertGreater(blocked["env_revision"], before["env_revision"])
                    self.assertEqual(blocked["groups"], [])
                    self.assertIsNone(blocked["fetched_at"])
        await self.service.refresh()
        target.mkdir(parents=True)
        self.assertFalse(quota._environment()[1])
        self.assertEqual(self.service.snapshot()["groups"], [])
        self.assertEqual((await self.service.refresh())["groups"], self.groups)
        self.assertIsNone(self.service.snapshot()["fetched_at"])

    async def test_posix_missing_token_stays_unobservable_and_file_replacement_invalidates(self):
        target = self.use_local_home("posix")
        self.assertFalse(quota._environment()[1])
        self.assertEqual((await self.service.refresh())["groups"], self.groups)
        self.assertEqual(self.service.snapshot()["groups"], [])
        target.parent.mkdir(parents=True)
        target.touch()
        self.assertTrue(quota._environment()[1])
        cached = await self.service.refresh()
        self.assertEqual(self.service.snapshot(), cached)
        replacement = target.with_suffix(".new")
        replacement.touch()
        replacement.replace(target)
        self.assertIsNone(self.service.snapshot()["fetched_at"])

    def test_quota_defaults_to_the_astrbot_logger(self):
        from astrbot.api import logger

        self.assertIs(self.service.logger, logger)

    def test_legacy_sample(self):
        self.assertEqual(len(self.groups[0]["models_shared"]), 8)
        self.assertEqual(self.groups[0]["buckets"][0]["window"], "weekly")
        self.assertIsNone(self.groups[1]["buckets"][1]["reset_time"])

    def test_version_selection(self):
        for version, parsed, method in (
            (None, None, None),
            ("v1.5", None, None),
            ("1.5.16", (1, 5, 16), None),
            ("1.5.17", (1, 5, 17), "legacy_slash_usage"),
            ("1.5.21", (1, 5, 21), "legacy_slash_usage"),
            ("1.5.22", (1, 5, 22), "usage_subcommand"),
            ("agy version v1.5.25", (1, 5, 25), "usage_subcommand"),
            ("2.0.0", (2, 0, 0), "usage_subcommand"),
        ):
            with self.subTest(version=version):
                self.assertEqual(quota._version_tuple(version), parsed)
                self.assertEqual(quota._select_query_method(version), method)

    def test_official_direct_payload_and_reset_normalization(self):
        payload = json.loads(OFFICIAL_SAMPLE.read_bytes())
        data = payload.pop("command")["data"]
        status = {"status": "CoMpLeTe", "num_turns": 0}
        for stamp in ("", None):
            data["groups"][0]["buckets"][1]["reset_time"] = stamp
            for envelope in ({"data": data}, {"groups": data["groups"], "data": {"description": "Example"}}):
                with self.subTest(stamp=stamp, envelope=envelope):
                    raw = json.dumps({**status, **envelope})
                    groups = quota._parse_quota_payload(raw, method="usage_subcommand", exit_code=0)
                    first, second = groups[0]["buckets"]
                    self.assertEqual(first["reset_time"], "2026-12-08T01:00:00+00:00")
                    self.assertIsNone(second["reset_time"])
                    with self.assertRaisesRegex(AgyError, "QUOTA_FORMAT"):
                        quota._groups(raw, exit_code=0)

    def test_rejects_unknown_or_invalid_payload_values(self):
        def parse(payload, exit_code=0):
            return quota._parse_quota_payload(
                json.dumps(payload), method="usage_subcommand", exit_code=exit_code
            )

        for field, values in (
            ("remaining_fraction", [None, 2, -1, True, "0.1", float("nan"), float("inf"), float("-inf")]),
            ("reset_time", [True, 0, "yesterday", "2026-12-06T09:00:00", "2026-02-30T09:00:00Z"]),
            ("id", ["", "private:detail"]),
        ):
            for value in values:
                data = json.loads(OFFICIAL_SAMPLE.read_bytes())
                data["command"]["data"]["groups"][0]["buckets"][0][field] = value
                with self.subTest(field=field, value=value), self.assertRaisesRegex(AgyError, "QUOTA_FORMAT"):
                    parse(data)
        for missing in ("id", "name", "window", "remaining_fraction"):
            data = json.loads(OFFICIAL_SAMPLE.read_bytes())
            del data["command"]["data"]["groups"][0]["buckets"][0][missing]
            with self.subTest(missing=missing), self.assertRaisesRegex(AgyError, "QUOTA_FORMAT"):
                parse(data)

        data = json.loads(OFFICIAL_SAMPLE.read_bytes())
        for field, values in (
            ("status", [None, 0, "queued", "failed"]),
            ("num_turns", [None, True, False, 1, 0.0, "0"]),
            ("command", [None, {"name": "other", "data": {"groups": []}}, {"name": "usage", "data": {}}]),
        ):
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaisesRegex(AgyError, "QUOTA_FORMAT"):
                    parse({**data, field: value})
        for rc in (None, 1, False, "0"):
            with self.subTest(rc=rc), self.assertRaisesRegex(AgyError, "QUOTA_FORMAT"):
                parse(data, rc)
        data.pop("status")
        with self.assertRaisesRegex(AgyError, "QUOTA_FORMAT"):
            parse(data)
        with self.assertRaisesRegex(AgyError, "QUOTA_FORMAT"):
            quota._groups(b"not json", exit_code=0)

    def test_accepts_omitted_reset_time_from_v1527_usage_buckets(self):
        payload = json.loads(OFFICIAL_SAMPLE.read_bytes())
        buckets = payload["command"]["data"]["groups"][0]["buckets"]
        del buckets[1]["reset_time"]
        parsed = quota._parse_quota_payload(
            json.dumps(payload), method="usage_subcommand", exit_code=0
        )
        self.assertEqual(parsed[0]["buckets"][0]["reset_time"], "2026-12-08T01:00:00+00:00")
        self.assertIsNone(parsed[0]["buckets"][1]["reset_time"])

        # Also accept omitted reset_time when remaining_fraction < 1 or in direct envelopes.
        direct = {
            "status": "SUCCESS",
            "num_turns": 0,
            "groups": [
                {
                    "name": "Example Models",
                    "description": "Models within this group: Example Pro",
                    "buckets": [
                        {
                            "id": "example-weekly",
                            "name": "Weekly Limit Remaining",
                            "window": "weekly",
                            "remaining_fraction": 0.5,
                        },
                        {
                            "id": "example-5h",
                            "name": "Five Hour Limit Remaining",
                            "window": "5h",
                            "remaining_fraction": 1,
                        },
                    ],
                }
            ],
        }
        parsed_direct = quota._parse_quota_payload(
            json.dumps(direct), method="usage_subcommand", exit_code=0
        )
        self.assertEqual([b["reset_time"] for b in parsed_direct[0]["buckets"]], [None, None])

    def test_sign_in_prompt_without_please_is_auth_on_failed_exit(self):
        with self.assertRaises(AgyError) as caught:
            quota._parse_quota_payload(
                b"", method="usage_subcommand", exit_code=1,
                stderr="Launch the CLI interactively to sign in. FAKE-PRIVATE",
            )
        self.assertEqual((caught.exception.code, caught.exception.exit_code), ("AUTH", 1))
        self.assertNotIn("FAKE-PRIVATE", str(caught.exception))

    async def test_cold_get_manual_refresh_cache_failure_and_login_switch(self):
        cold = self.service.snapshot()
        self.assertIsNone(cold["fetched_at"])
        self.assertEqual(cold["query_method"], "unknown")
        self.assertFalse(cold["auto_refresh_supported"])
        self.assertEqual(cold["retry_mode"], "none")
        self.assertIsNone(cold["retry_after_seconds"])
        self.query.assert_not_awaited()
        result = await self.service.refresh()
        await self.service.refresh()
        self.query.assert_awaited_once()
        self.assertFalse(result["stale"])
        self.assertEqual(result["query_method"], "legacy_slash_usage")
        self.assertFalse(result["auto_refresh_supported"])
        self.assertEqual(result["cache_ttl_seconds"], 60)
        self.service.updated -= 61
        self.assertTrue(self.service.snapshot()["stale"])
        self.query.side_effect = AgyError("UPSTREAM", "PRIVATE_ERROR")
        failed = await self.service.refresh()
        self.assertEqual(failed["groups"], self.groups)
        self.assertTrue(failed["stale"])
        self.assertNotIn("PRIVATE_ERROR", str(failed))
        self.environment.return_value = (("replaced",), True)
        self.assertEqual(self.service.snapshot()["groups"], [])
        self.assertNotEqual(self.service.snapshot()["login_env"], result["login_env"])
        self.query.side_effect = None
        await self.service.refresh()
        self.query.side_effect = AgyError("AUTH", "PRIVATE_URL")
        logged_out = await self.service.refresh(force=True)
        self.assertEqual(logged_out["groups"], [])
        self.assertEqual(logged_out["error"]["code"], "AUTH")

    async def test_coalesces_refresh_and_cancellation_is_per_waiter(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def query(*args):
            started.set()
            await release.wait()
            return self.groups
        self.query.side_effect = query
        a = asyncio.create_task(self.service.refresh())
        await started.wait()
        b = asyncio.create_task(self.service.refresh(force=True))
        a.cancel()
        await asyncio.gather(a, return_exceptions=True)
        release.set()
        self.assertEqual((await b)["groups"], self.groups)
        self.query.assert_awaited_once()

    async def test_close_reports_closed_to_active_refresh_waiter(self):
        started = asyncio.Event()

        async def query(*args):
            started.set()
            await asyncio.Event().wait()

        self.query.side_effect = query
        waiter = asyncio.create_task(self.service.refresh())
        await started.wait()
        await self.service.close()
        with self.assertRaisesRegex(AgyError, "CLOSED"):
            await waiter

    async def test_account_change_inflight_and_unobservable_keyring(self):
        async def switch(*_):
            self.environment.return_value = (("new",), True)
            return self.groups
        self.query.side_effect = switch
        result = await self.service.refresh()
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["error"]["code"], "ENV_CHANGED")
        self.assertEqual(result["retry_mode"], "manual")
        self.environment.return_value = (("keyring",), False)
        self.query.side_effect = None
        self.assertEqual((await self.service.refresh())["groups"], self.groups)
        self.assertEqual(self.service.snapshot()["groups"], [])
        self.assertIsNone(self.service.snapshot()["fetched_at"])

    async def test_unobservable_environment_retains_backoff_without_account_data(self):
        self.environment.return_value = (("keyring",), False)
        self.version.return_value = "1.5.25"
        clock = self.enterContext(patch.object(quota, "time"))
        now = 100.0
        clock.monotonic.side_effect = lambda: now
        self.query.side_effect = AgyError("NETWORK", "FAKE-PRIVATE")

        await self.service.refresh()
        for remaining in (60, 1):
            now = 160.0 - remaining
            blocked = await self.service.refresh()
            self.assertEqual(blocked["retry_mode"], "cooldown")
            self.assertEqual(blocked["retry_after_seconds"], remaining)
            self.assertEqual(blocked["consecutive_failures"], 1)
            self.assertEqual(blocked["groups"], [])
            self.assertIsNone(blocked["fetched_at"])
            self.query.assert_awaited_once()

        now = 160.0
        self.assertEqual(self.service.snapshot()["retry_after_seconds"], 0)
        failed = await self.service.refresh()
        self.assertEqual(failed["retry_after_seconds"], 120)
        self.assertEqual(failed["consecutive_failures"], 2)
        self.assertEqual(self.query.await_count, 2)

        self.query.side_effect = None
        self.environment.return_value = (("different-keyring-context",), False)
        self.assertEqual((await self.service.refresh())["groups"], self.groups)
        self.assertEqual(self.query.await_count, 3)
        snapshot = self.service.snapshot()
        self.assertEqual(snapshot["retry_mode"], "none")
        self.assertEqual(snapshot["consecutive_failures"], 0)
        self.assertEqual(snapshot["groups"], [])
        self.assertIsNone(snapshot["fetched_at"])

    async def test_unknown_old_cli_does_not_run_slash_command(self):
        for version in ("1.5.16", "unknown"):
            with self.subTest(version=version):
                self.binary.write_bytes(version.encode())
                self.version.return_value = version
                data = await self.service.refresh(force=True)
                self.assertEqual(data["error"]["code"], "UNSUPPORTED")
                self.assertEqual(data["capability"], "unsupported")
                self.assertEqual(data["query_method"], "unsupported")
                self.assertFalse(data["auto_refresh_supported"])
                self.assertEqual(data["retry_mode"], "manual")
                self.assertEqual(await self.service.refresh(force=True), data)
        self.query.assert_not_awaited()
        self.assertEqual(self.version.await_count, 2)

    async def test_restrictions_require_manual_refresh(self):
        for reason, code in (("Verification Required", "AUTH"), ("Account suspended", "POLICY"),
                             ("User location is not supported", "REGION")):
            self.query.reset_mock()
            self.query.side_effect = quota._query_error(reason, "", "QUOTA_FAILED", 1)
            result = await self.service.refresh(force=True)
            self.assertEqual(result["error"]["code"], code)
            self.assertEqual(result["retry_mode"], "manual")
            await self.service.refresh()
            self.query.assert_awaited_once()

    async def test_automatic_failure_cooldown_and_manual_retry(self):
        self.query.side_effect = AgyError("AUTH", "private")
        first = await self.service.refresh()
        self.assertEqual(await self.service.refresh(), first)
        self.query.assert_awaited_once()
        self.query.side_effect = None
        self.assertEqual((await self.service.refresh(force=True))["groups"], self.groups)
        self.assertEqual(self.query.await_count, 2)

    async def test_official_command_accepts_noisy_success_and_then_clears_on_sign_in_error(self):
        self.version.return_value = "agy version v1.5.25"
        self.service.settings = Settings(proxy_mode="direct")
        self.service.logger = Mock()
        self.query.side_effect = self.usage
        noise = "permission denied writing crash report\nListExperiments: not logged in"
        outputs = iter((
            (OFFICIAL_SAMPLE.read_text(encoding="utf-8"), noise, 0),
            ("", SIGN_IN_ERROR + " FAKE-PRIVATE", 1),
        ))
        directories = []

        async def launch(argv, cwd, env):
            self.assertEqual(argv, [str(self.binary), "usage", "--json"])
            self.assertTrue(cwd.is_dir())
            self.assertNotIn("HTTP_PROXY", env)
            directories.append(cwd)
            out, err, rc = next(outputs)
            script = f"import sys; print({out!r}, end=''); print({err!r}, file=sys.stderr); sys.exit({rc})"
            return await spawn([sys.executable, "-c", script], cwd, env=env)

        with patch.object(quota, "spawn", AsyncMock(side_effect=launch)) as child, patch.dict(
            os.environ, {"HTTP_PROXY": "http://proxy.invalid:8080"}
        ):
            success = await self.service.refresh()
            self.assertIsNone(success["error"])
            self.assertEqual(success["cli_version"], "1.5.25")
            self.assertEqual(success["query_method"], "usage_subcommand")
            self.assertTrue(success["auto_refresh_supported"])
            self.assertEqual(success["groups"][0]["models_shared"], ["Example Pro", "Example Flash"])

            failed = await self.service.refresh(force=True)
            self.assertEqual(failed["error"]["code"], "AUTH")
            self.assertEqual(failed["groups"], [])
            self.assertIsNone(failed["fetched_at"])
            self.assertEqual(failed["cli_version"], "1.5.25")
            self.assertEqual(failed["query_method"], "usage_subcommand")
            self.assertEqual(failed["capability"], "supported")
            self.assertTrue(failed["auto_refresh_supported"])
            self.assertEqual(failed["retry_mode"], "manual")
            self.assertIsNone(failed["retry_after_seconds"])
            self.assertEqual(await self.service.refresh(), failed)
            self.assertEqual(os.environ["HTTP_PROXY"], "http://proxy.invalid:8080")
        self.version.assert_awaited_once()
        self.assertEqual(child.await_count, 2)
        self.assertTrue(all(not directory.exists() for directory in directories))
        log = str(self.service.logger.mock_calls)
        self.assertIn("method=usage_subcommand", log)
        self.assertIn("exit_code=1", log)
        self.assertNotIn("FAKE-PRIVATE", log)
        self.assertNotIn("FAKE-PRIVATE", str(failed))

    async def test_official_subcommand_rejection_is_manual_and_never_falls_back(self):
        self.version.return_value = "1.5.22"
        self.query.side_effect = self.usage
        for marker in quota.UNSUPPORTED_MARKERS:
            async def launch(argv, cwd, env):
                self.assertEqual(argv, [str(self.binary), "usage", "--json"])
                script = f"import sys; print({marker!r} + '\\n' + 'x' * 5000, file=sys.stderr); sys.exit(2)"
                return await spawn([sys.executable, "-c", script], cwd, env=env)

            with self.subTest(marker=marker), patch.object(quota, "spawn", AsyncMock(side_effect=launch)) as child:
                failed = await self.service.refresh(force=True)
                self.assertEqual(failed["error"]["code"], "UNSUPPORTED")
                self.assertEqual(failed["capability"], "unsupported")
                self.assertEqual(failed["query_method"], "unsupported")
                self.assertFalse(failed["auto_refresh_supported"])
                self.assertEqual(failed["retry_mode"], "manual")
                self.assertEqual(await self.service.refresh(), failed)
                child.assert_awaited_once()
        self.version.assert_awaited_once()

    async def test_manual_install_and_permission_errors_do_not_auto_retry(self):
        for failure, code in (
            (AgyError("COMMAND_NOT_FOUND", "FAKE-PRIVATE"), "NOT_INSTALLED"),
            (PermissionError("FAKE-PRIVATE"), "PERMISSION"),
        ):
            self.service.invalidate()
            with self.subTest(code=code), patch.object(quota, "resolve_binary", side_effect=failure) as resolve:
                failed = await self.service.refresh()
                self.assertEqual(failed["error"]["code"], code)
                self.assertEqual(failed["retry_mode"], "manual")
                self.assertIsNone(failed["retry_after_seconds"])
                self.assertEqual(await self.service.refresh(), failed)
                self.assertNotIn("FAKE-PRIVATE", str(failed))
                resolve.assert_called_once_with(self.service.settings)
        self.query.assert_not_awaited()

    async def test_transient_cooldown_doubles_to_cap_and_resets_on_success(self):
        self.version.return_value = "1.5.22"
        clock = self.enterContext(patch.object(quota, "time"))
        now = 100.0
        clock.monotonic.side_effect = lambda: now
        self.query.side_effect = AgyError("NETWORK", "FAKE-PRIVATE")
        for failures, delay in enumerate((60, 120, 240, 300, 300), 1):
            failed = await self.service.refresh()
            self.assertEqual(failed["error"]["code"], "NETWORK")
            self.assertEqual(failed["query_method"], "usage_subcommand")
            self.assertTrue(failed["auto_refresh_supported"])
            self.assertEqual(failed["consecutive_failures"], failures)
            self.assertEqual(failed["retry_mode"], "cooldown")
            self.assertEqual(failed["retry_after_seconds"], delay)
            now += delay - 0.25
            self.assertEqual((await self.service.refresh())["retry_after_seconds"], 1)
            self.assertEqual(self.query.await_count, failures)
            now += 0.25
            self.assertEqual(self.service.snapshot()["retry_after_seconds"], 0)

        self.query.side_effect = None
        ok = await self.service.refresh()
        self.assertEqual(ok["consecutive_failures"], 0)
        self.assertEqual(ok["retry_mode"], "none")
        self.assertIsNone(ok["retry_after_seconds"])
        self.version.assert_awaited_once()

    async def test_reset_crossing_marks_snapshot_stale_once_and_respects_cooldown(self):
        self.version.return_value = "1.5.25"
        clock = self.enterContext(patch.object(quota, "datetime", wraps=datetime))
        monotonic = self.enterContext(patch.object(quota, "time")).monotonic
        monotonic.return_value = 100.0
        t0 = datetime(2026, 12, 5, 10, tzinfo=timezone.utc)
        reset = t0 + timedelta(seconds=10)
        self.groups[0]["buckets"][0]["reset_time"] = reset.isoformat()
        self.query.return_value = self.groups[:1]
        clock.now.return_value = t0
        self.assertFalse((await self.service.refresh())["stale"])

        clock.now.return_value = reset
        self.assertTrue(self.service.snapshot()["stale"])
        self.query.side_effect = AgyError("QUOTA_FAILED", "FAKE-PRIVATE")
        failed = await self.service.refresh()
        self.assertEqual(failed["retry_mode"], "cooldown")
        self.assertEqual(await self.service.refresh(), failed)
        self.assertEqual(self.query.await_count, 2)

        self.query.side_effect = None
        monotonic.return_value += quota.RETRY_COOLDOWN_SECONDS
        self.assertEqual(self.service.snapshot()["retry_after_seconds"], 0)
        refreshed = await self.service.refresh()
        self.assertEqual(refreshed["fetched_at"], reset.isoformat())
        self.assertFalse(refreshed["stale"])
        clock.now.return_value = reset + timedelta(seconds=1)
        self.assertEqual(await self.service.refresh(), refreshed)
        self.assertEqual(self.query.await_count, 3)

    async def test_total_timeout_reaps_official_process_and_cleans_tempdir(self):
        self.version.return_value = "1.5.22"
        self.query.side_effect = self.usage
        deadline = asyncio.timeout(None)
        processes = []

        async def launch(argv, cwd, env):
            self.assertEqual(argv, [str(self.binary), "usage", "--json"])
            proc = await spawn([sys.executable, "-c", "import time; time.sleep(60)"], cwd, env=env)
            processes.append((cwd, proc))
            # Trigger the service's 30s deadline once the child is running.
            deadline.reschedule(asyncio.get_running_loop().time())
            return proc

        with (
            patch.object(quota.asyncio, "timeout", return_value=deadline) as timeout,
            patch.object(quota, "spawn", AsyncMock(side_effect=launch)) as child,
            patch.object(quota, "stop_process", AsyncMock(wraps=quota.stop_process)) as stop,
        ):
            failed = await asyncio.wait_for(self.service.refresh(), 5)
            timeout.assert_called_once_with(30)
        child.assert_awaited_once()
        [(cwd, proc)] = processes
        stop.assert_awaited_once_with(proc)
        self.assertIsNotNone(proc.returncode)
        self.assertFalse(cwd.exists())
        self.assertEqual(failed["error"]["code"], "TIMEOUT")
        self.assertEqual(failed["query_method"], "usage_subcommand")
        self.assertEqual(failed["capability"], "supported")

    async def test_refresh_transport_error_does_not_clear_snapshot_or_require_manual_retry(self):
        await self.service.refresh()
        self.query.side_effect = remote_error("credential refresh: UNEXPECTED_EOF_WHILE_READING FAKE-PRIVATE")
        failed = await self.service.refresh(force=True)
        self.assertEqual(failed["error"]["code"], "TLS")
        self.assertEqual(failed["groups"], self.groups)
        self.assertTrue(failed["stale"])
        self.assertNotIn("FAKE-PRIVATE", str(failed))
        self.assertEqual(await self.service.refresh(), failed)
        self.service.retry_after -= quota.RETRY_COOLDOWN_SECONDS + 1
        self.query.side_effect = None
        self.assertFalse((await self.service.refresh())["stale"])
        self.assertEqual(self.query.await_count, 3)

    async def test_version_cache_detects_an_atomic_binary_replacement(self):
        replacement = self.binary.with_name("incoming")
        self.binary.write_bytes(b"v1")
        replacement.write_bytes(b"v2")
        stamp = self.binary.stat()
        os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.version.side_effect = ["1.5.17", "1.5.25"]
        old = await self.service.refresh()
        self.assertEqual((await self.service.refresh(force=True))["cli_version"], "1.5.17")
        replacement.replace(self.binary)
        status = self.service.snapshot()
        self.assertGreater(status["cli_revision"], old["cli_revision"])
        self.assertEqual(status["login_env"], old["login_env"])
        self.assertEqual(status["groups"], [])
        self.assertEqual(status["query_method"], "unknown")
        self.assertEqual(self.query.await_count, 2)
        new = await self.service.refresh()
        self.assertEqual(new["cli_version"], "1.5.25")
        self.assertEqual(new["query_method"], "usage_subcommand")
        self.assertTrue(new["auto_refresh_supported"])
        self.assertEqual(self.version.await_count, 2)

    async def test_replacement_clears_unsupported_cooldown_without_manual_refresh(self):
        self.version.side_effect = ["1.5.2", "1.5.21"]
        self.assertEqual((await self.service.refresh())["error"]["code"], "UNSUPPORTED")
        self.query.assert_not_awaited()
        self.binary.write_bytes(b"upgraded")
        self.assertEqual((await self.service.refresh())["groups"], self.groups)
        self.query.assert_awaited_once()

    async def test_replacement_during_version_probe_never_dispatches_usage(self):
        async def replace(*args, **kwargs):
            self.binary.write_bytes(b"changed")
            return "1.5.21"

        self.version.side_effect = replace
        data = await self.service.refresh()
        self.assertEqual(data["error"]["code"], "CLI_CHANGED")
        self.query.assert_not_awaited()

    async def test_aba_replacement_during_version_probe_cannot_cache_a_legacy_version(self):
        original = (str(self.binary), "original")
        current = original

        async def replace_and_restore(*args, **kwargs):
            nonlocal current
            current = (str(self.binary), "replacement")
            self.service.snapshot()
            current = original
            self.service.snapshot()
            return "1.5.21"

        with patch.object(quota, "configured_binary_identity", side_effect=lambda _settings: current):
            self.version.side_effect = replace_and_restore
            failed = await self.service.refresh()
            self.assertEqual(failed["error"]["code"], "CLI_CHANGED")
            self.assertIsNone(self.service.version_cache)
            self.query.assert_not_awaited()

            self.version.side_effect = None
            self.version.return_value = "1.5.25"
            fresh = await self.service.refresh()
            self.assertEqual(fresh["query_method"], "usage_subcommand")
            self.assertEqual(self.version.await_count, 2)

    async def test_replacement_during_usage_discards_inflight_result(self):
        async def replace(*args):
            self.binary.write_bytes(b"changed")
            return self.groups

        self.query.side_effect = replace
        data = await self.service.refresh()
        self.assertEqual(data["error"]["code"], "CLI_CHANGED")
        self.assertEqual(data["groups"], [])
        self.assertEqual(self.service.snapshot()["capability"], "unknown")

    async def test_aba_replacement_during_usage_reports_cli_changed(self):
        current = ("cli-a",)

        async def aba_usage(*args):
            nonlocal current
            current = ("cli-b",)
            self.service.snapshot()
            current = ("cli-a",)
            self.service.snapshot()
            return self.groups

        with (
            patch.object(quota, "configured_binary_identity", side_effect=lambda _s: current),
            patch.object(quota, "resolve_binary", return_value="cli-a"),
        ):
            self.query.side_effect = aba_usage
            data = await self.service.refresh(force=True)
        self.assertEqual(data["error"]["code"], "CLI_CHANGED")
        self.assertEqual(data["groups"], [])

    def test_failed_usage_payload_preserves_specific_diagnostics(self):
        for reason, code in (
            ("credential refresh: UNEXPECTED_EOF_WHILE_READING", "TLS"),
            ("credential refresh: ECONNRESET", "NETWORK"),
            ("authentication failed: context deadline exceeded", "TIMEOUT"),
            ("credential refresh: invalid_grant", "AUTH"),
            ("credential helper failed", "QUOTA_FAILED"),
        ):
            with self.subTest(code=code), self.assertRaises(AgyError) as caught:
                quota._groups(json.dumps({"status": "failed", "error": reason + " FAKE-PRIVATE"}), exit_code=1)
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn("FAKE-PRIVATE", str(caught.exception))

    async def test_transient_failure_expires_and_environment_change_clears_definite_error(self):
        self.query.side_effect = AgyError("QUOTA_FAILED", "private")
        failed = await self.service.refresh()
        self.assertEqual(await self.service.refresh(), failed)
        self.query.assert_awaited_once()
        self.service.retry_after -= 61
        self.query.side_effect = None
        self.assertFalse((await self.service.refresh())["stale"])
        self.assertEqual(self.query.await_count, 2)

        self.binary.write_bytes(b"older")
        self.version.return_value = "1.5.2"
        unsupported = await self.service.refresh(force=True)
        self.assertEqual(unsupported["error"]["code"], "UNSUPPORTED")
        self.service.retry_after -= 61
        self.assertEqual(await self.service.refresh(), unsupported)
        self.assertEqual(self.version.await_count, 2)
        self.environment.return_value = (("new login",), True)
        self.binary.write_bytes(b"updated version")
        self.version.return_value = "1.5.17"
        self.assertEqual((await self.service.refresh())["groups"], self.groups)
        self.assertEqual(self.version.await_count, 3)

    async def test_unobservable_auth_keeps_manual_lock_without_bumping_env_revision(self):
        self.environment.return_value = (("unauth-home",), False)
        self.version.return_value = "1.5.25"
        self.query.side_effect = AgyError("AUTH", "PRIVATE")
        before_rev = self.service.snapshot()["env_revision"]
        first = await self.service.refresh()
        self.assertEqual(first["error"]["code"], "AUTH")
        self.assertEqual(first["retry_mode"], "manual")
        self.assertEqual(self.service.snapshot()["env_revision"], before_rev)
        self.assertEqual(self.service.snapshot()["retry_mode"], "manual")
        self.assertEqual(self.service.snapshot()["groups"], [])
        self.assertEqual(await self.service.refresh(), self.service.snapshot())
        self.query.assert_awaited_once()

    async def test_login_started_during_version_probe_blocks_usage_spawn(self):
        login_busy = False
        service = quota.QuotaService(Settings(), is_login_busy=lambda: login_busy)
        self.addAsyncCleanup(service.close)

        async def start_login(*args, **kwargs):
            nonlocal login_busy
            login_busy = True
            return "1.5.25"

        with patch.object(quota, "capture", AsyncMock(side_effect=start_login)):
            result = await service.refresh()
        self.assertEqual(result["error"]["code"], "ENV_CHANGED")
        self.assertEqual(result["groups"], [])
        self.query.assert_not_awaited()

    def test_malformed_zero_exit_stdout_with_explicit_sign_in_stderr_is_auth(self):
        with self.assertRaises(AgyError) as caught:
            quota._parse_quota_payload(
                b"not json at all",
                method="usage_subcommand",
                stderr="Error: Please sign in to view account usage.",
                exit_code=0,
            )
        self.assertEqual(caught.exception.code, "AUTH")

        for stderr in ("oauth token rejected: invalid_grant", "HTTP 401 Unauthorized"):
            with self.subTest(stderr=stderr), self.assertRaises(AgyError) as err:
                quota._parse_quota_payload(
                    b"not json at all",
                    method="usage_subcommand",
                    stderr=stderr,
                    exit_code=1,
                )
            self.assertEqual(err.exception.code, "AUTH")

    async def test_invalidate_with_cancel_task_reaps_inflight_and_reports_env_changed(self):
        self.version.return_value = "1.5.25"
        started = asyncio.Event()
        cleaned = []
        self.query.side_effect = self.usage

        async def slow_launch(argv, cwd, env):
            proc = await spawn([sys.executable, "-c", "import time; time.sleep(60)"], cwd, env=env)
            cleaned.append(proc)
            started.set()
            return proc

        with patch.object(quota, "spawn", AsyncMock(side_effect=slow_launch)):
            waiter = asyncio.create_task(self.service.refresh())
            await started.wait()
            self.service.invalidate(cancel_task=True)
            result = await asyncio.wait_for(waiter, 5)
        self.assertEqual(result["error"]["code"], "ENV_CHANGED")
        self.assertEqual(result["retry_mode"], "manual")
        self.assertIsNotNone(cleaned[0].returncode)

    async def test_usage_rechecks_binary_identity_immediately_around_spawn(self):
        self.version.return_value = "1.5.25"
        self.query.side_effect = self.usage
        orig = quota.binary_identity(str(self.binary))
        identities = iter([orig, ("swapped",)])
        procs = []

        async def launch(argv, cwd, env):
            proc = await spawn([sys.executable, "-c", "import time; time.sleep(10)"], cwd, env=env)
            procs.append(proc)
            return proc

        with (
            patch.object(quota, "binary_identity", side_effect=lambda _b: next(identities, ("swapped",))),
            patch.object(quota, "spawn", AsyncMock(side_effect=launch)),
        ):
            failed = await self.service.refresh()
        self.assertEqual(failed["error"]["code"], "CLI_CHANGED")
        self.assertEqual(len(procs), 1)
        self.assertIsNotNone(procs[0].returncode)


class QuotaChildTests(unittest.IsolatedAsyncioTestCase):
    async def child(self, script):
        with tempfile.TemporaryDirectory() as tmp:
            proc = None
            async def launch(argv, cwd, env):
                nonlocal proc
                self.assertEqual(argv, ["agy", "-p", "/usage", "--output-format", "json"])
                proc = await spawn([sys.executable, "-c", script], cwd, env=env)
                return proc
            with patch.object(quota, "spawn", launch):
                try:
                    return await quota._usage("agy", {}, Path(tmp))
                finally:
                    self.assertIsNotNone(proc.returncode)

    async def test_stdin_closed_and_bounded_stdout(self):
        script = "import sys; assert sys.stdin.read() == ''; print(" + repr(SAMPLE.read_text()) + ")"
        self.assertEqual(len(await self.child(script)), 2)
        with self.assertRaisesRegex(AgyError, "QUOTA_FORMAT"):
            await self.child("print('x' * 300000)")

    async def test_login_and_timeout_reap_child_without_echoing_stderr(self):
        with self.assertRaises(AgyError) as caught:
            await self.child("import sys,time; print('authorization code private_marker', file=sys.stderr); time.sleep(10)")
        self.assertEqual(caught.exception.code, "AUTH")
        self.assertNotIn("private_marker", str(caught.exception))
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(0.3):
                await self.child("import time; time.sleep(10)")

    async def test_terminal_stderr_distinguishes_refresh_from_real_auth_rejection(self):
        for status in (0, 17):
            for message, expected in (
                ("authentication failed to refresh credential\n[SSL: UNEXPECTED_EOF_WHILE_READING]", "TLS"),
                ("authentication failed: invalid_grant", "AUTH"),
            ):
                script = f"import sys; print({message + ' FAKE-PRIVATE'!r}, file=sys.stderr); sys.exit({status})"
                with self.subTest(status=status, expected=expected), self.assertRaises(AgyError) as caught:
                    await self.child(script)
                self.assertEqual((caught.exception.code, caught.exception.exit_code), (expected, status))
                self.assertNotIn("FAKE-PRIVATE", str(caught.exception))

    async def test_terminal_json_and_stderr_agree_independently_of_exit_code(self):
        for status in (0, 17):
            for reason, expected in (("authentication failed", "TLS"), ("invalid_grant", "AUTH")):
                payload = json.dumps({"status": "error", "error": reason + " FAKE-PRIVATE"})
                script = (
                    f"import sys; print({payload!r}); "
                    "print('credential: UNEXPECTED_EOF_WHILE_READING FAKE-PRIVATE', file=sys.stderr); "
                    f"sys.exit({status})"
                )
                with self.subTest(status=status, expected=expected), self.assertRaises(AgyError) as caught:
                    await self.child(script)
                self.assertEqual((caught.exception.code, caught.exception.exit_code), (expected, status))
                self.assertNotIn("FAKE-PRIVATE", str(caught.exception))
