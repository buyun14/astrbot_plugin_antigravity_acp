"""Public errors deliberately exclude CLI output, prompts and credentials."""

import math
import re


class AgyError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: int | None = None,
        retry_after: int | None = None,
        origin_turn_id: str | None = None,
        no_retry: bool = False,
        no_fallback: bool = False,
        stage: str = "",
        permission_detail: str | None = None,
    ):
        self.code = code
        self.public_message = message
        self.exit_code = exit_code if type(exit_code) is int else None
        self.retry_after = (
            retry_after if type(retry_after) is int and retry_after >= 0 else None
        )
        self.origin_turn_id = (
            origin_turn_id
            if isinstance(origin_turn_id, str) and origin_turn_id
            else None
        )
        self.no_retry = bool(no_retry)
        self.no_fallback = bool(no_fallback)
        self.permission_detail = permission_detail
        self.rpc_stage = stage if stage in {
            "initialize", "session/new", "session/set_config_option", "session/prompt", "rpc"
        } else "idle"
        super().__init__(f"AGY [{code}] {message}")


PERMISSION_HINTS = {
    "path_access_denied": "无法访问 CLI 路径，请用 AstrBot 的服务用户检查文件和父目录权限。",
    "missing_execute_bits": "CLI 文件缺少执行权限位。确认文件为官方 CLI 后，按安装方式恢复所需执行权限。",
    "missing_execute_bits_with_backup": (
        "CLI 文件缺少执行权限位。同目录发现可执行的旧版备份，CLI 可能在自更新后丢失权限。"
        "确认文件为官方 CLI 后，按安装方式恢复所需执行权限。"
    ),
    "execute_denied": "CLI 已有执行权限位，请用 AstrBot 的服务用户检查文件归属、目录权限、ACL 和挂载点是否为 noexec。",
}

AUTH_HINT = (
    "AGY 认证检查未通过。若此前已登录，请先检查当前网络或代理能否连接 Google 认证域名，"
    "再重新检测。首次登录或确认授权失效时，请用运行 AstrBot 的同一系统用户完成官方登录。"
)

ACCOUNT_NOTICES = tuple(
    f"{subject} {state}"
    for subject in ("your account has been", "this account has been", "account has been", "account")
    for state in ("suspended", "disabled", "deactivated", "restricted")
)
VIOLATION_NOTICES = (
    "violation of the terms of service", "violation of our terms of service",
    "terms of service violation", "content policy violation", "abusive usage",
)
POLICY_NOTICES = ACCOUNT_NOTICES + VIOLATION_NOTICES
_POLICY_PATTERN = r"\b(?:" + "|".join(POLICY_NOTICES) + r")\b"


_MESSAGES = {
    "STARTUP_EXIT": (
        "CLI 已启动，但在完成 ACP 握手前退出。请检查 command 是否指向官方原生可执行文件，"
        "以及启动脚本的依赖、运行用户和隔离目录限制；这不等同于未安装或未登录。"
    ),
    "CLI_WRAPPER": (
        "CLI 启动脚本拒绝当前隔离目录或认证链接。请将 command 指向官方原生可执行文件，"
        "或更新旧启动脚本的目录限制；插件升级后数据目录可能已变化。"
    ),
    "PROXY_AUTH": "AGY 代理认证失败，请检查代理账号或代理服务配置。",
    "PROXY": "AGY 无法通过代理连接，请检查代理协议、地址与服务状态。",
    "NETWORK": "AGY 网络连接失败，请检查当前运行环境的网络、DNS 和代理。",
    "TLS": "AGY TLS 连接异常，请检查代理连通性、证书链与系统时间。",
    "AUTH": AUTH_HINT + "若普通 CLI 可用但隔离会话检查仍失败，请检查认证桥与官方认证后端，并保留配置隔离。",
    "POLICY": "AGY 提示账号受限或使用违规，已停止自动重试。请在官方客户端核对账号状态与服务条款。",
    "QUOTA": "AGY 账号额度不足，请检查官方 CLI 的额度状态。",
    "RATE_LIMIT": "AGY 请求受限，请稍后再试。",
    "TIMEOUT": "AGY 上游请求超时，请检查当前网络与 CLI 状态。",
    "REGION": "AGY 上游服务不支持当前地区，请检查 AstrBot 的网络出口地区或代理节点地区。",
    "UNSUPPORTED": "此 AGY 版本不支持所需 ACP 方法，请升级 CLI。",
    "UPSTREAM": "AGY 返回错误；请在本机 CLI 检查登录、网络与模型可用性。",
}


