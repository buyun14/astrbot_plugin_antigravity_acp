"""Validated plugin defaults. No shell fragments or credential contents."""

import ipaddress
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .errors import AgyError

EXPLICIT_THOUGHT_LEVELS = ("low", "medium", "high", "xhigh")
VALID_THOUGHT_LEVELS = ("default", *EXPLICIT_THOUGHT_LEVELS)


@dataclass(frozen=True)
class AdminBuiltins:
    """Bind elevated tool access to one verified sender within a session."""

    sender_hash: str = field(repr=False)


@dataclass(frozen=True)
class Settings:
    setup_auto_check: bool = True
    command: str = ""
    auth_bridge: bool = True
    proxy_mode: str = "inherit"
    proxy_url: str = field(default="", repr=False)
    thought_level: str = "default"
    startup_timeout: int = 60
    request_timeout: int = 180
    queue_timeout: int = 60
    max_concurrent: int = 2
    max_sessions: int = 4
    max_pending: int = 16
    idle_ttl: int = 600
    history_bytes: int = 160000
    max_output_bytes: int = 4194304
    enable_tools: bool = False
    admin_builtin_sessions: tuple[str, ...] = field(default=(), repr=False)
    builtin_read_file: str = "deny"
    builtin_search_web: str = "deny"
    enable_images: bool = False
    session_reuse_mode: str = "strict"
    cost_log_enabled: bool = False
    context_compaction_min_peak: int = 64000
    context_compaction_drop_percent: int = 50
    agy_customizations_mode: str = "inherit"
    empty_dedupe_ttl: int = 30
    quota_cooldown: int = 60
    tool_max_calls: int = 16
    tool_max_concurrent: int = 1
    tool_approval_timeout: int = 60
    tool_execution_timeout: int = 120
    tool_result_bytes: int = 262144
    eager_mcp_tools: tuple[str, ...] = ()
    media_roots: tuple[str, ...] = ()
    image_max_count: int = 8
    image_max_bytes: int = 8388608
    image_max_pixels: int = 20000000
    image_timeout: int = 15
    keep_recent_image_turns: int = 2

    @classmethod
    def from_dict(cls, values: dict, *, on_repair=None) -> "Settings":
        """Validate strictly, or repair numeric budgets during plugin startup.

        Security-sensitive paths, proxy settings and feature switches remain
        strict. The callback receives only a field name and its safe replacement.
        """
        limits = {
            "context_compaction_min_peak": (16000, 2000000),
            "context_compaction_drop_percent": (10, 90),
            "tool_max_calls": (1, 128),
            "tool_max_concurrent": (1, 8),
            "tool_approval_timeout": (1, 300),
            "tool_execution_timeout": (1, 1800),
            "tool_result_bytes": (1024, 8388608),
            "image_max_count": (1, 16),
            "image_max_bytes": (1024, 33554432),
            "image_max_pixels": (1, 40000000),
            "image_timeout": (1, 60),
            "keep_recent_image_turns": (0, 8),
            "startup_timeout": (5, 300),
            "request_timeout": (10, 1800),
            "queue_timeout": (1, 300),
            "max_concurrent": (1, 8),
            "max_sessions": (1, 16),
            "max_pending": (1, 128),
            "idle_ttl": (30, 86400),
            "history_bytes": (4096, 180224),
            "max_output_bytes": (4096, 8388608),
            "empty_dedupe_ttl": (0, 300),
            "quota_cooldown": (0, 300),
        }
        parsed = {}
        defaults = cls()
        for key in (
            "enable_tools",
            "enable_images",
            "auth_bridge",
            "setup_auto_check",
            "cost_log_enabled",
        ):
            value = values.get(key, getattr(defaults, key))
            if type(value) is not bool:
                raise AgyError("CONFIG", f"{key} 必须是布尔值。")
            parsed[key] = value
        sessions = values.get("admin_builtin_sessions", ())
        if not isinstance(sessions, (list, tuple)) or any(
            not isinstance(item, str) or "*" in item
            or len(parts := item.strip().split(":", 2)) != 3
            or not all(part.strip() for part in parts)
            for item in sessions
        ):
            raise AgyError("CONFIG", "admin_builtin_sessions 必须是完整的会话 UMO 列表，不支持通配符。")
        parsed["admin_builtin_sessions"] = tuple(item.strip() for item in sessions)
        read_policy = values.get("builtin_read_file", "deny")
        if read_policy not in ("deny", "allow_once"):
            raise AgyError("CONFIG", "builtin_read_file 应为 deny/allow_once。")
        parsed["builtin_read_file"] = read_policy
        search_policy = values.get("builtin_search_web", defaults.builtin_search_web)
        if search_policy not in ("deny", "allow"):
            raise AgyError("CONFIG", "builtin_search_web 应为 deny/allow。")
        parsed["builtin_search_web"] = search_policy
        reuse_mode = values.get("session_reuse_mode", defaults.session_reuse_mode)
        if not isinstance(reuse_mode, str) or reuse_mode not in {"strict", "structured"}:
            raise AgyError("CONFIG", "session_reuse_mode 应为 strict/structured。")
        parsed["session_reuse_mode"] = reuse_mode
        customizations = values.get("agy_customizations_mode", defaults.agy_customizations_mode)
        if not isinstance(customizations, str) or customizations not in {"inherit", "minimal"}:
            raise AgyError("CONFIG", "agy_customizations_mode 应为 inherit/minimal。")
        parsed["agy_customizations_mode"] = customizations
        mode = values.get("proxy_mode", defaults.proxy_mode)
        proxy_url = values.get("proxy_url", defaults.proxy_url)
        if not isinstance(mode, str) or mode not in {"inherit", "custom", "direct"}:
            raise AgyError("CONFIG", "proxy_mode 应为 inherit/custom/direct。")
        if not isinstance(proxy_url, str):
            raise AgyError("CONFIG", "proxy_url 必须是字符串。")
        if mode == "custom":
            validate_proxy_url(proxy_url)
        parsed["proxy_mode"] = mode
        parsed["proxy_url"] = proxy_url
        roots = values.get("media_roots", [])
        if not isinstance(roots, (list, tuple)) or any(
            not isinstance(p, str) or not Path(p).is_absolute() or ".." in Path(p).parts
            for p in roots
        ):
            raise AgyError("CONFIG", "media_roots 必须为授权媒体目录的绝对路径列表。")
        parsed["media_roots"] = tuple(roots)
        eager_tools = values.get("eager_mcp_tools", ())
        if not isinstance(eager_tools, (list, tuple)) or any(
            not isinstance(item, str) or not item.strip()
            for item in eager_tools
        ):
            raise AgyError("CONFIG", "eager_mcp_tools 必须为非空工具名称字符串列表。")
        parsed["eager_mcp_tools"] = tuple(item.strip() for item in eager_tools)
        for key, (low, high) in limits.items():
            raw = values.get(key, getattr(defaults, key))
            try:
                if isinstance(raw, bool) or str(int(raw)) != str(raw):
                    raise ValueError
                value = int(raw)
            except (TypeError, ValueError, OverflowError):
                if on_repair is None:
                    raise AgyError("CONFIG", f"{key} 必须是整数。") from None
                value = getattr(defaults, key)
                on_repair(key, value)
            if not low <= value <= high:
                if on_repair is None:
                    raise AgyError("CONFIG", f"{key} 范围为 {low}–{high}。")
                value = getattr(defaults, key)
                on_repair(key, value)
            parsed[key] = value
        command = str(values.get("command", "")).strip()
        if command and not Path(command).expanduser().is_absolute():
            raise AgyError(
                "CONFIG", "command 请填写 agy 可执行文件的绝对路径，不要填写命令参数。"
            )
        effort = str(values.get("thought_level", "default")).lower()
        if effort not in VALID_THOUGHT_LEVELS:
            raise AgyError("CONFIG", "thought_level 应为 default/low/medium/high/xhigh。")
        if parsed["max_concurrent"] > parsed["max_sessions"]:
            if on_repair is None:
                raise AgyError("CONFIG", "max_sessions 不能小于 max_concurrent。")
            parsed["max_concurrent"] = parsed["max_sessions"]
            on_repair("max_concurrent", parsed["max_concurrent"])
        return cls(command=command, thought_level=effort, **parsed)


