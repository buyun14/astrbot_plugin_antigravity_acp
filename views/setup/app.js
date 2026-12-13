import {getLanguage, mountLanguage, t} from "./modules/i18n.js";
import {parseBridgeError, isAuthDeniedError, formatPanelError, createApi} from "./modules/api.js";
import {createSetupStore} from "./modules/state.js";
import {createDom} from "./modules/dom.js";
import {mountTheme} from "./modules/theme.js";
import {createClipboard} from "./modules/clipboard.js";
import {buildDiagnosticReport, mountDiagnosticCopy} from "./modules/diagnostics.js";
import {mountEnvironment} from "./modules/environment.js";
import {mountRiskNotice} from "./modules/risk-notice.js";
import {mountProviders} from "./modules/providers.js";
import {mountToolPolicy} from "./modules/tool-policy.js";
import {mountQuota} from "./modules/quota.js";
import {mountDailyUsage} from "./modules/daily-usage.js";
import {mountMonitor} from "./modules/monitor.js";
import {mountSessions} from "./modules/sessions.js";
import {mountTurnHistory} from "./modules/turn-history.js";

export async function mountSetupPage({
  window, document, navigator, Option,
  bridge = window.AstrBotPluginView,
  setTimeout = globalThis.setTimeout, clearTimeout = globalThis.clearTimeout,
}) {
  const dom = createDom(document);
  const {$, badge, dialogs, el} = dom;
  const store = createSetupStore(document);
  const api = createApi(bridge, {setTimeout, clearTimeout});
  const {copy, copyText, toast, clearFeedback} = createClipboard({document, navigator, $, setTimeout, clearTimeout, store});
  const theme = mountTheme({window, document, $});
  const environment = mountEnvironment({window, dom, store, action, copy, copyText, toast});
  const risk = mountRiskNotice({dom, store, action});
  const providers = mountProviders({document, Option, dom, store, api, action, showError, recover, copyText});
  const policy = mountToolPolicy({Option, dom, store, api, recover, toast});
  const quota = mountQuota({window, dom, store, api, setTimeout, clearTimeout, recover});
  const daily = mountDailyUsage({Option, dom, store, api, recover});
  const sessions = mountSessions({dom, store, api, recover});
  const monitor = mountMonitor({
    dom, store, api, setTimeout, clearTimeout, action, switchTab, recover, sessions,
    onSnapshot: ({refreshHistory}) => {
      history.renderTurnHistory();
      if (refreshHistory) history.loadTurnHistory();
    },
    onDenied: () => {
      history.invalidateHistory({denied: true});
      daily.invalidateDaily({denied: true});
    },
  });
  const history = mountTurnHistory({window, Option, dom, store, api, readMonitor: () => monitor.snapshot, recover});
  const readReport = () => buildDiagnosticReport({
    setup: store.setup, monitor: monitor.snapshot, monitorStale: monitor.stale,
    policy: policy.snapshot, quota: quota.diagnostic, now: new Date(), language: getLanguage(),
  });
  const diagnostics = mountDiagnosticCopy({$, copyText, store, readReport});

  let pollTimer, pollRead, pollFailures = 0, recoveryQueued = false, connecting;
  const errors = {action: "", poll: ""};

  let connectionLabel;
  function repaintConnection() {
    if (connectionLabel !== undefined) $("connection").textContent = t(connectionLabel);
  }
  function setConnection(text, kind) {
    connectionLabel = text;
    repaintConnection();
    $("connection").dataset.state = kind;
  }

  function showError(message = "", source = "action") {
    errors[source] = message;
    $("error").textContent = errors.action || errors.poll;
    $("error").hidden = !($("error").textContent);
  }

  function closeDialogs() {
    sessions.closeSessionConfirm();
    providers.closeImpactModal(false);
    providers.closeFormModal(false);
    environment.closeCommandsModal(false);
  }

  function stopMonitor() {
    sessions.closeSessions();
    monitor.invalidate();
    history.invalidateHistory();
    quota.invalidateQuota();
    daily.invalidateDaily();
  }

  function startMonitor() {
    if (!store.canReadMonitor()) return;
    if (store.actionName && isProviderWrite(store.actionName)) monitor.beginProviderWrite();
    monitor.refreshMonitor({queue: true, history: true});
    daily.loadDailyUsage();
  }

  function switchTab(next) {
    if (!store.isLive()) return;
    const previous = store.activeTab;
    store.switchTab(next);
    for (const tab of ["monitor", "models", "tools", "setup"]) {
      const active = tab === next;
      $(`tab-${tab}`).hidden = !active;
      const button = $(`tab-btn-${tab}`);
      button.classList.toggle("is-active", active);
      if (active) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
    if (previous === next) return;
    closeDialogs();
    if (previous === "monitor") stopMonitor();
    if (next === "monitor") {
      startMonitor();
      quota.renderQuota();
      quota.checkQuotaOnEntry();
    }
  }

  function repaint({cliChanged = false, preserveConnection = false} = {}) {
    const data = store.setup;
    if (!data) return;
    const busy = store.actionPending || store.resyncing || data.busy || data.login.busy;
    if (!preserveConnection) setConnection(busy ? "正在同步…" : "已连接 AstrBot", busy ? "busy" : "ok");
    risk.render();
    environment.renderEnvironment({...data, providers: data.providers ?? []}, busy);
    providers.renderProviders({...data, providers: data.providers ?? []}, busy, {cliChanged});
    policy.renderToolPolicy();
    monitor.syncSetup(data);
    if (data.action_error) showError(`${data.action_error}：${data.action_hint || t("请核对设置。")}`);
  }

  function render(data, quotaRequest = quota.nextRequest()) {
    if (!store.isLive()) return;
    const {previous, rotated} = store.acceptSetup(data);
    const previousCliRevision = previous?.cli_revision;
    const cliChanged = (previousCliRevision !== undefined && previousCliRevision !== data.cli_revision) || rotated;
    const login = store.setup.login;
    const oldLogin = previous?.login;
    const loginChanged = Boolean(login.busy) && (!oldLogin?.busy
      || login.owned !== oldLogin.owned || login.owner !== oldLogin.owner || login.ticket !== oldLogin.ticket);
    if (rotated) {
      sessions.closeSessions();
      environment.clearAuthorization();
      clearFeedback();
      diagnostics.clear();
      providers.invalidateCatalog();
      environment.closeCommandsModal(false);
      policy.invalidatePolicy({clear: true});
      monitor.invalidate({clear: true});
      history.invalidateHistory({clear: true});
      daily.invalidateDaily({clear: true});
      showError(t("插件已重载，请核对最新状态后重新确认操作。"));
    }
    if (rotated || (loginChanged && quota.canInvalidateForLogin(data.quota_diagnostic, quotaRequest))) {
      if (!rotated) clearFeedback();
      quota.invalidateQuota({clearDiagnostic: true, detachPost: rotated, resetCliRevision: rotated});
      quotaRequest = quota.nextRequest();
    } else if (loginChanged) {
      clearFeedback();
    }
    policy.syncToolPolicyFromServer(data.tool_policy);
    quota.acceptSetupDiagnostic(data.quota_diagnostic, quotaRequest);
    repaint({cliChanged});
    if (rotated) startMonitor();
    else if ((previous?.busy && !data.busy) || (oldLogin?.busy && !login.busy)) {
      monitor.refreshMonitor({queue: true});
    }
    quota.checkQuotaOnEntry();
  }

  function isProviderWrite(name) {
    return name === "apply" || name.startsWith("provider-");
  }

  async function action(name, body = {}) {
    if (policy.saving) return;
    const write = store.beginAction(name);
    if (!write) return;
    const providerWrite = isProviderWrite(name);
    if (providerWrite) {
      providers.closeImpactModal(false);
      monitor.beginProviderWrite();
    }
    showError();
    repaint();
    const quotaRequest = quota.nextRequest();
    let result;
    try {
      result = await api.post(`setup/${name}`, {...body, csrf: write.csrf});
    } catch (error) {
      if (!store.finishAction(write)) return;
      repaint();
      showError(formatPanelError(error, t("请求失败，请刷新页面。")));
      if (providerWrite) monitor.finishProviderWrite();
      recover(error);
      return;
    }
    if (!store.finishAction(write)) return;
    try {
      render(result, quotaRequest);
    } catch {
      repaint();
      showError(t("操作结果未知，正在重新读取状态，请核对后再操作。"));
      recover({code: "WRITE_TIMEOUT"});
    } finally {
      if (providerWrite) monitor.finishProviderWrite();
      else if (!result?.busy) monitor.refreshMonitor();
    }
  }

  function recover(error) {
    const {code} = parseBridgeError(error);
    if (code !== "CSRF_EXPIRED" && code !== "WRITE_TIMEOUT") return;
    if (!store.isLive() || document.hidden) return;
    recoveryQueued = true;
    poll();
  }

  async function poll() {
    if (!store.ready || !store.isLive() || document.hidden || pollRead || store.actionPending) return;
    clearTimeout(pollTimer);
    recoveryQueued = false;
    const read = {...store.ticket(), revision: store.revision};
    pollRead = read;
    const current = () => pollRead === read && store.isCurrent(read) && read.revision === store.revision;
    const quotaRequest = quota.nextRequest();
    try {
      const data = await api.get("setup/status");
      if (!current()) return;
      render(data, quotaRequest);
      pollFailures = 0;
      showError("", "poll");
    } catch (error) {
      if (!current()) return;
      if (isAuthDeniedError(error) || ["CLOSED", "CSRF_EXPIRED"].includes(parseBridgeError(error).code)) {
        sessions.closeSessions();
      }
      if (isAuthDeniedError(error)) {
        store.clearLogin();
        environment.clearAuthorization();
        monitor.invalidate({clear: true});
        history.invalidateHistory({denied: true});
        daily.invalidateDaily({denied: true});
        quota.invalidateQuota({clearDiagnostic: true, detachPost: true});
      }
      pollFailures = Math.min(pollFailures + 1, 4);
      setConnection("连接中断，正在重试…", "error");
      showError(formatPanelError(error, t("无法读取状态。")), "poll");
    } finally {
      if (pollRead === read) {
        pollRead = null;
        if (store.isLive() && !document.hidden) {
          const delay = pollFailures ? Math.min(5000 * 2 ** (pollFailures - 1), 30000)
            : store.setup?.busy || store.setup?.login.busy ? 1200 : 5000;
          if (recoveryQueued && !store.actionPending) poll();
          else schedulePoll(delay);
        }
      }
    }
  }

  function schedulePoll(delay) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(() => {
      if (store.actionPending) schedulePoll(delay);
      else poll();
    }, delay);
  }

  function pauseRefresh() {
    clearTimeout(pollTimer);
    pollRead = null;
    recoveryQueued = false;
    providers.closeImpactModal(false);
    stopMonitor();
  }

  function resumeRefresh() {
    if (!store.isLive() || document.hidden) return;
    if (!store.ready) return connect();
    poll();
    startMonitor();
  }

  function onVisibilityChange() {
    if (document.hidden) pauseRefresh();
    else resumeRefresh();
  }

  function onPageHide({persisted = false} = {}) {
    if (store.disposed) return;
    risk.later();
    store.hide(persisted);
    connecting = null;
    api.cancelPending();
    clearTimeout(pollTimer);
    pollRead = null;
    recoveryQueued = false;
    environment.clearAuthorization();
    $("login-hint").textContent = "";
    $("cancel-login").hidden = true;
    closeDialogs();
    clearFeedback();
    diagnostics.clear();
    policy.invalidatePolicy({clear: !persisted});
    monitor.invalidate({clear: !persisted});
    history.invalidateHistory({clear: !persisted});
    daily.invalidateDaily({clear: !persisted});
    quota.invalidateQuota({clearDiagnostic: !persisted, detachPost: true, repaint: false, resetCliRevision: !persisted});
    if (!persisted) {
      quota.dispose();
      providers.invalidateCatalog();
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("pageshow", onPageShow);
      language.dispose();
    }
  }

  function onPageShow(event) {
    if (!event.persisted || store.disposed) return;
    store.resume();
    repaint();
    resumeRefresh();
  }

  function onKeyDown(event) {
    dialogs.handleKey(event, id => {
      if (id === "modal-impact") providers.closeImpactModal();
      else if (id === "modal-form") providers.closeFormModal();
      else environment.closeCommandsModal();
    });
    // Escape 也能撤销尚未打开弹窗的在途影响预览。
    if (event.key === "Escape" && !event.defaultPrevented) providers.closeImpactModal(false);
  }

  async function connect() {
    if (connecting || !bridge || !store.isLive()) return;
    const request = store.ticket();
    connecting = request;
    try {
      await api.ready();
      if (connecting !== request || !store.isCurrent(request)) return;
      store.markReady();
      theme.applyTheme();
      switchTab(store.activeTab);
      quota.renderQuota();
      history.renderTurnHistory();
      policy.renderToolPolicy();
      startMonitor();
      await poll();
    } catch (error) {
      if (connecting !== request || !store.isLive()) return;
      setConnection("面板连接失败", "error");
      showError(formatPanelError(error, t("面板连接失败。")));
      badge("monitor-badge", t("不可用"), "error");
      $("monitor-message").textContent = t("面板连接失败，请刷新页面。");
    } finally {
      if (connecting === request) connecting = null;
    }
  }

  for (const tab of ["monitor", "models", "tools", "setup"]) {
    $(`tab-btn-${tab}`).onclick = () => switchTab(tab);
  }
  $("goto-models").onclick = $("tool-policy-goto-models").onclick = () => switchTab("models");
  $("monitor-refresh").onclick = () => {
    monitor.refreshMonitor({queue: true, history: true});
    daily.loadDailyUsage();
  };
  document.addEventListener("keydown", onKeyDown);
  document.addEventListener("visibilitychange", onVisibilityChange);
  window.addEventListener("pagehide", onPageHide);
  window.addEventListener("pageshow", onPageShow);

  function renderNoBridge() {

    setConnection("未连接 AstrBot", "error");
    showError(t("请从 AstrBot WebUI 侧边栏或插件详情打开 Antigravity ACP 面板。"));
    badge("monitor-badge", t("不可用"));
    $("monitor-message").textContent = t("请从 AstrBot 管理面板打开运行监控。");
    badge("quota-badge", t("不可用"));
    $("quota-auto-switch").disabled = true;
    for (const sec of [60, 120, 300]) $(`quota-interval-${sec}`).disabled = true;
    $("quota-body").replaceChildren(el("div", "quota-empty", t("请从 AstrBot 管理面板打开后查看账号额度。")));
  }
  const language = mountLanguage({window, document, navigator, onChange: () => {
    if (!store.isLive()) return;
    theme.applyTheme();
    // Language is a presentation preference: do not refresh the API, close dialogs,
    // discard drafts, or change account credentials when it changes.
    if (!bridge) { renderNoBridge(); return; }
    repaint({preserveConnection: true});
    repaintConnection();
    environment.refreshLocale();
    providers.refreshLocale();
    sessions.refreshLocale();
    policy.renderToolPolicy();
    quota.renderQuota();
    daily.renderDaily();
    history.renderTurnHistory();
  }});
  if (bridge) await connect();
  else renderNoBridge();

  return {
    dispose: () => onPageHide(),
    render, action, poll, switchTab,
    providers, monitor, history, quota, daily, toolPolicy: policy,
    renderMonitor: monitor.renderMonitor, refreshMonitor: monitor.refreshMonitor,
    renderTurnHistory: history.renderTurnHistory, toggleTurnHistory: history.toggleTurnHistory, loadTurnHistory: history.loadTurnHistory,
    renderQuota: quota.renderQuota, refreshQuotaCache: quota.refreshQuotaCache, refreshQuotaManual: quota.refreshQuotaManual,
    renderDaily: daily.renderDaily, loadDailyUsage: daily.loadDailyUsage,
    saveToolPolicy: policy.saveToolPolicy, copyDiagnostics: diagnostics.copyDiagnostics, buildDiagnosticReport: readReport,
    parseBridgeError, isAuthDeniedError, formatPanelError,
  };
}

if (typeof window !== "undefined" && typeof document !== "undefined" && document.getElementById?.("connection")) {
  void mountSetupPage({window, document, navigator: window.navigator, Option: window.Option});
}