def classified_error(
    code: str,
    *,
    stage: str = "",
    exit_code: int | None = None,
    retry_after: int | None = None,
    origin_turn_id: str | None = None,
    no_retry: bool = False,
    verification: bool = False,
) -> AgyError:
    """Rebuild an error from an allowlisted code, without upstream text."""
    if code not in _MESSAGES:
        code = "UPSTREAM"
    prefix = (
        f"阶段 {stage}；"
        if stage
        in {
            "initialize",
            "session/new",
            "session/set_config_option",
            "session/prompt",
            "rpc",
        }
        else ""
    )
    suffix = f" CLI 退出码：{exit_code}。" if type(exit_code) is int else ""
    verification = code == "AUTH" and verification
    message = ("AGY 要求账号验证，已停止自动重试。请在官方客户端核对并完成验证。"
               if verification else _MESSAGES[code])
    return AgyError(
        code,
        prefix + message + suffix,
        exit_code=exit_code,
        retry_after=retry_after,
        origin_turn_id=origin_turn_id,
        no_retry=no_retry or verification or code in {"POLICY", "REGION"},
        no_fallback=verification or code == "POLICY",
        stage=stage,
    )


def extract_retry_after(error: object) -> int | None:
    """Extract only bounded positive numeric retry_after metadata from structured errors."""
    if not isinstance(error, dict):
        return None
    candidates = [error]
    data = error.get("data")
    if isinstance(data, dict):
        candidates.append(data)
    for source in candidates:
        for key in ("retry_after", "retryAfter", "retry_after_seconds"):
            raw = source.get(key)
            if type(raw) is int and raw > 0:
                return min(300, raw)
            if type(raw) is float and math.isfinite(raw) and raw > 0:
                return min(300, max(1, math.ceil(raw)))
    return None