def validate_proxy_url(value: str) -> None:
    """Validate without including the potentially credential-bearing URL in errors."""
    try:
        if (
            not value
            or any(c.isspace() or unicodedata.category(c) == "Cc" for c in value)
            or any(c in value for c in "\\?#")
            or any(unicodedata.category(c) == "Cc" for c in unquote(value))
            or re.search(r"%(?![0-9a-fA-F]{2})", value)
        ):
            raise ValueError
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "socks5h"} or parsed.path not in {"", "/"}:
            raise ValueError
        if not parsed.hostname or parsed.port is None or not 1 <= parsed.port <= 65535:
            raise ValueError
        authority = parsed.netloc.rsplit("@", 1)[-1]
        if parsed.netloc.count("@") > 1:
            raise ValueError
        host, separator, port = authority.rpartition(":")
        if not separator or not re.fullmatch(r"[0-9]+", port):
            raise ValueError
        if host.startswith("[") and host.endswith("]"):
            ipaddress.IPv6Address(host[1:-1])
        elif any(c in host for c in ":[]%"):
            raise ValueError
    except (ValueError, UnicodeError):
        raise AgyError(
            "CONFIG",
            "custom 代理须为 http:// 或 socks5h:// URL，包含主机和 1–65535 端口；"
            "IPv6 使用方括号，不允许空白、控制字符、反斜线、查询或片段。",
        ) from None
