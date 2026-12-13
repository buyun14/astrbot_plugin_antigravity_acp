import {getLanguage, t} from "./i18n.js";
export const activeLogin = (login) => Boolean(login?.busy);
export const stages = {
  discovery: "查找 CLI", isolation: "检查隔离目录", authentication: "检查认证",
  initialize: "ACP 握手", "session/new": "验证登录", model_catalog: "读取模型目录",
  model_selection: "检查模型档位", complete: "检查通过",
};
export const loginStates = {
  starting: "正在启动", waiting: "等待授权",
  verifying: "正在验证", failed: "登录操作未完成", cancelled: "已取消",
};
export const EXPLICIT_EFFORTS = ["low", "medium", "high", "xhigh"];
export const VALID_EFFORTS = ["default", ...EXPLICIT_EFFORTS];
export const effortLabels = {default: "CLI默认", low: "低", medium: "中", high: "高", xhigh: "极高", invalid: "无效配置"};
export const toolsModeLabels = {chat: "纯聊天", inherit: "跟随总闸", tools: "工具模式", invalid: "无效配置"};
export const turnStatusLabels = {ok: "成功", error: "失败", cancelled: "取消", short_circuited: "预检/熔断拦截", unknown: "未知"};
export const rebuildReasonLabels = {
  no_identity: "无会话标识",
  abort: "请求中断",
  previous_error: "上轮异常",
  upstream_compaction_detected: "疑似上下文压缩",
  process_dead: "子进程已退出",
  idle_expired: "空闲超时回收",
  pool_evicted: "会话池淘汰",
  manual_rebuild: "手动重建",
  runtime_restart: "实例重启",
  cold_start: "冷启动",
  system_changed: "系统提示变更",
  model_changed: "底层模型变更",
  effort_changed: "思考档位变更",
  tool_hash_changed: "工具列表变更",
  tool_ledger_limit: "工具账本上限",
  history_rewrite: "历史消息重写",
  history_host_trim: "宿主裁剪历史",
  history_append_gap: "历史断档",
  unknown: "其他原因",
};
export const fallbackReasonLabels = {
  policy_denial: "策略拒绝，已禁止重放",
  builtin_grant: "内置工具已授权，禁止重放",
  builtin_observed: "内置工具已执行，禁止重放",
  tool_handoff: "已交接宿主工具，禁止重放",
  tool_continuation: "已进入工具续轮，禁止重放",
  visible_prefix: "已输出可见正文，禁止重放",
  no_visible_prefix: "无可见输出，保留备用模型资格",
};
export const stopReasonLabels = {
  end_turn: "正常结束",
  max_tokens: "达到输出上限",
  cancelled: "已取消",
  error: "执行出错",
  failed: "执行失败",
  failure: "请求失败",
  agent_error: "代理异常",
  execution_error: "运行异常",
  internal_error: "内部异常",
};
export const transportLabels = {loopback_hmac: "本机认证连接", unix_socket: "Unix Socket", unsupported: "当前平台不支持"};
export const supervisionLabels = {windows_job: "Windows Job Object", windows_taskkill_fallback: "taskkill 回退", posix_process_group: "独立进程组"};
export const minimalToolsLabels = {inactive: "未启用精简", flag_available_unverified: "支持参数（待验收）", unsupported: "CLI 不支持"};
export const faultLabels = {
  RATE_LIMIT: "请求受限", QUOTA: "额度不足", AUTH: "认证失败", AUTH_BRIDGE: "认证桥接失败",
  REGION: "出口地区不受支持", POLICY: "账号受限或使用违规",
  TIMEOUT: "请求超时", NETWORK: "网络异常", PROXY: "代理异常", PROXY_AUTH: "代理认证失败",
  TLS: "证书/TLS 异常", TRANSPORT: "传输中断", BACKPRESSURE: "并发过载", BUSY: "实例忙碌",
  CANCELLED: "已取消", EMPTY: "空响应", UPSTREAM: "上游异常", PROTOCOL: "协议异常",
  TOOL_PERMISSION: "工具权限受限", CLI_CHANGED: "CLI 已变更，待重新检测",
};
export const permissionDetails = {
  path_access_denied: "无法访问 CLI 路径",
  missing_execute_bits: "CLI 缺少执行权限位",
  missing_execute_bits_with_backup: "CLI 缺少执行权限位，同目录发现可执行的旧版备份",
  execute_denied: "CLI 已有执行权限位但无法执行",
};

