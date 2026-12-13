import {reportMessages} from "./locales.js";
import {riskSignals, diagChoice, diagCount, diagError, diagPattern, diagTimestamp, diagUnknown, diagVersion, effortLabels, fallbackReasonLabels, formatDiagBool, formatDiagCapabilities,
  formatVerifiedChecks, latestServiceObservation, minimalToolsLabels, monitorPercent,
  permissionDetails, rebuildReasonLabels, stages, stopReasonLabels, supervisionLabels, toolsModeLabels, transportLabels} from "./formatters.js";

const diagConfigErrors = ["INVALID_THOUGHT_LEVEL", "INVALID_TOOLS_MODE", "UNSUPPORTED_AUDIO_MODALITY",
  "MODALITIES_DRIFT", "MISSING_SOURCE", "RUNTIME_CONFIG_DRIFT"];
const diagTurnFailures = ["error", "cancelled", "short_circuited"];
// 只保留已知的公开 Gemini 型号结构；目录也可能返回不透明 ID 或自定义别名。
const diagModelPattern = /^(?:models\/)?gemini-[0-9]{1,2}(?:\.[0-9]{1,2})?-(?:flash(?:-lite)?|pro|hydrogen|neon)(?:-(?:low|medium|high|xhigh|preview|exp|latest))?$/;
const diagKey = (value, labels) => typeof value === "string" && Object.hasOwn(labels, value) ? value : diagUnknown;
const diagModel = value => diagPattern(value, diagModelPattern) ? value : value ? "[已脱敏]" : diagUnknown;
const diagElapsed = value => diagCount(value) === diagUnknown ? diagUnknown : `${value}ms`;
const diagRatio = value => Number.isFinite(value) && value >= 0 && value <= 1 ? monitorPercent(value) : diagUnknown;
const diagList = (values, format) => Array.isArray(values) ? values.map(format).join(", ") || "无" : diagUnknown;



function formatDiagFallback(record) {
  const reason = diagKey(record?.fallback_reason, fallbackReasonLabels);
  const allowed = formatDiagBool(record?.fallback_allowed, "允许", "禁止");
  return reason === diagUnknown ? allowed : `${allowed}(${reason})`;
}

