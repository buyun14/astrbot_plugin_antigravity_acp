"""会话历史比较、复用决策与上游容量告警文本清洗（纯同步逻辑，无宿主依赖）。"""

import re
from dataclasses import dataclass, field

from .messages import ConversationInput

_UNSET = object()

_UPSTREAM_CAPACITY_NOTICE_RE = re.compile(
    r"^⚠\ufe0f?\s+API error \(attempt \d+\): UNAVAILABLE \(code 503\): "
    r"No capacity available for model \S+ on the server$"
)


def strip_upstream_capacity_notices(text: str) -> tuple[str, int]:
    """移除 CLI 输出的 503 容量重试告警行及其周围多余空行。"""
    if not text:
        return text, 0
    kept: list[str] = []
    pending_blanks: list[str] = []
    removed = 0
    after_notice = False
    had_blank_before_notice = False

    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if _UPSTREAM_CAPACITY_NOTICE_RE.match(stripped):
            removed += 1
            if pending_blanks:
                had_blank_before_notice = True
            pending_blanks.clear()
            after_notice = True
        elif stripped == "":
            pending_blanks.append(line)
        else:
            if kept:
                if not after_notice:
                    kept.extend(pending_blanks)
                elif pending_blanks or had_blank_before_notice:
                    kept.append(pending_blanks[0] if pending_blanks else "\n")
            pending_blanks.clear()
            after_notice = False
            had_blank_before_notice = False
            kept.append(line)

    if removed == 0:
        return text, 0
    if not after_notice:
        kept.extend(pending_blanks)
    elif kept:
        kept[-1] = kept[-1].rstrip("\r\n")
    return "".join(kept), removed


@dataclass
class SentWindow:
    """记录原生会话实际发送窗口的消息哈希与省略数量。"""

    hashes: list[str] = field(default_factory=list)
    omitted_messages: int = 0
    window_hash: str = ""


@dataclass
class ReuseDecision:
    """会话复用判定结果、重建原因列表与历史前缀关系。"""

    reuse: bool
    reasons: list[str]
    history_relation: str  # exact / host_trim / rewrite / append_gap / unknown


def compare_history(expected: list[str], incoming: list[str]) -> str:
    """将入站宿主历史哈希列表与会话记录的 host_expected 进行前缀对比。"""
    if not expected:
        return "unknown"
    if expected == incoming:
        return "exact"
    if 0 < len(incoming) < len(expected) and expected[-len(incoming) :] == incoming:
        return "host_trim"
    if len(incoming) > len(expected) and incoming[: len(expected)] == expected:
        return "append_gap"
    return "rewrite"


def classify_rebuild(
    session,
    request: ConversationInput,
    tombstone: object = None,
    *,
    temporary: bool = False,
    model: object = _UNSET,
    effort: object = _UNSET,
    snapshot: object = _UNSET,
    allow_builtins: object = _UNSET,
) -> list[str]:
    """按确定性诊断顺序收集所有命中的会话重建原因。"""
    incoming = request.hashes[:-1]
    expected = getattr(session, "host_expected", None)
    if expected is None:
        expected = getattr(session, "expected", [])
    history_relation = compare_history(expected, incoming)
    reasons: list[str] = []

    if temporary:
        reasons.append("no_identity")
    elif tombstone:
        if isinstance(tombstone, str):
            reasons.append(tombstone)
        elif isinstance(tombstone, (list, tuple)):
            reasons.extend(str(item) for item in tombstone if item)

    client = getattr(session, "client", None)
    if client is None:
        if not temporary and not tombstone:
            reasons.append("runtime_restart" if incoming else "cold_start")
    else:
        if not getattr(client, "alive", False) or not getattr(client, "reusable", True):
            reasons.append("process_dead")
        if (
            getattr(session, "system_hash", "") != request.system_hash
            or getattr(session, "system_structured", False)
            != getattr(request, "system_structured", False)
            or getattr(request, "force_rebuild", False)
        ):
            reasons.append("system_changed")
        if model is not _UNSET and getattr(session, "model", "") != model:
            reasons.append("model_changed")
        if effort is not _UNSET and getattr(session, "effort", "") != effort:
            reasons.append("effort_changed")
        if snapshot is not _UNSET:
            req_tool_hash = (
                snapshot.fingerprint
                if (snapshot is not None and getattr(snapshot, "tools", None))
                else ""
            )
            if getattr(session, "tool_hash", "") != req_tool_hash:
                reasons.append("tool_hash_changed")
        if (
            allow_builtins is not _UNSET
            and getattr(session, "allow_builtins", False) != allow_builtins
            and "tool_hash_changed" not in reasons
        ):
            reasons.append("tool_hash_changed")
        broker = getattr(session, "broker", None)
        if broker is not None:
            ledger_near_limit = getattr(broker, "ledger_near_limit", None)
            near_limit = (
                ledger_near_limit(4000) if callable(ledger_near_limit)
                else max(len(getattr(broker, "seen", ())),
                         len(getattr(broker, "read_decisions", ())),
                         len(getattr(broker, "search_seen", ()))) >= 4000
            )
            if near_limit:
                reasons.append("tool_ledger_limit")
        if history_relation == "host_trim":
            reasons.append("history_host_trim")
        elif history_relation == "rewrite":
            reasons.append("history_rewrite")
        elif history_relation == "append_gap":
            reasons.append("history_append_gap")
        elif history_relation == "unknown" and not reasons:
            reasons.append("cold_start")

    seen: set[str] = set()
    unique: list[str] = []
    for reason in reasons:
        if reason not in seen:
            seen.add(reason)
            unique.append(reason)
    return unique


def decide_reuse(
    session,
    request: ConversationInput,
    model: str,
    effort: str,
    snapshot: object | None = None,
    *,
    temporary: bool = False,
    tombstone: object = None,
    allow_builtins: object = _UNSET,
) -> ReuseDecision:
    """结合历史对比与上下文一致性做出最终会话复用或重建决策。"""
    expected = getattr(session, "host_expected", None)
    if expected is None:
        expected = getattr(session, "expected", [])
    history_relation = compare_history(expected, request.hashes[:-1])
    reasons = classify_rebuild(
        session,
        request,
        tombstone,
        temporary=temporary,
        model=model,
        effort=effort,
        snapshot=snapshot,
        allow_builtins=allow_builtins,
    )
    reuse = not reasons and history_relation == "exact"
    return ReuseDecision(reuse=reuse, reasons=reasons, history_relation=history_relation)