// 官方 CLI 额度固定脱敏错误文案（严格按契约 error.code 映射）
export const quotaErrorMessages = {
  POLICY: "请停止重试，在官方客户端核对账号状态与服务条款。",
  REGION: "当前地区不受支持，请核对官方服务可用范围。",
  AUTH: "额度查询的认证检查未通过。若此前已登录，请先检查网络或代理能否连接 Google 认证域名。需要登录时请前往「环境与认证」。",
  NETWORK: "额度查询遇到网络异常，请检查网络、DNS 和代理后重试。",
  TLS: "额度查询遇到 TLS 连接异常，请检查代理连通性、证书链和系统时间。",
  PROXY: "额度查询无法通过代理连接，请检查代理配置和连接状态。",
  PROXY_AUTH: "额度查询的代理认证失败，请检查代理认证配置。",
  TIMEOUT: "额度查询超时，请检查网络或代理设置后重试。",
  NOT_INSTALLED: "未检测到官方 AGY CLI，请先在「环境与认证」完成安装配置。",
  PERMISSION: "无法执行 AGY CLI，请在「环境与认证」重新检测并检查权限。",
  UNSUPPORTED: "当前官方 CLI 版本暂不支持额度查询，请升级 CLI 后重试。",
  QUOTA_FORMAT: "未能解析官方 CLI 返回的额度信息，请稍后重试或检查 CLI 版本。",
  QUOTA_FAILED: "官方 CLI 额度查询失败，请稍后重试。",
  ENV_CHANGED: "检测到登录环境已变更，旧缓存已清空，请点击「刷新额度」重新获取。",
  CLI_CHANGED: "CLI 文件已变更，请点击「刷新额度」重新获取。",
};

export const quotaWindowLabels = {
  "5h": "5 小时窗口",
  weekly: "周窗口",
  daily: "日窗口",
  monthly: "月窗口",
};

export const quotaBucketNameLabels = {
  "Weekly Limit Remaining": "每周剩余",
  "Five Hour Limit Remaining": "5 小时剩余",
  "Daily Limit Remaining": "每日剩余",
  "Monthly Limit Remaining": "每月剩余",
};

export const quotaQueryMethodLabels = {
  usage_subcommand: "官方 agy usage",
  legacy_slash_usage: "旧版 /usage",
};

export const toolPolicyChoiceLabels = {
  deny: "拒绝",
  allow_once: "单次允许",
  allow: "允许",
};

export const toolCapabilityLabels = {
  supported: {text: "支持", state: "ready"},
  experimental: {text: "实验性", state: "warn"},
  unverified: {text: "未验证", state: "warn"},
  unsupported: {text: "暂不支持", state: ""},
};

export const toolSourceSections = {
  mcp: {title: "AstrBot MCP 工具", desc: ""},
  builtin: {title: "AGY CLI 内置工具", desc: ""},
};

// 契约注册的聊天管理员指令清单

export function formatFaultBrief(code) {
  if (!code) return t("请求异常");
  return t(faultLabels[code]) || t("请求异常");
}

export function formatQuotaError(error) {
  if (!error || typeof error !== "object") return "";
  return t(quotaErrorMessages[error.code]) || t("额度查询暂不可用，请稍后重试。");
}

export function formatQuotaWindow(win) {
  if (typeof win !== "string" || !win.trim()) return "";
  return t(quotaWindowLabels[win]) || win;
}

export function formatQuotaQueryMethod(method) {
  if (typeof method !== "string" || !Object.hasOwn(quotaQueryMethodLabels, method)) return "";
  return t(quotaQueryMethodLabels[method]);
}

export function globalEffortText(globalEffort = "default") {
  return globalEffort === "default"
    ? t("跟随全局（CLI默认）")
    : t("跟随全局（{0}）", [t(effortLabels[globalEffort]) || globalEffort]);
}

export function formatEffortBadge(effort, globalEffort) {
  if (effort === "default") return globalEffortText(globalEffort);
  return t("思考：{0}", [t(effortLabels[effort]) || effort]);
}

export const monitorCount = value => Number.isFinite(value) ? value.toLocaleString() : "未知";
export const monitorPercent = value => Number.isFinite(value) ? `${(value * 100).toFixed(1)}%` : "未知";

