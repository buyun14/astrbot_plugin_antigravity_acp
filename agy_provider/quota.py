"""On-demand official CLI quota queries. Keep only projected quota fields in memory."""

import asyncio
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import stat
import time
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .errors import AUTH_HINT, AgyError, classified_error, remote_error
from .process import (
    binary_identity, build_child_env, capture, cli_changed, cli_version,
    configured_binary_identity, resolve_binary, spawn, stop_process,
)

LEGACY_QUOTA_MIN_VERSION = (1, 5, 17)
OFFICIAL_QUOTA_MIN_VERSION = (1, 5, 22)
CACHE_TTL_SECONDS = 60
_WINDOWS_KEYRING = "windows-keyring"
_WINDOWS_PROFILE_VARS = ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH", "HOME")
RETRY_COOLDOWN_SECONDS = 60
MAX_RETRY_COOLDOWN_SECONDS = 300
MANUAL_RETRY_ERRORS = {"AUTH", "POLICY", "REGION", "NOT_INSTALLED", "PERMISSION", "UNSUPPORTED"}
MANUAL_RETRY_CODES = MANUAL_RETRY_ERRORS | {"ENV_CHANGED", "CLI_CHANGED"}
CONNECTION_ERRORS = {"PROXY", "PROXY_AUTH", "NETWORK", "TLS"}
QUERY_DIAGNOSTICS = CONNECTION_ERRORS | {"TIMEOUT", "AUTH", "POLICY", "REGION"}
UNSUPPORTED_MARKERS = ("flags provided but not defined", "unknown command", "unknown flag")
EXPLICIT_SIGN_IN_MARKERS = (
    "accounts.google.com/o/oauth2/auth?",
    "accounts.google.com/o/oauth2/v2/auth?",
    "authorization code",
    "sign in to continue",
)


def _has_explicit_sign_in(text):
    lowered = text.lower()
    return (
        "please sign in" in lowered
        or ("launch the cli" in lowered and "sign in" in lowered)
        or any(marker in lowered for marker in EXPLICIT_SIGN_IN_MARKERS)
    )

MESSAGES = {
    **{code: classified_error(code).public_message for code in CONNECTION_ERRORS | {"POLICY", "REGION"}},
    "AUTH": AUTH_HINT,
    "TIMEOUT": "额度查询超时。",
    "NOT_INSTALLED": "未找到配置的 AGY CLI。",
    "PERMISSION": "无法执行 AGY CLI，请在环境与认证页重新检测并检查权限。",
    "UNSUPPORTED": "此 CLI 未确认支持无生成的额度查询。",
    "QUOTA_FORMAT": "CLI 返回的额度格式无法识别。",
    "QUOTA_FAILED": "官方 CLI 未能完成额度查询。",
    "ENV_CHANGED": "登录环境已变化，请重新查询。",
    "CLI_CHANGED": "CLI 文件已变化，请重新查询。",
}


def _version_tuple(version):
    normalized = cli_version(version)
    return tuple(map(int, normalized.split("."))) if normalized else None


def _select_query_method(version):
    parsed = _version_tuple(version)
    if parsed is None or parsed < LEGACY_QUOTA_MIN_VERSION:
        return None
    if parsed >= OFFICIAL_QUOTA_MIN_VERSION:
        return "usage_subcommand"
    return "legacy_slash_usage"


def _label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w ()+.,/–-]{1,200}", value):
        raise ValueError
    return value


def _query_error(reason, stderr, default, exit_code):
    diagnostic = f"{reason[:4096]}\n{stderr}".lower()
    if any(marker in diagnostic for marker in UNSUPPORTED_MARKERS):
        return AgyError("UNSUPPORTED", MESSAGES["UNSUPPORTED"], exit_code=exit_code)
    if _has_explicit_sign_in(diagnostic):
        return AgyError("AUTH", MESSAGES["AUTH"], exit_code=exit_code)
    detail = remote_error(diagnostic, strict_auth=True)
    if detail.code in QUERY_DIAGNOSTICS:
        detail.exit_code = exit_code
        return detail
    return AgyError(default, MESSAGES[default], exit_code=exit_code)


def _groups(raw, *, stderr="", exit_code=None):
    return _parse_quota_payload(raw, stderr=stderr, exit_code=exit_code)