def remote_error(
    error: object, *, retry_notice: bool = False, strict_auth: bool = False
) -> AgyError:
    # Inspect transiently for classification; never propagate upstream text.
    # In particular, -32000 is the generic JSON-RPC server-error range, not AUTH.
    # Quota needs stronger auth evidence because AUTH clears its cache and
    # stops automatic retries until an environment change or manual refresh.
    retry_after = extract_retry_after(error)
    text = str(error).lower()
    if re.search(r"\bverification required\b", text):
        return classified_error("AUTH", verification=True)
    # Relax bare EOF matching only inside bounded retry-notice diagnostics (and
    # explicit ": EOF" Go net/http error tails) so unrelated phrases like
    # "nonunexpected eof" in generic RPC/stderr text stay UPSTREAM.
    eof_pattern = (
        r"\b(?:unexpected[\s_-]+)?eof\b"
        if retry_notice
        else r"\bunexpected[\s_-]+eof\b|:\s*eof\b"
    )
    patterns = (
        ("POLICY", _POLICY_PATTERN),
        (
            "CLI_WRAPPER",
            r"refusing auth bridge outside agy plugin session directory|"
            r"invalid isolated acp directories|unexpected existing auth symlink|"
            r"unexpected existing isolated auth file; refusing overwrite",
        ),
        (
            "PROXY_AUTH",
            r"""(?:\bhttp(?:/\d(?:\.\d)?)?|\bstatus(?:[\s_-]*code)?["']?)"""
            r"""[\s:'"=]+407\b|^407$|\bproxy[\s:_-]+(?:requires?[\s:_-]+)?"""
            r"(?:authentication|authorization|auth|credentials?)\b|"
            r"\b(?:authentication|authorization|auth|credentials?)[\s:_-]+"
            r"(?:for[\s:_-]+|to[\s:_-]+)proxy\b|err_proxy_auth",
        ),
        (
            "AUTH",
            r"\b(?:invalid_grant|invalid_client|invalid_token)\b|"
            r"\bhttp(?:/\d(?:\.\d)?)?\s+401\b",
        ),
        (
            "PROXY",
            r"\bproxy[\s:_-]+(?:error|unavailable|refused|failed)\b|"
            r"\bproxy[\s:_-]+(?:connection|connect|tunnel)[\s:_-]+"
            r"(?:failed|failure|error|refused|reset)\b|err_proxy_connection|"
            r"(?:failed|unable).to.connect.to.(?:the.)?proxy|"
            r"\bsocks(?:5h?)?[\s:_-]+(?:handshake[\s:_-]+)?"
            r"(?:failed|failure|error|refused)\b|"
            r"\bconnect[\s:_-]+(?:tunnel[\s:_-]+)?(?:failed|failure|error)\b|"
            r"\btunnel[\s:_-]+(?:failed|failure|error)\b",
        ),
        (
            "TLS",
            r"\b(?:tls|ssl)[\s:_-]+(?:(?:handshake|connection|verification|verify)"
            r"[\s:_-]+)?(?:failed|failure|error|alert|timeout|timed out)\b|"
            r"certificate[\s:_-]+(?:(?:verify|verification|validation)[\s:_-]+)?"
            r"(?:failed|failure|error|expired|invalid|untrusted)\b|"
            r"\bcert_(?:has_expired|untrusted|authority_invalid)|"
            r"self[\s_-]signed[\s_-]cert|"
            r"unable[\s_-]to[\s_-](?:verify|get[\s_-]issuer)[\s_-]+"
            r"(?:the[\s_-]first[\s_-])?cert|err_(?:tls|ssl)_[a-z_]+|"
            r"\bunexpected[\s_-]+eof[\s_-]+while[\s_-]+reading\b|"
            r"\bssl\s*:\s*eof occurred in violation of protocol\b",
        ),
        (
            "NETWORK",
            r"\bdns[\s:_-]+(?:resolution[\s:_-]+)?(?:failed|failure|error)\b|"
            r"enotfound|eai_again|econnrefused|econnreset|enetunreach|ehostunreach|"
            r"connection.(?:refused|reset)|network.(?:unreachable|error)|"
            r"getaddrinfo[\s:_-]+(?:failed|failure|error)|"
            r"name.or.service.not.known|failed.to.fetch|fetch.failed|"
            r"\b(?:etimedout|socket hang up|i/o timeout|no such host|"
            r"connection timed out|connection closed by (?:peer|remote host))\b|"
            r"the stream was interrupted\. please continue|"
            + eof_pattern,
        ),
        (
            "AUTH",
            r"\b(?:unauthenticated|unauthorized)\b|"
            r"\b(?:authentication[\s:_-]+required|not[\s_-]+logged[\s_-]+in|"
            r"sign[\s_-]+in[\s_-]+to[\s_-]+continue|"
            r"invalid[\s_-]+credentials?|token[\s_-]+(?:has[\s_-]+)?expired)\b"
        ),
        ("TIMEOUT", r"\b(?:request timed out|context deadline exceeded)\b"),
        (
            "AUTH",
            r"\bauthentication[\s:_-]+failed\b"
            + ("" if strict_auth else r"|unauth|sign.in|login|credential|\b401\b"),
        ),
        ("QUOTA", r"quota[\s_-]+(?:exceeded|exhausted)|insufficient.credits|"
         r"resource.{0,32}exhausted.{0,16}\(quota\)|"
         r"(?:daily|monthly|account|subscription|billing).{0,80}(?:quota|limit|credits?).{0,40}"
         r"(?:exceeded|exhausted|reached|depleted)"),
        ("RATE_LIMIT", r"rate.limit|too.many|\b429\b|resource_exhausted|capacity|\b503\b"),
        ("TIMEOUT", r"timeout|timed.out|deadline"),
        # The API's location restriction also contains "not supported".
        ("REGION", r"\b(?:user location is not supported|location is not supported for the api use)\b"),
        ("UNSUPPORTED", r"-32601|method.not.found|not.supported"),
    )
    for code, pattern in patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return classified_error(
                code,
                retry_after=retry_after if code in {"QUOTA", "RATE_LIMIT"} else None,
            )
    return classified_error("UPSTREAM")
