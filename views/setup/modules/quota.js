import {getLanguage, t} from "./i18n.js";
import {isAuthDeniedError, parseBridgeError} from "./api.js";
import {activeLogin, diagChoice, diagCount, diagError, diagTimestamp, diagUnknown, diagVersion, formatDiagBool,
  formatLocalShortDateTime, formatQuotaError, formatQuotaFraction, formatQuotaQueryMethod, formatQuotaReset,
  formatQuotaWindow, quotaBucketNameLabels} from "./formatters.js";

export const quotaAutoRefreshKey = "agy-acp.quota.auto_refresh";
export const quotaAutoIntervalKey = "agy-acp.quota.auto_interval";
export const quotaAutoIntervals = [60, 120, 300];
const DEFAULT_AUTO_INTERVAL = 60;
const MAX_RETRY_BACKOFF_SECONDS = 300;
const RESET_BUFFER_MS = 2000;
const MAX_TIMEOUT_MS = 2_147_483_647;
const TRANSIENT_CLIENT_STOP_CODES = new Set(["CLOSED", "CSRF_EXPIRED", "LOGIN_BUSY", "CONFIG", "UNSUPPORTED"]);
const QUERY_METHODS = ["usage_subcommand", "legacy_slash_usage", "unsupported"];
const MANUAL_RETRY_CODES = new Set([
  "AUTH", "REGION", "POLICY", "NOT_INSTALLED", "PERMISSION", "UNSUPPORTED", "ENV_CHANGED", "CLI_CHANGED",
]);
const RETRY_MODES = ["none", "cooldown", "manual"];

function extractQuotaDiag(raw) {
  if (!raw || typeof raw !== "object") return null;
  const fetched = diagTimestamp(raw.fetched_at);
  const error = Object.hasOwn(raw, "error_code") ? raw.error_code : raw.error === null ? null : raw.error?.code;
  const capability = diagChoice(raw.capability, ["supported", "unsupported"]);
  const queryMethod = diagChoice(raw.query_method, QUERY_METHODS);
  const knownError = diagError(error) !== diagUnknown;
  const noResult = raw.fetched_at === null && (knownError || (error === null && raw.capability === "unknown"));
  return {
    capability,
    cli_version: diagVersion(raw.cli_version),
    fetched_at: fetched?.toISOString() ?? (noResult ? "无成功查询记录" : diagUnknown),
    stale: fetched || knownError ? formatDiagBool(raw.stale) : diagUnknown,
    groups_count: fetched ? diagCount(raw.groups_count ?? (Array.isArray(raw.groups) ? raw.groups.length : null)) : diagUnknown,
    error_code: error === null && fetched ? "无" : diagError(error),
    query_method: queryMethod,
    auto_refresh_supported: formatDiagBool(raw.auto_refresh_supported),
  };
}

function getSafeStorage(win) {
  try {
    return win?.localStorage ?? null;
  } catch {
    return null;
  }
}

function readAutoPreference(win) {
  let enabled = true;
  let interval = DEFAULT_AUTO_INTERVAL;
  try {
    const storage = getSafeStorage(win);
    const rawEnabled = storage?.getItem?.(quotaAutoRefreshKey);
    if (rawEnabled === "false") enabled = false;
    else if (rawEnabled === "true") enabled = true;
    const rawInterval = Number(storage?.getItem?.(quotaAutoIntervalKey));
    if (quotaAutoIntervals.includes(rawInterval)) interval = rawInterval;
  } catch { /* storage may be blocked in the host iframe */ }
  return {enabled, interval};
}

function writeStorageItem(win, key, value) {
  try {
    getSafeStorage(win)?.setItem?.(key, String(value));
  } catch { /* storage may be blocked in the host iframe */ }
}

function hasSnapshotResetElapsed(snap, nowMs = Date.now()) {
  const fetchedMs = diagTimestamp(snap?.fetched_at)?.getTime();
  if (!Number.isFinite(fetchedMs) || !Array.isArray(snap?.groups)) return false;
  for (const group of snap.groups) {
    const buckets = Array.isArray(group?.buckets) ? group.buckets : [];
    for (const bucket of buckets) {
      const resetMs = diagTimestamp(bucket?.reset_time)?.getTime();
      if (Number.isFinite(resetMs) && resetMs > fetchedMs && resetMs <= nowMs) {
        return true;
      }
    }
  }
  return false;
}