def _parse_quota_payload(raw, *, method="legacy_slash_usage", stderr="", exit_code=None):
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        payload = None
    status = payload.get("status") if isinstance(payload, dict) else None
    status = status.lower() if isinstance(status, str) else None

    if type(exit_code) is int and exit_code != 0:
        if isinstance(payload, dict):
            reason = str(payload.get("error", ""))
        else:
            tail = raw[-4096:] if isinstance(raw, (str, bytes, bytearray)) else ""
            reason = tail if isinstance(tail, str) else tail.decode("utf-8", "replace")
        default = "QUOTA_FAILED" if payload is None or status in {"error", "failed"} else "QUOTA_FORMAT"
        raise _query_error(reason, stderr, default, exit_code)
    if status in {"error", "failed"}:
        raise _query_error(str(payload.get("error", "")), stderr, "QUOTA_FORMAT", exit_code)
    if isinstance(raw, (str, bytes, bytearray)) and not raw.strip():
        raise _query_error("", stderr, "QUOTA_FORMAT", exit_code)

    try:
        if status not in {"success", "complete"} or type(exit_code) is not int or exit_code != 0:
            raise ValueError
        if "num_turns" in payload and (type(payload["num_turns"]) is not int or payload["num_turns"] != 0):
            raise ValueError
        if "command" in payload or method != "usage_subcommand":
            command = payload["command"]
            if command["name"] != "usage":
                raise ValueError
            groups = command["data"]["groups"]
        elif "groups" in payload:
            groups = payload["groups"]
        else:
            groups = payload["data"]["groups"]
        if not isinstance(groups, list):
            raise ValueError
        projected = []
        for group in groups:
            models = []
            description = group.get("description")
            prefix = "Models within this group:"
            if isinstance(description, str) and description.startswith(prefix):
                models = [_label(name.strip()) for name in description[len(prefix):].split(",") if name.strip()]
            buckets = []
            if not isinstance(group["buckets"], list):
                raise ValueError
            for row in group["buckets"]:
                fraction = row["remaining_fraction"]
                if type(fraction) not in (int, float) or not math.isfinite(fraction) or not 0 <= fraction <= 1:
                    raise ValueError
                stamp = row.get("reset_time")
                if stamp is None or stamp == "":
                    stamp = None
                else:
                    parsed = datetime.fromisoformat(stamp)
                    if parsed.tzinfo is None:
                        raise ValueError
                    utc = parsed.astimezone(timezone.utc)
                    stamp = None if fraction == 1 and utc == datetime(1970, 1, 1, tzinfo=timezone.utc) else utc.isoformat()
                buckets.append({"id": _label(row["id"]), "name": _label(row["name"]),
                                "window": _label(row["window"]), "remaining_fraction": fraction,
                                "reset_time": stamp})
            projected.append({"name": _label(group["name"]), "models_shared": models, "buckets": buckets})
        return projected
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        if _has_explicit_sign_in(stderr):
            raise AgyError("AUTH", MESSAGES["AUTH"], exit_code=exit_code) from None
        detail = remote_error(stderr, strict_auth=True)
        if detail.code in QUERY_DIAGNOSTICS:
            raise AgyError(
                detail.code,
                MESSAGES.get(detail.code, detail.public_message),
                exit_code=exit_code,
            ) from None
        raise AgyError("QUOTA_FORMAT", MESSAGES["QUOTA_FORMAT"], exit_code=exit_code) from None