export function formatCompactTokens(value) {
  if (!Number.isFinite(value)) return "未知";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(2)}M`;
  if (value >= 10_000) return `${(value / 1_000).toFixed(1)}k`;
  return value.toLocaleString();
}

export function monitorTime(value) {
  const date = new Date(value);
  if (!value || !Number.isFinite(date.getTime())) return "未报告";
  try {
    return date.toLocaleString(getLanguage(), {
      year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    });
  } catch {
    return date.toLocaleString();
  }
}

export function formatLocalShortDateTime(date) {
  try {
    return date.toLocaleString(getLanguage(), {
      month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
    });
  } catch {
    return date.toLocaleString();
  }
}

export function monitorShortTime(value) {
  const date = new Date(value);
  if (!value || !Number.isFinite(date.getTime())) return "未报告";
  try {
    return date.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false});
  } catch {
    return date.toLocaleTimeString();
  }
}

export function monitorAgo(value) {
  const timestamp = value ? Date.parse(value) : NaN;
  if (!Number.isFinite(timestamp)) return t("时间未报告");
  const seconds = Math.max(0, Math.floor((Date.now() - timestamp) / 1000));
  if (seconds < 60) return t("刚刚");
  if (seconds < 3600) return t("{0} 分钟前", [Math.floor(seconds / 60)]);
  return t("{0} 小时前", [Math.floor(seconds / 3600)]);
}

export function formatDuration(ms) {
  if (!Number.isFinite(ms)) return "未知";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(ms >= 10000 ? 1 : 2)} s`;
}

export function diagTimestamp(value) {
  const iso = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$/;
  if (typeof value !== "string" || iso.exec(value)?.[0] !== value) return null;
  const date = new Date(value);
  // Date 会把部分非法日期进位；不能把它们当作有效观测时间。
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 19) === value.slice(0, 19) ? date : null;
}

export function latestServiceObservation(config, monitor) {
  const key = routing => {
    const stamp = routing?.last_observed_at;
    if (typeof routing?.last_observed_provider_id !== "string" || !routing.last_observed_provider_id || !diagTimestamp(stamp)) return "";
    // Python 时间戳可能包含微秒，直接用 Date 比较会丢失精度。
    return stamp.replace(/(?:\.(\d+))?(?:Z|\+00:00)$/, (_, fraction = "") => `.${fraction.padEnd(6, "0")}`);
  };
  const configKey = key(config), monitorKey = key(monitor);
  return monitorKey > configKey ? monitor : configKey ? config : null;
}

export function formatQuotaFraction(fraction) {
  if (typeof fraction !== "number" || !Number.isFinite(fraction) || fraction < 0 || fraction > 1) {
    return {valid: false, text: t("未知"), pct: null, level: "unknown"};
  }
  const pct = fraction * 100;
  const rounded = Math.round(pct);
  const text = Math.abs(pct - rounded) < 0.05 ? `${rounded}%` : `${pct.toFixed(1)}%`;
  const level = fraction <= 0.15 ? "low" : fraction <= 0.4 ? "warn" : "ok";
  return {valid: true, text, pct, level};
}

export function formatQuotaReset(resetTime, nowMs = Date.now()) {
  if (resetTime === null) return {text: t("重置时间：不适用"), applicable: false};
  const ts = Date.parse(resetTime);
  if (typeof resetTime !== "string" || !Number.isFinite(ts)) return {text: t("重置时间：未知"), applicable: false};
  if (ts <= 86_400_000) return {text: t("重置时间：不适用"), applicable: false};
  const localStr = formatLocalShortDateTime(new Date(ts));
  const diffMs = ts - nowMs;
  if (diffMs <= 0) return {text: t("已到重置时间（{0}）", [localStr]), applicable: true};
  const totalMinutes = Math.max(1, Math.round(diffMs / 60_000));
  const days = Math.floor(totalMinutes / 1440);
  const hours = Math.floor((totalMinutes % 1440) / 60);
  const minutes = totalMinutes % 60;
  let countdown;
  if (days > 0) countdown = hours > 0 ? t("{0} 天 {1} 小时后重置", [days, hours]) : t("{0} 天后重置", [days]);
  else if (hours > 0) countdown = minutes > 0 ? t("{0} 小时 {1} 分钟后重置", [hours, minutes]) : t("{0} 小时后重置", [hours]);
  else countdown = t("{0} 分钟后重置", [minutes]);
  return {text: `${countdown} · ${localStr}`, applicable: true};
}
export function panelRouting(config, monitor) {
  const routing = config ?? monitor;
  const observed = latestServiceObservation(routing, monitor);
  return observed ? {...routing, last_observed_provider_id: observed.last_observed_provider_id,
    last_observed_at: observed.last_observed_at} : routing;
}