export function buildDiagnosticReport({setup, monitor: monitorSnapshot, monitorStale, quota: quotaDiag, policy = setup?.tool_policy, now, language = "zh-CN"} = {}) {
  const tr = (label, values = []) => {
    const text = language === "en-US" && Object.hasOwn(reportMessages, label) ? reportMessages[label] : label;
    return values.length ? text.replace(/\{(\d+)\}/g, (slot, i) => values[Number(i)] ?? slot) : text;
  };
  const generatedAt = now instanceof Date ? now : diagTimestamp(now);
  const data = setup || {};
  const env = data.environment && typeof data.environment === "object" ? data.environment : {};
  const report = data.report && typeof data.report === "object" ? data.report : {};
  const routing = data.routing;
  const observed = latestServiceObservation(routing, monitorSnapshot?.routing);
  const ids = new Map(), tags = new Map();
  const monitorIds = new Map();
  const monitorRows = Array.isArray(monitorSnapshot?.instances) ? monitorSnapshot.instances : null;
  const providers = Array.isArray(data.providers) ? data.providers : [];
  const fallbacks = Array.isArray(routing?.explicit_fallback_ids) ? routing.explicit_fallback_ids : [];
  for (const id of [...providers.map(p => p?.id), routing?.configured_primary_id, routing?.resolved_primary_id, ...fallbacks]) {
    if (typeof id !== "string") continue;
    // 监控接口将 provider_id 截到 256 个 Unicode 码点。
    const prefix = [...id].slice(0, 256).join("");
    monitorIds.set(prefix, monitorIds.has(prefix) && monitorIds.get(prefix) !== id ? null : id);
  }
  const seenMonitorIds = new Set();
  for (const row of monitorRows ?? []) {
    const id = row?.provider_id;
    if (!id || typeof id !== "string") continue;
    if (seenMonitorIds.has(id)) monitorIds.set(id, null);
    seenMonitorIds.add(id);
  }
  const monitorId = id => monitorIds.has(id) ? monitorIds.get(id) : id;
  let instanceCount = 0;
  const instance = (id, tag = null) => {
    const hasId = typeof id === "string" && id.length > 0;
    const hasTag = diagPattern(tag, /^[0-9a-f]{32}$/);
    if (!hasId && !hasTag) return diagUnknown;
    const label = ids.get(id) || tags.get(tag) || `实例 #${++instanceCount}`;
    if (hasId) ids.set(id, label);
    if (hasTag) tags.set(tag, label);
    return label;
  };
  const timestamp = value => diagTimestamp(value) ? value.replace(/\+00:00$/, "Z") : diagUnknown;
  const lines = [
    tr("Antigravity ACP 脱敏诊断报告"),
    tr("生成时间: {0}", [Number.isFinite(generatedAt?.getTime()) ? generatedAt.toISOString() : diagUnknown]),
    "",
    tr("[版本与平台]"),
    tr("插件版本: {0}", [diagVersion(env.plugin_version)]),
    tr("AstrBot 版本: {0}", [diagVersion(env.host_version)]),
    tr("AGY CLI 版本（自检）: {0}", [report.cli_version === "unrecognized" ? tr("无法识别") : diagVersion(report.cli_version)]),
    tr("运行平台: {0} · Python {1} · 容器={2}", [diagChoice(env.system, ["Linux", "Windows", "Darwin", "FreeBSD", "OpenBSD", "NetBSD"]), diagVersion(env.python), formatDiagBool(env.container)]),
  ];

  const doctorStatusLabels = {passed: tr("通过"), blocked: tr("未通过"), checking: tr("检测中"), pending: tr("待检测")};
  const stage = diagKey(report.stage, stages);
  const stageText = stage === diagUnknown ? diagChoice(report.stage, ["configuration", "interrupted"]) : `${stage} (${stages[stage]})`;
  const doctorError = report.status === "pending" ? tr("未执行") : report.status === "checking" ? tr("检测中")
    : report.status === "passed" && report.error_code == null ? tr("无") : diagError(report.error_code);
  const permissionDetail = report.error_code === "PERMISSION" ? diagKey(report.permission_detail, permissionDetails) : diagUnknown;

  lines.push(
    "",
    tr("[环境自检]"),
    tr("自检状态: {0} · 阶段: {1}", [doctorStatusLabels[diagKey(report.status, doctorStatusLabels)] ?? diagUnknown, stageText]),
    tr("错误码: {0} · 退出码={1}{2}", [doctorError, Number.isSafeInteger(report.exit_code) ? report.exit_code : diagUnknown, data.action_error ? tr(" · 最近操作错误={0}", [diagError(data.action_error)]) : ""]),
    ...(permissionDetail === diagUnknown ? [] : [tr("CLI 权限: {0}", [permissionDetails[permissionDetail]])]),
    tr("可用模型数: {0}", [diagCount(report.model_count)]),
    tr("代理模式: {0} · 认证桥接: {1}", [diagChoice(report.proxy_mode, ["inherit", "custom", "direct"]), formatDiagBool(report.auth_bridge, tr("开启"), tr("关闭"))]),
    tr("组件模式: {0} · 精简状态: {1}", [diagChoice(report.customizations_mode, ["inherit", "minimal"]), diagKey(report.minimal_tools_status, minimalToolsLabels)]),
    tr("工具桥: {0} · 进程托管: {1}", [diagKey(report.tool_bridge_transport, transportLabels), diagKey(report.process_supervision, supervisionLabels)]),
    tr("ACP 能力声明: {0} · 内置读文件版本门槛={1}", [formatDiagCapabilities(report.advertised_capabilities), formatDiagBool(report.verified_read, tr("已验证版本"), tr("未验证"))]),
    tr("无生成实测: {0}", [formatVerifiedChecks(report.verified_checks)]),
    tr("插件范围告警: {0}", [data.command_scope_warning === null || data.command_scope_warning === "" ? tr("无") : typeof data.command_scope_warning === "string" ? tr("存在") : diagUnknown]),
  );

  lines.push(
    "",
    tr("[模型与工具策略]"),
    tr("全局策略: 思考={0} · 工具总闸={1} · 识图={2}", [diagKey(data.global_effort, effortLabels), formatDiagBool(data.global_enable_tools, tr("开启"), tr("关闭")), formatDiagBool(data.global_enable_images, tr("开启"), tr("关闭"))]),
  );
  if (policy && Array.isArray(policy.tools)) {
    const notableTools = policy.tools
      .filter(t => ["read_file", "search_web"].includes(t?.id))
      .map(t => `${t.id}=${diagChoice(t.policy, ["deny", t.id === "read_file" ? "allow_once" : "allow"])}(cap=${diagChoice(t.capability, ["supported", "unsupported", "unverified", "experimental"])}, eff=${formatDiagBool(t.effective)})`);
    lines.push(
      tr("内置工具策略: {0} · 待重载={1}", [notableTools.join(" · ") || diagUnknown, formatDiagBool(policy.reload_required)]),
    );
  } else {
    lines.push(tr("内置工具策略: 未知"));
  }
  if (!Array.isArray(data.providers)) {
    lines.push(tr("已配置实例: 未知"));
  } else if (!providers.length) {
    lines.push(tr("已配置实例 (0):"));
    lines.push(tr("- 无"));
  } else {
    lines.push(tr("已配置实例 ({0}):", [providers.length]));
    providers.forEach((p) => {
      lines.push(
        `- ${instance(p?.id)} | model=${diagModel(p?.model)} | effort=${diagKey(p?.thought_level, effortLabels)} | mode=${diagKey(p?.tools_mode, toolsModeLabels)} | enabled=${formatDiagBool(p?.enabled)} | default=${formatDiagBool(p?.is_default)} | drifted=${formatDiagBool(p?.config_drifted)} | runtime=${formatDiagBool(p?.runtime_active, "active", "inactive")} · errors=${diagList(p?.config_errors, e => diagChoice(e, diagConfigErrors))}`,
      );
    });
  }

  lines.push("", tr("[当前全局路由（配置快照）]"));
  const routeReason = diagChoice(routing?.resolution_reason, ["configured_primary", "implicit_first_provider", "missing_primary", "non_local_runner"]);
  if (routeReason === "non_local_runner") {
    lines.push(tr("当前 runner 未使用本地路由 (reason=non_local_runner)"));
  } else {
    const configRead = routeReason !== diagUnknown || typeof routing?.primary_exists === "boolean";
    lines.push(
      tr("配置主模型: {0}", [routing?.configured_primary_id === null && configRead ? tr("未设置") : instance(routing?.configured_primary_id)]),
      tr("实际解析主模型: {0} (reason={1})", [routing?.resolved_primary_id === null && routeReason === "missing_primary" ? tr("未解析") : instance(routing?.resolved_primary_id), routeReason]),
      tr("显式备用模型: {0} · 独立 Profile 覆盖: {1}", [configRead ? diagList(routing?.explicit_fallback_ids, id => instance(id)) : diagUnknown, routeReason === diagUnknown ? diagUnknown : diagCount(routing?.non_default_profile_overrides)]),
    );
    lines.push(tr("主实例存在={0} · 已启用={1} · 解析为 ACP={2}", [formatDiagBool(routing?.primary_exists), formatDiagBool(routing?.primary_enabled), formatDiagBool(routing?.is_acp)]));
    lines.push(tr("无效备用模型: {0}", [configRead ? diagList(routing?.invalid_fallback_ids, id => instance(id)) : diagUnknown]));
  }
  lines.push(tr("最近服务观测（插件历史）: {0}", [observed ? `${instance(monitorId(observed.last_observed_provider_id))} @ ${timestamp(observed.last_observed_at)}` : diagUnknown]));

  lines.push("", tr("[运行监控（近 24 小时）]"));
  if (!monitorRows) {
    lines.push(tr("运行监控快照: 未知（尚未加载）"));
  } else {
    lines.push(tr("快照时间: {0}{1}", [timestamp(monitorSnapshot.sampled_at), monitorStale ? tr("（最近一次读取失败）") : ""]));
    if (!monitorRows.length) {
      lines.push(tr("- 无实例快照"));
    } else {
      monitorRows.forEach((inst) => {
        const pool = inst.pool && typeof inst.pool === "object" ? inst.pool : null;
        const summary = inst.summary && typeof inst.summary === "object" ? inst.summary : null;
        const poolText = pool
          ? tr("会话={0}/{1} · 进程={2} · 续轮={3}", [diagCount(pool.active_sessions), diagCount(pool.max_sessions), diagCount(pool.live_processes), diagCount(pool.active_tool_turns)])
          : tr("会话池=未知");
        lines.push(
          `- ${instance(monitorId(inst.provider_id), inst.provider_tag)} | model=${diagModel(inst.model)} | mode=${diagChoice(inst.effective_mode, ["chat", "tools"])} | runtime=${diagChoice(inst.runtime_state, ["active", "configured"])} | storage=${diagChoice(inst.history_storage, ["available", "memory_only"])} | ${poolText}`,
        );
        if (summary) {
          const rebuilds = diagList(summary.rebuild_reasons, entry => Array.isArray(entry)
            ? `${diagKey(entry[0], rebuildReasonLabels)}×${diagCount(entry[1])}` : diagUnknown);
          lines.push(
            tr("  统计: 总轮次={0} (发往上游={1}, 成功={2}, 失败={3}) · 复用率={4} · 缓存占比={5} · 用量未知={6}", [diagCount(summary.total_turns), diagCount(summary.request_sent_turns), diagCount(summary.success_turns), diagCount(summary.failed_turns), diagRatio(summary.reuse_rate), diagRatio(summary.cache_token_ratio), diagCount(summary.unavailable_usage_turns)]),
            tr("  会话重建原因: {0}", [rebuilds]),
          );
        }
        const recent = Array.isArray(inst.recent_turns) ? inst.recent_turns : [];
        const abnormal = recent.filter(t => diagTurnFailures.includes(t?.status)).slice(0, 5);
        if (abnormal.length) {
          lines.push(tr("  近期异常轮次:"));
          abnormal.forEach((turn) => {
            lines.push(
              `  * ${timestamp(turn.recorded_at)} | status=${turn.status} | code=${diagError(turn.error_code)} | elapsed=${diagElapsed(turn.elapsed_ms)} | stop=${diagKey(turn.stop_reason, stopReasonLabels)} | fallback=${formatDiagFallback(turn)} | tool_handoff=${formatDiagBool(turn.tool_handed_off)} | rebuild=${diagList(turn.rebuild_reasons, r => diagKey(r, rebuildReasonLabels))}${turn.historical === true ? " | historical" : ""}`,
            );
          });
        }
      });
    }
  }

  lines.push("", tr("[请求节流与风险信号（近 24 小时）]"));
  if (!monitorRows?.length) lines.push(tr(monitorRows ? "- 无" : "- 未知"));
  const localizeUnknown = value => value === diagUnknown ? tr("未知") : value;
  const count = value => localizeUnknown(diagCount(value));
  const stamp = value => localizeUnknown(timestamp(value));
  for (const inst of monitorRows ?? []) {
    const traffic = inst.summary?.traffic, pool = inst.pool;
    const label = instance(monitorId(inst.provider_id), inst.provider_tag);
    const name = label === diagUnknown ? tr("未知") : label.replace("实例", tr("实例"));
    lines.push(
      tr("- {0} | 实发={1} · 短路={2} · 峰值/时={3} · 重试轮次={4} · 最大档={5} · 快速中止={6}",
        [name, count(traffic?.requests_sent), count(traffic?.requests_short_circuited),
          count(traffic?.peak_hourly_requests), count(traffic?.cli_retry_turns),
          count(traffic?.max_cli_retry_attempt), count(traffic?.fast_abort_turns)]),
      tr("  并发请求={0}/{1} · 会话={2}/{3} · 等待={4}/{5} · 排队超时（秒）={6}",
        [pool?.active_requests, pool?.max_concurrent, pool?.active_sessions, pool?.max_sessions,
          pool?.waiting_callers, pool?.max_pending, pool?.queue_timeout].map(count)),
    );
    const signals = riskSignals(traffic);
    if (!signals?.length) lines.push(tr("  风险信号={0}", [tr(signals ? "无" : "未知")]));
    for (const row of signals ?? []) {
      lines.push(tr("  风险信号={0} × {1} · 首次={2} · 末次={3}",
        [diagError(row.code), count(row.count), stamp(row.first_at), stamp(row.last_at)]));
    }
  }

  lines.push("", tr("[持久失败记录（近 7 天）]"));
  if (!monitorSnapshot) {
    lines.push(tr("失败记录状态: 未知（监控尚未加载）"));
  } else {
    const retention = monitorSnapshot.failure_retention && typeof monitorSnapshot.failure_retention === "object"
      ? monitorSnapshot.failure_retention
      : null;
    const storage = diagChoice(retention?.storage_state, ["available", "unavailable"]);
    lines.push(tr("存储状态: {0}", [storage]));
    const events = monitorSnapshot.failure_events;
    if (!Array.isArray(events) || !events.length) {
      lines.push(Array.isArray(events) && storage === "available" ? tr("- 无") : tr("- 未知"));
    } else {
      events.slice(0, 5).forEach((ev) => {
        lines.push(
          `- ${timestamp(ev?.recorded_at)} | ${instance(null, ev?.provider_tag)} | status=${diagChoice(ev?.status, diagTurnFailures)} | code=${diagError(ev?.error_code)} | mode=${diagChoice(ev?.mode, ["chat", "tools"])} | elapsed=${diagElapsed(ev?.elapsed_ms)} | attempt=${diagCount(ev?.attempt)} | stop=${diagKey(ev?.stop_reason, stopReasonLabels)} | fallback=${formatDiagFallback(ev)} | tool_handoff=${formatDiagBool(ev?.tool_handed_off)} | perm_denials=${diagCount(ev?.permission_denial_count)}`,
        );
      });
    }
  }

  lines.push("", tr("[额度查询诊断（已加载快照）]"));
  if (!quotaDiag) {
    lines.push(tr("额度诊断: 未知"));
  } else {
    lines.push(
      tr("能力状态: {0} · CLI 版本: {1}", [quotaDiag.capability, quotaDiag.cli_version]),
      tr("额度获取时间: {0} · 快照标记过期={1} · 额度组数={2}", [quotaDiag.fetched_at, quotaDiag.stale, quotaDiag.groups_count]),
      tr("错误码: {0}", [quotaDiag.error_code]),
      tr("查询方式: {0} · 自动刷新支持={1}", [quotaDiag.query_method ?? diagUnknown, quotaDiag.auto_refresh_supported ?? diagUnknown]),
    );
  }

  return lines.join("\n");
}

export function mountDiagnosticCopy({$, copyText, store, readReport}) {
  let diagnosticCopy;
  $("copy-diagnostics").onclick = copyDiagnostics;

  function clear() {
    diagnosticCopy = null;
    $("diag-report-fallback").value = "";
    $("diag-report-fallback").hidden = true;
  }

  async function copyDiagnostics() {
    if (!store.isLive() || !store.setup) return false;
    if (diagnosticCopy) return diagnosticCopy;
    const text = readReport();
    const attempt = copyText(text, $("copy-diagnostics"), $("diag-report-fallback"), {revealFallback: true});
    diagnosticCopy = attempt;
    try {
      return await attempt;
    } finally {
      if (diagnosticCopy === attempt) diagnosticCopy = null;
    }
  }

  return {copyDiagnostics, clear};
}