async def _usage(binary, env, cwd, method="legacy_slash_usage"):
    if method == "usage_subcommand":
        argv = [binary, "usage", "--json"]
    elif method == "legacy_slash_usage":
        argv = [binary, "-p", "/usage", "--output-format", "json"]
    else:
        raise AgyError("UNSUPPORTED", MESSAGES["UNSUPPORTED"])
    initial_identity = binary_identity(binary)
    proc = await spawn(argv, cwd, env=env)

    async def stdout():
        buf = bytearray()
        while chunk := await proc.stdout.read(8192):
            if len(buf) + len(chunk) > 256 * 1024:
                raise AgyError("QUOTA_FORMAT", MESSAGES["QUOTA_FORMAT"])
            buf.extend(chunk)
        return buf

    async def stderr():
        tail = b""
        unsupported = False
        markers = tuple(marker.encode("ascii") for marker in UNSUPPORTED_MARKERS)
        while chunk := await proc.stderr.read(4096):
            window = tail + chunk.lower()
            unsupported = unsupported or any(marker in window for marker in markers)
            # Older CLI versions can wait for interactive login after printing this prompt.
            if method == "legacy_slash_usage" and any(marker in window for marker in (
                b"accounts.google.com/o/oauth2/auth?",
                b"accounts.google.com/o/oauth2/v2/auth?",
                b"authorization code", b"sign in to continue",
            )):
                detail = remote_error(window.decode("utf-8", "replace"), strict_auth=True)
                if detail.code in QUERY_DIAGNOSTICS:
                    raise detail
                raise AgyError("AUTH", MESSAGES["AUTH"])
            tail = window[-4096:]
        return tail, unsupported

    tasks = []
    try:
        if initial_identity is not None and binary_identity(binary) != initial_identity:
            raise cli_changed()
        tasks = [asyncio.create_task(stdout()), asyncio.create_task(stderr())]
        proc.stdin.close()
        out, (err, unsupported) = await asyncio.gather(*tasks)
        rc = await proc.wait()
        if rc != 0 and unsupported:
            raise AgyError("UNSUPPORTED", MESSAGES["UNSUPPORTED"], exit_code=rc)
        return _parse_quota_payload(out, method=method, stderr=err.decode("utf-8", "replace"), exit_code=rc)
    finally:
        try:
            await stop_process(proc)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def _environment():
    # Metadata changes (including atomic replacement) invalidate even warm data.
    home = Path.home()
    key = (str(home), os.environ.get("XDG_CONFIG_HOME"), os.environ.get("XDG_DATA_HOME"),
           os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
    if os.name == "nt":
        key += tuple(os.environ.get(name) for name in _WINDOWS_PROFILE_VARS)
    try:
        info = (home / ".gemini/antigravity-cli/antigravity-oauth-token").lstat()
        stamp = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_mode)
        observable = stat.S_ISREG(info.st_mode)
    except FileNotFoundError:
        # Windows CLI can use the native keyring. Keep its profile distinct
        # from failed metadata probes, even when the home path is unchanged.
        observable = os.name == "nt"
        stamp = _WINDOWS_KEYRING if observable else None
    except OSError:
        stamp, observable = None, False
    return (*key, stamp), observable