// 诊断字段只接受公开枚举或受限格式。
const riskCodes = ["AUTH", "QUOTA", "RATE_LIMIT", "REGION", "POLICY"];
export function riskSignals(traffic) {
  const rows = traffic?.risk_signals;
  return Array.isArray(rows) && rows.length <= riskCodes.length
    && rows.every(row => riskCodes.includes(row?.code)) ? rows : null;
}

const diagErrorCodes = new Set(`
  AUTH AUTH_BRIDGE BACKPRESSURE BUSY CANCELLED CLOSED CONFIG EMPTY IMAGE_CAPABILITY
  INPUT INPUT_LIMIT LAUNCH LOGIN_EXPIRED LOGIN_URL MODEL NOT_INSTALLED NO_MODELS
  OUTPUT_LIMIT PERMISSION PROTOCOL RATE_LIMIT QUOTA REGION POLICY STARTUP_EXIT STOP TIMEOUT
  TOOLS_DISABLED TOOL_ARGUMENTS TOOL_BUDGET TOOL_CANCELLED TOOL_CHOICE
  TOOL_CONCURRENCY TOOL_CONTEXT TOOL_DUPLICATE TOOL_HISTORY TOOL_ID TOOL_PERMISSION
  TOOL_PROTOCOL TOOL_RESULT TOOL_RESULT_LIMIT TOOL_SCHEMA TOOL_SESSION TOOL_STALE
  TOOL_TERMINATED TOOL_TIMEOUT TOOL_UNKNOWN TRANSPORT UNSUPPORTED UPSTREAM
  CLI_CHANGED CLI_WRAPPER COMMAND_NOT_FOUND PROXY_AUTH PROXY NETWORK TLS IMAGE IMAGE_BYTES IMAGE_COUNT
  IMAGE_DOWNLOAD IMAGE_EOI IMAGE_FORMAT IMAGE_MIME IMAGE_PATH IMAGE_PIXELS IMAGE_SSRF
  IMAGE_TIMEOUT IMAGE_URL IMAGES_DISABLED HOST ROUTE_MISMATCH REFERENCE_BLOCKED
  LOCAL UNKNOWN ENV_CHANGED QUOTA_FORMAT QUOTA_FAILED
`.trim().split(/\s+/));
const diagVersionPattern = /^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:(?:a|b|rc|[-.]?(?:alpha|beta|dev|post|rc))\.?[0-9]{1,4})?$/;
export const diagUnknown = "未知";
export const diagChoice = (value, allowed) => allowed.includes(value) ? value : diagUnknown;
export const diagPattern = (value, pattern) => typeof value === "string" && pattern.exec(value)?.[0] === value;
export const diagVersion = value => diagPattern(value, diagVersionPattern) ? value : diagUnknown;
export const diagError = value => diagErrorCodes.has(value) ? value : diagUnknown;
export const diagCount = value => Number.isSafeInteger(value) && value >= 0 ? value : diagUnknown;
export function formatDiagBool(value, yes = "是", no = "否") {
  return value === true ? yes : value === false ? no : "未知";
}
export function formatDiagCapabilities(caps) {
  const format = value => formatDiagBool(value, "true", "false");
  const mcp = caps?.mcpCapabilities, prompt = caps?.promptCapabilities;
  return `MCP(http=${format(mcp?.http)}, sse=${format(mcp?.sse)}) · 模态(img=${format(prompt?.image)}, audio=${format(prompt?.audio)})`;
}
export function formatVerifiedChecks(checks) {
  return [["initialize", "握手"], ["session_new", t("新建会话")], ["model_selection", "选模"]]
    .map(([key, label]) => `${label}=${checks?.[key] === true ? "通过" : diagUnknown}`).join(" · ");
}