export function mountQuota({window, dom: {$, badge, el}, store, api, setTimeout, clearTimeout, recover}) {
  let quotaSnapshot = null, quotaDiagSnapshot = null, quotaMeta = null, quotaLoginEnv = null;
  let quotaLoading = false, quotaRequestError = "", quotaClientFailures = 0, quotaClientRetryAt = 0;
  let quotaClientErrorFetchedAt;
  let quotaServerRetryAt = 0, quotaServerRetryKey = "", quotaLastAttemptAt = 0;
  let quotaLastPostAt = 0, quotaLastPostFetchedAt = null, drawerScopeKey = null;
  let quotaCountdownTimer, autoRefreshTimer, resetTriggerTimer;
  let autoRefreshDeadlineMs = 0, resetTriggerDeadlineMs = 0;
  let quotaRead, quotaSyncRead, quotaPost, quotaVisitPending = true;
  let quotaSequence = 0, quotaAccepted = 0, quotaCliRevision, quotaEnvRevision, resetRows = [], bodyKey;
  const triggeredResetKeys = new Set();

  const initialPref = readAutoPreference(window);
  let autoEnabled = initialPref.enabled;
  let autoInterval = initialPref.interval;

  function nextRequest() {
    return ++quotaSequence;
  }

  function extractQuotaMeta(raw) {
    if (!raw || typeof raw !== "object") return null;
    const errorCode = Object.hasOwn(raw, "error_code") ? raw.error_code : raw.error === null ? null : raw.error?.code;
    const queryMethod = QUERY_METHODS.includes(raw.query_method) ? raw.query_method : "unknown";
    const retryMode = RETRY_MODES.includes(raw.retry_mode)
      ? raw.retry_mode
      : MANUAL_RETRY_CODES.has(errorCode)
        ? "manual"
        : errorCode ? "cooldown" : "none";
    const retryAfter = typeof raw.retry_after_seconds === "number" && Number.isFinite(raw.retry_after_seconds) && raw.retry_after_seconds >= 0
      ? Math.ceil(raw.retry_after_seconds)
      : null;
    return {
      query_method: queryMethod,
      auto_refresh_supported: raw.auto_refresh_supported === true && queryMethod === "usage_subcommand",
      retry_mode: retryMode,
      retry_after_seconds: retryAfter,
      capability: raw.capability ?? "unknown",
      login_env: typeof raw.login_env === "string" && raw.login_env ? raw.login_env : null,
      cache_ttl_seconds: typeof raw.cache_ttl_seconds === "number" && Number.isFinite(raw.cache_ttl_seconds) && raw.cache_ttl_seconds > 0
        ? raw.cache_ttl_seconds
        : DEFAULT_AUTO_INTERVAL,
    };
  }

  function applyServerRetryState(raw, {full = false, fromPost = false} = {}) {
    if (!raw || typeof raw !== "object") {
      quotaServerRetryAt = 0;
      quotaServerRetryKey = "";
      return;
    }
    const meta = extractQuotaMeta(raw);
    const errorCode = Object.hasOwn(raw, "error_code") ? raw.error_code : raw.error === null ? null : raw.error?.code;
    const stateKey = `${raw.cli_revision ?? ""}|${raw.env_revision ?? ""}|${raw.fetched_at ?? ""}|${errorCode ?? ""}|${raw.consecutive_failures ?? ""}|${meta.retry_mode}`;
    if (meta.retry_mode === "cooldown") {
      if (full || stateKey !== quotaServerRetryKey || quotaServerRetryAt <= 0) {
        const waitSec = Number.isFinite(meta.retry_after_seconds) && meta.retry_after_seconds >= 0
          ? meta.retry_after_seconds
          : DEFAULT_AUTO_INTERVAL;
        const now = Date.now();
        quotaServerRetryAt = now + waitSec * 1000;
        quotaLastAttemptAt = now;
      }
    } else {
      quotaServerRetryAt = 0;
      if (full && !raw.error && (fromPost || quotaClientFailures === 0)) quotaLastAttemptAt = Date.now();
    }
    quotaServerRetryKey = stateKey;
  }

  function isAutoRefreshSupported() {
    const meta = quotaSnapshot ? extractQuotaMeta(quotaSnapshot) : quotaMeta;
    if (!meta) return false;
    if (meta.capability === "unsupported" || meta.query_method === "unsupported") return false;
    return meta.auto_refresh_supported === true;
  }

  function isManualRetryOnly() {
    const meta = quotaSnapshot ? extractQuotaMeta(quotaSnapshot) : quotaMeta;
    const errorCode = quotaSnapshot?.error?.code ?? quotaDiagSnapshot?.error_code;
    if (meta?.retry_mode === "manual") return true;
    return MANUAL_RETRY_CODES.has(errorCode);
  }

  function clearAutoTimers() {
    clearTimeout(autoRefreshTimer);
    autoRefreshTimer = undefined;
    autoRefreshDeadlineMs = 0;
    clearTimeout(resetTriggerTimer);
    resetTriggerTimer = undefined;
    resetTriggerDeadlineMs = 0;
  }

  function canReadQuota() {
    return store.canReadMonitor() && Boolean(store.setup?.csrf) && !activeLogin(store.setup.login);
  }

  function canAutoRefresh() {
    return canReadQuota() && autoEnabled && isAutoRefreshSupported() && !isManualRetryOnly();
  }

  // 额度卡片、诊断和是否自动查询共用一次接收判定。
  function acceptQuota(raw, request, full = false, {fromPost = false} = {}) {
    const cliRevision = raw?.cli_revision;
    if (Number.isInteger(cliRevision) && quotaCliRevision !== undefined && cliRevision < quotaCliRevision) {
      return false;
    }
    const envRevision = raw?.env_revision;
    if (Number.isInteger(envRevision) && quotaEnvRevision !== undefined && envRevision < quotaEnvRevision
      && (cliRevision === undefined || cliRevision <= quotaCliRevision)) {
      return false;
    }
    const cliChanged = Number.isInteger(cliRevision) && cliRevision !== quotaCliRevision;
    const envRevChanged = Number.isInteger(envRevision) && quotaEnvRevision !== undefined && envRevision !== quotaEnvRevision;
    if (request <= quotaAccepted && !cliChanged && !envRevChanged) return false;
    if (full && (raw?.schema_version !== 1 || !Array.isArray(raw.groups)
      || raw.groups.some(group => !group || typeof group !== "object"
        || (Array.isArray(group.buckets) && group.buckets.some(bucket => !bucket || typeof bucket !== "object"))))) {
      throw new Error("quota schema");
    }
    const prevDiag = quotaDiagSnapshot;
    const diagnostic = extractQuotaDiag(raw);
    const nextMeta = extractQuotaMeta(raw);
    const nextEnv = nextMeta?.login_env ?? null;
    const envChanged = Boolean((quotaLoginEnv && nextEnv && nextEnv !== quotaLoginEnv) || envRevChanged);
    const sameDiag = JSON.stringify(diagnostic) === JSON.stringify(prevDiag);
    if (!full && quotaRead && sameDiag && !cliChanged && !envChanged) {
      // 等价的轮询摘要不应覆盖尚未返回的首次完整 monitor/quota 读取。
      return false;
    }
    if (cliChanged || envChanged) {
      if (cliChanged) quotaCliRevision = cliRevision;
      if (Number.isInteger(envRevision)) quotaEnvRevision = envRevision;
      quotaClientFailures = 0;
      quotaClientRetryAt = 0;
      quotaClientErrorFetchedAt = undefined;
      quotaServerRetryAt = 0;
      quotaServerRetryKey = "";
      quotaLastAttemptAt = 0;
      quotaLastPostAt = 0;
      quotaLastPostFetchedAt = null;
      drawerScopeKey = null;
      bodyKey = undefined;
      triggeredResetKeys.clear();
      clearAutoTimers();
      if (!full) {
        quotaSnapshot = null;
        quotaRequestError = "";
      }
    }
    if (Number.isInteger(envRevision)) quotaEnvRevision = envRevision;
    if (full) {
      quotaSnapshot = raw;
      if (nextEnv) quotaLoginEnv = nextEnv;
      else if (raw === null) quotaLoginEnv = null;
      if (!raw.error) {
        const refreshedElsewhere = raw.stale === false
          && typeof raw.fetched_at === "string" && raw.fetched_at
          && raw.fetched_at !== quotaClientErrorFetchedAt;
        if (fromPost || refreshedElsewhere) {
          quotaClientFailures = 0;
          quotaClientRetryAt = 0;
          quotaClientErrorFetchedAt = undefined;
        }
      }
      if (fromPost && !raw.error && raw.fetched_at && raw.stale !== true) {
        quotaLastPostAt = Date.now();
        quotaLastPostFetchedAt = raw.fetched_at;
      }
      applyServerRetryState(raw, {full: true, fromPost});
    } else if (cliChanged || envChanged || diagnostic === null || diagnostic.error_code === "AUTH" || diagnostic.fetched_at === "无成功查询记录") {
      quotaSnapshot = null;
      if (quotaRead || envChanged || cliChanged) quotaVisitPending = true;
      applyServerRetryState(raw, {full: false});
    } else if (!sameDiag) {
      applyServerRetryState(raw, {full: false});
      if (quotaSnapshot && prevDiag && diagnostic
        && prevDiag.fetched_at === diagnostic.fetched_at
        && prevDiag.error_code === diagnostic.error_code
        && prevDiag.groups_count === diagnostic.groups_count
        && prevDiag.stale !== diagnostic.stale) {
        // 仅有缓存 TTL 过期状态翻转为 true：就地更新过期标志，不触发额外的 GET 或 POST。
        quotaSnapshot = {...quotaSnapshot, stale: raw.stale === true};
      } else {
        // 同环境/同 CLI 下其他标签页或命令更新了快照：保留旧卡片不闪烁，通过只读 GET 同步（绝不自动 POST）。
        void syncQuotaCacheReadOnly();
      }
    }
    quotaDiagSnapshot = diagnostic;
    quotaMeta = nextMeta;
    if (nextEnv) quotaLoginEnv = nextEnv;
    else if (raw === null) quotaLoginEnv = null;
    quotaAccepted = Math.max(request, quotaAccepted);
    return true;
  }

  function acceptSetupDiagnostic(data, request) {
    if (data && typeof data === "object") {
      const nextRev = data.cli_revision;
      const nextEnvRev = data.env_revision;
      if (Number.isInteger(nextRev) && quotaCliRevision !== undefined && nextRev < quotaCliRevision) {
        return;
      }
      if (Number.isInteger(nextEnvRev) && quotaEnvRevision !== undefined && nextEnvRev < quotaEnvRevision
        && (nextRev === undefined || nextRev <= quotaCliRevision)) {
        return;
      }
      if (request && request <= quotaAccepted
        && (nextRev === undefined || nextRev === quotaCliRevision)
        && (nextEnvRev === undefined || nextEnvRev === quotaEnvRevision)) {
        return;
      }
      const nextEnv = typeof data.login_env === "string" && data.login_env ? data.login_env : null;
      const envChanged = Boolean(
        (quotaLoginEnv && nextEnv && nextEnv !== quotaLoginEnv)
        || (Number.isInteger(nextEnvRev) && quotaEnvRevision !== undefined && nextEnvRev > quotaEnvRevision),
      );
      const cliChanged = Number.isInteger(nextRev) && quotaCliRevision !== undefined && nextRev > quotaCliRevision;
      if (envChanged || cliChanged) {
        if (quotaPost) quotaPost.invalid = true;
        quotaRead = null;
        quotaSyncRead = null;
        quotaLoading = false;
        quotaSnapshot = null;
        quotaRequestError = "";
        quotaVisitPending = true;
        bodyKey = undefined;
        if (request) acceptQuota(data, request);
        renderQuota();
        return;
      }
    }
    if (request && (!quotaPost || quotaPost.invalid)) acceptQuota(data, request);
    renderQuota();
  }

  function canInvalidateForLogin(data, request) {
    if (!data || typeof data !== "object") {
      return !request || request > quotaAccepted;
    }
    const nextRev = data.cli_revision;
    if (Number.isInteger(nextRev) && quotaCliRevision !== undefined && nextRev < quotaCliRevision) {
      return false;
    }
    const nextEnvRev = data.env_revision;
    if (Number.isInteger(nextEnvRev) && quotaEnvRevision !== undefined && nextEnvRev < quotaEnvRevision
      && (nextRev === undefined || nextRev <= quotaCliRevision)) {
      return false;
    }
    if (request && request <= quotaAccepted
      && (nextRev === undefined || nextRev === quotaCliRevision)
      && (nextEnvRev === undefined || nextEnvRev === quotaEnvRevision)) {
      return false;
    }
    return true;
  }

  function invalidateQuota({clearDiagnostic = false, detachPost = false, repaint = true, resetCliRevision = false} = {}) {
    quotaRead = null;
    quotaSyncRead = null;
    if (quotaPost) quotaPost.invalid = true;
    if (detachPost) quotaPost = null;
    quotaLoading = false;
    quotaSnapshot = null;
    quotaRequestError = "";
    quotaClientFailures = 0;
    quotaClientRetryAt = 0;
    quotaClientErrorFetchedAt = undefined;
    quotaServerRetryAt = 0;
    quotaServerRetryKey = "";
    quotaLastAttemptAt = 0;
    quotaLastPostAt = 0;
    quotaLastPostFetchedAt = null;
    drawerScopeKey = null;
    quotaVisitPending = true;
    if (resetCliRevision) {
      quotaCliRevision = undefined;
      quotaEnvRevision = undefined;
      quotaLoginEnv = null;
      triggeredResetKeys.clear();
    }
    if (clearDiagnostic) {
      quotaDiagSnapshot = null;
      quotaMeta = null;
      quotaEnvRevision = undefined;
      quotaLoginEnv = null;
      triggeredResetKeys.clear();
      quotaAccepted = nextRequest();
    }
    clearTimeout(quotaCountdownTimer);
    quotaCountdownTimer = undefined;
    clearAutoTimers();
    resetRows = [];
    bodyKey = undefined;
    if (repaint) renderQuota();
  }

  function scheduleQuotaCountdown() {
    clearTimeout(quotaCountdownTimer);
    quotaCountdownTimer = undefined;
    if (!canReadQuota() || !resetRows.some(({time}) => Date.parse(time) > Date.now())) return;
    quotaCountdownTimer = setTimeout(() => {
      if (!canReadQuota()) return;
      for (const {node, time} of resetRows) node.textContent = formatQuotaReset(time).text;
      scheduleQuotaCountdown();
    }, 60_000);
  }

  function currentRetryWaitSeconds(nowMs = Date.now()) {
    const serverWait = quotaServerRetryAt > nowMs
      ? Math.max(0, Math.ceil((quotaServerRetryAt - nowMs) / 1000))
      : 0;
    const clientWait = quotaClientRetryAt > nowMs
      ? Math.max(0, Math.ceil((quotaClientRetryAt - nowMs) / 1000))
      : 0;
    return Math.max(serverWait, clientWait);
  }

  function makeResetKey(snap, resetTime) {
    return `${snap?.login_env ?? ""}|${snap?.cli_revision ?? ""}|${snap?.fetched_at ?? ""}|${resetTime}`;
  }

  function findNextResetTarget(snap) {
    const fetchedMs = diagTimestamp(snap?.fetched_at)?.getTime();
    if (!Number.isFinite(fetchedMs) || !Array.isArray(snap?.groups)) return null;
    let best = null;
    for (const group of snap.groups) {
      const buckets = Array.isArray(group?.buckets) ? group.buckets : [];
      for (const bucket of buckets) {
        const resetTime = bucket?.reset_time;
        const resetMs = diagTimestamp(resetTime)?.getTime();
        if (!Number.isFinite(resetMs) || resetMs <= fetchedMs) continue;
        const key = makeResetKey(snap, resetTime);
        if (triggeredResetKeys.has(key)) continue;
        if (!best || resetMs < best.resetMs) {
          best = {resetTime, resetMs, key};
        }
      }
    }
    return best;
  }

  function scheduleResetTrigger() {
    if (!canAutoRefresh() || quotaLoading || quotaPost || quotaRead) {
      clearTimeout(resetTriggerTimer);
      resetTriggerTimer = undefined;
      resetTriggerDeadlineMs = 0;
      return;
    }
    if (currentRetryWaitSeconds() > 0 || quotaClientFailures > 0 || quotaSnapshot?.error) {
      clearTimeout(resetTriggerTimer);
      resetTriggerTimer = undefined;
      resetTriggerDeadlineMs = 0;
      return;
    }
    const target = findNextResetTarget(quotaSnapshot);
    if (!target) {
      clearTimeout(resetTriggerTimer);
      resetTriggerTimer = undefined;
      resetTriggerDeadlineMs = 0;
      return;
    }
    const nowMs = Date.now();
    const targetDeadlineMs = Math.max(nowMs + RESET_BUFFER_MS, target.resetMs + RESET_BUFFER_MS);
    const remainingMs = targetDeadlineMs - nowMs;
    const clamped = remainingMs > MAX_TIMEOUT_MS;
    const stepMs = clamped ? MAX_TIMEOUT_MS : remainingMs;
    const nextFireAt = nowMs + stepMs;
    if (resetTriggerTimer && Math.abs(nextFireAt - resetTriggerDeadlineMs) <= 1000) {
      return;
    }
    clearTimeout(resetTriggerTimer);
    resetTriggerDeadlineMs = nextFireAt;
    resetTriggerTimer = setTimeout(() => {
      resetTriggerTimer = undefined;
      resetTriggerDeadlineMs = 0;
      if (!canAutoRefresh()) return;
      if (clamped && targetDeadlineMs - Date.now() > 1000) {
        scheduleResetTrigger();
        return;
      }
      if (triggeredResetKeys.size > 50) triggeredResetKeys.clear();
      triggeredResetKeys.add(target.key);
      void runAutoRefreshTick();
    }, stepMs);
  }

  function effectiveFetchedMs(data) {
    const fetchedMs = diagTimestamp(data?.fetched_at)?.getTime();
    if (!Number.isFinite(fetchedMs)) return NaN;
    if (quotaLastPostAt > 0 && quotaLastPostFetchedAt === data?.fetched_at) {
      return Math.max(fetchedMs, quotaLastPostAt);
    }
    return fetchedMs;
  }

  function computeAutoDeadlineMs(nowMs = Date.now()) {
    const intervalMs = autoInterval * 1000;
    const retryAt = Math.max(quotaServerRetryAt, quotaClientRetryAt);
    const meta = quotaSnapshot ? extractQuotaMeta(quotaSnapshot) : quotaMeta;
    if (retryAt > nowMs || meta?.retry_mode === "cooldown" || quotaClientFailures > 0) {
      const anchor = quotaLastAttemptAt > 0 ? quotaLastAttemptAt : nowMs;
      return Math.max(retryAt, anchor + intervalMs, nowMs + 1000);
    }
    const fetchedMs = effectiveFetchedMs(quotaSnapshot);
    if (Number.isFinite(fetchedMs) && !quotaSnapshot?.stale && !quotaRequestError) {
      return Math.max(nowMs + 1000, fetchedMs + intervalMs);
    }
    if (quotaLastPostAt > nowMs - intervalMs && quotaLastPostFetchedAt === quotaSnapshot?.fetched_at) {
      return Math.max(nowMs + 1000, quotaLastPostAt + intervalMs);
    }
    if (autoRefreshDeadlineMs > nowMs) {
      return autoRefreshDeadlineMs;
    }
    return nowMs + intervalMs;
  }

  function scheduleAutoRefresh({forceReschedule = false} = {}) {
    if (!canAutoRefresh() || quotaLoading || quotaPost || quotaRead) {
      clearTimeout(autoRefreshTimer);
      autoRefreshTimer = undefined;
      autoRefreshDeadlineMs = 0;
      return;
    }
    const nowMs = Date.now();
    const nextDeadlineMs = computeAutoDeadlineMs(nowMs);
    if (!forceReschedule && autoRefreshTimer && Math.abs(nextDeadlineMs - autoRefreshDeadlineMs) <= 1000) {
      return;
    }
    clearTimeout(autoRefreshTimer);
    autoRefreshDeadlineMs = nextDeadlineMs;
    const delayMs = Math.max(1000, nextDeadlineMs - nowMs);
    autoRefreshTimer = setTimeout(() => {
      autoRefreshTimer = undefined;
      autoRefreshDeadlineMs = 0;
      if (!canAutoRefresh()) return;
      void runAutoRefreshTick();
    }, delayMs);
  }

  function isCacheFreshForInterval(data, nowMs = Date.now()) {
    if (!data || data.error) return false;
    const anchorMs = effectiveFetchedMs(data);
    if (!Number.isFinite(anchorMs)) return false;
    const confirmedNotStale = data.stale === false && quotaLastPostAt > 0 && quotaLastPostFetchedAt === data.fetched_at;
    if (data.stale === true && !confirmedNotStale) return false;
    if (hasSnapshotResetElapsed(data, nowMs) && !confirmedNotStale) return false;
    return nowMs - anchorMs < autoInterval * 1000;
  }

  async function syncQuotaCacheReadOnly() {
    if (quotaRead || quotaSyncRead || (quotaPost && !quotaPost.invalid) || !canReadQuota()) return;
    const read = {...store.ticket(), request: nextRequest()};
    quotaSyncRead = read;
    const current = () => quotaSyncRead === read && store.isCurrent(read) && canReadQuota();
    try {
      const data = await api.get("monitor/quota");
      if (!current()) return;
      renderQuota(data, read.request);
    } catch {
      // 后台只读同步失败时不覆盖当前有效快照，交由后续轮询或手动/自动刷新处理。
    } finally {
      if (quotaSyncRead === read) quotaSyncRead = null;
    }
  }

  async function runAutoRefreshTick() {
    if (!canAutoRefresh() || quotaRead || (quotaPost && !quotaPost.invalid)) return;
    quotaSyncRead = null;
    const startInterval = autoInterval;
    const read = {...store.ticket(), request: nextRequest()};
    quotaRead = read;
    const current = () => quotaRead === read && store.isCurrent(read) && canReadQuota();
    try {
      const data = await api.get("monitor/quota");
      if (!current() || !renderQuota(data, read.request)) return;
      if (data.retry_mode === "manual" || data.auto_refresh_supported !== true) {
        return;
      }
      if ((data.retry_mode === "cooldown" && Number.isFinite(data.retry_after_seconds) && data.retry_after_seconds > 0)
        || currentRetryWaitSeconds() > 0) {
        return;
      }
      if (autoInterval > startInterval || isCacheFreshForInterval(data)) {
        return;
      }
      quotaRead = null;
      if (canAutoRefresh()) {
        await refreshQuota(false);
      }
    } catch (error) {
      if (!current() || read.request <= quotaAccepted) return;
      handleQuotaRequestFailure(error, read.request, {isCacheRead: true});
    } finally {
      if (quotaRead === read) quotaRead = null;
      if (canAutoRefresh() && !quotaLoading && !quotaPost) {
        scheduleAutoRefresh({forceReschedule: true});
        scheduleResetTrigger();
      }
    }
  }

  function canRetainLastValidSnapshot() {
    if (!quotaSnapshot || !Array.isArray(quotaSnapshot.groups) || !quotaSnapshot.groups.length) return false;
    const snapEnv = quotaSnapshot.login_env;
    if (quotaLoginEnv && snapEnv && quotaLoginEnv !== snapEnv) return false;
    const snapRev = quotaSnapshot.cli_revision;
    if (Number.isInteger(snapRev) && quotaCliRevision !== undefined && snapRev !== quotaCliRevision) return false;
    const snapEnvRev = quotaSnapshot.env_revision;
    if (Number.isInteger(snapEnvRev) && quotaEnvRevision !== undefined && snapEnvRev !== quotaEnvRevision) return false;
    return true;
  }

  function handleQuotaRequestFailure(error, requestId, {isCacheRead = false} = {}) {
    const nowMs = Date.now();
    if (error?.message === "quota schema") {
      const keep = canRetainLastValidSnapshot();
      if (!keep) quotaSnapshot = null;
      quotaAccepted = Math.max(requestId, quotaAccepted);
      quotaRequestError = isCacheRead
        ? keep ? t("额度缓存格式异常，已保留上次有效结果，请稍后重试。") : t("额度缓存格式异常，请点击「刷新额度」重试。")
        : keep ? t("额度刷新返回格式异常，已保留上次有效结果，请稍后重试。") : t("额度刷新返回格式异常，请稍后重试。");
      if (isAutoRefreshSupported()) {
        quotaClientFailures += 1;
        quotaLastAttemptAt = nowMs;
        quotaClientErrorFetchedAt = quotaSnapshot?.fetched_at ?? null;
        quotaClientRetryAt = nowMs + Math.min(MAX_RETRY_BACKOFF_SECONDS, DEFAULT_AUTO_INTERVAL * (2 ** (quotaClientFailures - 1))) * 1000;
      }
      renderQuota();
      return;
    }

    const parsed = parseBridgeError(error);
    const authDenied = isAuthDeniedError(error);
    const nonTransient = authDenied
      || TRANSIENT_CLIENT_STOP_CODES.has(parsed.code)
      || (!parsed.code && parsed.status === 409)
      || (parsed.code === "CLOSED" && parsed.status === 503);

    if (nonTransient || !canRetainLastValidSnapshot()) {
      acceptQuota(null, requestId);
      quotaSnapshot = null;
      if (nonTransient) {
        quotaClientFailures = 0;
        quotaClientRetryAt = 0;
        quotaClientErrorFetchedAt = undefined;
      }
    } else {
      quotaAccepted = Math.max(requestId, quotaAccepted);
    }

    if (!nonTransient && isAutoRefreshSupported()) {
      quotaClientFailures += 1;
      quotaLastAttemptAt = nowMs;
      quotaClientErrorFetchedAt = quotaSnapshot?.fetched_at ?? null;
      quotaClientRetryAt = nowMs + Math.min(MAX_RETRY_BACKOFF_SECONDS, DEFAULT_AUTO_INTERVAL * (2 ** (quotaClientFailures - 1))) * 1000;
    }

    if (authDenied) {
      quotaRequestError = isCacheRead
        ? (parsed.code === "UNAUTHENTICATED"
          ? t("无权读取账号额度或登录已过期，请重新登录后重试。")
          : t("无权读取账号额度，请使用 AstrBot 管理员账号登录后重试。"))
        : t("无权刷新账号额度或登录已过期，请重新登录后重试。");
    } else if (parsed.code === "CLOSED") {
      quotaRequestError = isCacheRead ? t("插件已停用，请确认插件已启用后重试。") : t("插件已停用，请启用插件后再刷新额度。");
    } else if (parsed.code === "QUOTA_UNAVAILABLE") {
      quotaRequestError = t("额度服务暂不可用，请稍后再试。");
    } else if (parsed.code === "STORAGE_UNAVAILABLE") {
      quotaRequestError = t("本地统计暂不可用，请稍后再试。");
    } else if (parsed.code === "CSRF_EXPIRED") {
      quotaRequestError = t("页面已过期，请刷新页面后再试。");
      recover(error);
    } else if (parsed.code === "LOGIN_BUSY") {
      quotaRequestError = t("官方登录正在进行中，请等待登录完成后再刷新额度。");
    } else if (parsed.code === "BUSY") {
      quotaRequestError = t("其他操作正在进行中，请稍后再试。");
    } else if (!isCacheRead && (parsed.code === "CONFIG" || parsed.code === "UNSUPPORTED")) {
      quotaRequestError = t("当前操作不被允许，请刷新页面后重试。");
    } else if (!parsed.code && parsed.status === 503) {
      quotaRequestError = isCacheRead
        ? t("插件当前已停用或服务不可用（503），请确认插件已启用后重试。")
        : t("插件当前已停用（503），请启用插件后再刷新额度。");
    } else if (!parsed.code && parsed.status === 409) {
      quotaRequestError = t("官方登录正在进行中，请等待登录完成后再刷新额度。");
    } else {
      quotaRequestError = isCacheRead
        ? t("暂时无法读取额度缓存，请点击「刷新额度」重试。")
        : t("额度刷新请求失败，请稍后重试。");
    }
    renderQuota();
  }

  function renderAutoControls({isUnsupported, isUnqueried, method}) {
    const switchEl = $("quota-auto-switch");
    const sourceTag = $("quota-source-tag");
    const statusEl = $("quota-refresh-status");
    const intervalBtns = quotaAutoIntervals.map(sec => [sec, $(`quota-interval-${sec}`)]);

    const sourceLabel = formatQuotaQueryMethod(method);
    sourceTag.textContent = sourceLabel;
    sourceTag.hidden = !sourceLabel;

    const autoSupported = isAutoRefreshSupported();
    const canControl = Boolean(store.setup) && !activeLogin(store.setup?.login) && autoSupported;

    switchEl.checked = autoEnabled;
    switchEl.disabled = !canControl;
    for (const [sec, btn] of intervalBtns) {
      const active = autoInterval === sec;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
      btn.disabled = !canControl || !autoEnabled;
    }

    let statusText = "";
    if (!store.ready || !store.setup) {
      statusText = "";
    } else if (activeLogin(store.setup?.login)) {
      statusText = t("官方登录进行中，已暂停自动刷新");
    } else if (method === "legacy_slash_usage") {
      statusText = t("当前 CLI 仅支持旧版 /usage 手动查询；升级至 1.5.22+ 可开启自动刷新");
    } else if (isUnsupported) {
      statusText = "";
    } else if (isManualRetryOnly()) {
      statusText = t("当前状态需处理后手动点击「刷新额度」");
    } else if (autoSupported) {
      if (!autoEnabled) {
        statusText = t("自动刷新已关闭，可随时点击「刷新额度」");
      } else {
        const retryWait = currentRetryWaitSeconds();
        const effectiveWait = retryWait > 0 ? Math.max(autoInterval, retryWait) : 0;
        statusText = effectiveWait > 0
          ? t("将在约 {0} 秒后自动重试", [effectiveWait])
          : t("自动刷新已开启 · 每 {0} 秒（页面可见时）", [autoInterval]);
      }
    } else if (isUnqueried) {
      statusText = t("正在等待版本检测以确认是否支持自动刷新");
    }
    statusEl.textContent = statusText;
    statusEl.hidden = !statusText;
  }

  function renderQuota(nextData, request, options = {}) {
    if (nextData !== undefined) {
      if (!canReadQuota() || !acceptQuota(nextData, request ?? nextRequest(), true, options)) return false;
      quotaRequestError = "";
    }

    const card = $("quota-card");
    const alertEl = $("quota-alert");
    const bodyEl = $("quota-body");
    const metaEl = $("quota-meta");
    const updatedEl = $("quota-updated");
    const refreshBtn = $("quota-refresh");

    refreshBtn.disabled = Boolean(quotaPost) || !canReadQuota();
    refreshBtn.textContent = quotaLoading ? t("查询中…") : t("刷新额度");

    const snap = quotaSnapshot;
    const groups = Array.isArray(snap?.groups) ? snap.groups : [];
    const hasGroups = groups.length > 0;
    const snapError = snap?.error && typeof snap.error === "object" ? snap.error : null;
    const method = snap?.query_method ?? quotaMeta?.query_method ?? "unknown";
    const isUnsupported = snap?.capability === "unsupported" || snapError?.code === "UNSUPPORTED" || method === "unsupported";
    const isStale = Boolean(snap?.stale || (quotaRequestError && hasGroups) || hasSnapshotResetElapsed(snap));
    const isUnqueried = !snap || (snap.fetched_at === null && !snapError && !hasGroups && !isUnsupported);
    const fetchedDate = diagTimestamp(snap?.fetched_at);
    const statusKnown = Boolean(fetchedDate) && typeof snap?.stale === "boolean";

    card.dataset.stale = String(isStale);
    updatedEl.textContent = fetchedDate
      ? t("更新于 {0}", [formatLocalShortDateTime(fetchedDate)])
      : "";

    renderAutoControls({isUnsupported, isUnqueried, method});

    // 状态徽标
    if (quotaLoading) {
      badge("quota-badge", hasGroups ? t("更新中") : t("查询中"), "");
    } else if (quotaRequestError) {
      badge("quota-badge", hasGroups ? t("数据过期") : t("查询失败"), hasGroups ? "warn" : "error");
    } else if (isUnsupported) {
      badge("quota-badge", t("暂不支持"), "warn");
    } else if (snapError?.code === "AUTH" && !hasGroups) {
      badge("quota-badge", t("未登录"), "warn");
    } else if (snapError) {
      badge("quota-badge", hasGroups ? t("数据过期") : t("查询失败"), hasGroups ? "warn" : "error");
    } else if (isUnqueried) {
      badge("quota-badge", t("未查询"), "");
    } else if (isStale) {
      badge("quota-badge", t("数据过期"), "warn");
    } else if (!statusKnown) {
      badge("quota-badge", t("状态未知"));
    } else {
      badge("quota-badge", t("已更新"), "ready");
    }

    const errorText = quotaLoading ? "" : quotaRequestError || formatQuotaError(snapError);
    alertEl.className = "alert alert-error";
    alertEl.textContent = errorText;
    alertEl.hidden = !errorText;

    metaEl.textContent = hasGroups
      ? (isStale && !quotaLoading ? t("当前已保留上次有效额度数据，可等待自动或手动重试。") : t("同组模型共享额度"))
      : "";
    const emptyText = quotaLoading ? t("正在查询额度…")
      : isUnsupported || snapError || quotaRequestError ? t("暂无额度数据")
      : isUnqueried ? t("尚未查询账号额度")
      : statusKnown ? t("本次查询未返回可用额度组。") : t("额度数据未知");
    const currentDrawerScope = `${quotaCliRevision ?? ""}|${quotaEnvRevision ?? ""}|${quotaLoginEnv ?? ""}`;
    const nextBodyKey = hasGroups ? JSON.stringify({lang: getLanguage(), scope: currentDrawerScope, groups}) : emptyText;
    if (nextBodyKey === bodyKey) {
      for (const {node, time} of resetRows) node.textContent = formatQuotaReset(time).text;
      scheduleQuotaCountdown();
      scheduleAutoRefresh();
      scheduleResetTrigger();
      return true;
    }
    bodyKey = nextBodyKey;
    resetRows = [];

    // 仅在同一账号/同一 CLI 下保留同组模型列表的展开状态与焦点，切号/换 CLI 不继承旧抽屉。
    const openDrawers = new Set();
    let focusedDrawerKey = null;
    if (drawerScopeKey === currentDrawerScope) {
      const activeEl = bodyEl.ownerDocument?.activeElement ?? null;
      for (const box of bodyEl.children?.[0]?.children ?? []) {
        const titleText = box.children?.[0]?.children?.[0]?.textContent ?? "";
        for (const child of box.children?.[0]?.children ?? []) {
          if (child.tagName?.toLowerCase?.() === "details" || child.tag === "details") {
            if (child.open) openDrawers.add(titleText);
            if (activeEl && (activeEl === child || activeEl === child.children?.[0])) {
              focusedDrawerKey = titleText;
            }
          }
        }
      }
    }
    drawerScopeKey = currentDrawerScope;

    // 主体内容
    if (hasGroups) {
      const grid = el("div", "quota-groups");
      let focusRestoreTarget = null;
      groups.forEach((group) => {
        const box = el("article", "quota-group");
        const head = el("div", "quota-group-head");
        const groupTitle = group.name || t("未命名额度池");
        head.append(el("h3", "quota-group-title", groupTitle));
        const shared = Array.isArray(group.models_shared) ? group.models_shared.filter(Boolean) : [];
        if (shared.length > 3) {
          const drawer = el("details", "quota-models-drawer");
          if (openDrawers.has(groupTitle)) drawer.open = true;
          const summaryEl = el("summary", "small", t("适用 {0} 个模型", [shared.length]));
          if (focusedDrawerKey === groupTitle && focusRestoreTarget === null) {
            focusRestoreTarget = summaryEl;
          }
          drawer.append(summaryEl);
          const chips = el("div", "quota-models");
          shared.forEach(modelName => chips.append(el("span", "quota-model-chip", modelName)));
          drawer.append(chips);
          head.append(drawer);
        } else if (shared.length) {
          const chips = el("div", "quota-models");
          shared.forEach(modelName => chips.append(el("span", "quota-model-chip", modelName)));
          head.append(chips);
        } else {
          head.append(el("p", "small", t("同组模型共享以下额度窗口")));
        }
        box.append(head);

        const bucketsWrap = el("div", "quota-buckets");
        const buckets = Array.isArray(group.buckets) ? group.buckets : [];
        if (!buckets.length) {
          bucketsWrap.append(el("p", "small", t("未返回可用额度窗口")));
        } else {
          buckets.forEach((bucket) => {
            const item = el("div", "quota-bucket");
            const frac = formatQuotaFraction(bucket.remaining_fraction);
            const winLabel = formatQuotaWindow(bucket.window);

            const bHead = el("div", "quota-bucket-head");
            const titleWrap = el("div", "quota-bucket-title");
            const rawBucketName = bucket.name || bucket.id || t("额度窗口");
            titleWrap.append(el("span", "", t(quotaBucketNameLabels[rawBucketName]) || rawBucketName));
            if (winLabel) titleWrap.append(el("span", "badge", winLabel));
            const pctEl = el("span", "quota-pct", frac.text);
            pctEl.dataset.level = frac.level;
            bHead.append(titleWrap, pctEl);
            item.append(bHead);

            if (frac.valid) {
              const progress = el("progress", "quota-progress");
              progress.max = 100;
              progress.value = Number(frac.pct.toFixed(1));
              progress.dataset.level = frac.level;
              progress.setAttribute("aria-label", t("{0} {1} 剩余 {2}", [group.name || t("额度池"), bucket.name || "", frac.text]));
              item.append(progress);
            } else {
              const placeholder = el("div", "quota-progress-unknown");
              placeholder.setAttribute("role", "img");
              placeholder.setAttribute("aria-label", t("剩余额度未知"));
              item.append(placeholder);
            }

            const resetRow = el("div", "quota-reset");
            const resetLabel = el("span", "", formatQuotaReset(bucket.reset_time).text);
            resetRows.push({node: resetLabel, time: bucket.reset_time});
            resetRow.append(resetLabel);
            item.append(resetRow);
            bucketsWrap.append(item);
          });
        }
        box.append(bucketsWrap);
        grid.append(box);
      });
      bodyEl.replaceChildren(grid);
      focusRestoreTarget?.focus?.();
    } else {
      bodyEl.replaceChildren(el("div", "quota-empty", emptyText));
    }

    scheduleQuotaCountdown();
    scheduleAutoRefresh();
    scheduleResetTrigger();
    return true;
  }

  function checkQuotaOnEntry() {
    if (!quotaVisitPending || quotaRead || (quotaPost && !quotaPost.invalid) || !canReadQuota()) return;
    quotaVisitPending = false;
    return refreshQuotaCache();
  }

  async function refreshQuotaCache() {
    if (quotaRead || !canReadQuota()) return;
    quotaSyncRead = null;
    const read = {...store.ticket(), request: nextRequest()};
    quotaRead = read;
    const current = () => quotaRead === read && store.isCurrent(read) && canReadQuota();
    try {
      const data = await api.get("monitor/quota");
      if (!current() || !renderQuota(data, read.request)) return;
      const retryBlocked = data.retry_mode === "manual"
        || (data.retry_mode === "cooldown" && Number.isFinite(data.retry_after_seconds) && data.retry_after_seconds > 0);
      if ((data.fetched_at === null || data.stale === true || hasSnapshotResetElapsed(data)) && !retryBlocked) {
        quotaRead = null;
        if (quotaPost?.invalid) quotaVisitPending = true;
        else await refreshQuota(false);
      }
    } catch (error) {
      if (!current() || read.request <= quotaAccepted) return;
      handleQuotaRequestFailure(error, read.request, {isCacheRead: true});
    } finally {
      if (quotaRead === read) quotaRead = null;
      if (canAutoRefresh() && !quotaLoading && !quotaPost) {
        scheduleAutoRefresh();
        scheduleResetTrigger();
      }
    }
  }

  function refreshQuotaManual() {
    return refreshQuota(true);
  }

  async function refreshQuota(force) {
    if (quotaPost || !canReadQuota()) return;
    quotaRead = null;
    quotaSyncRead = null;
    quotaVisitPending = false;
    clearAutoTimers();
    const post = {...store.ticket(), request: nextRequest()};
    quotaPost = post;
    const current = () => quotaPost === post && !post.invalid && store.isCurrent(post) && canReadQuota();
    quotaLoading = true;
    quotaRequestError = "";
    renderQuota();
    try {
      const data = await api.post("setup/quota-refresh", force ? {csrf: store.setup.csrf} : {csrf: store.setup.csrf, force});
      if (!current()) return;
      renderQuota(data, post.request, {fromPost: true});
    } catch (error) {
      if (!current() || post.request <= quotaAccepted) return;
      handleQuotaRequestFailure(error, post.request, {isCacheRead: false});
    } finally {
      if (quotaPost === post) {
        quotaPost = null;
        if (!post.invalid) quotaLoading = false;
        if (canReadQuota()) {
          renderQuota();
          checkQuotaOnEntry();
        }
      }
    }
  }

  function setAutoEnabled(next) {
    const nextBool = Boolean(next);
    autoEnabled = nextBool;
    writeStorageItem(window, quotaAutoRefreshKey, nextBool ? "true" : "false");
    renderQuota();
    if (nextBool && canAutoRefresh()) {
      void runAutoRefreshTick();
    }
  }

  function setAutoInterval(seconds) {
    if (!quotaAutoIntervals.includes(seconds) || seconds === autoInterval) return;
    autoInterval = seconds;
    writeStorageItem(window, quotaAutoIntervalKey, String(seconds));
    renderQuota();
    if (canAutoRefresh()) {
      scheduleAutoRefresh({forceReschedule: true});
    }
  }

  function onStorage(event) {
    if (!event || (event.key !== quotaAutoRefreshKey && event.key !== quotaAutoIntervalKey)) return;
    const pref = readAutoPreference(window);
    if (pref.enabled === autoEnabled && pref.interval === autoInterval) return;
    autoEnabled = pref.enabled;
    autoInterval = pref.interval;
    renderQuota();
    if (canAutoRefresh()) {
      scheduleAutoRefresh({forceReschedule: true});
    }
  }

  $("quota-refresh").onclick = refreshQuotaManual;
  const switchEl = $("quota-auto-switch");
  switchEl.onchange = () => setAutoEnabled(switchEl.checked);
  for (const sec of quotaAutoIntervals) {
    $(`quota-interval-${sec}`).onclick = () => setAutoInterval(sec);
  }
  window?.addEventListener?.("storage", onStorage);

  function dispose() {
    invalidateQuota({clearDiagnostic: true, detachPost: true, repaint: false, resetCliRevision: true});
    window?.removeEventListener?.("storage", onStorage);
  }

  return {
    renderQuota, refreshQuotaCache, refreshQuotaManual, checkQuotaOnEntry, invalidateQuota,
    canInvalidateForLogin, nextRequest, acceptSetupDiagnostic, dispose, setAutoEnabled, setAutoInterval,
    get diagnostic() { return quotaDiagSnapshot; },
  };
}