class QuotaService:
    def __init__(self, settings, *, logger=None, is_login_busy=None):
        self.settings = settings
        if logger is None:
            from astrbot.api import logger

        self.logger = logger
        self._is_login_busy = is_login_busy if is_login_busy is not None else (lambda: False)
        self.version_cache = None
        self.cli_identity = None
        self.cli_revision = 0
        self.env_revision = 0
        self.secret = secrets.token_bytes(32)
        self.key = None
        self.task = None
        self.closed = False
        self.generation = 0
        self.invalidate()

    def invalidate(self, *, bump_env=True, cancel_task=False):
        self.generation += 1
        if bump_env:
            self.env_revision += 1
        self.data = {}
        self.updated = None
        self.error = None
        self.retry_after = 0
        self.consecutive_failures = 0
        if cancel_task and self.task is not None and not self.task.done():
            self.task.cancel()

    def _sync(self):
        key, observable = _environment()
        identity = configured_binary_identity(self.settings)
        if self.key != key or self.cli_identity != identity:
            if self.cli_identity != identity:
                self.version_cache = None
                self.cli_revision += 1
            self.key, self.cli_identity = key, identity
            self.invalidate()
        return observable

    def _abort_if_stale_context(self, generation, identity, start_cli_revision):
        self._sync()
        if self.cli_revision != start_cli_revision or configured_binary_identity(self.settings) != identity:
            raise cli_changed()
        if self.closed or self.generation != generation or self._is_login_busy():
            raise AgyError("ENV_CHANGED", MESSAGES["ENV_CHANGED"])

    def _is_stale(self, now):
        if self.error:
            return True
        if self.updated is None:
            return False
        if now - self.updated >= CACHE_TTL_SECONDS:
            return True
        fetched_raw = self.data.get("fetched_at")
        if not fetched_raw:
            return False
        fetched_at = datetime.fromisoformat(fetched_raw)
        now_utc = datetime.now(timezone.utc)
        return any(
            fetched_at < datetime.fromisoformat(bucket["reset_time"]) <= now_utc
            for group in self.data.get("groups", []) for bucket in group["buckets"]
            if bucket["reset_time"] is not None
        )

    def _discard_account_data(self):
        # Preserve CLI capability and the environment's retry state.
        self.updated = None
        self.data.pop("groups", None)
        self.data.pop("fetched_at", None)

    def snapshot(self):
        self._sync()
        env_id = hmac.new(self.secret, repr(self.key).encode(), hashlib.sha256).hexdigest()[:16]
        now = time.monotonic()
        # External keyring switches have no file stamp. Never serve these
        # account fields past the TTL, even during a long retry cooldown.
        if (self.key[-1] == _WINDOWS_KEYRING and self.updated is not None
                and now - self.updated >= CACHE_TTL_SECONDS):
            self._discard_account_data()
        capability = self.data.get("capability", "unknown")
        method = self.data.get("query_method", "unknown")
        retry_mode = "none"
        if self.error:
            retry_mode = "manual" if self.error["code"] in MANUAL_RETRY_CODES else "cooldown"
        return {"schema_version": 1, "source": "official_cli", "login_env": env_id,
                "cli_revision": self.cli_revision,
                "env_revision": self.env_revision,
                "cli_version": None, "groups": [], "fetched_at": None, **self.data,
                "capability": capability, "query_method": method,
                "auto_refresh_supported": method == "usage_subcommand" and capability == "supported",
                "cache_ttl_seconds": CACHE_TTL_SECONDS, "stale": self._is_stale(now),
                "retry_mode": retry_mode,
                "retry_after_seconds": max(0, math.ceil(self.retry_after - now)) if retry_mode == "cooldown" else None,
                "consecutive_failures": self.consecutive_failures,
                "error": self.error}

    async def refresh(self, *, force=False):
        if self.closed:
            raise AgyError("CLOSED", "插件已停用。")
        data = self.snapshot()
        generation = self.generation
        identity = self.cli_identity
        cli_revision = self.cli_revision
        if self.task is None or self.task.done():
            if not force and ((data["fetched_at"] and not data["stale"])
                              or time.monotonic() < self.retry_after):
                return data
            self.task_generation = generation
            self.task = asyncio.create_task(self._refresh(generation, identity, cli_revision))
            self.task.add_done_callback(self._finished)
        same_environment = generation == self.task_generation
        try:
            result, result_generation = await asyncio.shield(self.task)
        except asyncio.CancelledError:
            if not self.closed and not asyncio.current_task().cancelling():
                return self._changed("ENV_CHANGED")
            if not self.closed or asyncio.current_task().cancelling():
                raise
            raise AgyError("CLOSED", "插件已停用。") from None
        if self.closed:
            raise AgyError("CLOSED", "插件已停用。")
        if not same_environment:
            return await self.refresh(force=force)
        self._sync()
        if cli_revision != self.cli_revision or identity != self.cli_identity:
            return self._changed("CLI_CHANGED")
        if result_generation != self.generation:
            return self._changed("ENV_CHANGED")
        return result

    def _finished(self, task):
        if self.task is task:
            self.task = None

    def _changed(self, code):
        return {**self.snapshot(), "stale": True, "groups": [], "fetched_at": None,
                "retry_mode": "manual", "retry_after_seconds": None,
                "error": {"code": code, "message": MESSAGES[code]}}

    async def _cli_version(self, binary, env, key):
        if self.version_cache is not None and self.version_cache[0] == key:
            return self.version_cache[1]
        revision = self.cli_revision
        self.version_cache = None
        version = cli_version(await capture([binary, "--version"], 30, env=env))
        if self.cli_revision != revision or configured_binary_identity(self.settings) != key:
            raise cli_changed()
        if key is not None:
            self.version_cache = (key, version)
        return version

    async def _refresh(self, generation, identity, start_cli_revision):
        version = code = None
        method = None
        started = time.monotonic()
        version_ms = usage_ms = None
        stage = "resolve"
        try:
            async with asyncio.timeout(30):
                binary = resolve_binary(self.settings)
                if identity is None:
                    raise AgyError("UNSUPPORTED", MESSAGES["UNSUPPORTED"])
                if binary != identity[0] or configured_binary_identity(self.settings) != identity:
                    raise cli_changed()
                stage = "version"
                probe_start = time.monotonic()
                try:
                    version = await self._cli_version(
                        binary, build_child_env(self.settings, purpose="probe"), identity,
                    )
                finally:
                    version_ms = round((time.monotonic() - probe_start) * 1000)
                self._abort_if_stale_context(generation, identity, start_cli_revision)
                # Older clients may treat an unknown slash command as a prompt.
                method = _select_query_method(version)
                if method is None:
                    raise AgyError("UNSUPPORTED", MESSAGES["UNSUPPORTED"])
                stage = "tempdir"
                directory = tempfile.TemporaryDirectory(prefix="agy-usage-")
                stage = "usage"
                usage_start = time.monotonic()
                try:
                    self._abort_if_stale_context(generation, identity, start_cli_revision)
                    groups = await _usage(
                        binary, build_child_env(self.settings, purpose="quota"), Path(directory.name), method,
                    )
                finally:
                    usage_ms = round((time.monotonic() - usage_start) * 1000)
                    try:
                        directory.cleanup()
                    except OSError as exc:
                        self.logger.warning(
                            f"AGY quota stage=cleanup method={method} exception={type(exc).__name__} "
                            f"errno={exc.errno} winerror={getattr(exc, 'winerror', None)}"
                        )
        except (AgyError, OSError, ValueError) as exc:
            if isinstance(exc, TimeoutError):
                reason = "TIMEOUT"
            elif isinstance(exc, PermissionError) and stage != "tempdir":
                reason = "PERMISSION"
            else:
                reason = getattr(exc, "code", "QUOTA_FAILED")
            code = "NOT_INSTALLED" if reason == "COMMAND_NOT_FOUND" else reason
            if code not in MESSAGES:
                code = "QUOTA_FAILED"
            self.logger.warning(
                f"AGY quota stage={stage} method={method or 'unknown'} code={code} reason={reason} "
                f"exception={type(exc).__name__} "
                f"exit_code={getattr(exc, 'exit_code', None)} errno={getattr(exc, 'errno', None)} "
                f"winerror={getattr(exc, 'winerror', None)} version_ms={version_ms} usage_ms={usage_ms} "
                f"total_ms={round((time.monotonic() - started) * 1000)}"
            )
        else:
            self.logger.debug(
                f"AGY quota method={method} version_ms={version_ms} usage_ms={usage_ms} "
                f"total_ms={round((time.monotonic() - started) * 1000)}"
            )
        observable = self._sync()
        if generation != self.generation or self._is_login_busy():
            code = (
                "CLI_CHANGED"
                if start_cli_revision != self.cli_revision or identity != self.cli_identity
                else "ENV_CHANGED"
            )
            return self._changed(code), self.generation
        if code == "AUTH":
            self.invalidate(bump_env=False)
        self.data["cli_version"] = version
        if code == "UNSUPPORTED":
            self.data.update(capability="unsupported", query_method="unsupported")
        elif method is not None and code not in {"NOT_INSTALLED", "PERMISSION"}:
            self.data.update(capability="supported", query_method=method)
        else:
            self.data.update(capability="unknown", query_method="unknown")
        if code:
            self.error = {"code": code, "message": MESSAGES[code]}
            if code in MANUAL_RETRY_CODES:
                self.consecutive_failures = 0
                self.retry_after = math.inf
            else:
                self.consecutive_failures += 1
                delay = min(
                    MAX_RETRY_COOLDOWN_SECONDS,
                    RETRY_COOLDOWN_SECONDS * 2 ** (self.consecutive_failures - 1),
                )
                self.retry_after = time.monotonic() + delay
        else:
            self.error = None
            self.retry_after = 0
            self.consecutive_failures = 0
            self.updated = time.monotonic()
            self.data.update(groups=groups, fetched_at=datetime.now(timezone.utc).isoformat())
        result = self.snapshot()
        if not observable:
            self._discard_account_data()
        return result, self.generation

    async def close(self):
        self.closed = True
        self.invalidate()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
