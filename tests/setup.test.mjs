import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync, readdirSync} from "node:fs";
import {detectLanguage, t, languageKey} from "../views/setup/modules/i18n.js";
import {zh, en, reportMessages} from "../views/setup/modules/locales.js";
import {mountSetupPage} from "../views/setup/app.js";

const setupDir = new URL("../views/setup/", import.meta.url);
const moduleNames = readdirSync(new URL("modules/", setupDir)).filter(name => name.endsWith(".js"));
const scriptFiles = ["app.js", ...moduleNames.map(name => "modules/" + name)];
const source = scriptFiles.map(path => readFileSync(new URL(path, setupDir), "utf8")).join("\n");
const html = readFileSync(new URL("../views/setup/index.html", import.meta.url), "utf8");
const base = () => ({
  csrf: "test-nonce", busy: false, operation: "", report: {
    status: "passed", stage: "complete", cli_version: "1.5.2", selected_model: "gemini-test",
    models: [{id: "gemini-test", name: "Gemini Test"}], efforts: ["low", "high"],
  }, hint: "checked", environment: {system: "Test OS", python: "3.11", install_url: "https://example.test/install"},
  login: {state: "idle", busy: false, owned: false, url: "", ticket: ""},
  providers: [], result: null, action_error: "", global_effort: "default",
});

class Element {
  constructor(tag = "div") {
    this.tag = tag; this.value = ""; this.dataset = {}; this.children = [];
    this.hidden = false; this.disabled = false; this.checked = false; this.textContent = "";
    this.open = false; this.className = ""; this.attributes = {};
    this.listeners = new Map();
    this.tabIndex = ["button", "input", "select", "textarea"].includes(tag) ? 0 : -1;
    this._classes = new Set();
    this.classList = {
      add: (...names) => names.forEach(n => this._classes.add(n)),
      remove: (...names) => names.forEach(n => this._classes.delete(n)),
      toggle: (name, force) => {
        const next = force === undefined ? !this._classes.has(name) : Boolean(force);
        if (next) this._classes.add(name); else this._classes.delete(name);
        return next;
      },
      contains: name => this._classes.has(name) || this.className.split(/\s+/).includes(name),
    };
  }
  replaceChildren(...children) {
    for (const child of this.children) {
      child.parent = child.parentElement = null;
    }
    this.children = [];
    this.append(...children);
    if (this.tag === "select") this.value = children[0]?.value || "";
  }
  append(...children) {
    for (const child of children) {
      this.appendChild(typeof child === "string" || typeof child === "number"
        ? {tag: "#text", textContent: String(child), children: [], attributes: {}}
        : child);
    }
  }
  appendChild(child) {
    child.parent = child.parentElement = this;
    this.children.push(child);
    return child;
  }
  remove() {
    if (this.parent) this.parent.children = this.parent.children.filter(c => c !== this);
    this.parent = this.parentElement = null;
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === "class") {
      this.className = String(value);
      this._classes = new Set(this.className.split(/\s+/).filter(Boolean));
    }
  }
  getAttribute(name) {return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null;}
  removeAttribute(name) {delete this.attributes[name];}
  addEventListener(name, callback) {
    if (!this.listeners.has(name)) this.listeners.set(name, new Set());
    this.listeners.get(name).add(callback);
  }
  removeEventListener(name, callback) { this.listeners.get(name)?.delete(callback); }
  listenerCount(name) { return this.listeners.get(name)?.size || 0; }
  dispatch(name, event = {}) {
    event.target ??= this;
    event.currentTarget = this;
    event.preventDefault ??= () => { event.defaultPrevented = true; };
    const callbacks = [...(this.listeners.get(name) || [])];
    if (this["on" + name]) callbacks.push(this["on" + name]);
    const results = callbacks.map(callback => callback.call(this, event));
    return results.length > 1 ? Promise.all(results) : results[0];
  }
  click(event) {return this.dispatch("click", event);}
  mouseenter(event) {return this.dispatch("mouseenter", event);}
  get mouseleave() {
    return this.listenerCount("mouseleave") ? event => this.dispatch("mouseleave", event) : undefined;
  }
  focus() {
    this.focused = true;
    if (this.ownerDocument) this.ownerDocument.activeElement = this;
  }
  querySelectorAll() {
    return collectNodes(this).slice(1).filter(node => node.tabIndex >= 0);
  }
  closest(selector) {
    if (selector !== "[hidden]") throw new Error("Unsupported selector");
    return this.hidden ? this : this.parentElement?.closest(selector) ?? null;
  }
  select() {this.selected = true;}
  showModal() {this.open = true;}
  close() {this.open = false;}
}

async function boot(initial = base(), hooks = {}) {
  const elements = new Map([...html.matchAll(/<([\w-]+)([^>]*)\bid="([^"]+)"([^>]*)>/g)]
    .map(([, tag, pre, id, post]) => {
      const el = new Element(tag);
      if (/\bhidden\b/.test(`${pre} ${post}`)) el.hidden = true;
      return [id, el];
    }));
  const page = new Element();
  const host = new Element();
  const handlers = {
    visibilitychange: event => page.dispatch("visibilitychange", event),
    keydown: event => page.dispatch("keydown", event),
    pagehide: event => host.dispatch("pagehide", event),
    pageshow: event => host.dispatch("pageshow", event),
  };
  const requests = [];
  const getRequests = [];
  const bridge = {
    ready: hooks.ready ?? (async () => ({})),
    apiGet: async (endpoint, params) => {
      getRequests.push(endpoint);
      if (hooks.apiGet) return hooks.apiGet(endpoint, params);
      return initial;
    },
    apiPost: async (endpoint, body) => {
      requests.push({endpoint, body});
      if (hooks.apiPost) return hooks.apiPost(endpoint, body);
      return initial;
    },
  };
  const env = {
    window: {
      AstrBotPluginView: Object.hasOwn(hooks, "bridge") ? hooks.bridge : bridge, open: hooks.open, localStorage: hooks.localStorage,
      addEventListener: host.addEventListener.bind(host), removeEventListener: host.removeEventListener.bind(host),
    },
    document: {body: new Element("body"), execCommand: () => false, documentElement: new Element("html"), getElementById: id => {
      assert.ok(elements.has(id), `Missing element ${id}`);
      return elements.get(id);
    }, createElement: tag => Object.assign(new Element(tag), {ownerDocument: env.document}),
    createElementNS: (_ns, tag) => Object.assign(new Element(tag), {ownerDocument: env.document}),
    createTextNode: text => ({tag: "#text", textContent: String(text), children: [], attributes: {}}),
    hidden: false,
    addEventListener: page.addEventListener.bind(page), removeEventListener: page.removeEventListener.bind(page)},
    Option: class {constructor(name, value) {this.text = name; this.value = value;}},
    navigator: {language: hooks.language, clipboard: hooks.clipboard ?? {writeText: async () => {throw new Error("iframe clipboard unavailable");}}},
    setTimeout: hooks.setTimeout ?? (() => 1), clearTimeout: hooks.clearTimeout ?? (() => {}),
  };
  for (const el of elements.values()) el.ownerDocument = env.document;
  const api = await mountSetupPage(env);
  return {api, bridge, requests, getRequests, handlers, doc: env.document, page, host, get: id => elements.get(id)};
}

test("theme toggle switches light and dark theme on documentElement", async () => {
  const ui = await boot();
  ui.get("theme-toggle").onclick();
  assert.equal(ui.doc.documentElement.dataset.themeMode, "dark");
  assert.equal(ui.get("theme-toggle").textContent, "主题：深色");
  ui.get("theme-toggle").onclick();
  assert.equal(ui.get("theme-toggle").textContent, "主题：自动");
  ui.get("theme-toggle").onclick();
  assert.equal(ui.doc.documentElement.dataset.themeMode, "light");
  assert.equal(ui.get("theme-toggle").textContent, "主题：浅色");
});

test("native bridge initialization populates real model and effort options", async () => {
  const ui = await boot();
  assert.equal(ui.get("model").value, "gemini-test");
  assert.equal(ui.get("apply").disabled, false);
  assert.deepEqual(ui.get("effort").children.map(option => option.value), ["default", "low", "high"]);
  assert.equal(ui.get("use-default").checked, false);
});

test("missing CLI enables installation guidance and prevents login/save", async () => {
  const data = base(); data.report = {status: "blocked", error_code: "NOT_INSTALLED"};
  const ui = await boot(data);
  assert.equal(ui.get("install-details").open, true);
  assert.equal(ui.get("install-url").value, data.environment.install_url);
  assert.doesNotMatch(html, /id="(?:install-command|copy-command)"/);
  assert.equal(ui.get("login").disabled, true);
  assert.equal(ui.get("apply").disabled, true);
  assert.equal(ui.get("check-badge").textContent, "未找到 CLI");
});

test("startup diagnostics show search scope, stage and zero exit code", async () => {
  const data = base();
  data.report = {status: "blocked", stage: "initialize", error_code: "STARTUP_EXIT", exit_code: 0};
  data.environment.discovery_hint = "当前默认搜索范围：PATH、~/.local/bin/agy。";
  const ui = await boot(data);
  assert.equal(ui.get("check-badge").textContent, "握手前退出");
  assert.match(ui.get("discovery-hint").textContent, /PATH/);
  assert.ok(ui.get("facts").children.some(row => row.textContent === "CLI 退出码：0"));
  assert.ok(ui.get("facts").children.some(row => row.textContent === "失败阶段：ACP 握手"));
  assert.equal(ui.get("install-details").open, true);
});

test("configured path and wrapper failures get distinct labels", async () => {
  for (const [code, label] of [["COMMAND_NOT_FOUND", "配置路径无效"], ["CLI_WRAPPER", "启动脚本不兼容"]]) {
    const data = base(); data.report = {status: "blocked", error_code: code};
    const ui = await boot(data);
    assert.equal(ui.get("check-badge").textContent, label);
    assert.equal(ui.get("apply").disabled, true);
  }
});

test("a failed authentication check keeps login status neutral and suggests network troubleshooting", async () => {
  const data = base();
  data.report = {status: "blocked", stage: "session/new", error_code: "AUTH", cli_version: "1.5.21"};
  data.hint = "若此前已登录，请先检查网络或代理能否连接 Google 认证域名。";
  const ui = await boot(data);
  assert.equal(ui.get("check-badge").textContent, "认证检查未通过");
  assert.match(ui.get("check-hint").textContent, /Google 认证域名/);
  assert.equal(ui.get("login-badge").textContent, "待验证");
  assert.equal(ui.get("login-hint").textContent, "");
  assert.equal(ui.get("login").disabled, false);
  data.report.error_code = "TLS";
  data.login = {...data.login, state: "failed", cli_login_completed: true, error_code: "TLS"};
  ui.api.render(data);
  assert.match(ui.get("check-badge").textContent, /TLS/);
  assert.equal(ui.get("login-badge").textContent, "登录后检查未通过");
  assert.match(ui.get("login-hint").textContent, /官方登录命令已完成.*TLS/);
  data.login = {...data.login, cli_login_completed: false, error_code: "AUTH"};
  ui.api.render(data);
  assert.equal(ui.get("login-badge").textContent, "登录操作未完成");
});

test("CLI permission hints and diagnostic export use the allowlisted detail", async () => {
  const data = base();
  data.report = {
    status: "blocked", stage: "discovery", error_code: "PERMISSION",
    permission_detail: "missing_execute_bits_with_backup",
    raw_error: "fake-secret /private/local/agy.123.old",
  };
  data.hint = "CLI 文件缺少执行权限位，可能在自更新后丢失权限。";
  const ui = await boot(data);
  assert.equal(ui.get("check-badge").textContent, "CLI 权限异常");
  assert.match(ui.get("check-hint").textContent, /缺少执行权限位/);
  assert.equal(ui.get("login").disabled, true);
  let report = ui.api.buildDiagnosticReport();
  assert.match(report, /CLI 权限: CLI 缺少执行权限位，同目录发现可执行的旧版备份/);
  assert.doesNotMatch(report, /fake-secret|\/private\/local/);
  for (const detail of [data.report.raw_error, "__proto__"]) {
    ui.api.render({...data, report: {...data.report, permission_detail: detail}});
    report = ui.api.buildDiagnosticReport();
    assert.doesNotMatch(report, /CLI 权限:|fake-secret|\/private\/local|__proto__/);
  }
});

test("duplicate actions are blocked and nonce is sent", async () => {
  const ui = await boot();
  let release;
  ui.bridge.apiPost = async (endpoint, body) => {
    ui.requests.push({endpoint, body});
    return new Promise(resolve => {release = resolve;});
  };
  const first = ui.api.action("check");
  await ui.api.action("login");
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.requests[0].body.csrf, "test-nonce");
  assert.equal(ui.get("apply").disabled, true);
  release(base()); await first;
  assert.equal(ui.get("apply").disabled, false);
});

test("late status response cannot overwrite a newer save", async () => {
  const ui = await boot();
  let release;
  ui.bridge.apiGet = async endpoint => endpoint === "setup/status"
    ? new Promise(resolve => {release = resolve;})
    : {schema_version: 2, instances: []};
  const poll = ui.api.poll();
  const saved = base(); saved.result = {provider_id: "saved-id", default_selected: false};
  saved.providers = [{id: "saved-id", model: "gemini-test", enabled: true}];
  ui.bridge.apiPost = async () => saved;
  await ui.api.action("apply");
  release(base()); await poll;
  assert.equal(ui.get("finish-badge").textContent, "已保存");
});

test("authorization code clears immediately and URL clears while verifying", async () => {
  const data = base(); data.login = {state: "waiting", busy: true, owned: true, ticket: "fake-ticket", url: "https://accounts.google.com/fake", expires_in: 100};
  const ui = await boot(data);
  ui.get("auth-code").value = "fake-code";
  const next = base(); next.login = {...data.login, state: "verifying", url: ""};
  ui.bridge.apiPost = async (endpoint, body) => {
    assert.equal(endpoint, "setup/login-code"); assert.equal(body.code, "fake-code");
    assert.equal(body.ticket, "fake-ticket");
    assert.equal(ui.get("auth-code").value, ""); return next;
  };
  await ui.get("code-form").onsubmit({preventDefault() {}});
  assert.equal(ui.get("auth-url").value, "");
  assert.equal(ui.get("authorization").hidden, true);
});

test("copy failure selects text and offers keyboard fallback", async () => {
  const ui = await boot();
  await ui.get("copy-install").onclick();
  assert.equal(ui.get("install-url").selected, true);
  assert.match(ui.get("copy-status").textContent, /Ctrl\+C/);
});

test("page exit clears sensitive fields and stops polling", async () => {
  const ui = await boot();
  ui.get("auth-code").value = "fake-code";
  ui.get("auth-url").value = "fake-url";
  ui.handlers.pagehide();
  assert.equal(ui.get("auth-code").value, "");
  assert.equal(ui.get("auth-url").value, "");
  ui.bridge.apiGet = () => {throw new Error("disposed page must not poll");};
  await ui.api.poll();
});

test("model change resets thought effort from cache without immediate probe and refresh checks catalog", async () => {
  const data = base();
  data.report.models = [{id: "gemini-test", name: "Gemini Test"}, {id: "gemini-other", name: "Gemini Other"}];
  data.efforts_by_model = {"gemini-test": ["low", "high"], "gemini-other": ["medium"]};
  const ui = await boot(data);
  ui.get("open-add-model").onclick();
  ui.get("effort").value = "high";
  ui.get("model").value = "gemini-other";
  ui.get("model").onchange();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.requests.length, 0);
  assert.equal(ui.get("effort").value, "default");
  assert.deepEqual(ui.get("effort").children.map(option => option.value), ["default", "medium"]);

  ui.get("refresh-catalog").onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.requests[0].endpoint, "setup/check");
});

test("model save sends selected tools_mode with chat default and create_only flag", async () => {
  const ui = await boot();
  assert.equal(ui.get("tools-mode").value, "chat");
  ui.get("model-form").onsubmit({preventDefault() {}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.requests[0].endpoint, "setup/apply");
  assert.equal(ui.requests[0].body.tools_mode, "chat");
  assert.equal(ui.requests[0].body.create_only, true);

  ui.get("tools-mode").value = "tools";
  ui.get("model-form").onsubmit({preventDefault() {}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.requests[1].body.tools_mode, "tools");
  assert.equal(ui.requests[1].body.create_only, true);
});

test("a replaced CLI discards old catalog and effort options even with an open dialog", async () => {
  const old = {...base(), cli_revision: 1, efforts_by_model: {"gemini-test": ["high"]}};
  old.report.efforts = ["high"];
  const ui = await boot(old);
  ui.get("open-add-model").onclick();
  ui.get("effort").value = "high";
  ui.api.render({...old, cli_revision: 2, cached_models: [], efforts_by_model: {},
    report: {status: "blocked", error_code: "CLI_CHANGED"}});
  assert.equal(ui.get("modal-form").hidden, true);
  assert.equal(ui.get("model").value, "");
  assert.equal(ui.get("effort").value, "default");
  assert.equal(ui.get("apply").disabled, true);

  const fresh = {...base(), cli_revision: 3, efforts_by_model: {"gemini-test": ["low"]}};
  fresh.report.efforts = ["low"];
  ui.api.render(fresh);
  assert.deepEqual(ui.get("effort").children.map(option => option.value), ["default", "low"]);
});

test("a replaced CLI drops the displayed quota and an older quota response", async () => {
  const initial = {...base(), quota_diagnostic: {cli_revision: 1}};
  const ui = await boot(initial);
  const old = {schema_version: 1, cli_revision: 1, cli_version: "1.5.18", fetched_at: "2026-12-02T12:00:00Z", stale: false, groups: []};
  ui.api.renderQuota(old);
  assert.equal(ui.get("quota-badge").textContent, "已更新");
  ui.api.render({...initial, quota_diagnostic: {cli_revision: 2, capability: "unknown", fetched_at: null, error_code: null}}, 1);
  ui.api.renderQuota(old);
  assert.equal(ui.get("quota-badge").textContent, "未查询");
  assert.match(ui.api.buildDiagnosticReport(), /额度获取时间: 无成功查询记录/);
  ui.api.dispose();
});

function collectNodes(root) {
  const nodes = [root];
  for (const child of root.children || []) nodes.push(...collectNodes(child));
  return nodes;
}

const TEST_INSTANCE_ID = "0123456789abcdef0123456789abcdef";

function monitorPayload(latestContext) {
  return {
    schema_version: 1,
    sampled_at: "2026-11-17T00:00:00+00:00",
    instances: [{
      provider_id: "agy-main",
      instance_id: TEST_INSTANCE_ID,
      model: "gemini-test",
      enabled: true,
      tools_mode: "chat",
      effective_mode: "chat",
      tools_enabled: false,
      runtime_state: "active",
      pool: {active_sessions: 1, max_sessions: 8, live_processes: 1, active_tool_turns: 0},
      summary: {
        total_turns: 0, request_sent_turns: 0, success_turns: 0, failed_turns: 0,
        reuse_rate: null, cache_token_ratio: null, unavailable_usage_turns: 0,
        reported_usage_turns: 0, missing_cache_field_turns: 0,
        total_input_other: null, total_input_cached: null, total_output: null,
        rebuild_reasons: [],
      },
      latest_context: latestContext,
      recent_turns: [],
    }],
  };
}

test("monitor removes redundant context usage, detailed records, diagnostics, and persistent failures panels", async () => {
  assert.doesNotMatch(html, /persistent-failures|failure-storage|持久失败诊断/);
  const ui = await boot();
  ui.api.renderMonitor(monitorPayload({
    context_used: 50000, context_window_size: 200000,
    observed_at: "2026-11-17T00:00:00+00:00",
    source: "acp_usage_update", scope: "latest_live_session", model: "gemini-test",
  }));
  const card = ui.get("monitor-instances").children[0];
  const nodes = collectNodes(card);
  const texts = nodes.map(n => n.textContent).filter(Boolean);
  assert.equal(nodes.some(n => n.classList.contains("monitor-context")), false);
  assert.equal(nodes.some(n => n.classList.contains("monitor-details")), false);
  assert.equal(nodes.some(n => n.classList.contains("monitor-diag")), false);
  assert.equal(texts.some(t => t.includes("上下文占用") || t.includes("详细记录") || t === "诊断"), false);
});

test("passed environment streamlines main hints and moves technical facts to advanced diagnostics", async () => {
  const data = base();
  data.report = {
    ...data.report,
    model_count: 3,
    customizations_mode: "minimal",
    cli_flags: {include_default_customizations: true, disable_telemetry: true},
    minimal_tools_status: "flag_available_unverified",
    tool_bridge_transport: "unix_socket",
    process_supervision: "posix_process_group",
    proxy_mode: "system",
    cli_update_status: "not_checked",
  };
  data.environment.discovery_hint = "当前默认搜索范围：PATH。";
  const ui = await boot(data);
  assert.deepEqual(ui.get("facts").children.map(n => n.textContent), ["CLI 1.5.2", "3 个可用模型"]);
  assert.equal(ui.get("check-hint").textContent, "");
  assert.equal(ui.get("login-badge").textContent, "已连接");
  assert.equal(ui.get("login-hint").textContent, "");
  assert.equal(ui.get("env-diagnostics").open, false);
  const diagTexts = collectNodes(ui.get("env-diag-list")).map(n => n.textContent).filter(Boolean);
  assert.ok(diagTexts.some(t => t.includes("Unix Socket")));
  assert.ok(diagTexts.some(t => t.includes("独立进程组")));
  assert.ok(diagTexts.some(t => t.includes("组件模式")));
  assert.equal(diagTexts.some(t => t.includes("CLI 更新策略")), false);
});

test("local path limitations follow host support and a language change", async () => {
  const data = base();
  data.environment.local_image_paths_supported = false;
  const ui = await boot(data);
  assert.equal(ui.get("local-image-hint").hidden, false);
  assert.match(ui.get("local-image-hint").textContent, /media_roots.*内嵌 PNG/);
  ui.get("language-select").value = "en-US";
  ui.get("language-select").onchange();
  assert.match(ui.get("local-image-hint").textContent, /Local image paths.*inline PNG/);
  data.environment.local_image_paths_supported = true;
  ui.api.render(data);
  assert.equal(ui.get("local-image-hint").hidden, true);
});

test("reuse hint shows only a recurring primary reason and never renders raw causes", async () => {
  const ui = await boot();
  const data = monitorPayload();
  const summary = data.instances[0].summary;
  const hint = () => collectNodes(ui.get("monitor-instances")).find(n => n.classList.contains("reuse-hint"));
  summary.total_turns = 7;
  summary.rebuild_summary = {total: 5, count: 3, reason: "idle_expired"};
  ui.api.renderMonitor(data);
  assert.match(hint().textContent, /5 次会话重建中，3 次主因是空闲超时回收.*调高/);
  ui.get("language-select").value = "en-US";
  ui.get("language-select").onchange();
  ui.api.renderMonitor(data);
  assert.match(hint().textContent, /3 of 5.*increasing the idle timeout/);
  for (const [count, reason] of [[1, "pool_evicted"], [6, "idle_expired"], [3, "private-unknown"]]) {
    summary.rebuild_summary = {total: 5, count, reason};
    ui.api.renderMonitor(data);
    assert.equal(hint(), undefined);
  }
});

test("save feedback avoids redundant placeholder text and the page has no help popovers", async () => {
  const saved = base();
  saved.providers = [{id: "inst-1", model: "gemini-test", tools_mode: "chat", enabled: true}];
  saved.result = {provider_id: "inst-1", default_selected: false};
  const ui = await boot(saved);
  assert.equal(ui.get("finish-badge").textContent, "已保存");
  assert.equal(ui.get("finish-hint").textContent, "");

  const withDefault = {...saved, result: {provider_id: "inst-1", default_selected: true}};
  ui.api.render(withDefault);
  assert.match(ui.get("finish-hint").textContent, /全局默认/);

  assert.doesNotMatch(html, /help-popover|popovertarget|scope-pill/);
});

test("streamlined monitor keeps core KPIs and SVG charts, hides internal fields, and auto-clears fault on recovery", async () => {
  const ui = await boot();
  const payload = monitorPayload({
    context_used: 80000, context_window_size: 200000,
    observed_at: "2026-11-17T00:05:00+00:00",
    source: "acp_usage_update", scope: "latest_live_session", model: "gemini-test",
  });
  payload.instances[0].summary = {
    total_turns: 10, request_sent_turns: 8, success_turns: 7, failed_turns: 3,
    reuse_rate: 0.75, cache_token_ratio: 0.6, unavailable_usage_turns: 1,
    reported_usage_turns: 7, missing_cache_field_turns: 1,
    total_input_other: 4000, total_input_cached: 6000, total_output: 2000,
    rebuild_reasons: [["cold_start", 2], ["system_changed", 1]],
  };
  payload.instances[0].recent_turns = [
    {
      recorded_at: "2026-11-17T00:04:00+00:00", model: "gemini-test", mode: "chat",
      status: "error", error_code: "RATE_LIMIT", elapsed_ms: 1450,
      input_other: null, input_cached: null, output: null, usage_status: "unavailable",
      cache_fields_present: {cachedReadTokens: false, cachedWriteTokens: false},
      context_used: null, context_window_size: null, observed_at: null,
      reused: false, rebuild_reasons: ["cold_start"],
      prompt_bytes: 512, replay_bytes: 0, omitted_messages: 0,
      content_429_candidate: {system_hash8: "a1b2c3d4", system_bytes: 2048, has_output: false, attempt: 2},
    },
    {
      recorded_at: "2026-11-17T00:02:00+00:00", model: "gemini-test", mode: "chat",
      status: "ok", error_code: null, elapsed_ms: 620,
      input_other: 1000, input_cached: 3000, output: 500, usage_status: "reported",
      cache_fields_present: {cachedReadTokens: true, cachedWriteTokens: false},
      context_used: 80000, context_window_size: 200000, observed_at: "2026-11-17T00:02:00+00:00",
      reused: true, rebuild_reasons: [],
      prompt_bytes: 256, replay_bytes: 0, omitted_messages: 0,
      content_429_candidate: null,
    },
  ];
  ui.api.renderMonitor(payload);

  const card = ui.get("monitor-instances").children[0];
  const overview = card.children.find(n => n.className === "monitor-overview");
  assert.ok(overview);
  assert.equal(card.children.some(n => n.classList.contains("monitor-details")), false);
  assert.equal(card.children.some(n => n.classList.contains("monitor-diag")), false);

  const overviewTexts = collectNodes(overview).map(n => n.textContent).filter(Boolean);
  assert.ok(overviewTexts.some(t => t.includes("近 24h")));
  assert.ok(overviewTexts.some(t => t === "7 / 3"));
  assert.ok(overviewTexts.some(t => t.includes("当前异常") && t.includes("请求受限")));
  for (const forbidden of ["tools_mode", "effective_mode", "active_sessions", "total_input_other", "cachedReadTokens", "content_429_candidate", "a1b2c3d4"]) {
    assert.equal(overviewTexts.some(t => t.includes(forbidden)), false, `Overview exposed internal field ${forbidden}`);
  }

  const overviewNodes = collectNodes(overview);
  assert.ok(overviewNodes.some(n => n.tag === "svg" && n.classList.contains("token-stack-svg")));
  assert.ok(overviewNodes.some(n => n.tag === "svg" && n.classList.contains("latency-svg")));
  assert.ok(overviewNodes.some(n => n.tag === "svg" && n.classList.contains("donut-svg")));
  assert.ok(overviewNodes.some(n => n.tag === "svg" && n.classList.contains("seg-svg")));
  assert.equal(overviewNodes.filter(n => n.tag === "svg" && n.classList.contains("gauge-svg")).length, 2);
  assert.ok(overviewTexts.includes("75.0%"));
  assert.ok(overviewTexts.includes("60.0%"));

  const reloaded = structuredClone(payload);
  reloaded.instances[0].history_storage = "memory_only";
  reloaded.instances[0].recent_turns.forEach(turn => { turn.historical = true; });
  ui.api.renderMonitor(reloaded);
  const reloadedNodes = collectNodes(ui.get("monitor-instances").children[0]);
  assert.ok(reloadedNodes.some(n => n.classList?.contains("latency-svg")));
  assert.ok(reloadedNodes.some(n => n.textContent === "仅内存统计"));
  assert.ok(!reloadedNodes.some(n => n.className === "fault-banner"));

  // 新一轮请求成功后，当前异常提示自动消失（历史错误不常驻）
  const recovered = structuredClone(payload);
  recovered.instances[0].recent_turns.unshift({
    recorded_at: "2026-11-17T00:06:00+00:00", model: "gemini-test", mode: "chat",
    status: "ok", error_code: null, elapsed_ms: 480,
    input_other: 800, input_cached: 2000, output: 400, usage_status: "reported",
  });
  ui.api.renderMonitor(recovered);
  const recoveredNodes = collectNodes(ui.get("monitor-instances").children[0]);
  assert.equal(recoveredNodes.some(n => n.className === "fault-banner"), false);
});

test("monitor distinguishes genuine 0.0% reuse rate from missing/null data and renders inactive instances cleanly", async () => {
  const ui = await boot();
  const payload = monitorPayload({
    context_used: null, context_window_size: null, observed_at: null,
    source: "not_reported", scope: "latest_live_session", model: "gemini-test",
  });
  payload.instances[0].summary = {
    total_turns: 3, request_sent_turns: 3, success_turns: 3, failed_turns: 0,
    reuse_rate: 0, cache_token_ratio: null, unavailable_usage_turns: 0,
    reported_usage_turns: 2, missing_cache_field_turns: 2,
    total_input_other: 1200, total_input_cached: null, total_output: 300,
    rebuild_reasons: [],
  };
  payload.instances.push({
    provider_id: "agy-idle", model: "gemini-idle", enabled: false,
    tools_mode: "inherit", effective_mode: "chat", tools_enabled: false,
    runtime_state: "configured", pool: null, summary: null,
    latest_context: {context_used: null, context_window_size: null, observed_at: null, source: "not_reported", scope: "latest_live_session", model: "gemini-idle"},
    recent_turns: [],
  });
  ui.api.renderMonitor(payload);

  const [activeCard, idleCard] = ui.get("monitor-instances").children;
  const activeOverviewTexts = collectNodes(activeCard.children.find(n => n.className === "monitor-overview")).map(n => n.textContent).filter(Boolean);
  assert.ok(activeOverviewTexts.includes("0.0%"));
  assert.ok(activeOverviewTexts.includes("未报告缓存字段"));
  assert.ok(activeOverviewTexts.some(t => t.includes("缓存读取 上游未报告")));
  // 无重建原因且无历史记录时不渲染空的详细记录层
  assert.equal(activeCard.children.some(n => n.classList.contains("monitor-details")), false);

  const idleTexts = collectNodes(idleCard).map(n => n.textContent).filter(Boolean);
  assert.ok(idleTexts.some(t => t.includes("已配置未初始化")));
});

test("stylesheet and HTML enforce mobile overflow safety and system dark theme support", () => {
  const css = readFileSync(new URL("../views/setup/style.css", import.meta.url), "utf8");
  assert.match(html, /<meta\s+name="color-scheme"\s+content="light dark">/);
  assert.match(css, /@media\s*\(prefers-color-scheme:\s*dark\)/);
  assert.match(css, /minmax\(min\(100%,\s*360px\),\s*1fr\)/);
  assert.match(css, /overflow-wrap:\s*anywhere/);
});

test("setup progress stepper reflects environment, login, model and enabled instance", async () => {
  const none = await boot(base());
  const items = () => none.get("setup-progress").children;
  assert.deepEqual(items().map(li => li.className), ["is-done", "is-done", "is-current", ""]);
  assert.equal(items()[0].children[0].textContent, "✓");
  assert.equal(items()[2].children[0].textContent, "3");

  const done = base();
  done.providers = [{id: "inst-1", model: "gemini-test", tools_mode: "chat", enabled: true}];
  none.api.render(done);
  assert.deepEqual(items().map(li => li.className), ["is-done", "is-done", "is-done", "is-done"]);

  const blocked = base();
  blocked.report = {status: "blocked", error_code: "NOT_INSTALLED"};
  none.api.render(blocked);
  assert.deepEqual(items().map(li => li.className), ["is-current", "", "", ""]);
});

test("app.js only references CSS variables defined in style.css", () => {
  const css = readFileSync(new URL("../views/setup/style.css", import.meta.url), "utf8");
  const defined = new Set([...css.matchAll(/(--[\w-]+)\s*:/g)].map(([, name]) => name));
  const referenced = new Set([...source.matchAll(/var\((--[\w-]+)/g)].map(([, name]) => name));
  const missing = [...referenced].filter(name => !defined.has(name));
  assert.deepEqual(missing, []);
});

test("connection indicator tracks ok, busy and error states and cancelled turns use warn tone", async () => {
  const ui = await boot(base());
  assert.equal(ui.get("connection").dataset.state, "ok");

  const busy = base();
  busy.busy = true;
  ui.api.render(busy);
  assert.equal(ui.get("connection").dataset.state, "busy");

  ui.bridge.apiGet = async () => {throw new Error("network down");};
  await ui.api.poll();
  assert.equal(ui.get("connection").dataset.state, "error");

  const payload = monitorPayload({
    context_used: null, context_window_size: null, observed_at: null,
    source: "not_reported", scope: "latest_live_session", model: "gemini-test",
  });
  payload.instances[0].recent_turns = [{
    recorded_at: "2026-11-17T00:04:00+00:00", model: "gemini-test", mode: "chat",
    status: "cancelled", error_code: "CANCELLED", elapsed_ms: 350,
    input_other: null, input_cached: null, output: null, usage_status: "unavailable",
    cache_fields_present: {cachedReadTokens: false, cachedWriteTokens: false},
    context_used: null, context_window_size: null, observed_at: null,
    reused: true, rebuild_reasons: [],
    prompt_bytes: 120, replay_bytes: 0, omitted_messages: 0,
    content_429_candidate: null,
  }];
  ui.api.renderMonitor(payload);
  const nodes = collectNodes(ui.get("monitor-instances"));
  assert.equal(nodes.some(n => n.className === "fault-banner"), false);
  assert.ok(nodes.some(n => n.tag === "rect" && n.attributes.fill === "var(--warn)"));
});


test("monitor v2 keeps routing summary while omitting removed persistent diagnostics UI", async () => {
  const ui = await boot();
  const payload = monitorPayload({});
  payload.schema_version = 2;
  payload.routing = {configured_primary_id: "primary", resolved_primary_id: "resolved", last_observed_provider_id: "observed", explicit_fallback_ids: []};
  payload.failure_events = [{error_code: "TIMEOUT", provider_tag: "tag", elapsed_ms: 50, recorded_at: "2026-11-24T00:00:00Z"}];
  payload.failure_retention = {storage_state: "available"};
  ui.api.renderMonitor(payload);
  assert.equal(ui.get("routing-summary").children[0].children[1].textContent, "primary");
  assert.equal(ui.get("routing-summary").children[1].children[1].textContent, "resolved");
  assert.equal(ui.get("persistent-failures"), undefined);
});
test("HTTP sandbox can copy through synchronous fallback", async () => {
  const ui = await boot();
  let copied = false;
  ui.doc.execCommand = name => {copied = name === "copy"; return copied;};
  await ui.get("copy-install").onclick();
  assert.equal(copied, true);
  assert.equal(ui.get("copy-status").textContent, "已复制");
});

test("monitor is the default tab and tab navigation switches panels and active button state", async () => {
  const ui = await boot();
  assert.equal(ui.get("tab-monitor").hidden, false);
  assert.equal(ui.get("tab-models").hidden, true);
  assert.equal(ui.get("tab-setup").hidden, true);
  assert.equal(ui.get("tab-btn-monitor").classList.contains("is-active"), true);

  ui.get("goto-models").onclick();
  assert.equal(ui.get("tab-monitor").hidden, true);
  assert.equal(ui.get("tab-models").hidden, false);
  assert.equal(ui.get("tab-btn-models").classList.contains("is-active"), true);

  ui.get("tab-btn-setup").onclick();
  assert.equal(ui.get("tab-models").hidden, true);
  assert.equal(ui.get("tab-setup").hidden, false);
  assert.equal(ui.get("tab-btn-setup").classList.contains("is-active"), true);
});

test("route-alert, drift-alert, routing-strip, and global effort label reflect live routing state", async () => {
  const data = base();
  data.global_effort = "high";
  data.providers = [{
    id: "acp-1", model: "gemini-test", thought_level: "default",
    tools_mode: "inherit", enabled: true, is_default: false, config_drifted: true,
  }];
  data.routing = {
    configured_primary_id: "acp-gone",
    resolved_primary_id: "acp-1",
    resolution_reason: "implicit_first_provider",
    explicit_fallback_ids: ["fb-1"],
    non_default_profile_overrides: 2,
  };
  const ui = await boot(data);
  assert.equal(ui.get("route-alert").hidden, false);
  assert.match(ui.get("route-alert").children[0].textContent, /acp-gone/);
  assert.equal(ui.get("drift-alert").hidden, false);
  assert.match(ui.get("routing-strip-meta").textContent, /备用 1 项/);
  assert.match(ui.get("routing-strip-meta").textContent, /2 个独立 Profile 覆盖/);
  assert.match(ui.get("global-policy-summary").textContent, /思考 高/);

  const cardText = collectNodes(ui.get("configured")).map(n => n.textContent).filter(Boolean);
  assert.ok(cardText.some(t => t.includes("跟随全局（高）")));
  assert.ok(cardText.includes("需同步"));

  // 点击顶部异常恢复按钮应将 acp-1 设为默认；待请求完成后点击漂移同步按钮触发批量修复
  ui.get("route-alert").children[1].click();
  await new Promise(resolve => setImmediate(resolve));
  ui.get("drift-alert").children[1].click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.requests[0].endpoint, "setup/provider-default");
  assert.deepEqual({...ui.requests[0].body}, {provider_id: "acp-1", confirm: true, csrf: "test-nonce"});
  assert.equal(ui.requests[1].endpoint, "setup/provider-repair");
  assert.deepEqual({...ui.requests[1].body}, {all: true, csrf: "test-nonce"});
});

test("add modal blocks duplicate config, protects fields from background polls, and caches catalog during busy probe", async () => {
  const data = base();
  data.report.models = [{id: "gemini-test", name: "Gemini Test"}, {id: "gemini-other", name: "Gemini Other"}];
  data.efforts_by_model = {"gemini-test": ["low", "high"], "gemini-other": ["medium"]};
  data.providers = [{
    id: "acp-1", model: "gemini-test", thought_level: "default",
    tools_mode: "chat", enabled: true, is_default: true, config_drifted: false,
  }];
  const ui = await boot(data);

  // 打开添加弹窗时默认参数恰好与 acp-1 重复，提交应被禁用
  ui.get("open-add-model").onclick();
  assert.equal(ui.get("modal-form").hidden, false);
  assert.equal(ui.get("form-dup-warn").hidden, false);
  assert.equal(ui.get("apply").disabled, true);

  // 修改参数并在弹窗开启期间模拟后台轮询写入其他状态，当前编辑项不应被覆盖
  ui.get("model").value = "gemini-other";
  ui.get("model").onchange();
  ui.get("effort").value = "medium";
  ui.get("effort").onchange();
  ui.get("tools-mode").value = "tools";
  ui.get("tools-mode").onchange();
  assert.equal(ui.get("form-dup-warn").hidden, true);
  assert.equal(ui.get("apply").disabled, false);

  const busyPoll = base();
  busyPoll.busy = true;
  busyPoll.report = {status: "checking", stage: "model_catalog", models: []};
  busyPoll.cached_models = data.report.models;
  ui.api.render(busyPoll);
  assert.equal(ui.get("model").value, "gemini-other");
  assert.equal(ui.get("effort").value, "medium");
  assert.equal(ui.get("tools-mode").value, "tools");
});

test("xhigh is offered for a base model and selected automatically for its advertised variant", async () => {
  const data = base();
  const model = "gemini-4-hydrogen";
  const variant = `${model}-xhigh`;
  data.report.models.push({id: model, name: "Gemini Hydrogen"}, {
    id: variant, name: "Gemini Hydrogen XHigh", base_model: model, effort: "xhigh",
  });
  data.global_effort = "xhigh";
  data.providers = [{id: "acp-x", model, thought_level: "xhigh", tools_mode: "tools", enabled: true}];
  const ui = await boot(data);
  const select = id => {
    ui.get("model").value = id;
    ui.get("model").onchange();
  };
  ui.get("open-add-model").onclick();
  select(model);
  assert.deepEqual(ui.get("effort").children.map(option => option.value), ["default", "low", "medium", "high", "xhigh"]);
  assert.equal(ui.get("effort").children.find(option => option.value === "xhigh").text, "极高");
  assert.match(ui.api.buildDiagnosticReport(), /思考=xhigh/);
  assert.match(ui.api.buildDiagnosticReport(), /effort=xhigh/);
  select(variant);
  assert.equal(ui.get("effort").value, "xhigh");
  ui.get("tools-mode").value = "tools";
  ui.get("tools-mode").onchange();
  assert.equal(ui.get("form-dup-warn").hidden, false);
  ui.get("tools-mode").value = "chat";
  ui.get("model-form").onsubmit({preventDefault() {}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.requests[0].endpoint, "setup/apply");
  assert.equal(ui.requests[0].body.model, variant);
  assert.equal(ui.requests[0].body.effort, "xhigh");
  ui.get("language-select").value = "en-US";
  ui.get("language-select").onchange();
  assert.equal(ui.get("effort").children.find(option => option.value === "xhigh").text, "XHigh");
});

test("edit modal preserves provider_id, warns on model swap, and submits setup/provider-update", async () => {
  const data = base();
  data.report.models = [{id: "gemini-test", name: "Gemini Test"}, {id: "gemini-other", name: "Gemini Other"}];
  data.efforts_by_model = {"gemini-test": ["low", "high"], "gemini-other": ["medium"]};
  data.providers = [{
    id: "acp-1", model: "gemini-test", thought_level: "low",
    tools_mode: "tools", enabled: true, is_default: true, config_drifted: false,
  }];
  const ui = await boot(data);
  const card = ui.get("configured").children[0];
  const editBtn = collectNodes(card).find(n => n.tag === "button" && n.textContent === "编辑");
  editBtn.click();

  assert.equal(ui.get("modal-form").hidden, false);
  assert.equal(ui.get("form-id-row").hidden, false);
  assert.equal(ui.get("form-id-val").textContent, "acp-1");
  assert.equal(ui.get("use-default-row").hidden, true);
  assert.equal(ui.get("model").value, "gemini-test");
  assert.equal(ui.get("effort").value, "low");
  assert.equal(ui.get("tools-mode").value, "tools");
  assert.equal(ui.get("form-model-warn").hidden, true);

  ui.get("model").value = "gemini-other";
  ui.get("model").onchange();
  assert.equal(ui.get("form-model-warn").hidden, false);

  ui.get("model-form").onsubmit({preventDefault() {}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get("modal-form").hidden, true);
  assert.equal(ui.requests[0].endpoint, "setup/provider-update");
  assert.deepEqual({...ui.requests[0].body}, {
    provider_id: "acp-1",
    model: "gemini-other",
    effort: "default",
    tools_mode: "tools",
    csrf: "test-nonce",
  });
});

test("controlled offboarding fetches provider-impact and sends migrate_default_to with force_confirm", async () => {
  const data = base();
  data.providers = [
    {id: "acp-1", model: "gemini-test", thought_level: "default", tools_mode: "chat", enabled: true, is_default: true, config_drifted: false},
    {id: "acp-2", model: "gemini-flash", thought_level: "low", tools_mode: "chat", enabled: true, is_default: false, config_drifted: false},
  ];
  const ui = await boot(data);
  ui.bridge.apiPost = async (endpoint, body) => {
    ui.requests.push({endpoint, body});
    if (endpoint === "setup/provider-impact") {
      return {
        impact: {
          references: {primary: 1, fallback: 0, auxiliary: 1, observed_session_overrides: 2},
          requires_migration: true,
          replacement_candidates: [{id: "acp-2", model: "gemini-flash", thought_level: "low", is_acp: true}],
        },
      };
    }
    return data;
  };

  const firstCard = ui.get("configured").children[0];
  const delBtn = collectNodes(firstCard).find(n => n.tag === "button" && n.textContent === "删除");
  delBtn.click();
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(ui.requests[0].endpoint, "setup/provider-impact");
  assert.equal(ui.get("modal-impact").hidden, false);
  assert.equal(ui.get("impact-mig-wrap").hidden, false);
  assert.deepEqual(ui.get("impact-mig-select").children.map(o => o.value), ["acp-2", "__NONE__"]);

  ui.get("impact-confirm").onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get("modal-impact").hidden, true);
  assert.equal(ui.requests[1].endpoint, "setup/provider-delete");
  assert.deepEqual({...ui.requests[1].body}, {
    provider_id: "acp-1",
    confirm: true,
    force_confirm: true,
    migrate_default_to: "acp-2",
    csrf: "test-nonce",
  });

  // 停用并选择置空全局默认时，migrate_default_to 应传空字符串
  const currentCard = ui.get("configured").children[0];
  const disableBtn = collectNodes(currentCard).find(n => n.tag === "button" && n.textContent === "停用");
  disableBtn.click();
  await new Promise(resolve => setImmediate(resolve));
  ui.get("impact-mig-select").value = "__NONE__";
  ui.get("impact-confirm").onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.requests[3].endpoint, "setup/provider-toggle");
  assert.deepEqual({...ui.requests[3].body}, {
    provider_id: "acp-1",
    enabled: false,
    confirm: true,
    force_confirm: true,
    migrate_default_to: "",
    csrf: "test-nonce",
  });
});

test("monitor cards display provider metadata badges when state.providers matches", async () => {
  const data = base();
  data.global_effort = "medium";
  data.providers = [{
    id: "agy-main", model: "gemini-test", thought_level: "default",
    tools_mode: "chat", enabled: true, is_default: true, config_drifted: true,
  }];
  const ui = await boot(data);
  ui.api.renderMonitor(monitorPayload({
    context_used: null, context_window_size: null, observed_at: null,
    source: "not_reported", scope: "latest_live_session", model: "gemini-test",
  }));
  const card = ui.get("monitor-instances").children[0];
  const texts = collectNodes(card).map(n => n.textContent).filter(Boolean);
  assert.ok(texts.includes("默认"));
  assert.ok(texts.includes("跟随全局（中）"));
  assert.ok(texts.includes("需同步"));
});

test("command_scope_warning shows warning alert when non-empty and hides when null or empty", async () => {
  const data = base();
  data.command_scope_warning = "当前默认配置排除了本插件，聊天指令 /agy 不会生效，请检查插件启用范围。";
  const ui = await boot(data);
  assert.equal(ui.get("command-scope-alert").hidden, false);
  assert.match(ui.get("command-scope-alert").textContent, /默认配置排除了本插件/);

  ui.api.render({...data, command_scope_warning: null});
  assert.equal(ui.get("command-scope-alert").hidden, true);

  ui.api.render({...data, command_scope_warning: "   "});
  assert.equal(ui.get("command-scope-alert").hidden, true);
});

function previewFixture() {
  const active = {
    id: "tool-model", model: "Gemini", tools_mode: "inherit", enabled: true,
    effective_tools: true, modalities: ["text", "tool_use", "image"], config_drifted: false, runtime_active: true,
  };
  return {
    ...base(), global_enable_tools: true, global_enable_images: true,
    providers: [active, {
      ...active, id: "chat-model", is_default: true, tools_mode: "chat",
      effective_tools: false, modalities: ["text", "image"],
    }],
    tool_policy: {
      enable_tools: true, reload_required: false, tools: [
        {id: "astrbot_mcp", source: "mcp", capability: "supported", choices: [], policy: "allow_once", effective: true},
        {id: "read_file", source: "builtin", capability: "unverified", choices: ["deny"], policy: "deny", effective: false},
        {id: "search_web", source: "builtin", risk: "network", capability: "experimental", choices: ["deny", "allow"],
          policy: "allow", effective: true, reload_required: false, pre_execution_approval: false},
      ],
    },
  };
}

const preview = ui => collectNodes(ui.get("tool-preview-capabilities")).filter(n => n.tag === "dd").map(n => n.textContent);

test("instance preview respects chat mode, keeps drafts separate and follows polls, reloads and language changes", async () => {
  const data = previewFixture();
  const ui = await boot(data);
  ui.get("tab-btn-tools").onclick();
  const picker = ui.get("tool-preview-instance");
  const mode = () => ui.get("tool-preview-mode").textContent;
  assert.equal(picker.value, "chat-model");
  assert.equal(mode(), "纯聊天");
  assert.deepEqual(preview(ui), ["已启用", "关闭", "关闭", "关闭"]);
  const switchNode = () => collectNodes(ui.get("tool-policy-list")).find(n => n.getAttribute?.("role") === "switch");
  switchNode().click(); // A global draft must not change the loaded policy.
  picker.value = "tool-model";
  picker.onchange();
  assert.equal(mode(), "跟随总闸");
  assert.deepEqual(preview(ui), ["已启用", "取决于宿主", "允许", "未验证"]);
  assert.equal(ui.requests.length, 0);
  const option = picker.children[0];
  ui.api.render(data);
  assert.equal(picker.children[0], option);
  assert.equal(switchNode().getAttribute("aria-checked"), "false");
  assert.equal(picker.value, "tool-model");

  const saved = {
    ...data.tool_policy, reload_required: true,
    tools: data.tool_policy.tools.map(row => row.id === "search_web"
      ? {...row, policy: "deny", reload_required: true} : row),
  };
  ui.bridge.apiPost = async (path, body) => {
    assert.equal(path, "setup/tool-policy");
    assert.deepEqual({...body}, {csrf: "test-nonce", search_web: "deny"});
    return saved;
  };
  await ui.api.saveToolPolicy();
  assert.equal(preview(ui)[2], "允许（待重载）");
  ui.get("language-select").value = "en-US";
  ui.get("language-select").onchange();
  assert.equal(picker.value, "tool-model");
  assert.equal(mode(), "Use global tool switch");
  assert.deepEqual(preview(ui), ["Enabled", "Depends on AstrBot", "Allow (reload pending)", "Unverified"]);
  assert.equal(switchNode().getAttribute("aria-label"), "Web search switch");
  assert.match(collectNodes(ui.get("tool-policy-list")).map(n => n.textContent).join(" "), /may already have been sent/);
  ui.api.render({...data, providers: [data.providers[1]]});
  assert.equal(picker.value, "chat-model");
  assert.deepEqual(preview(ui), ["Enabled", "Off", "Off", "Off"]);
  ui.api.render({...data, providers: []});
  assert.equal(picker.disabled, true);
  assert.equal(ui.get("tool-preview-capabilities").hidden, true);
  assert.deepEqual(preview(ui), []);
});

test("instance preview avoids promising tools on unknown, disabled, unloaded or drifted instances and honors the global switch", async () => {
  const data = previewFixture();
  const ui = await boot(data);
  const render = (changes, other = {}) => ui.api.render({
    ...data, ...other, providers: [{...data.providers[0], tools_mode: "tools", ...changes}],
  });
  for (const [changes, label] of [
    [{enabled: false}, "已停用"], [{runtime_active: false}, "实例未加载"],
    [{config_drifted: true}, "需同步"], [{runtime_active: undefined}, "状态未知"],
  ]) {
    render(changes);
    assert.equal(ui.get("tool-preview-mode").textContent, "工具模式 · " + label);
    assert.deepEqual(preview(ui), ["未知", "未知", "未知", "未知"]);
  }
  render({config_drifted: true, tools_mode: "chat", effective_tools: false, modalities: ["text"]},
    {global_enable_images: false});
  assert.deepEqual(preview(ui), ["未知", "未知", "未知", "未知"]);
  render({modalities: ["text"]});
  assert.deepEqual(preview(ui), ["未知", "未知", "未知", "未知"]);
  render({}, {tool_policy: undefined});
  assert.deepEqual(preview(ui), ["已启用", "未知", "未知", "未知"]);
  render({effective_tools: false, modalities: ["text"]}, {
    global_enable_images: false, global_enable_tools: false, tool_policy: {...data.tool_policy, enable_tools: false},
  });
  assert.deepEqual(preview(ui), ["关闭", "关闭", "关闭", "关闭"]);
  render({}, {tool_policy: {...data.tool_policy, reload_required: true, tools: [
    {...data.tool_policy.tools[2], reload_required: true, effective: false},
    {...data.tool_policy.tools[1], capability: "supported", policy: "allow_once", effective: true},
  ]}});
  assert.deepEqual(preview(ui), ["已启用", "未知", "关闭（待重载）", "单次允许"]);
});

test("tool policy renders dynamic backend tools, hides switches for unverified/unsupported tools, preserves draft on poll and save error, and sends csrf on save", async () => {
  const initialPolicy = {
    enable_tools: true,
    reload_required: false,
    tools: [
      {id: "astrbot_mcp", source: "mcp", purpose: "宿主提供的工具", risk: "host", capability: "supported", choices: [], policy: "allow_once", effective: true},
      {id: "read_file", source: "builtin", purpose: "读取隔离工作区的普通文本文件", risk: "high", capability: "supported", choices: ["deny", "allow_once"], policy: "deny", effective: false},
      {id: "search_web", source: "builtin", purpose: "联网搜索", risk: "network", capability: "unsupported", choices: ["deny"], policy: "deny", effective: false},
      {id: "custom_future_tool", source: "builtin", purpose: "未来实验工具", risk: "high", capability: "unverified", choices: ["deny", "allow_once"], policy: "deny", effective: false},
    ],
  };
  const data = {...base(), csrf: "fresh-nonce", tool_policy: initialPolicy};
  const ui = await boot(data);

  // 切换到工具权限页签
  ui.get("tab-btn-tools").onclick();
  assert.equal(ui.get("tab-tools").hidden, false);
  assert.equal(ui.get("tool-policy-master-badge").textContent, "总闸已开启");
  assert.equal(ui.get("tool-policy-master-alert").hidden, true);
  assert.equal(ui.get("tool-policy-reload-alert").hidden, true);

  const listNodes = collectNodes(ui.get("tool-policy-list"));
  const rows = listNodes.filter(n => n.className === "tool-row");
  assert.equal(rows.length, 4);

  // 校验动态渲染后端工具名且 capability=unverified / unsupported / choices=[] 不显示可切换按钮
  const findRow = (id) => rows.find(r => collectNodes(r).some(n => n.tag === "code" && n.textContent === id));
  const mcpRow = findRow("astrbot_mcp");
  const readRow = findRow("read_file");
  const searchRow = findRow("search_web");
  const futureRow = findRow("custom_future_tool");
  assert.ok(mcpRow && readRow && searchRow && futureRow);

  assert.equal(collectNodes(mcpRow).some(n => n.tag === "button"), false);
  assert.equal(collectNodes(searchRow).some(n => n.tag === "button"), false);
  assert.equal(collectNodes(futureRow).some(n => n.tag === "button"), false);
  assert.ok(collectNodes(futureRow).some(n => n.textContent === "未验证"));
  assert.ok(collectNodes(searchRow).some(n => n.textContent === "暂不支持"));

  // read_file 有可切换的 拒绝 / 单次允许 按钮及高风险提示
  const readBtns = collectNodes(readRow).filter(n => n.tag === "button");
  assert.deepEqual(readBtns.map(b => b.textContent), ["拒绝", "单次允许"]);
  assert.ok(collectNodes(readRow).some(n => n.className === "tool-risk-note"));

  // 切换为单次允许，标记未保存且后台轮询不会覆盖草稿
  readBtns[1].click();
  assert.equal(ui.get("tool-policy-dirty-badge").hidden, false);
  assert.equal(ui.get("tool-policy-save").disabled, false);

  ui.api.render({...data, tool_policy: initialPolicy});
  assert.equal(ui.get("tool-policy-dirty-badge").hidden, false);
  const refreshedReadBtns = collectNodes(
    collectNodes(ui.get("tool-policy-list")).find(r => r.className === "tool-row" && collectNodes(r).some(n => n.textContent === "read_file")),
  ).filter(n => n.tag === "button");
  assert.equal(refreshedReadBtns[1].getAttribute("aria-pressed"), "true");

  // 模拟保存失败：保留编辑内容并给出错误提示
  ui.bridge.apiPost = async (endpoint, body) => {
    ui.requests.push({endpoint, body});
    const err = new Error("持久化写入失败");
    err.status = 500;
    throw err;
  };
  await ui.api.saveToolPolicy();
  assert.equal(ui.requests[0].endpoint, "setup/tool-policy");
  assert.deepEqual({...ui.requests[0].body}, {csrf: "fresh-nonce", read_file: "allow_once"});
  assert.equal(ui.get("tool-policy-feedback").hidden, false);
  assert.match(ui.get("tool-policy-feedback").textContent, /持久化写入失败/);
  assert.equal(ui.get("tool-policy-dirty-badge").hidden, false);
  assert.equal(ui.get("tool-policy-save").disabled, false);

  // 模拟保存成功：直接返回同结构 tool_policy（无外层同名字段）并展示 reload_required 提示
  const savedPolicy = {
    enable_tools: true,
    reload_required: true,
    tools: initialPolicy.tools.map(t => t.id === "read_file" ? {...t, policy: "allow_once", effective: false} : t),
  };
  ui.bridge.apiPost = async (endpoint, body) => {
    ui.requests.push({endpoint, body});
    return savedPolicy;
  };
  await ui.api.saveToolPolicy();
  assert.equal(ui.get("tool-policy-dirty-badge").hidden, true);
  assert.equal(ui.get("tool-policy-reload-alert").hidden, false);
  assert.match(ui.get("tool-policy-reload-alert").textContent, /重载插件/);

  // 总闸关闭时明确提示不生效
  ui.api.render({...data, tool_policy: {...savedPolicy, enable_tools: false}});
  assert.equal(ui.get("tool-policy-master-badge").textContent, "总闸已关闭");
  assert.equal(ui.get("tool-policy-master-alert").hidden, false);
  const allTexts = collectNodes(ui.get("tool-policy-list")).map(n => n.textContent).filter(Boolean);
  assert.ok(allTexts.includes("未生效（总闸关闭）"));
});

test("tool policy page stays concise without redundant per-row descriptions or duplicate readonly labels", async () => {
  const data = base();
  data.tool_policy = {
    enable_tools: true,
    reload_required: false,
    tools: [
      {id: "astrbot_mcp", source: "mcp", purpose: "宿主提供的工具", risk: "host", capability: "supported", choices: [], policy: "allow_once", effective: true, reload_required: false},
      {id: "read_file", source: "builtin", purpose: "读取隔离工作区顶层文本文件", risk: "high", capability: "unverified", choices: ["deny"], policy: "deny", effective: false, reload_required: false},
      {id: "run_command", source: "builtin", purpose: "执行终端命令", risk: "high", capability: "unsupported", choices: ["deny"], policy: "deny", effective: false, reload_required: false},
    ],
  };
  const ui = await boot(data);
  ui.get("tab-btn-tools").onclick();

  assert.doesNotMatch(html, /单个模型是否启用工具在/);
  const listNodes = collectNodes(ui.get("tool-policy-list"));
  assert.equal(listNodes.some(n => n.tag === "p"), false);
  const allTexts = listNodes.map(n => n.textContent).filter(Boolean);
  assert.ok(allTexts.includes("宿主管控"));
  assert.ok(allTexts.includes("已拒绝"));
  for (const noisy of ["拒绝（只读）", "单次允许（宿主管控）", "未生效", "高风险", "当前版本或安全边界不支持此工具"]) {
    assert.equal(allTexts.some(t => t.includes(noisy)), false, `Unexpected noisy text: ${noisy}`);
  }
});

test("quota panel handles loading, data, stale snapshots, and sanitized diagnostic codes", async () => {
  const unqueried = {
    schema_version: 1, source: "official_cli", login_env: "env-a", cli_version: "1.5.17",
    capability: "supported", fetched_at: null, stale: false, groups: [], error: null,
  };
  const ui = await boot(base(), {
    apiGet: async (ep) => ep === "monitor/quota" ? {...unqueried, fetched_at: "2026-11-26T05:00:00Z"} : base(),
  });
  await new Promise(resolve => setImmediate(resolve));
  ui.api.renderQuota(unqueried);
  assert.equal(ui.get("quota-badge").textContent, "未查询");
  assert.match(collectNodes(ui.get("quota-body")).map(n => n.textContent).join(" "), /尚未查询/);

  // 手动刷新：加载态与防重复请求 + 携带 csrf
  let releaseQuota;
  ui.bridge.apiPost = async (endpoint, body) => {
    ui.requests.push({endpoint, body});
    return new Promise(resolve => {releaseQuota = resolve;});
  };
  const firstRefresh = ui.api.refreshQuotaManual();
  await ui.api.refreshQuotaManual();
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.requests[0].endpoint, "setup/quota-refresh");
  assert.deepEqual({...ui.requests[0].body}, {csrf: "test-nonce"});
  assert.equal(ui.get("quota-refresh").disabled, true);
  assert.equal(ui.get("quota-badge").textContent, "查询中");

  const populated = {
    schema_version: 1, source: "official_cli", login_env: "env-a", cli_version: "1.5.17",
    capability: "supported", fetched_at: "2026-11-26T05:00:00+00:00", stale: false,
    groups: [
      {
        name: "Gemini 组",
        models_shared: ["Gemini 4 Neon", "Gemini 4 Carbon"],
        buckets: [
          {id: "g-week", name: "周额度", window: "weekly", remaining_fraction: 0.471, reset_time: "2099-11-30T20:11:31Z"},
          {id: "g-5h", name: "5小时额度", window: "5h", remaining_fraction: 0.85, reset_time: "1970-01-01T00:00:00Z"},
        ],
      },
      {
        name: "未知模型组",
        models_shared: [],
        buckets: [
          {id: "u-custom", name: "自定义池", window: "custom_window", remaining_fraction: null, reset_time: null},
        ],
      },
    ],
    error: null,
  };
  releaseQuota(populated);
  await firstRefresh;

  assert.equal(ui.get("quota-badge").textContent, "已更新");
  assert.equal(ui.get("quota-card").dataset.stale, "false");
  const qTexts = collectNodes(ui.get("quota-body")).map(n => n.textContent).filter(Boolean);
  assert.ok(qTexts.includes("Gemini 组"));
  assert.ok(qTexts.includes("Gemini 4 Neon"));
  assert.ok(qTexts.includes("47.1%"));
  assert.ok(qTexts.includes("85%"));
  assert.ok(qTexts.includes("周窗口"));
  assert.ok(qTexts.includes("5 小时窗口"));
  assert.ok(qTexts.includes("custom_window"));
  assert.ok(qTexts.includes("未知"));
  assert.equal(qTexts.filter(t => t === "重置时间：不适用").length, 2);
  assert.ok(qTexts.some(t => t.includes("后重置")));
  // 绝不把 login_env 或未上报分数显示成 0%
  assert.equal(ui.get("quota-meta").textContent.includes("env-a"), false);
  assert.equal(qTexts.includes("0%"), false);

  // stale=true 且带错误时保留旧组数据并标记过期
  ui.api.renderQuota({...populated, stale: true, error: {code: "TIMEOUT", message: "raw stderr secret"}});
  assert.equal(ui.get("quota-card").dataset.stale, "true");
  assert.equal(ui.get("quota-badge").textContent, "数据过期");
  assert.match(ui.get("quota-alert").textContent, /超时/);
  assert.equal(ui.get("quota-alert").textContent.includes("raw stderr secret"), false);
  assert.ok(collectNodes(ui.get("quota-body")).some(n => n.textContent === "Gemini 组"));

  // 额度错误按固定错误码显示脱敏文案。
  for (const [code, expected] of [
    ["AUTH", /认证检查未通过.*Google 认证域名/],
    ["NETWORK", /网络异常/],
    ["TLS", /TLS 连接异常/],
    ["PROXY", /无法通过代理连接/],
    ["PROXY_AUTH", /代理认证失败/],
    ["TIMEOUT", /超时/],
    ["NOT_INSTALLED", /未检测到官方/],
    ["PERMISSION", /检查权限/],
    ["UNSUPPORTED", /暂不支持/],
    ["QUOTA_FORMAT", /未能解析/],
    ["QUOTA_FAILED", /查询失败/],
    ["ENV_CHANGED", /登录环境已变更/],
  ]) {
    ui.api.renderQuota({
      schema_version: 1, source: "official_cli", login_env: "env-b", cli_version: null,
      capability: code === "UNSUPPORTED" ? "unsupported" : "unknown",
      fetched_at: null, stale: false, groups: [],
      error: {code, message: `LEAKED_${code}_SECRET`},
    });
    assert.match(ui.get("quota-alert").textContent, expected, `Expected sanitized copy for ${code}`);
    assert.equal(ui.get("quota-alert").textContent.includes(`LEAKED_${code}_SECRET`), false);
  }

  // capability=unsupported 且 error=null
  ui.api.renderQuota({
    schema_version: 1, source: "official_cli", login_env: "env-b", cli_version: "1.2.0",
    capability: "unsupported", fetched_at: null, stale: false, groups: [], error: null,
  });
  assert.equal(ui.get("quota-badge").textContent, "暂不支持");

  // 登录进行中时清空无法确认归属的旧额度。
  ui.api.renderQuota(populated);
  ui.bridge.apiPost = async () => {
    const err = new Error("login in progress");
    err.status = 409;
    throw err;
  };
  await ui.api.refreshQuotaManual();
  assert.match(ui.get("quota-alert").textContent, /登录正在进行中/);
  assert.equal(ui.get("quota-badge").textContent, "查询失败");
  assert.ok(!collectNodes(ui.get("quota-body")).some(n => n.textContent === "Gemini 组"));
});

const quotaSample = (name = "Gemini", overrides = {}) => ({
  schema_version: 1, login_env: "env-a", capability: "supported",
  fetched_at: "2026-11-26T05:00:00Z", stale: false, error: null,
  groups: [{name, buckets: []}], ...overrides,
});
const flushRequests = () => new Promise(resolve => setImmediate(resolve));
const quotaReads = ui => ui.getRequests.filter(endpoint => endpoint === "monitor/quota").length;
const quotaHasGroup = (ui, name) => collectNodes(ui.get("quota-body")).some(n => n.textContent === name);

test("quota checks cache on entry and restoration, never on ordinary polling", async () => {
  let cache = quotaSample("", {groups: [], fetched_at: null});
  let release;
  const ui = await boot(base(), {
    apiGet: async endpoint => endpoint === "monitor/quota" ? cache : base(),
    apiPost: () => new Promise(resolve => { release = resolve; }),
  });
  assert.equal(quotaReads(ui), 1);
  assert.equal(ui.requests.length, 1);
  assert.deepEqual({...ui.requests[0].body}, {csrf: "test-nonce", force: false});
  assert.equal(ui.get("quota-badge").textContent, "查询中");
  await ui.api.refreshQuotaManual();
  assert.equal(ui.requests.length, 1);
  cache = quotaSample("首次采样");
  release(cache);
  await flushRequests();
  assert.ok(quotaHasGroup(ui, "首次采样"));

  await ui.api.poll();
  await ui.api.refreshMonitor();
  assert.equal(quotaReads(ui), 1);
  ui.get("tab-btn-setup").onclick();
  ui.get("tab-btn-monitor").onclick();
  await flushRequests();
  assert.equal(quotaReads(ui), 2);
  assert.equal(ui.requests.length, 1);

  cache = {...cache, stale: true};
  ui.doc.hidden = true;
  ui.handlers.visibilitychange();
  ui.doc.hidden = false;
  ui.handlers.visibilitychange();
  await flushRequests();
  assert.equal(quotaReads(ui), 3);
  assert.equal(ui.requests.length, 2);
  assert.equal(ui.get("quota-badge").textContent, "更新中");
  assert.ok(quotaHasGroup(ui, "首次采样"));
  release({...cache, error: {code: "TIMEOUT"}});
  await flushRequests();
  assert.equal(ui.get("quota-badge").textContent, "数据过期");
  assert.ok(quotaHasGroup(ui, "首次采样"));

  cache = quotaSample("恢复后的缓存");
  ui.handlers.pagehide({persisted: true});
  ui.handlers.pageshow({persisted: true});
  ui.handlers.visibilitychange();
  await flushRequests();
  assert.equal(quotaReads(ui), 4);
  assert.equal(ui.requests.length, 2);
  assert.ok(quotaHasGroup(ui, "恢复后的缓存"));
});

test("manual quota refresh supersedes an older GET and unload discards later POST", async () => {
  let releaseRead, releasePost;
  const ui = await boot(base(), {
    apiGet: async endpoint => endpoint === "monitor/quota"
      ? new Promise(resolve => { releaseRead = resolve; }) : base(),
    apiPost: () => new Promise(resolve => { releasePost = resolve; }),
  });
  const manual = ui.api.refreshQuotaManual();
  releasePost(quotaSample("手动结果"));
  await manual;
  releaseRead(quotaSample("迟到的缓存", {stale: true}));
  await flushRequests();
  assert.deepEqual({...ui.requests[0].body}, {csrf: "test-nonce"});
  assert.equal(ui.requests.length, 1);
  assert.ok(quotaHasGroup(ui, "手动结果"));

  const late = ui.api.refreshQuotaManual();
  const status = ui.get("quota-badge").textContent;
  ui.handlers.pagehide();
  releasePost(quotaSample("迟到的查询"));
  await late;
  assert.equal(ui.get("quota-badge").textContent, status);
  assert.ok(!quotaHasGroup(ui, "迟到的查询"));
});

test("quota waits for login and a readable cache, then ignores a pre-login POST", async () => {
  let status = {...base(), login: {state: "waiting", busy: true}};
  let failGet = true, releasePost;
  const ui = await boot(status, {
    apiGet: async endpoint => {
      if (endpoint !== "monitor/quota") return status;
      if (failGet) throw new Error("cache unavailable");
      return quotaSample("", {groups: [], fetched_at: null});
    },
    apiPost: () => new Promise(resolve => { releasePost = resolve; }),
  });
  assert.equal(quotaReads(ui), 0);
  status = base();
  await ui.api.poll();
  await flushRequests();
  assert.equal(quotaReads(ui), 1);
  assert.equal(ui.requests.length, 0);
  assert.equal(ui.get("quota-badge").textContent, "查询失败");
  await ui.api.poll();
  assert.equal(quotaReads(ui), 1);

  failGet = false;
  ui.get("tab-btn-setup").onclick();
  ui.get("tab-btn-monitor").onclick();
  await flushRequests();
  assert.equal(ui.requests.length, 1);
  status = {...base(), login: {state: "waiting", busy: true}};
  await ui.api.poll();
  releasePost(quotaSample("旧账号"));
  await flushRequests();
  assert.ok(!quotaHasGroup(ui, "旧账号"));
  assert.equal(ui.get("quota-refresh").disabled, true);

  status = base();
  await ui.api.poll();
  await flushRequests();
  assert.equal(ui.requests.length, 2);
  releasePost(quotaSample("新账号"));
  await flushRequests();
  assert.ok(quotaHasGroup(ui, "新账号"));
});

test("daily heatmap distinguishes empty days, zero usage, and unknown tokens, supports local metric/model filters and range switching", async () => {
  const sample90 = {
    schema_version: 1,
    timezone: "host_local",
    range: {days: 90, start: "2026-11-20", end: "2026-11-26"},
    models: ["gemini-4-neon", "gemini-3.8-flash"],
    days: [
      // 11-21: 已知零消耗（例如全部本地短路/未发送）
      {
        date: "2026-11-21", requests: 1, success: 0, failed: 1,
        input_tokens: 0, cached_tokens: 0, output_tokens: 0, total_tokens: 0, usage_unknown_turns: 0,
        by_model: {
          "gemini-4-neon": {requests: 1, success: 0, failed: 1, input_tokens: 0, cached_tokens: 0, output_tokens: 0, total_tokens: 0, usage_unknown_turns: 0},
        },
      },
      // 11-22: 全部轮次 usage 未知（各列为 null，绝不可当成 0）
      {
        date: "2026-11-22", requests: 2, success: 0, failed: 2,
        input_tokens: null, cached_tokens: null, output_tokens: null, total_tokens: null, usage_unknown_turns: 2,
        by_model: {
          "gemini-3.8-flash": {requests: 2, success: 0, failed: 2, input_tokens: null, cached_tokens: null, output_tokens: null, total_tokens: null, usage_unknown_turns: 2},
        },
      },
      // 11-26 (今日 = range.end): 正常有 Token 消耗
      {
        date: "2026-11-26", requests: 4, success: 3, failed: 1,
        input_tokens: 1200, cached_tokens: 400, output_tokens: 300, total_tokens: 1500, usage_unknown_turns: 1,
        by_model: {
          "gemini-4-neon": {requests: 4, success: 3, failed: 1, input_tokens: 1200, cached_tokens: 400, output_tokens: 300, total_tokens: 1500, usage_unknown_turns: 1},
        },
      },
    ],
  };

  const ui = await boot(base(), {
    apiGet: async (ep) => {
      if (ep === "monitor/daily/90") return sample90;
      if (ep === "monitor/daily/30") return {...sample90, range: {days: 30, start: "2026-11-20", end: "2026-11-26"}};
      if (ep === "monitor/daily/365") {
        const err = new Error("storage unavailable");
        err.status = 503;
        throw err;
      }
      return base();
    },
  });
  await new Promise(resolve => setImmediate(resolve));

  // 默认 90 天 + 请求数
  assert.ok(ui.getRequests.includes("monitor/daily/90"));
  assert.match(html, /id="daily-footnote"[^>]*>[^<]*插件本地/);

  const cells = () => collectNodes(ui.get("daily-heatmap")).filter(n => n.classList.contains("hm-cell"));
  assert.equal(cells().length, 7);
  const byDate = (d) => cells().find(c => c.dataset.date === d);

  // 11-20 无记录 → empty；11-26 有 4 次请求 → 活跃等级
  assert.equal(byDate("2026-11-20").dataset.level, "empty");
  assert.ok(["1", "2", "3", "4"].includes(byDate("2026-11-26").dataset.level));

  // 切换到 Token 指标（本地切换，不发新网络请求）
  const beforeCount = ui.getRequests.length;
  ui.get("daily-metric-tokens").onclick();
  assert.equal(ui.getRequests.length, beforeCount);
  assert.equal(byDate("2026-11-20").dataset.level, "empty");    // 无记录
  assert.equal(byDate("2026-11-21").dataset.level, "zero");     // 已知 0 Token
  assert.equal(byDate("2026-11-22").dataset.level, "unknown");  // 全未知 null（区别于 0 和无记录）
  assert.ok(["1", "2", "3", "4"].includes(byDate("2026-11-26").dataset.level));

  // 点击无记录日期与未知日期，详情栏准确区分
  byDate("2026-11-20").click();
  assert.equal(ui.get("daily-detail").textContent, "2026-11-20：无记录");
  byDate("2026-11-22").click();
  assert.match(ui.get("daily-detail").textContent, /输入 未知.*输出 未知.*合计 未知 Token.*2 轮用量未知/);

  // 仅按 gemini-3.8-flash 筛选：该模型仅 11-22 有记录且全未知 → 汇总显示未知而非 0，今日无记录
  ui.get("daily-model-filter").value = "gemini-3.8-flash";
  ui.get("daily-model-filter").onchange();
  assert.equal(ui.getRequests.length, beforeCount);
  const summaryTexts = collectNodes(ui.get("daily-summary")).map(n => n.textContent).filter(Boolean);
  assert.ok(summaryTexts.includes("无记录"));
  assert.ok(summaryTexts.includes("未知"));
  assert.ok(summaryTexts.includes("1 / 90 天"));

  // 切换 30 天发新请求；切换 365 天触发 503 错误提示
  ui.get("daily-range-30").onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(ui.getRequests.includes("monitor/daily/30"));

  ui.get("daily-range-365").onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get("daily-alert").hidden, false);
  assert.match(ui.get("daily-alert").children[0].textContent, /503/);
  assert.equal(ui.get("daily-alert").children[1].textContent, "重试");
});

test("admin command help modal opens on demand, lists all 9 contract commands, and supports copy", async () => {
  const ui = await boot();
  assert.equal(ui.get("modal-commands").hidden, true);
  ui.get("open-commands").onclick();
  assert.equal(ui.get("modal-commands").hidden, false);

  const cmdNodes = collectNodes(ui.get("commands-list"));
  const codes = cmdNodes.filter(n => n.tag === "code").map(n => n.textContent);
  for (const expected of ["/agy help", "/agy setup", "/agy use <provider_id>", "/agy cost", "/agy doctor", "/agy quota", "/agy status", "/agy models", "/agy usage [30|90|365]"]) {
    assert.ok(codes.includes(expected), `Missing command ${expected}`);
  }

  let copied = false;
  ui.doc.execCommand = name => {copied = name === "copy"; return copied;};
  const copyBtn = cmdNodes.find(n => n.tag === "button" && n.textContent === "复制");
  await copyBtn.click();
  assert.equal(copied, true);

  ui.get("commands-close").onclick();
  assert.equal(ui.get("modal-commands").hidden, true);
});

test("experimental search_web renders independent off-by-default switch, honest post-observation copy, and saves only changed keys", async () => {
  const searchTool = {
    id: "search_web",
    source: "builtin",
    purpose: "联网搜索",
    risk: "network",
    capability: "experimental",
    choices: ["deny", "allow"],
    policy: "deny",
    effective: false,
    reload_required: false,
    pre_execution_approval: false,
    enforcement: "post_observation",
    limitation: "CLI 自动执行搜索，无法在执行前审批。关闭时由模型护栏和事后中止限制，发现时搜索请求可能已发出。开启后按通知计入预算，超预算时中止本轮。",
  };
  const readTool = {
    id: "read_file",
    source: "builtin",
    purpose: "读取隔离工作区顶层文本文件",
    risk: "high",
    capability: "supported",
    choices: ["deny", "allow_once"],
    policy: "deny",
    effective: false,
    reload_required: false,
  };
  const data = base();
  data.tool_policy = {
    enable_tools: true,
    reload_required: false,
    tools: [
      {id: "astrbot_mcp", source: "mcp", purpose: "宿主提供的工具", risk: "host", capability: "supported", choices: [], policy: "allow_once", effective: true, reload_required: false},
      readTool,
      searchTool,
      {id: "run_command", source: "builtin", purpose: "执行终端命令", risk: "high", capability: "unsupported", choices: ["deny"], policy: "deny", effective: false, reload_required: false},
    ],
  };
  const ui = await boot(data);
  ui.get("tab-btn-tools").onclick();

  const findRow = (id) => collectNodes(ui.get("tool-policy-list")).find(
    r => r.className === "tool-row" && collectNodes(r).some(n => n.tag === "code" && n.textContent === id),
  );
  const searchRow = findRow("search_web");
  assert.ok(searchRow);
  const searchNodes = collectNodes(searchRow);
  const searchTexts = searchNodes.map(n => n.textContent).filter(Boolean);

  // 实验性徽标 + 默认关闭的独立开关（role="switch"）
  assert.ok(searchTexts.includes("实验性"));
  assert.ok(searchTexts.includes("联网搜索"));
  assert.ok(searchTexts.includes("关闭"));
  assert.deepEqual(searchNodes.filter(n => n.className === "badge").map(n => n.textContent), ["实验性"]);
  const sw = searchNodes.find(n => n.tag === "button" && n.getAttribute("role") === "switch");
  assert.ok(sw);
  assert.equal(sw.getAttribute("aria-checked"), "false");

  // 诚实文案：必须说明事后拦截、请求可能已发出、不能保证百分百拦住、计入工具调用次数，且不得包含虚假承诺或技术术语
  const noteOff = searchNodes.find(n => n.className === "tool-risk-note")?.textContent || "";
  assert.match(noteOff, /事后拦截/);
  assert.match(noteOff, /请求可能已经发出/);
  assert.match(noteOff, /关闭时只能事后拦截/);
  assert.match(noteOff, /工具调用次数/);
  for (const forbidden of ["已阻止", "执行前拒绝", "绝对安全", "post_observation", "tool_max_calls"]) {
    assert.equal(noteOff.includes(forbidden), false, `Search OFF copy must not contain "${forbidden}"`);
  }

  // 开启开关 → 文案切换仍诚实、不承诺硬上限；保存只提交 search_web
  sw.click();
  assert.equal(ui.get("tool-policy-dirty-badge").hidden, false);
  const searchRowOn = findRow("search_web");
  const swOn = collectNodes(searchRowOn).find(n => n.tag === "button" && n.getAttribute("role") === "switch");
  assert.equal(swOn.getAttribute("aria-checked"), "true");
  const noteOn = collectNodes(searchRowOn).find(n => n.className === "tool-risk-note")?.textContent || "";
  assert.match(noteOn, /事后拦截/);
  assert.match(noteOn, /工具调用次数/);
  assert.match(noteOn, /尽量中止/);
  assert.match(noteOn, /无法撤回/);
  for (const forbidden of ["已阻止", "执行前拒绝", "绝对安全", "post_observation", "tool_max_calls"]) {
    assert.equal(noteOn.includes(forbidden), false, `Search ON copy must not contain "${forbidden}"`);
  }

  const savedPolicy = {
    enable_tools: true,
    reload_required: true,
    tools: data.tool_policy.tools.map(t => t.id === "search_web" ? {...t, policy: "allow", effective: false, reload_required: true} : t),
  };
  ui.bridge.apiPost = async (endpoint, body) => {
    ui.requests.push({endpoint, body});
    return savedPolicy;
  };
  await ui.api.saveToolPolicy();
  assert.equal(ui.requests[0].endpoint, "setup/tool-policy");
  assert.deepEqual({...ui.requests[0].body}, {csrf: "test-nonce", search_web: "allow"});

  // 保存后待重载徽标明确提示「当前未生效 · 重载后开启」
  const reloadedRow = findRow("search_web");
  assert.equal(reloadedRow.dataset.reloadPending, "true");
  const reloadedBadge = collectNodes(reloadedRow).find(n => n.className === "badge" && n.textContent.includes("重载后"));
  assert.ok(reloadedBadge);
  assert.equal(reloadedBadge.textContent, "当前未生效 · 重载后开启");
  assert.equal(reloadedBadge.dataset.state, "warn");
});

test("pending reload badges clearly distinguish on->off downgrade and off->on upgrade per row", async () => {
  const data = base();
  data.tool_policy = {
    enable_tools: true,
    reload_required: true,
    tools: [
      {id: "astrbot_mcp", source: "mcp", purpose: "宿主提供的工具", risk: "host", capability: "supported", choices: [], policy: "allow_once", effective: true, reload_required: false},
      {id: "read_file", source: "builtin", purpose: "读取隔离工作区顶层文本文件", risk: "high", capability: "supported", choices: ["deny", "allow_once"], policy: "deny", effective: true, reload_required: true},
      {id: "search_web", source: "builtin", purpose: "联网搜索", risk: "network", capability: "experimental", choices: ["deny", "allow"], policy: "allow", effective: false, reload_required: true, pre_execution_approval: false, enforcement: "post_observation"},
    ],
  };
  const ui = await boot(data);
  const findRow = (id) => collectNodes(ui.get("tool-policy-list")).find(
    r => r.className === "tool-row" && collectNodes(r).some(n => n.tag === "code" && n.textContent === id),
  );

  // read_file: allow_once -> deny 待重载时绝不能只显示绿色「当前生效」
  const readRow = findRow("read_file");
  const readBadges = collectNodes(readRow).filter(n => n.className === "badge");
  assert.equal(readRow.dataset.reloadPending, "true");
  assert.equal(readBadges.some(b => b.textContent === "当前生效" && b.dataset.state === "ready"), false);
  const readPendingBadge = readBadges.find(b => b.textContent === "当前生效 · 重载后关闭");
  assert.ok(readPendingBadge);
  assert.equal(readPendingBadge.dataset.state, "warn");

  // search_web: deny -> allow 待重载显示「当前未生效 · 重载后开启」
  const searchRow = findRow("search_web");
  const searchBadges = collectNodes(searchRow).filter(n => n.className === "badge");
  assert.equal(searchRow.dataset.reloadPending, "true");
  assert.ok(searchBadges.some(b => b.textContent === "当前未生效 · 重载后开启" && b.dataset.state === "warn"));

  // 未变化的 MCP 行仅说明全局允许，不能代表每个实例均能调用。
  const mcpRow = findRow("astrbot_mcp");
  const mcpBadges = collectNodes(mcpRow).filter(n => n.className === "badge");
  assert.equal(mcpRow.dataset.reloadPending, undefined);
  assert.ok(mcpBadges.some(b => b.textContent === "全局允许" && b.dataset.state === "primary"));
  assert.equal(mcpBadges.some(b => b.textContent === "当前生效"), false);

  // search_web: allow -> deny 与 read_file: deny -> allow_once 反向场景
  ui.api.render({
    ...data,
    tool_policy: {
      enable_tools: true,
      reload_required: true,
      tools: [
        {id: "read_file", source: "builtin", purpose: "读取隔离工作区顶层文本文件", risk: "high", capability: "supported", choices: ["deny", "allow_once"], policy: "allow_once", effective: false, reload_required: true},
        {id: "search_web", source: "builtin", purpose: "联网搜索", risk: "network", capability: "experimental", choices: ["deny", "allow"], policy: "deny", effective: true, reload_required: true, pre_execution_approval: false, enforcement: "post_observation"},
      ],
    },
  });
  assert.ok(collectNodes(findRow("read_file")).some(b => b.className === "badge" && b.textContent === "当前未生效 · 重载后单次允许" && b.dataset.state === "warn"));
  assert.ok(collectNodes(findRow("search_web")).some(b => b.className === "badge" && b.textContent === "当前生效 · 重载后关闭" && b.dataset.state === "warn"));
});

test("string-only bridge decodes [AGY:CODE] across all panel branches, prevents 409 LOGIN_BUSY auth misclassification, and keeps fallback without code", async () => {
  // 真实 AstrBot 4.29.4 plugin_page_bridge.js 只用 new Error(stringMessage) reject，绝不带 .status
  const bridgeErr = (msg) => new Error(msg);
  const data = base();
  data.tool_policy = {
    enable_tools: true,
    reload_required: false,
    tools: [
      {id: "read_file", source: "builtin", purpose: "读取文件", risk: "high", capability: "supported", choices: ["deny", "allow_once"], policy: "deny", effective: false, reload_required: false},
    ],
  };

  const ui = await boot(data, {
    apiGet: async (ep) => {
      if (ep === "setup/status") return data;
      if (ep === "monitor/status") return {schema_version: 2, sampled_at: "2026-11-26T00:00:00Z", instances: []};
      if (ep === "monitor/quota") throw bridgeErr("[AGY:CLOSED] 插件已停用。");
      if (ep.startsWith("monitor/daily/")) throw bridgeErr("[AGY:STORAGE_UNAVAILABLE] 每日统计存储不可用。");
      return data;
    },
  });
  await new Promise(resolve => setImmediate(resolve));

  // 1. monitor/quota [AGY:CLOSED]（无 .status）显示停用提示且剥离前缀
  assert.match(ui.get("quota-alert").textContent, /插件已停用/);
  assert.equal(ui.get("quota-alert").textContent.includes("[AGY:"), false);

  // 2. monitor/daily [AGY:STORAGE_UNAVAILABLE]（无 .status）显示本地统计暂不可用且剥离前缀
  assert.match(ui.get("daily-alert").children[0].textContent, /本地统计暂不可用/);
  assert.equal(ui.get("daily-alert").children[0].textContent.includes("[AGY:"), false);

  // 3. setup/quota-refresh [AGY:LOGIN_BUSY]（文案含「登录」且无 .status）绝不被误判为鉴权失败
  assert.equal(ui.api.isAuthDeniedError(bridgeErr("[AGY:LOGIN_BUSY] 登录中，请稍后刷新。")), false);
  assert.equal(ui.api.isAuthDeniedError(bridgeErr("[AGY:BUSY] 检测、登录或保存正在进行，请等待完成。")), false);
  assert.equal(ui.api.isAuthDeniedError(bridgeErr("[AGY:CSRF_EXPIRED] 页面已过期，请刷新后重试。")), false);
  assert.equal(ui.api.isAuthDeniedError(bridgeErr("[AGY:UNAUTHENTICATED] 请先登录 AstrBot 管理面板。")), true);
  assert.equal(ui.api.isAuthDeniedError(bridgeErr("[AGY:FORBIDDEN] 仅 AstrBot 面板管理员可使用。")), true);

  ui.bridge.apiPost = async () => {throw bridgeErr("[AGY:LOGIN_BUSY] 登录中，请稍后刷新。");};
  await ui.api.refreshQuotaManual();
  assert.match(ui.get("quota-alert").textContent, /官方登录正在进行中/);
  assert.equal(ui.get("quota-alert").textContent.includes("无权"), false);
  assert.equal(ui.get("quota-alert").textContent.includes("[AGY:"), false);

  // 4. quota-refresh 覆盖 QUOTA_UNAVAILABLE / CSRF_EXPIRED / FORBIDDEN / UNAUTHENTICATED / BUSY
  for (const [raw, expected] of [
    ["[AGY:QUOTA_UNAVAILABLE] 额度服务尚未就绪。", /额度服务暂不可用/],
    ["[AGY:CSRF_EXPIRED] 页面已过期，请刷新后重试。", /页面已过期，请刷新/],
    ["[AGY:FORBIDDEN] 仅 AstrBot 面板管理员可使用设置页面。", /无权刷新账号额度/],
    ["[AGY:UNAUTHENTICATED] 请先登录 AstrBot 管理面板。", /无权刷新账号额度/],
    ["[AGY:BUSY] 操作进行中。", /其他操作正在进行中/],
  ]) {
    ui.bridge.apiPost = async () => {throw bridgeErr(raw);};
    await ui.api.refreshQuotaManual();
    assert.match(ui.get("quota-alert").textContent, expected);
    assert.equal(ui.get("quota-alert").textContent.includes("[AGY:"), false);
  }

  // 5. setup/tool-policy 覆盖 CSRF_EXPIRED / CLOSED / FORBIDDEN / UNSUPPORTED / INTERNAL（均保留草稿并剥离前缀）
  const readBtns = collectNodes(ui.get("tool-policy-list")).filter(n => n.tag === "button");
  readBtns[1].click();
  for (const [raw, expected] of [
    ["[AGY:CSRF_EXPIRED] 页面已过期，请刷新后重试。", /页面已过期，请刷新.*已保留当前编辑内容/],
    ["[AGY:CLOSED] 插件已停用。", /插件已停用.*已保留当前编辑内容/],
    ["[AGY:FORBIDDEN] 仅面板管理员。", /无权修改工具策略.*已保留当前编辑内容/],
    ["[AGY:UNSUPPORTED] 请先完成受支持 CLI 的版本检测。", /请先完成受支持 CLI 的版本检测.*已保留当前编辑内容/],
    ["[AGY:INTERNAL] AGY 本地操作失败。", /AGY 本地操作失败.*已保留当前编辑内容/],
  ]) {
    ui.bridge.apiPost = async () => {throw bridgeErr(raw);};
    await ui.api.saveToolPolicy();
    assert.match(ui.get("tool-policy-feedback").textContent, expected);
    assert.equal(ui.get("tool-policy-feedback").textContent.includes("[AGY:"), false);
    assert.equal(ui.get("tool-policy-dirty-badge").hidden, false);
  }

  // 6. 首次设置 action() 与 poll() 同样剥离 [AGY:CODE] 并输出对应提示
  ui.bridge.apiPost = async () => {throw bridgeErr("[AGY:CSRF_EXPIRED] 页面已过期，请刷新后重试。");};
  await ui.api.action("check");
  assert.match(ui.get("error").textContent, /页面已过期，请刷新/);
  assert.equal(ui.get("error").textContent.includes("[AGY:"), false);

  ui.bridge.apiPost = async () => {throw bridgeErr("[AGY:BUSY] 检测、登录或保存正在进行，请等待完成。");};
  await ui.api.action("login");
  assert.match(ui.get("error").textContent, /正在进行中/);
  assert.equal(ui.get("error").textContent.includes("[AGY:"), false);

  ui.bridge.apiGet = async () => {throw bridgeErr("[AGY:CLOSED] 插件已停用。");};
  await ui.api.poll();
  assert.equal(ui.get("error").textContent.includes("[AGY:"), false);

  // 7. 无稳定码时的回退行为：直接请求的 HTTP status 仍兼容；纯字符串宿主鉴权错误仍命中鉴权提示
  const direct409 = new Error("登录中，请稍后刷新。");
  direct409.status = 409;
  assert.equal(ui.api.isAuthDeniedError(direct409), false);
  ui.bridge.apiPost = async () => {throw direct409;};
  await ui.api.refreshQuotaManual();
  assert.match(ui.get("quota-alert").textContent, /官方登录正在进行中/);

  const hostAuthErr = bridgeErr("Unauthorized");
  assert.equal(ui.api.isAuthDeniedError(hostAuthErr), true);
  ui.bridge.apiPost = async () => {throw hostAuthErr;};
  await ui.api.refreshQuotaManual();
  assert.match(ui.get("quota-alert").textContent, /无权刷新账号额度/);

  const unknownErr = bridgeErr("some network glitch");
  assert.equal(ui.api.isAuthDeniedError(unknownErr), false);
  ui.bridge.apiPost = async () => {throw unknownErr;};
  await ui.api.refreshQuotaManual();
  assert.equal(ui.get("quota-alert").textContent, "额度刷新请求失败，请稍后重试。");
});

test("setup-guide-alert guides blocked unauthenticated users to setup tab and hides once ready", async () => {
  const blocked = {
    ...base(),
    report: {status: "blocked", stage: "cli", cli_version: "", selected_model: "", models: [], efforts: []},
    login: {state: "idle", busy: false, owned: false, url: "", ticket: ""},
    providers: [],
  };
  const ui = await boot(blocked);
  const guideAlert = ui.get("setup-guide-alert");
  assert.equal(guideAlert.hidden, false);
  const guideNodes = collectNodes(guideAlert);
  assert.match(guideNodes.map(n => n.textContent).join(" "), /环境与认证/);
  const jumpBtn = guideNodes.find(n => n.tag === "button" && n.textContent.includes("前往配置"));
  assert.ok(jumpBtn);
  jumpBtn.click();
  assert.equal(ui.get("tab-setup").hidden, false);
  assert.equal(ui.get("tab-monitor").hidden, true);

  ui.api.render({...blocked, report: base().report});
  assert.equal(guideAlert.hidden, true);

  ui.api.render({...blocked, providers: [{provider_id: "agy-main", model: "gemini-test", enabled: true}]});
  assert.equal(guideAlert.hidden, true);
});

test("active 0-turn monitor card renders compact single-line status while non-empty turns keep KPI grid", async () => {
  const ui = await boot();
  const hasClass = (node, cls) => String(node.className || "").split(/\s+/).includes(cls);
  const emptyMon = monitorPayload();
  ui.api.renderMonitor(emptyMon);
  const cardsEmpty = collectNodes(ui.get("monitor-instances")).filter(n => n.tag === "article");
  assert.equal(cardsEmpty.length, 1);
  const emptyNodes = collectNodes(cardsEmpty[0]);
  assert.ok(emptyNodes.some(n => hasClass(n, "monitor-empty") && /已就绪，近 24h 暂无请求样本/.test(n.textContent)));
  assert.equal(emptyNodes.some(n => hasClass(n, "kpi-grid")), false);

  const activeMon = monitorPayload();
  activeMon.instances[0].summary.total_turns = 2;
  activeMon.instances[0].summary.request_sent_turns = 2;
  activeMon.instances[0].summary.success_turns = 2;
  ui.api.renderMonitor(activeMon);
  const activeNodes = collectNodes(ui.get("monitor-instances"));
  assert.ok(activeNodes.some(n => hasClass(n, "kpi-grid")));
  assert.equal(activeNodes.some(n => hasClass(n, "monitor-empty")), false);
});

test("quota panel localizes English bucket names and collapses model lists longer than 3", async () => {
  const ui = await boot();
  const hasClass = (node, cls) => String(node.className || "").split(/\s+/).includes(cls);
  ui.api.renderQuota({
    schema_version: 1,
    status: "ok",
    capability: "supported",
    fetched_at: "2099-11-26T10:00:00Z",
    stale: false,
    error: null,
    groups: [
      {
        name: "Gemini",
        models_shared: ["M1", "M2", "M3", "M4"],
        buckets: [
          {id: "w", name: "Weekly Limit Remaining", window: "weekly", remaining_fraction: 0.9, reset_time: "2099-12-03T08:00:00Z"},
          {id: "5h", name: "Five Hour Limit Remaining", window: "five_hour", remaining_fraction: 0.8, reset_time: "2099-11-26T13:00:00Z"},
        ],
      },
      {
        name: "Compact",
        models_shared: ["C1", "C2"],
        buckets: [
          {id: "d", name: "Daily Limit Remaining", window: "daily", remaining_fraction: 1.0, reset_time: null},
          {id: "m", name: "Monthly Limit Remaining", window: "monthly", remaining_fraction: 1.0, reset_time: null},
        ],
      },
    ],
  });
  const nodes = collectNodes(ui.get("quota-body"));
  const text = nodes.map(n => n.textContent).join(" ");
  assert.match(text, /每周剩余/);
  assert.match(text, /5 小时剩余/);
  assert.match(text, /每日剩余/);
  assert.match(text, /每月剩余/);
  assert.doesNotMatch(text, /Weekly Limit Remaining|Five Hour Limit Remaining/);
  const drawers = nodes.filter(n => n.tag === "details" && hasClass(n, "quota-models-drawer"));
  assert.equal(drawers.length, 1);
  assert.match(collectNodes(drawers[0]).find(n => n.tag === "summary").textContent, /适用 4 个模型/);
});

test("tool policy folds locked unsupported builtins into drawer only when group has primary items", async () => {
  const hasClass = (node, cls) => String(node.className || "").split(/\s+/).includes(cls);
  const ui = await boot({
    ...base(),
    tool_policy: {
      enable_tools: true,
      reload_required: false,
      tools: [
        {
          id: "read_file", source: "builtin", purpose: "读取文件", policy: "deny",
          choices: ["deny", "allow_once"], capability: "unverified", risk: "medium", effective: false,
        },
        {
          id: "write_file", source: "builtin", purpose: "写入文件", policy: "deny",
          choices: ["deny"], capability: "unsupported", risk: "high", effective: false,
        },
        {
          id: "run_command", source: "builtin", purpose: "执行命令", policy: "deny",
          choices: ["deny"], capability: "unsupported", risk: "high", effective: false,
        },
      ],
    },
  });
  const nodes = collectNodes(ui.get("tool-policy-list"));
  const drawers = nodes.filter(n => n.tag === "details" && hasClass(n, "tool-locked-drawer"));
  assert.equal(drawers.length, 1);
  assert.equal(collectNodes(drawers[0]).find(n => n.tag === "summary").textContent, "普通会话禁用的内置工具（2 项）");
  const drawerRowIds = collectNodes(drawers[0]).filter(n => n.tag === "code").map(n => n.textContent);
  assert.deepEqual(drawerRowIds, ["write_file", "run_command"]);
});

test("heatmap fixes hover scale jitter, stabilizes footer layout, avoids month label overlap, and clears hover only on grid exit", async () => {
  const css = readFileSync(new URL("../views/setup/style.css", import.meta.url), "utf8");
  // 热力图格子悬浮禁止使用 transform: scale(...)，页脚采用纵向固定布局防高度跳变抽动
  const hmHoverMatch = css.match(/\.hm-cell:hover\s*\{([^}]*)\}/);
  assert.ok(hmHoverMatch);
  assert.doesNotMatch(hmHoverMatch[1], /transform\s*:\s*scale/);
  assert.match(css, /\.heatmap-footer\s*\{[^}]*flex-direction:\s*column/);
  assert.match(css, /\.heatmap-detail\s*\{[^}]*min-height:/);

  // 2026-10-30（周五）至 2026-11-28：第 0 列仅含 10 月末 2 天且第 1 列即进入 11 月，不应把 10月 与 11月 叠在相邻两列
  const ui = await boot(base(), {
    apiGet: async (ep) => {
      if (ep === "monitor/daily/30") {
        return {
          schema_version: 1,
          timezone: "host_local",
          range: {days: 30, start: "2026-10-30", end: "2026-11-28"},
          models: ["gemini-4-hydrogen"],
          days: [
            {date: "2026-11-27", requests: 10, success: 9, failed: 1, input_tokens: 1000, cached_tokens: 400, output_tokens: 200, total_tokens: 1200, usage_unknown_turns: 0, by_model: {}},
          ],
        };
      }
      return base();
    },
  });
  await ui.api.loadDailyUsage(30);

  const monthLabels = collectNodes(ui.get("daily-heatmap"))
    .filter(n => n.className === "heatmap-month-label")
    .map(n => n.textContent)
    .filter(Boolean);
  assert.deepEqual(monthLabels, ["11月"]);

  // 鼠标悬停到无记录日期，再到另一个日期，中间经过格子间隙时不依赖单格 mouseleave 闪烁；仅离开整个网格才恢复选中日期
  const grid = collectNodes(ui.get("daily-heatmap")).find(n => n.className === "heatmap-grid");
  const cells = collectNodes(grid).filter(n => n.className === "hm-cell");
  const cellEmpty = cells.find(c => c.dataset.date === "2026-11-20");
  assert.equal(cellEmpty.mouseleave, undefined);
  cellEmpty.mouseenter();
  assert.equal(ui.get("daily-detail").textContent, "2026-11-20：无记录");
  grid.mouseleave();
  assert.match(ui.get("daily-detail").textContent, /^2026-11-27：10 次请求/);
});

test("collapsible turn history card defaults collapsed, fetches monitor/turns on expand, filters/paginates, and exposes sanitized per-turn metrics", async () => {
  const turns25 = Array.from({length: 25}, (_, idx) => ({
    recorded_at: `2026-11-28T10:${String(59 - idx).padStart(2, "0")}:00+00:00`,
    model: "gemini-4-hydrogen",
    negotiated_model: idx === 0 ? "gemini-4-hydrogen" : null,
    mode: "tools",
    status: idx === 1 ? "error" : idx === 2 ? "short_circuited" : "ok",
    error_code: idx === 1 ? "TIMEOUT" : idx === 2 ? "RATE_LIMIT" : null,
    usage_status: idx === 1 ? "unavailable" : idx === 2 ? "not_sent" : idx === 3 ? "reported" : "reported",
    elapsed_ms: idx === 1 ? 30500 : 1200 + idx * 100,
    input_other: idx === 1 ? null : idx === 2 ? 0 : 1000 + idx,
    input_cached: idx === 1 ? null : idx === 2 ? 0 : idx === 3 ? null : 4000,
    output: idx === 1 ? null : idx === 2 ? 0 : 250 + idx,
    cache_fields_present: {cachedReadTokens: idx !== 3 && idx !== 1, cachedWriteTokens: false},
    reused: idx % 2 === 0,
    rebuild_reasons: idx % 2 === 0 ? [] : ["history_host_trim"],
    prompt_bytes: 2048,
    current_bytes: idx % 2 === 0 ? 1920 : 896, transient_wire_bytes: 128,
    replay_bytes: idx % 2 === 0 ? 0 : 1024,
    omitted_messages: idx === 0 ? 2 : 0,
    body_bytes: 512,
    thought_bytes: 128,
    context_used: 12000,
    context_window_size: 200000,
    historical: idx >= 20,
    turn_id: `abcdef012345${String(idx).padStart(4, "0")}`,
    content_429_candidate: {system_hash8: "a1b2c3d4", system_bytes: 2048, has_output: false, attempt: 1},
  }));

  const mon = monitorPayload(null);
  mon.schema_version = 2;
  mon.instances[0].model = "gemini-4-hydrogen";
  mon.instances[0].summary.total_turns = 25;
  mon.instances[0].recent_turns = turns25.slice(0, 20);

  let failTurnsEndpoint = false;
  const ui = await boot(base(), {
    apiGet: async (ep) => {
      if (ep === "monitor/status") return mon;
      if (ep === "monitor/turns") {
        if (failTurnsEndpoint) throw new Error("[AGY:INTERNAL] 暂时不可用");
        return {
          schema_version: 1,
          sampled_at: "2026-11-28T11:00:00+00:00",
          window: {hours: 24, max_turns_per_instance: 100},
          instances: [{
            provider_id: "agy-main",
            model: "gemini-4-hydrogen",
            enabled: true,
            effective_mode: "tools",
            runtime_state: "active",
            history_storage: "available",
            total_turns: 25,
            turns: turns25,
          }],
        };
      }
      return base();
    },
  });
  await new Promise(resolve => setImmediate(resolve));

  // 默认折叠且不主动发 monitor/turns 请求，但徽标和摘要预览直接展示
  assert.equal(ui.get("turn-history-panel").hidden, true);
  assert.equal(ui.get("turn-history-toggle").getAttribute("aria-expanded"), "false");
  assert.equal(ui.getRequests.includes("monitor/turns"), false);
  assert.equal(ui.get("turn-history-badge").textContent, "25 条");
  assert.match(ui.get("turn-history-preview").textContent, /最新 1\.20 s · 成功 · 缓存命中 80\.0%/);

  // 点击展开：拉取 monitor/turns（展示 25 条，第 1 页 20 条，支持翻页与详情展开）
  ui.get("turn-history-toggle").onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.get("turn-history-panel").hidden, false);
  assert.equal(ui.get("turn-history-toggle").getAttribute("aria-expanded"), "true");
  assert.equal(ui.getRequests.filter(e => e === "monitor/turns").length, 1);
  assert.equal(ui.get("turn-history-range-info").textContent, "第 1–20 / 25 条");

  const bodyTexts = collectNodes(ui.get("turn-history-body")).map(n => n.textContent).filter(Boolean);
  assert.ok(bodyTexts.includes("1.20 s"));
  assert.ok(bodyTexts.includes("30.5 s"));
  assert.ok(bodyTexts.includes("4,000"));
  assert.ok(bodyTexts.includes("命中 80.0%"));
  assert.ok(bodyTexts.includes("未报告")); // idx=3 缺缓存读取字段
  assert.ok(bodyTexts.includes("未知"));   // idx=1 usage unavailable
  assert.ok(bodyTexts.includes("失败 · 请求超时"));
  assert.ok(bodyTexts.includes("重建 · 宿主裁剪历史"));
  // 绝不泄露内部 hash 或原始 turn_id
  assert.equal(bodyTexts.some(t => t.includes("a1b2c3d4") || t.includes("abcdef012345")), false);

  // 展开首行详情，核验总计 Token 与发送/历史重放字节
  const firstDetailBtn = collectNodes(ui.get("turn-history-body"))
    .find(n => n.tag === "button" && n.classList.contains("turn-detail-btn"));
  firstDetailBtn.click();
  const detailTexts = collectNodes(ui.get("turn-history-body"))
    .filter(n => n.className === "turn-detail-row")
    .flatMap(r => collectNodes(r).map(n => n.textContent).filter(Boolean));
  assert.ok(detailTexts.includes("5,000")); // 1000 + 4000
  assert.ok(detailTexts.includes("5,250")); // 1000 + 4000 + 250
  assert.ok(detailTexts.some(t => t.includes("本轮 1,920 B · 重放 0 B · 临时上下文 128 B · 裁剪 2 条")));

  // 翻到第 2 页看到第 21-25 条（含重启前 historical 标记）
  ui.get("turn-history-next").onclick();
  assert.equal(ui.get("turn-history-range-info").textContent, "第 21–25 / 25 条");
  const page2Texts = collectNodes(ui.get("turn-history-body")).map(n => n.textContent).filter(Boolean);
  assert.ok(page2Texts.includes("重启前"));

  // 状态筛选：仅看异常（idx=1 error + idx=2 short_circuited = 2 条）
  ui.get("turn-history-status-abnormal").onclick();
  assert.equal(ui.get("turn-history-range-info").textContent, "第 1–2 / 2 条");

  // 切回全部，模拟 monitor/turns 拉取失败时保留降级提示与已有快照
  ui.get("turn-history-status-all").onclick();
  failTurnsEndpoint = true;
  await ui.api.loadTurnHistory();
  assert.equal(ui.get("turn-history-alert").hidden, false);
  assert.match(ui.get("turn-history-alert").children[0].textContent, /回退展示/);

  // 再次点击收起面板
  ui.get("turn-history-toggle").onclick();
  assert.equal(ui.get("turn-history-panel").hidden, true);
  assert.equal(ui.get("turn-history-toggle").getAttribute("aria-expanded"), "false");
});

test("heatmap color scale goes from light green to dark green across light and dark themes with matching legend and accessible contrast", async () => {
  const css = readFileSync(new URL("../views/setup/style.css", import.meta.url), "utf8");
  const parseHex = (hex) => {
    const m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex.trim());
    assert.ok(m, `Expected 6-digit hex color, got ${hex}`);
    return [parseInt(m[1], 16), parseInt(m[2], 16), parseInt(m[3], 16)];
  };
  const relLum = ([r, g, b]) => {
    const lin = c => {
      const s = c / 255;
      return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
  };
  const contrastRatio = (c1, c2) => {
    const l1 = relLum(c1), l2 = relLum(c2);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };

  // 提取全部 5 处主题块中的 --hm-l1..--hm-l4 定义（浅色 2 处 + 深色 3 处）
  const scales = [...css.matchAll(/--hm-l1:\s*(#[0-9a-f]{6});\s*--hm-l2:\s*(#[0-9a-f]{6});\s*--hm-l3:\s*(#[0-9a-f]{6});\s*--hm-l4:\s*(#[0-9a-f]{6});/gi)];
  assert.equal(scales.length, 5, "Expected 2 light and 3 dark heatmap scale blocks");

  const darkSurface = parseHex("#1f1f1f");
  scales.forEach((match, idx) => {
    const rgbList = [match[1], match[2], match[3], match[4]].map(parseHex);
    const lums = rgbList.map(relLum);
    // 每档均为绿色系，且少→多亮度严格递减（浅绿→深绿）
    for (const [r, g, b] of rgbList) {
      assert.ok(g > r && g > b, `Theme block #${idx} color must be green-dominant`);
    }
    assert.ok(
      lums[0] > lums[1] && lums[1] > lums[2] && lums[2] > lums[3],
      `Theme block #${idx} must go from light green to dark green, got ${match.slice(1).join(" -> ")}`,
    );
    // 深色主题块（idx 1, 2, 4）最深档在 #1f1f1f 深色卡片底上仍满足非文本 ≥ 3:1 对比度
    if ([1, 2, 4].includes(idx)) {
      assert.ok(
        contrastRatio(rgbList[3], darkSurface) >= 3.0,
        `Dark theme block #${idx} level 4 contrast too low: ${contrastRatio(rgbList[3], darkSurface).toFixed(2)}`,
      );
    }
  });

  // 格子与图例均映射到相同的 --hm-l1..--hm-l4 变量，且图例渲染严格按 少 -> 1..4 -> 多
  for (const level of ["1", "2", "3", "4"]) {
    assert.match(css, new RegExp(`\\.hm-cell\\[data-level="${level}"\\]\\s*\\{[^}]*background:\\s*var\\(--hm-l${level}\\)`));
    assert.match(css, new RegExp(`\\.hm-swatch\\[data-level="${level}"\\]\\s*\\{[^}]*background:\\s*var\\(--hm-l${level}\\)`));
  }

  const ui = await boot(base(), {
    apiGet: async (ep) => ep.startsWith("monitor/daily/")
      ? {
        schema_version: 1, timezone: "host_local",
        range: {days: 90, start: "2026-11-23", end: "2026-11-26"},
        models: ["gemini-test"],
        days: [
          {date: "2026-11-23", requests: 1, success: 1, failed: 0, input_tokens: 10, cached_tokens: 0, output_tokens: 5, total_tokens: 15, usage_unknown_turns: 0, by_model: {}},
          {date: "2026-11-24", requests: 4, success: 4, failed: 0, input_tokens: 40, cached_tokens: 0, output_tokens: 20, total_tokens: 60, usage_unknown_turns: 0, by_model: {}},
          {date: "2026-11-25", requests: 8, success: 8, failed: 0, input_tokens: 80, cached_tokens: 0, output_tokens: 40, total_tokens: 120, usage_unknown_turns: 0, by_model: {}},
          {date: "2026-11-26", requests: 20, success: 20, failed: 0, input_tokens: 200, cached_tokens: 0, output_tokens: 100, total_tokens: 300, usage_unknown_turns: 0, by_model: {}},
        ],
      }
      : base(),
  });
  await new Promise(resolve => setImmediate(resolve));

  const legendItems = ui.get("daily-legend").children;
  const scaleItem = legendItems[legendItems.length - 1];
  const scaleChildren = scaleItem.children;
  assert.equal(scaleChildren[0].textContent, "少");
  assert.deepEqual(
    scaleChildren.filter(n => n.className === "hm-swatch").map(n => n.dataset.level),
    ["1", "2", "3", "4"],
  );
  assert.equal(scaleChildren[scaleChildren.length - 1].textContent, "多");

  const cells = collectNodes(ui.get("daily-heatmap")).filter(n => n.className === "hm-cell");
  const levels = cells.map(c => Number(c.dataset.level));
  assert.deepEqual(levels, [1, 2, 3, 4]);
});

test("copy diagnostic report reuses sanitized state without extra requests, marks unknowns honestly, redacts sensitive tokens, and degrades cleanly when clipboard fails", async () => {
  const secretToken = "ya29." + "SECRET_TOKEN_SAMPLE_1234567890";
  const secretProxy = "http://ops" + ":Pass123@" + "10.0.0.9:7890";
  const secretEmail = "private.user" + "@corp.internal";
  const data = {
    ...base(),
    environment: {
      plugin_version: "0.9.4",
      host_version: "4.29.4",
      system: "Linux",
      python: "3.12.3",
      container: true,
      install_url: "https://example.test/install",
    },
    report: {
      status: "passed",
      stage: "complete",
      cli_version: "1.5.18",
      model_count: 2,
      proxy_mode: "custom",
      auth_bridge: true,
      customizations_mode: "minimal",
      minimal_tools_status: "flag_available_unverified",
      tool_bridge_transport: "unix_socket",
      process_supervision: "posix_process_group",
      verified_read: true,
      advertised_capabilities: {mcpCapabilities: {http: false, sse: true}, promptCapabilities: {image: true, audio: false}},
      models: [{id: "gemini-test", name: "Gemini Test"}],
      efforts: ["low", "high"],
    },
    global_effort: "medium",
    global_enable_tools: true,
    global_enable_images: true,
    tool_policy: {
      enable_tools: true,
      reload_required: true,
      tools: [
        {id: "read_file", source: "builtin", purpose: "读文件", risk: "high", capability: "supported", choices: ["deny", "allow_once"], policy: "allow_once", effective: false, reload_required: true},
        {id: "search_web", source: "builtin", purpose: "搜索", risk: "network", capability: "experimental", choices: ["deny", "allow"], policy: "deny", effective: false, reload_required: false},
      ],
    },
    providers: [
      {id: "agy_setup_ok", model: "gemini-3.8-flash-low", thought_level: "default", tools_mode: "chat", enabled: true, is_default: true, config_drifted: false, runtime_active: true},
      {id: secretEmail, model: secretProxy, thought_level: "high", tools_mode: "tools", enabled: false, is_default: false, config_drifted: true, config_errors: ["INVALID_TOOLS_MODE"], runtime_active: false},
    ],
    routing: {
      configured_primary_id: "agy_setup_ok",
      resolved_primary_id: "agy_setup_ok",
      resolution_reason: "configured_primary",
      last_observed_provider_id: "agy_setup_ok",
      last_observed_at: "2026-12-01T10:00:00+00:00",
      explicit_fallback_ids: ["backup-1"],
      invalid_fallback_ids: ["backup-1"],
      non_default_profile_overrides: 1,
    },
    quota_diagnostic: {
      capability: "supported",
      cli_version: "1.5.18",
      fetched_at: "2026-12-01T10:05:00+00:00",
      stale: false,
      groups_count: 2,
      error_code: null,
    },
  };
  const mon = {
    schema_version: 2,
    sampled_at: "2026-12-01T10:06:00+00:00",
    routing: data.routing,
    failure_retention: {storage_state: "available"},
    failure_events: [
      {
        recorded_at: "2026-12-01T10:03:00+00:00",
        provider_tag: "abcdef0123456789abcdef0123456789",
        status: "error",
        error_code: "TOOL_SCHEMA",
        mode: "tools",
        elapsed_ms: 0,
        fallback_allowed: true,
        fallback_reason: "no_visible_prefix",
        tool_handed_off: false,
        message: "private_tool_description",
        tool_name: "private_tool_name",
        inputSchema: {properties: {private_argument_name: {type: "string"}}},
      },
      {
        recorded_at: "2026-12-01T09:50:00+00:00",
        provider_tag: "abcdef0123456789abcdef0123456789",
        turn_id: "0123456789abcdef",
        status: "error",
        error_code: "TIMEOUT",
        mode: "tools",
        elapsed_ms: 30120,
        attempt: 1,
        stop_reason: "error",
        fallback_allowed: false,
        fallback_reason: "tool_handoff",
        tool_handed_off: true,
        permission_denial_count: 2,
      },
    ],
    instances: [
      {
        provider_id: "agy_setup_ok",
        provider_tag: "abcdef0123456789abcdef0123456789",
        model: "gemini-3.8-flash-low",
        enabled: true,
        tools_mode: "chat",
        effective_mode: "chat",
        tools_enabled: false,
        runtime_state: "active",
        history_storage: "available",
        pool: {active_sessions: 1, max_sessions: 8, live_processes: 1, active_tool_turns: 0},
        summary: {
          total_turns: 6, request_sent_turns: 5, success_turns: 4, failed_turns: 2,
          reuse_rate: 0.8, cache_token_ratio: 0.5, unavailable_usage_turns: 1,
          reported_usage_turns: 4, missing_cache_field_turns: 0,
          total_input_other: 1000, total_input_cached: 1000, total_output: 500,
          rebuild_reasons: [["cold_start", 1], ["history_host_trim", 1]],
        },
        recent_turns: [
          {
            recorded_at: "2026-12-01T10:04:00+00:00",
            turn_id: "fedcba9876543210",
            model: "gemini-test",
            mode: "chat",
            status: "error",
            error_code: "RATE_LIMIT",
            elapsed_ms: 1450,
            stop_reason: "error",
            fallback_allowed: false,
            fallback_reason: "visible_prefix",
            tool_handed_off: false,
            rebuild_reasons: ["cold_start"],
            content_429_candidate: {system_hash8: "a1b2c3d4"},
          },
        ],
      },
    ],
  };
  const quotaPayload = {
    schema_version: 1,
    source: "official_cli",
    login_env: "secret-login-env-fingerprint",
    cli_version: "1.5.18",
    capability: "supported",
    fetched_at: "2026-12-01T10:05:00+00:00",
    stale: true,
    groups: [{name: "Gemini", buckets: []}],
    error: {code: "TIMEOUT", message: `RAW_STDERR_${secretToken}`},
  };

  const ui = await boot(data, {
    apiGet: async (ep) => {
      if (ep === "monitor/status") return mon;
      if (ep === "monitor/quota") return quotaPayload;
      if (ep.startsWith("monitor/daily/")) return {schema_version: 1, range: {days: 90, start: "2026-11-26", end: "2026-11-26"}, models: [], days: []};
      return data;
    },
  });
  await new Promise(resolve => setImmediate(resolve));

  // 切到环境与认证页后，仍保留只读额度诊断摘要；且点击复制不发任何新请求
  ui.get("tab-btn-setup").onclick();
  assert.equal(ui.get("copy-diagnostics").disabled, false);
  const reqBefore = ui.requests.length;
  const getBefore = ui.getRequests.length;

  let copiedBuffer = "";
  const origAppend = ui.doc.body.appendChild.bind(ui.doc.body);
  ui.doc.body.appendChild = (node) => {
    if (node.tag === "textarea") copiedBuffer = node.value;
    return origAppend(node);
  };
  ui.doc.execCommand = (name) => name === "copy";

  await ui.get("copy-diagnostics").onclick();
  assert.equal(ui.requests.length, reqBefore);
  assert.equal(ui.getRequests.length, getBefore);
  assert.equal(ui.get("copy-status").textContent, "已复制");
  assert.equal(ui.get("diag-report-fallback").hidden, true);
  assert.equal(ui.get("diag-report-fallback").value, "");

  // 核对报告包含关键诊断信息且严格脱敏
  assert.match(copiedBuffer, /插件版本: 0\.9\.4/);
  assert.match(copiedBuffer, /AstrBot 版本: 4\.29\.4/);
  assert.match(copiedBuffer, /AGY CLI 版本（自检）: 1\.5\.18/);
  assert.match(copiedBuffer, /运行平台: Linux · Python 3\.12\.3 · 容器=是/);
  assert.match(copiedBuffer, /代理模式: custom · 认证桥接: 开启/);
  assert.match(copiedBuffer, /read_file=allow_once/);
  assert.match(copiedBuffer, /配置主模型: 实例 #1\n实际解析主模型: 实例 #1 \(reason=configured_primary\)/);
  assert.match(copiedBuffer, /显式备用模型: 实例 #3/);
  assert.match(copiedBuffer, /无效备用模型: 实例 #3/);
  assert.match(copiedBuffer, /最近服务观测（插件历史）: 实例 #1 @/);
  assert.match(copiedBuffer, /- 实例 #1 \| model=gemini-3\.8-flash-low \| mode=chat \| runtime=active/);
  assert.match(copiedBuffer, /复用率=80\.0%/);
  assert.match(copiedBuffer, /会话重建原因: cold_start×1, history_host_trim×1/);
  assert.match(copiedBuffer, /code=RATE_LIMIT \| elapsed=1450ms .*fallback=禁止\(visible_prefix\)/);
  assert.match(copiedBuffer, /实例 #1 \| status=error \| code=TOOL_SCHEMA \| mode=tools .*fallback=允许\(no_visible_prefix\)/);
  assert.match(copiedBuffer, /实例 #1 \| status=error \| code=TIMEOUT \| mode=tools \| elapsed=30120ms .*fallback=禁止\(tool_handoff\)/);
  assert.match(copiedBuffer, /\[额度查询诊断（已加载快照）\][\s\S]*错误码: TIMEOUT/);
  assert.match(copiedBuffer, /\[已脱敏\]/);
  for (const forbidden of [
    secretToken, secretProxy, secretEmail, "secret-login-env-fingerprint", "agy_setup_ok", "backup-1",
    "RAW_STDERR_", "abcdef0123456789abcdef0123456789", "0123456789abcdef", "fedcba9876543210", "a1b2c3d4",
    "private_tool_description", "private_tool_name", "private_argument_name",
  ]) {
    assert.equal(copiedBuffer.includes(forbidden), false, `Diagnostic report leaked ${forbidden}`);
  }

  // 复制失败时自动展开只读降级文本框并选中，且不发起任何请求
  ui.doc.execCommand = () => false;
  await ui.get("copy-diagnostics").onclick();
  assert.equal(ui.requests.length, reqBefore);
  assert.equal(ui.getRequests.length, getBefore);
  assert.equal(ui.get("diag-report-fallback").hidden, false);
  assert.equal(ui.get("diag-report-fallback").selected, true);
  assert.match(ui.get("diag-report-fallback").value, /Antigravity ACP 脱敏诊断报告/);
  assert.match(ui.get("copy-status").textContent, /Ctrl\+C/);

  // 退出页面时清空并隐藏降级文本框
  ui.handlers.pagehide();
  assert.equal(ui.get("diag-report-fallback").hidden, true);
  assert.equal(ui.get("diag-report-fallback").value, "");

  // 环境受阻且监控尚未加载时按钮仍可用，未知项如实标记「未知」
  const blockedData = {
    ...base(),
    environment: {plugin_version: "0.9.4", host_version: null, system: "Windows", python: "3.11.9", container: false},
    report: {status: "blocked", stage: "discovery", error_code: "NOT_INSTALLED"},
    quota_diagnostic: null,
  };
  const blockedUi = await boot(blockedData, {
    apiGet: async (ep) => {
      if (ep === "setup/status") return blockedData;
      throw new Error("unavailable");
    },
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(blockedUi.get("copy-diagnostics").disabled, false);
  const blockedReport = blockedUi.api.buildDiagnosticReport();
  assert.match(blockedReport, /AstrBot 版本: 未知/);
  assert.match(blockedReport, /AGY CLI 版本（自检）: 未知/);
  assert.match(blockedReport, /自检状态: 未通过 · 阶段: discovery \(查找 CLI\)/);
  assert.match(blockedReport, /错误码: NOT_INSTALLED/);
  assert.match(blockedReport, /运行监控快照: 未知（尚未加载）/);
  assert.match(blockedReport, /额度诊断: 未知/);
});

test("diagnostic export accepts only known fields and keeps unknown evidence distinct from false or zero", async () => {
  const [ip, ip6, port, qq, group, windows, linux, customId, fakeCode] = [
    "192.0.2.172", "2001:db8::42", "45872", "928374615", "847362519", "D:/private/sign-in",
    "/unlisted-volume/team/auth", "custom-private-provider", "UNRECOGNIZED_PRIVATE_CODE",
  ];
  const setup = {
    ...base(),
    environment: {plugin_version: ip, host_version: qq, python: ip6, system: windows},
    report: {
      status: "pending", stage: linux, cli_version: port, proxy_mode: ip6, error_message: group,
      advertised_capabilities: {mcpCapabilities: {http: false, sse: "true"}, promptCapabilities: {image: true}},
    },
    global_effort: "constructor", action_error: fakeCode,
    providers: [
      {id: customId, model: `gemini-4-pro-${port}`, config_errors: [fakeCode]},
      {id: qq, model: ip}, {id: group, model: windows}, {id: linux, model: ip6},
    ],
    routing: {configured_primary_id: customId, resolved_primary_id: customId, resolution_reason: "constructor",
      primary_exists: true, explicit_fallback_ids: [group, qq]},
    tool_policy: {tools: [
      {id: group, source: "builtin", choices: ["deny", "allow"], policy: "allow"},
      {id: "read_file", source: "builtin", capability: linux, policy: ip},
    ]},
    quota_diagnostic: {fetched_at: null, capability: "unknown", stale: false, groups_count: 0, error_code: null},
  };
  const ui = await boot(setup);
  ui.api.renderMonitor({schema_version: 2, sampled_at: "2026-02-30T14:00:00Z",
    failure_retention: {storage_state: "unavailable"},
    instances: [{provider_id: customId, model: `${linux}/gemini-4-pro`, runtime_state: ip,
      summary: {total_turns: -1, reuse_rate: 2, rebuild_reasons: [[group, -1]]},
      recent_turns: [{status: "error", error_code: fakeCode, stop_reason: port, fallback_reason: windows,
        elapsed_ms: 0, tool_handed_off: false, historical: "false"}]}],
  });
  const report = ui.api.buildDiagnosticReport();
  for (const value of [ip, ip6, port, qq, group, windows, linux, customId, fakeCode, "constructor", "2026-02-30"]) {
    assert.ok(!report.includes(value), `unvalidated value in diagnostic export: ${value}`);
  }
  assert.match(report, /错误码: 未执行 · 退出码=未知 · 最近操作错误=未知/);
  assert.match(report, /MCP\(http=false, sse=未知\) · 模态\(img=true, audio=未知\)/);
  assert.match(ui.get("env-diag-list").children.at(-1).children[1].textContent, /sse=未知.*audio=未知/);
  assert.match(report, /显式备用模型: 实例 #3, 实例 #2/);
  assert.match(report, /总轮次=未知.*复用率=未知/);
  assert.match(report, /status=error \| code=未知 \| elapsed=0ms \| stop=未知 \| fallback=未知 \| tool_handoff=否/);
  assert.doesNotMatch(report, /historical/);
  assert.match(report, /存储状态: unavailable\n- 未知/);
  assert.match(report, /额度获取时间: 无成功查询记录 · 快照标记过期=未知 · 额度组数=未知\n错误码: 未知/);
  for (const [status, error] of [["checking", "检测中"], ["blocked", "未知"], ["passed", "无"], [undefined, "未知"]]) {
    ui.api.render({...setup, providers: undefined, report: {status, exit_code: 0}, quota_diagnostic: null});
    const updated = ui.api.buildDiagnosticReport();
    assert.ok(updated.includes(`错误码: ${error} · 退出码=0`));
    assert.ok(updated.includes("已配置实例: 未知"));
  }
});

test("diagnostic routing keeps current config while using the newest historical service observation", async () => {
  const old = "old-provider";
  const current = "新".repeat(257);
  const currentShort = "新".repeat(256);
  const at = "2026-12-01T10:02:00";
  const route = (id, observed, last_observed_at) => ({configured_primary_id: id, resolved_primary_id: id,
    resolution_reason: "configured_primary", explicit_fallback_ids: [], last_observed_provider_id: observed, last_observed_at});
  const setup = {...base(), providers: [{id: current, model: "models/gemini-2.5-pro"}], routing: route(current, currentShort, `${at}.123456+00:00`)};
  const ui = await boot(setup);
  const snapshot = {schema_version: 2, sampled_at: `${at}Z`, instances: [{provider_id: currentShort, model: "models/gemini-2.5-pro"}]};
  ui.api.renderMonitor({...snapshot, routing: route(old, old, `${at}.123455Z`)});
  const summary = () => ui.get("routing-summary").children.map(row => row.children[1].textContent);
  assert.equal(summary()[0], current);
  assert.equal(summary()[2], currentShort);
  let report = ui.api.buildDiagnosticReport();
  assert.match(report, /配置主模型: 实例 #1\n实际解析主模型: 实例 #1/);
  assert.match(report, /最近服务观测（插件历史）: 实例 #1 @ 2026-12-01T10:02:00\.123456Z/);
  assert.match(report, /\[运行监控（近 24 小时）\][\s\S]*- 实例 #1 \| model=models\/gemini-2\.5-pro/);

  ui.api.renderMonitor({...snapshot, routing: route(old, old, `${at}.123457Z`)});
  ui.api.render(setup);
  assert.equal(summary()[0], current);
  assert.equal(summary()[2], old);
  report = ui.api.buildDiagnosticReport();
  assert.match(report, /配置主模型: 实例 #1\n实际解析主模型: 实例 #1/);
  assert.match(report, /最近服务观测（插件历史）: 实例 #2 @ 2026-12-01T10:02:00\.123457Z/);
  assert.ok(!report.includes(old));
  assert.ok(!report.includes(currentShort));

  await ui.api.refreshMonitor(); // boot 的默认响应没有监控 schema。
  ui.api.render(setup);
  assert.match(ui.api.buildDiagnosticReport(), /快照时间: 2026-12-01T10:02:00Z（最近一次读取失败）/);

  ui.api.render({...setup, routing: undefined});
  report = ui.api.buildDiagnosticReport();
  assert.match(report, /配置主模型: 未知\n实际解析主模型: 未知/);
  assert.match(report, /最近服务观测（插件历史）: 实例 #2/);
});

test("diagnostic clipboard writes once per concurrent click, reselects failures, and clears on pagehide", async () => {
  let failWrite, succeedWrite, writes = 0;
  const timers = new Map();
  let timerId = 0;
  const ui = await boot(base(), {
    clipboard: {writeText: () => {
      writes++;
      return new Promise((resolve, reject) => { succeedWrite = resolve; failWrite = reject; });
    }},
    setTimeout: (callback, delay) => { timers.set(++timerId, {callback, delay}); return timerId; },
    clearTimeout: id => timers.delete(id),
  });
  const button = ui.get("copy-diagnostics");
  const fallback = ui.get("diag-report-fallback");
  const toast = ui.get("copy-status");
  button.textContent = "复制脱敏诊断报告";
  const first = button.onclick(), duplicate = button.onclick();
  assert.equal(writes, 1);
  assert.equal(ui.doc.body.children.length, 0);
  failWrite(new Error("clipboard denied"));
  assert.deepEqual(await Promise.all([first, duplicate]), [false, false]);
  assert.equal(fallback.hidden, false);
  assert.equal(fallback.focused, true);
  assert.equal(fallback.selected, true);
  assert.match(toast.textContent, /已选中/);
  const firstToast = toast.textContent;

  fallback.selected = false;
  const retry = button.onclick();
  failWrite(new Error("clipboard still denied"));
  assert.equal(await retry, false);
  assert.equal(fallback.selected, true);
  assert.notEqual(toast.textContent, firstToast);
  const success = button.onclick();
  succeedWrite();
  assert.equal(await success, true);
  assert.equal(button.textContent, "已复制 ✓");
  assert.equal(fallback.value, "");
  assert.equal(fallback.hidden, true);

  const failed = button.onclick();
  failWrite(new Error("denied"));
  await failed;
  const late = button.onclick();
  ui.handlers.pagehide({persisted: true});
  assert.equal(fallback.hidden, true);
  assert.equal(fallback.value, "");
  assert.equal(toast.textContent, "");
  assert.equal(button.textContent, "复制脱敏诊断报告");
  assert.ok(![...timers.values()].some(t => [2000, 3000].includes(t.delay)));
  const calls = writes;
  assert.equal(await button.onclick(), false);
  assert.equal(writes, calls);
  ui.handlers.pageshow({persisted: true});
  failWrite(new Error("late result"));
  assert.equal(await late, false);
  assert.equal(fallback.hidden, true);
  assert.equal(toast.textContent, "");

  ui.doc.execCommand = () => true;
  assert.equal(await button.onclick(), true);
  assert.equal(writes, calls);
  ui.handlers.pagehide();
  assert.equal(await button.onclick(), false);
  assert.equal(toast.textContent, "");
});

test("diagnostic quota ignores an older setup reply and clears an unavailable snapshot", async () => {
  const old = {capability: "supported", cli_version: "1.5.18", fetched_at: "2026-12-01T10:05:00Z",
    stale: false, groups_count: 0, error_code: null};
  const current = {capability: "unsupported", cli_version: "1.5.12", fetched_at: null,
    stale: true, groups_count: null, error_code: "UNSUPPORTED"};
  let status = {...base(), quota_diagnostic: old};
  let read, allowStatus;
  const ui = await boot(status, {apiGet: async endpoint => {
    if (endpoint === "monitor/quota") return new Promise(resolve => { read = resolve; });
    if (endpoint === "setup/status") return allowStatus ? allowStatus : status;
    throw new Error("unavailable");
  }});
  assert.match(ui.api.buildDiagnosticReport(), /额度组数=0\n错误码: 无/);
  let returnStatus;
  allowStatus = new Promise(resolve => { returnStatus = resolve; });
  const polling = ui.api.poll();
  ui.api.renderQuota({schema_version: 1, groups: [], ...current, error: {code: "UNSUPPORTED"}});
  returnStatus(status);
  await polling;
  assert.match(ui.api.buildDiagnosticReport(), /额度获取时间: 无成功查询记录 · 快照标记过期=是 · 额度组数=未知\n错误码: UNSUPPORTED/);

  allowStatus = null;
  status = {...status, quota_diagnostic: null};
  await ui.api.poll();
  read({schema_version: 1, groups: [], ...old});
  await flushRequests();
  assert.match(ui.api.buildDiagnosticReport(), /额度诊断: 未知/);
  assert.equal(ui.get("quota-badge").textContent, "未查询");
  assert.equal(ui.requests.length, 0);
});

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return {promise, resolve, reject};
}

function timersFixture() {
  const timers = new Map();
  let id = 0;
  return {
    timers,
    setTimeout(callback, delay) { timers.set(++id, {callback, delay}); return id; },
    clearTimeout(timer) { timers.delete(timer); },
    fire(delay) {
      const entry = [...timers].find(([, timer]) => timer.delay === delay);
      assert.ok(entry, "缺少定时器 " + delay);
      timers.delete(entry[0]);
      entry[1].callback();
    },
  };
}

const provider = (id, model = "gemini-test") => ({
  id, model, enabled: true, thought_level: "high", tools_mode: "chat",
});
const impact = {impact: {requires_migration: false, references: {}}};
const dailySample = (days, model) => ({
  schema_version: 1, range: {days, start: "2026-12-01", end: "2026-12-01"},
  models: [model], days: [{date: "2026-12-01", requests: 1, success: 1, failed: 0}],
});
const emptyMonitor = {schema_version: 2, instances: []};
const waitingLogin = (ticket, extra = {}) => ({
  state: "waiting", busy: true, owned: true, ticket,
  url: "https://accounts.google.com/example", expires_in: 50, ...extra,
});
const policyWith = value => ({
  enable_tools: true, reload_required: value === "allow_once",
  tools: [{id: "read_file", source: "builtin", risk: "high", capability: "supported",
    choices: ["deny", "allow_once"], policy: value, effective: false, reload_required: value === "allow_once"}],
});
const texts = node => collectNodes(node).map(n => n.textContent).filter(Boolean);
const policyButtons = ui => collectNodes(ui.get("tool-policy-list")).filter(n => n.tag === "button");
const countGets = (ui, endpoint) => ui.getRequests.filter(path => path === endpoint).length;

test("影响预览按目标、操作和序号提交，关闭与离开页签使迟到响应失效", async () => {
  const status = {...base(), providers: [provider("A", "Alpha"), provider("B", "Beta")]};
  const previews = [];
  const ui = await boot(status, {apiPost: endpoint => {
    if (endpoint !== "setup/provider-impact") return status;
    const read = deferred();
    previews.push(read);
    return read.promise;
  }});
  ui.get("tab-btn-models").onclick();
  const a = ui.api.providers.openImpactModal("A", "delete");
  const b = ui.api.providers.openImpactModal("B", "disable");
  previews[1].resolve(impact);
  await b;
  assert.equal(ui.get("impact-title").textContent, "停用 Beta");
  assert.ok(texts(ui.get("impact-kv")).includes("未知 处"));
  previews[0].resolve(impact);
  await a;
  assert.equal(ui.get("impact-title").textContent, "停用 Beta");
  ui.get("impact-confirm").onclick();
  await flushRequests();
  assert.deepEqual(ui.requests.at(-1), {endpoint: "setup/provider-toggle", body: {
    provider_id: "B", enabled: false, confirm: true, force_confirm: true, csrf: status.csrf,
  }});

  const closed = ui.api.providers.openImpactModal("A", "delete");
  ui.handlers.keydown({key: "Escape"});
  previews[2].resolve(impact);
  await closed;
  assert.equal(ui.get("modal-impact").hidden, true);
  const switched = ui.api.providers.openImpactModal("A", "disable");
  ui.get("tab-btn-setup").onclick();
  ui.get("tab-btn-models").onclick();
  previews[3].resolve(impact);
  await switched;
  assert.equal(ui.get("modal-impact").hidden, true);
  assert.equal(ui.get("impact-title").textContent, "停用 Beta");
});

test("目录外原模型和思考档位保留，编辑仅提交显式修改并恢复焦点", async () => {
  const status = {...base(), providers: [provider("A", "gemini-outside")]};
  status.report.efforts = ["low"];
  const ui = await boot(status);
  ui.get("tab-btn-models").onclick();
  const button = collectNodes(ui.get("configured")).find(node => node.textContent === "编辑");
  button.click();
  assert.equal(ui.doc.activeElement, ui.get("model"));
  assert.ok(ui.doc.body.classList.contains("has-modal"));
  assert.equal(ui.get("model").value, "gemini-outside");
  assert.match(ui.get("model").children.find(o => o.value === "gemini-outside").text, /当前配置.*未在缓存/);
  assert.equal(ui.get("effort").value, "high");
  assert.equal(ui.get("form-model-warn").hidden, true);
  ui.handlers.keydown({key: "Escape"});
  assert.equal(ui.doc.activeElement, button);
  assert.equal(ui.doc.body.classList.contains("has-modal"), false);
  assert.ok(!ui.get("model").children.some(o => o.value === "gemini-outside"));
  button.click();
  ui.get("tools-mode").value = "tools";
  ui.get("model-form").onsubmit({preventDefault() {}});
  await flushRequests();
  assert.deepEqual(ui.requests.at(-1).body, {
    csrf: "test-nonce", provider_id: "A", model: "gemini-outside", effort: "high", tools_mode: "tools",
  });
});

test("工具策略保存同时拒绝写入开始前及终态前的旧轮询", async () => {
  const initial = {...base(), tool_policy: policyWith("deny")};
  const ui = await boot(initial);
  const verify = () => {
    assert.equal(policyButtons(ui)[1].getAttribute("aria-pressed"), "true");
    assert.equal(ui.get("tool-policy-dirty-badge").hidden, true);
    assert.equal(ui.get("tool-policy-reload-alert").hidden, false);
  };
  for (const startBeforeWrite of [true, false]) {
    ui.api.render(initial);
    policyButtons(ui)[1].click();
    const read = deferred(), write = deferred();
    ui.bridge.apiGet = () => read.promise;
    ui.bridge.apiPost = () => write.promise;
    let poll;
    if (startBeforeWrite) poll = ui.api.poll();
    const saving = ui.api.saveToolPolicy();
    if (!startBeforeWrite) poll = ui.api.poll();
    write.resolve(policyWith("allow_once"));
    await saving;
    verify();
    read.resolve(initial);
    await poll;
    verify();
  }
});

test("bfcache 清掉授权状态和所有定时器，仅恢复新的当前管理员授权链接", async () => {
  const initial = {...base(), login: waitingLogin("old-ticket")};
  const timer = timersFixture();
  const ui = await boot(initial, timer);
  assert.equal(ui.get("auth-url").value, initial.login.url);
  const oldRead = deferred(), newRead = deferred(), pendingLogin = deferred();
  let next = oldRead;
  ui.bridge.apiGet = endpoint => endpoint === "setup/status" ? next.promise : Promise.resolve(emptyMonitor);
  const poll = ui.api.poll();
  ui.bridge.apiPost = () => pendingLogin.promise;
  const action = ui.api.action("login");
  ui.get("auth-code").value = "fixture-code";
  ui.handlers.pagehide({persisted: true});
  assert.equal(timer.timers.size, 0);
  assert.equal(ui.get("auth-url").value, "");
  assert.equal(ui.get("auth-code").value, "");
  assert.equal(ui.get("authorization").hidden, true);
  assert.equal(ui.get("login-hint").textContent, "");
  next = newRead;
  ui.handlers.pageshow({persisted: true});
  oldRead.resolve(initial);
  pendingLogin.resolve(initial);
  await Promise.all([poll, action]);
  assert.equal(ui.get("auth-url").value, "");
  const latest = waitingLogin("latest-ticket", {url: "https://accounts.google.com/latest"});
  newRead.resolve({...initial, login: latest});
  await flushRequests();
  assert.equal(ui.get("auth-url").value, latest.url);
  assert.equal(ui.get("auth-code").value, "");
  assert.equal(ui.get("authorization").hidden, false);
  ui.api.dispose();
  assert.equal(timer.timers.size, 0);
  assert.equal(ui.page.listenerCount("visibilitychange"), 0);
  assert.equal(ui.host.listenerCount("pagehide"), 0);
});

test("切换登录 ticket、归属和插件实例时清空验证码，同一会话普通轮询保留输入", async () => {
  const initial = {...base(), login: waitingLogin("ticket-1", {owner: "owner-a"})};
  const ui = await boot(initial);
  ui.get("auth-code").value = "typed-code";
  ui.api.render({...initial, login: {...initial.login, expires_in: 20}});
  assert.equal(ui.get("auth-code").value, "typed-code");
  for (const patch of [{ticket: "ticket-2"}, {owner: "owner-b"}, {owned: false}]) {
    ui.get("auth-code").value = "typed-code";
    ui.api.render({...initial, login: {...initial.login, ...patch}});
    assert.equal(ui.get("auth-code").value, "");
  }
  assert.equal(ui.get("auth-url").value, "");
  ui.api.render(initial);
  ui.get("auth-code").value = "typed-code";
  ui.api.render({...initial, csrf: "new-instance"});
  assert.equal(ui.get("auth-code").value, "");
  assert.equal(ui.get("auth-url").value, initial.login.url);
});

test("Provider 写操作使旧 monitor/status 失效，成功和失败终态都排队补刷", async () => {
  for (const fails of [false, true]) {
    const initial = {...base(), providers: [provider("A")]};
    const ui = await boot(initial, {apiGet: ep => ep === "monitor/status" ? emptyMonitor : initial});
    const reads = [];
    const write = deferred();
    ui.bridge.apiGet = endpoint => {
      assert.equal(endpoint, "monitor/status");
      const next = deferred();
      reads.push(next);
      return next.promise;
    };
    ui.bridge.apiPost = () => write.promise;
    const old = ui.api.refreshMonitor();
    const saving = ui.api.action("provider-delete", {provider_id: "A"});
    if (fails) write.reject(new Error("failed"));
    else write.resolve({...initial, providers: []});
    await saving;
    assert.equal(reads.length, 1);
    reads[0].resolve({schema_version: 2, instances: [{model: "OLD_INSTANCE"}]});
    await old;
    assert.equal(reads.length, 2);
    assert.ok(!texts(ui.get("monitor-instances")).includes("OLD_INSTANCE"));
    reads[1].resolve({schema_version: 2, instances: [{model: "FRESH_INSTANCE"}]});
    await flushRequests();
    assert.ok(texts(ui.get("monitor-instances")).includes("FRESH_INSTANCE"));
    assert.equal(ui.get("monitor-refresh").disabled, false);
  }
});

test("每日用量隐藏后归位加载态，恢复按当前范围读并舍弃旧范围与未授权快照", async () => {
  const reads = [];
  const ui = await boot(base(), {apiGet: ep => {
    if (!ep.startsWith("monitor/daily/")) return base();
    const next = deferred();
    reads.push({ep, ...next});
    return next.promise;
  }});
  reads[0].resolve(dailySample(90, "old-90-model"));
  await flushRequests();
  const old = ui.api.loadDailyUsage(90);
  const range30 = ui.api.loadDailyUsage(30);
  assert.equal(ui.get("daily-range-30").getAttribute("aria-pressed"), "true");
  assert.ok(!texts(ui.get("daily-summary")).includes("近 90 天累计"));
  reads[1].resolve(dailySample(90, "late-90-model"));
  await old;
  assert.equal(ui.get("daily-range-30").disabled, true);
  ui.doc.hidden = true;
  ui.handlers.visibilitychange();
  assert.equal(ui.get("daily-range-30").disabled, false);
  ui.doc.hidden = false;
  ui.handlers.visibilitychange();
  assert.equal(reads.at(-1).ep, "monitor/daily/30");
  reads[2].resolve(dailySample(30, "before-pause"));
  await range30;
  assert.equal(ui.get("daily-range-30").disabled, true);
  reads[3].resolve(dailySample(30, "current-30"));
  await flushRequests();
  assert.equal(ui.get("daily-model-filter").children.at(-1).value, "current-30");
  assert.equal(ui.get("daily-range-30").disabled, false);

  const mismatch = ui.api.loadDailyUsage(30);
  reads[4].resolve(dailySample(90, "wrong-response-range"));
  await mismatch;
  assert.match(texts(ui.get("daily-alert")).join(" "), /读取失败/);
  assert.equal(ui.get("daily-model-filter").children.at(-1).value, "current-30");
  const denied = ui.api.loadDailyUsage(30);
  reads[5].reject(new Error("[AGY:FORBIDDEN] denied"));
  await denied;
  assert.equal(ui.get("daily-model-filter").children.length, 1);
  assert.equal(ui.get("daily-summary").children.length, 0);
});

test("额度 POST 切页后作废，返回监控页使用新 GET 同步卡片和诊断", async () => {
  const post = deferred(), cache = deferred();
  let count = 0;
  const ui = await boot(base(), {
    apiGet: ep => ep === "monitor/quota" ? (++count === 1 ? quotaSample("起始") : cache.promise) : base(),
    apiPost: () => post.promise,
  });
  await flushRequests();
  const pending = ui.api.refreshQuotaManual();
  ui.get("tab-btn-setup").onclick();
  ui.get("tab-btn-monitor").onclick();
  assert.equal(quotaReads(ui), 2);
  cache.resolve(quotaSample("当前页面", {cli_version: "1.5.22"}));
  await flushRequests();
  post.resolve(quotaSample("旧页面", {cli_version: "1.5.21"}));
  await pending;
  assert.ok(quotaHasGroup(ui, "当前页面"));
  assert.ok(!quotaHasGroup(ui, "旧页面"));
  assert.match(ui.api.buildDiagnosticReport(), /CLI 版本: 1\.5\.22/);
  assert.doesNotMatch(ui.api.buildDiagnosticReport(), /CLI 版本: 1\.5\.21/);
  assert.equal(ui.requests.length, 1);
});

test("CSRF 轮换统一清空目录、草稿、弹窗、额度、历史和每日统计并只读同步", async () => {
  const initial = {...base(), providers: [provider("A")], tool_policy: policyWith("deny")};
  const full = {schema_version: 1, instances: [{provider_id: "A", total_turns: 1,
    turns: [{model: "old-history", status: "ok"}]}]};
  const ui = await boot(initial, {apiGet: ep => {
    if (ep === "monitor/status") return emptyMonitor;
    if (ep === "monitor/turns") return full;
    if (ep === "monitor/quota") return quotaSample("旧额度", {cli_version: "1.5.20"});
    if (ep === "monitor/daily/90") return dailySample(90, "old-daily");
    return initial;
  }});
  ui.api.toggleTurnHistory(true);
  await flushRequests();
  assert.ok(texts(ui.get("turn-history-body")).includes("old-history"));
  assert.equal(ui.get("daily-model-filter").children.at(-1).value, "old-daily");
  assert.ok(quotaHasGroup(ui, "旧额度"));
  policyButtons(ui)[1].click();
  const policyWrite = deferred(), preview = deferred();
  ui.bridge.apiPost = ep => ep === "setup/tool-policy" ? policyWrite.promise : preview.promise;
  const save = ui.api.saveToolPolicy();
  const impactRead = ui.api.providers.openImpactModal("A", "delete");
  ui.get("open-add-model").onclick();
  assert.equal(ui.get("modal-form").hidden, false);
  const latest = {...base(), csrf: "reloaded", report: {}, tool_policy: policyWith("deny")};
  const newDaily = deferred(), newMonitor = deferred(), newQuota = deferred();
  ui.bridge.apiGet = ep => ({
    "monitor/daily/90": newDaily.promise, "monitor/status": newMonitor.promise, "monitor/quota": newQuota.promise,
  })[ep] ?? latest;
  await ui.api.poll();
  assert.equal(ui.get("modal-form").hidden, true);
  assert.equal(ui.get("modal-impact").hidden, true);
  assert.equal(ui.get("model").children.length, 1);
  assert.equal(ui.get("tool-policy-dirty-badge").hidden, true);
  assert.ok(!texts(ui.get("turn-history-body")).includes("old-history"));
  assert.equal(ui.get("daily-model-filter").children.length, 1);
  assert.ok(!quotaHasGroup(ui, "旧额度"));
  assert.doesNotMatch(ui.api.buildDiagnosticReport(), /CLI 版本: 1\.5\.20/);
  preview.resolve(impact);
  policyWrite.resolve(policyWith("allow_once"));
  await Promise.all([impactRead, save]);
  assert.equal(ui.get("modal-impact").hidden, true);
  assert.equal(policyButtons(ui)[0].getAttribute("aria-pressed"), "true");
  newDaily.resolve(dailySample(90, "new-daily"));
  newMonitor.resolve(emptyMonitor);
  newQuota.resolve(quotaSample("新额度"));
  await flushRequests();
  assert.ok(quotaHasGroup(ui, "新额度"));
  assert.equal(ui.get("daily-model-filter").children.at(-1).value, "new-daily");
});

test("历史请求合并、收起时失效，并准确区分最近样本、过期完整历史和权限拒绝", async () => {
  const requests = [];
  const ui = await boot(base(), {apiGet: ep => {
    if (ep === "monitor/status") return emptyMonitor;
    if (ep !== "monitor/turns") return base();
    const read = deferred();
    requests.push(read);
    return read.promise;
  }});
  const full = title => ({schema_version: 1, instances: [{provider_id: "A", total_turns: 1,
    turns: [{model: title, status: "unexpected"}]}]});
  ui.api.toggleTurnHistory(true);
  const first = ui.api.loadTurnHistory();
  assert.equal(ui.api.loadTurnHistory(), first);
  assert.equal(requests.length, 1);
  ui.api.toggleTurnHistory(false);
  ui.api.toggleTurnHistory(true);
  requests[0].resolve(full("collapsed-request"));
  await first;
  assert.ok(!texts(ui.get("turn-history-body")).includes("collapsed-request"));
  requests[1].resolve(full("full-history"));
  await flushRequests();
  assert.ok(texts(ui.get("turn-history-body")).includes("full-history"));
  assert.ok(!texts(ui.get("turn-history-body")).includes("失败"));
  assert.ok(texts(ui.get("turn-history-body")).includes("未知"));

  const stale = ui.api.loadTurnHistory();
  requests[2].reject(new Error("offline"));
  await stale;
  assert.match(texts(ui.get("turn-history-alert")).join(" "), /上次完整历史快照.*过期/);
  ui.api.renderMonitor({schema_version: 2, instances: [{provider_id: "A",
    recent_turns: [{model: "recent-sample", status: "ok"}]}]});
  assert.match(texts(ui.get("turn-history-alert")).join(" "), /最近 1 条监控快照/);
  assert.ok(texts(ui.get("turn-history-body")).includes("recent-sample"));
  assert.ok(!texts(ui.get("turn-history-body")).includes("full-history"));

  ui.get("monitor-refresh").onclick();
  await flushRequests();
  assert.equal(countGets(ui, "monitor/turns"), 4);
  requests[3].reject(new Error("[AGY:UNAUTHENTICATED] denied"));
  await flushRequests();
  assert.match(texts(ui.get("turn-history-alert")).join(" "), /无权读取/);
  assert.ok(!texts(ui.get("turn-history-body")).includes("recent-sample"));
  assert.ok(!texts(ui.get("turn-history-body")).includes("full-history"));
});

test("授权弹窗只导航 HTTPS 官方 Google 域名，受限时提示手动复制", async () => {
  const opened = [], visited = [];
  let blocked = true;
  const pop = {opener: {}, location: {replace: url => visited.push(url)}};
  const ui = await boot({...base(), login: waitingLogin("ticket")}, {open: (...args) => {
    opened.push(args);
    return blocked ? null : pop;
  }});
  for (const url of ["http://accounts.google.com/path", "https://accounts.google.com.test/path",
    ["https://accounts.google.com", "invalid.test/path"].join("@"), "https://accounts.google.com:443/path",
    "https://accounts.google.com/path\n", "javascript:alert(1)"]) {
    ui.get("auth-url").value = url;
    ui.get("open-auth").onclick();
    assert.match(ui.get("copy-status").textContent, /复制授权链接/);
  }
  assert.equal(opened.length, 0);
  const valid = "https://accounts.google.com/path";
  ui.get("auth-url").value = valid;
  ui.get("open-auth").onclick();
  assert.equal(opened.length, 1);
  assert.match(ui.get("copy-status").textContent, /手动打开/);
  blocked = false;
  ui.get("open-auth").onclick();
  assert.deepEqual(opened[1], ["about:blank", "_blank"]);
  assert.equal(pop.opener, null);
  assert.deepEqual(visited, [valid]);
});

test("桥接写入超时和过期 CSRF 只读核对，不自动重发操作", async () => {
  const timer = timersFixture();
  let status = base();
  const frozen = deferred();
  let posts = 0;
  const ui = await boot(status, {...timer, apiGet: ep => ep === "setup/status" ? status : emptyMonitor,
    apiPost: () => ++posts === 1 ? frozen.promise : Promise.reject(new Error("[AGY:CSRF_EXPIRED] expired")),
  });
  const writing = ui.api.action("check");
  timer.fire(180_000);
  await writing;
  await flushRequests();
  assert.match(ui.get("error").textContent, /结果未知/);
  assert.equal(countGets(ui, "setup/status"), 2);
  status = {...status, csrf: "rotated-on-recovery"};
  await ui.api.action("check");
  await flushRequests();
  assert.equal(countGets(ui, "setup/status"), 3);
  assert.equal(posts, 2);
  assert.match(ui.get("error").textContent, /插件已重载/);
  frozen.resolve(base());
  await flushRequests();
  assert.equal(posts, 2);
  ui.api.dispose();
  assert.equal(timer.timers.size, 0);
});

test("缺失监控计数保留未知，合法零值仍有独立显示", async () => {
  const ui = await boot();
  ui.api.renderMonitor({schema_version: 2, instances: [
    {provider_id: "zero-turn", enabled: true, runtime_state: "active", summary: {total_turns: 0}},
    {provider_id: "unreported", enabled: true, runtime_state: "active", summary: {}},
  ]});
  const [zero, missing] = ui.get("monitor-instances").children;
  assert.match(texts(zero).join(" "), /会话 未知 \/ 未知 · 存活进程 未知/);
  assert.ok(texts(missing).includes("未知"));
  assert.ok(!texts(missing).includes("0"));
  assert.ok(!texts(missing).some(s => s.includes("暂无样本")));
});

test("模块入口遍历所有原生模块、无循环依赖且全视图禁用 HTML 字符串注入", () => {
  assert.match(html, /<script type="module" src="\.\/app\.js"><\/script>/);
  const seen = new Set(), active = new Set();
  const supported = new Set(scriptFiles.map(path => new URL(path, setupDir).href));
  function visit(url) {
    assert.ok(!active.has(url.href), "模块依赖成环 " + url.href);
    assert.ok(supported.has(url.href), "模块超出视图目录 " + url.href);
    if (seen.has(url.href)) return;
    active.add(url.href);
    const code = readFileSync(url, "utf8");
    for (const [, importPath] of code.matchAll(/^\s*import\s+[^;"']+from\s*["']([^"']+)["']/gm)) {
      assert.match(importPath, /^\.\/(?!.*(?:^|\/)\.\.\/)[\w./-]+\.js$/);
      visit(new URL(importPath, url));
    }
    active.delete(url.href);
    seen.add(url.href);
  }
  visit(new URL("app.js", setupDir));
  assert.deepEqual(seen, supported);
  assert.ok(moduleNames.includes("locales.js") && moduleNames.includes("i18n.js"));
  assert.doesNotMatch(source, /\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b/);
});

test("主题和窄屏样式满足文字对比度、内容换行与弹窗纵向滚动", async () => {
  const css = readFileSync(new URL("style.css", setupDir), "utf8");
  const luminance = hex => {
    const rgb = hex.match(/[a-f\d]{2}/gi).map(pair => parseInt(pair, 16) / 255)
      .map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
  };
  const ratio = (a, b) => (Math.max(luminance(a), luminance(b)) + 0.05) / (Math.min(luminance(a), luminance(b)) + 0.05);
  const warningText = css.match(/--on-warning:\s*(#[\da-f]{6})/i)[1];
  for (const mode of ["light", "dark"]) {
    const palette = css.split('[data-theme-mode="' + mode + '"] {').at(-1).split("}")[0];
    const color = name => palette.match(new RegExp(name + ":\\s*(#[\\da-f]{6})", "i"))[1];
    for (const bg of ["--primary", "--primary-hover"]) assert.ok(ratio(color(bg), color("--on-primary")) >= 4.5);
    assert.ok(ratio(color("--paused"), warningText) >= 4.5);
  }
  assert.match(css, /\.copy-row\s*\{[^}]*flex-wrap:\s*wrap/);
  assert.match(css, /\.quota-bucket-title\s*\{[^}]*flex-wrap:\s*wrap[^}]*overflow-wrap:\s*anywhere/);
  assert.match(css, /\.modal-card\s*\{[^}]*max-height:[^}]*overflow-y:\s*auto/);
  const ui = await boot(base(), {localStorage: {
    getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); },
  }});
  assert.equal(ui.doc.documentElement.dataset.themeMode, "auto");
  ui.get("theme-toggle").onclick();
  assert.equal(ui.doc.documentElement.dataset.themeMode, "dark");
  const modal = ui.get("modal-commands");
  const first = ui.get("commands-close");
  const last = new Element("button");
  last.ownerDocument = ui.doc;
  modal.append(first, last);
  ui.get("open-commands").onclick();
  assert.equal(ui.doc.activeElement, first);
  ui.handlers.keydown({key: "Tab", shiftKey: true});
  assert.equal(ui.doc.activeElement, last);
  ui.handlers.keydown({key: "Tab"});
  assert.equal(ui.doc.activeElement, first);
  ui.handlers.keydown({key: "Escape"});
  assert.equal(ui.doc.activeElement, ui.get("open-commands"));
});

test("事件夹具派发同节点多个监听器，命令复制保留可选中回退与页面清理", async () => {
  const events = new Element();
  const callbacks = [];
  const first = () => callbacks.push("first");
  events.addEventListener("click", first);
  events.addEventListener("click", () => callbacks.push("second"));
  events.addEventListener("click", first);
  assert.equal(events.listenerCount("click"), 2);
  events.click();
  events.removeEventListener("click", first);
  events.click();
  assert.deepEqual(callbacks, ["first", "second", "second"]);

  const copyAttempt = deferred();
  let copies = 0;
  const ui = await boot(base(), {clipboard: {writeText: () => {
    copies++;
    return copyAttempt.promise;
  }}});
  ui.get("open-commands").onclick();
  const copy = collectNodes(ui.get("commands-list")).find(node => node.tag === "button");
  const attempt = copy.click(), repeated = copy.click();
  assert.equal(copies, 1);
  copyAttempt.reject(new Error("blocked"));
  await Promise.all([attempt, repeated]);
  const field = copy.parentElement.children.find(node => node.tag === "textarea");
  assert.equal(field.value, "/agy help");
  assert.equal(field.selected, true);
  ui.handlers.pagehide({persisted: true});
  assert.equal(field.value, "");
  assert.equal(field.parentElement, null);
});

test("轮询保留告警按钮和单个监听器，热力图仅保留一个键盘 Tab 入口", async () => {
  const data = {...base(), providers: [{...provider("A"), config_drifted: true}]};
  const ui = await boot(data);
  const drift = ui.get("drift-alert").children[1];
  drift.focus();
  ui.api.render(data);
  assert.equal(ui.get("drift-alert").children[1], drift);
  assert.equal(ui.doc.activeElement, drift);
  assert.equal(drift.listenerCount("click"), 1);
  ui.api.renderDaily({...dailySample(90, "gemini-test"),
    range: {days: 90, start: "2026-11-25", end: "2026-12-01"}});
  const cells = collectNodes(ui.get("daily-heatmap")).filter(node => node.className === "hm-cell");
  const [entry] = cells.filter(cell => cell.tabIndex === 0);
  assert.equal(entry.dataset.date, "2026-12-01");
  entry.focus();
  entry.dispatch("keydown", {key: "ArrowUp"});
  const focused = ui.doc.activeElement;
  // 真实浏览器聚焦时会派发 focus，夹具独立派发以核对 Tab 索引变更。
  focused.dispatch("focus");
  assert.equal(focused.dataset.date, "2026-11-30");
  assert.deepEqual(cells.filter(cell => cell.tabIndex === 0), [focused]);
});

test("额度倒计时和等价状态轮询就地更新，保留展开状态和焦点", async () => {
  const sample = quotaSample("组", {groups: [{
    name: "组", models_shared: ["A", "B", "C", "D"], buckets: [
      {name: "额度", remaining_fraction: 0.6, reset_time: "2099-01-01T00:00:00Z"},
    ],
  }]});
  const status = {...base(), quota_diagnostic: {...sample, groups_count: 1}};
  const timer = timersFixture();
  const ui = await boot(status, {...timer, apiGet: ep => ep === "monitor/quota" ? sample : status});
  await flushRequests();
  const drawer = collectNodes(ui.get("quota-body")).find(node => node.tag === "details");
  const summary = drawer.children[0];
  drawer.open = true;
  summary.focus();
  await ui.api.poll();
  timer.fire(60_000);
  assert.equal(collectNodes(ui.get("quota-body")).find(node => node.tag === "details"), drawer);
  assert.equal(drawer.open, true);
  assert.equal(ui.doc.activeElement, summary);
  ui.get("tab-btn-tools").onclick();
  assert.ok(![...timer.timers.values()].some(t => t.delay === 60_000));
  ui.api.dispose();
});

test("路由变化立即作废旧影响预览，阻止携带旧确认提交 force_confirm", async () => {
  const initial = {
    ...base(),
    providers: [provider("acp_a")],
    routing: {configured_primary_id: "other", resolved_primary_id: "other", fallback_provider_ids: []},
  };
  let status = initial;
  const ui = await boot(initial, {
    apiGet: ep => ep === "setup/status" ? status : emptyMonitor,
    apiPost: async (ep) => ep === "setup/provider-impact"
      ? {impact: {requires_migration: false, references: {fallback: 0, auxiliary: 0, observed_session_overrides: 0}}}
      : status,
  });
  ui.api.switchTab("models");
  await ui.api.providers.openImpactModal("acp_a", "delete");
  assert.equal(ui.get("modal-impact").hidden, false);
  // 模拟后台路由已被加入 fallback_provider_ids，轮询读回新路由。
  status = {
    ...initial,
    routing: {configured_primary_id: "other", resolved_primary_id: "other", fallback_provider_ids: ["acp_a"]},
  };
  ui.api.render(status);
  assert.equal(ui.get("modal-impact").hidden, true);
  assert.match(ui.get("error").textContent, /重新查看影响/);
  const beforePosts = ui.requests.length;
  ui.get("impact-confirm").onclick();
  assert.equal(ui.requests.length, beforePosts);
  ui.api.dispose();
});

test("普通轮询返回等价未查询摘要不会拦截首次在途 monitor/quota 及其自动刷新", async () => {
  const unqueried = {schema_version: 1, fetched_at: null, stale: false, capability: "unknown", groups: [], error: null};
  const refreshed = quotaSample("刷新成功", {fetched_at: "2026-12-02T06:00:00Z"});
  const status = {...base(), quota_diagnostic: {capability: "unknown", fetched_at: null, stale: false, groups_count: 0, error_code: null}};
  const quotaGet = deferred();
  let quotaPosts = 0;
  const ui = await boot(status, {
    apiGet: ep => ep === "monitor/quota" ? quotaGet.promise : ep === "setup/status" ? status : emptyMonitor,
    apiPost: async ep => {
      if (ep === "setup/quota-refresh") {
        quotaPosts++;
        return refreshed;
      }
      return status;
    },
  });
  // 在首次 monitor/quota 尚未返回期间，先来一次携带相同未查询摘要的普通轮询。
  await ui.api.poll();
  quotaGet.resolve(unqueried);
  await flushRequests();
  assert.equal(quotaPosts, 1);
  assert.equal(ui.get("quota-badge").textContent, "已更新");
  ui.api.dispose();
});

test("bfcache 恢复后在首轮状态核对完成前禁用写操作，同步完成后才放行", async () => {
  const initial = {...base(), providers: [provider("acp_a")]};
  const resumePoll = deferred();
  let pollCalls = 0;
  const ui = await boot(initial, {
    apiGet: ep => {
      if (ep === "setup/status") {
        pollCalls++;
        return pollCalls === 1 ? initial : resumePoll.promise;
      }
      return emptyMonitor;
    },
  });
  ui.api.switchTab("models");
  ui.handlers.pagehide({persisted: true});
  ui.handlers.pageshow({persisted: true});
  // 核对完成前，写操作必须被阻断。
  await ui.api.action("provider-default", {provider_id: "acp_a", confirm: true});
  assert.equal(ui.requests.length, 0);
  assert.equal(ui.get("connection").dataset.state, "busy");
  resumePoll.resolve(initial);
  await flushRequests();
  await ui.api.action("provider-default", {provider_id: "acp_a", confirm: true});
  assert.equal(ui.requests.length, 1);
  ui.api.dispose();
});

test("编辑弹窗监测到思考档位或工具模式被他人更新时立即关闭并提示重开", async () => {
  const initial = {...base(), providers: [{...provider("acp_a"), thought_level: "low", tools_mode: "chat"}]};
  const ui = await boot(initial);
  ui.api.switchTab("models");
  ui.api.providers.openEditModal("acp_a");
  assert.equal(ui.get("modal-form").hidden, false);
  // 另一管理员将思考档位由 low 改为 high。
  ui.api.render({...initial, providers: [{...provider("acp_a"), thought_level: "high", tools_mode: "chat"}]});
  assert.equal(ui.get("modal-form").hidden, true);
  assert.match(ui.get("error").textContent, /重新打开编辑/);
  ui.api.dispose();
});

test("每日统计缺失请求数时日均卡片显示未知而非 0.0 次，且无 Bridge 时展示未连接提示", async () => {
  const ui = await boot();
  ui.get("daily-metric-requests").onclick();
  ui.api.renderDaily({
    schema_version: 1,
    range: {days: 30, start: "2026-11-30", end: "2026-12-01"},
    models: ["gemini-test"],
    days: [{date: "2026-12-01", requests: null, success: null, failed: null, total_tokens: 100, by_model: {}}],
  });
  const summaryTexts = texts(ui.get("daily-summary")).join(" ");
  assert.match(summaryTexts, /日均 未知/);
  assert.doesNotMatch(summaryTexts, /0\.0 次/);
  ui.api.dispose();

  // 无 Bridge 环境挂载应明确渲染未连接提示。
  const offline = await boot(base(), {bridge: null});
  assert.equal(offline.get("connection").textContent, "未连接 AstrBot");
  assert.match(offline.get("error").textContent, /请从 AstrBot WebUI/);
  offline.api.dispose();
});

test("每日统计返回 partial_data 时提示区明确标示数据可能不完整", async () => {
  const ui = await boot();
  ui.api.renderDaily({
    ...dailySample(30, "gemini-test"),
    partial_data: true,
    partial_days: ["2026-12-01"],
  });
  assert.equal(ui.get("daily-alert").hidden, false);
  const alertText = texts(ui.get("daily-alert")).join(" ");
  assert.match(alertText, /1 天曾发生本地统计写入失败/);
  assert.match(alertText, /可能不完整/);
  ui.api.dispose();
});

test("plugin reload with same cli_revision closes open model modal and resets cached catalog", async () => {
  let status = {
    ...base(),
    csrf: "csrf-old",
    cli_revision: 1,
    report: {
      status: "passed",
      stage: "done",
      cli_version: "1.5.21",
      models: [{id: "old-model", name: "Old Model"}],
      selected_model: "old-model",
      efforts: ["high"],
    },
    cached_models: [{id: "old-model", name: "Old Model"}],
    efforts_by_model: {"old-model": ["high"]},
  };
  const ui = await boot(status, {
    apiGet: async endpoint => {
      if (endpoint === "setup/status") return status;
      throw new Error("unavailable");
    },
  });
  ui.get("open-add-model").onclick();
  assert.equal(ui.get("modal-form").hidden, false);
  assert.equal(ui.get("model").value, "old-model");

  status = {
    ...base(),
    csrf: "csrf-new",
    cli_revision: 1,
    report: {
      status: "passed",
      stage: "done",
      cli_version: "1.5.22",
      models: [{id: "new-model", name: "New Model"}],
      selected_model: "new-model",
      efforts: ["low"],
    },
    cached_models: [{id: "new-model", name: "New Model"}],
    efforts_by_model: {"new-model": ["low"]},
  };
  await ui.api.poll();
  assert.equal(ui.get("modal-form").hidden, true);
  assert.equal(ui.get("model").value, "new-model");
  assert.equal(ui.get("effort").value, "default");
  ui.api.dispose();
});

function sessionData(handle, rows = [{}]) {
  return {
    schema_version: 1,
    instance: TEST_INSTANCE_ID,
    sessions: rows.map((row, index) => ({
      session_tag: "tag-" + index,
      session_handle: handle,
      state: "idle",
      can_rebuild: true,
      completed_turns: 2,
      idle_seconds: 13,
      last_turn: {reused: false, primary_reason: "manual_rebuild"},
      ...row,
    })),
  };
}

const sessionNodes = ui => collectNodes(ui.get("monitor-instances"));
const sessionButton = (ui, label) => sessionNodes(ui).find(n => n.tag === "button" && n.textContent === label);

test("查看当前会话按需展开，常规刷新不重取；确认、取消与双击均只作用于当前行", async () => {
  const monitor = monitorPayload();
  monitor.instances.push({...monitor.instances[0], provider_id: "off", instance_id: null, runtime_state: "configured"});
  let reply, reads = 0;
  const ui = await boot(base(), {
    apiGet: async (ep, params) => {
      if (ep === "monitor/status") return monitor;
      if (ep !== "monitor/sessions") return base();
      assert.deepEqual({...params}, {instance: TEST_INSTANCE_ID});
      reads++;
      return reads === 1 ? sessionData("private-handle", [{}, {can_rebuild: false, block_code: "BUSY"}]) : sessionData("", []);
    },
    apiPost: () => new Promise(resolve => { reply = resolve; }),
  });
  assert.equal(reads, 0);
  assert.equal(sessionNodes(ui).filter(n => n.textContent === "查看当前会话").length, 1);
  const toggle = sessionButton(ui, "查看当前会话");
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  await toggle.onclick();
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
  monitor.instances[0].pool.live_processes = 2;
  await ui.api.refreshMonitor();
  assert.equal(reads, 1);
  assert.equal(sessionNodes(ui).filter(n => n.textContent === "重建").length, 1);
  assert.ok(sessionNodes(ui).some(n => n.textContent.includes("手动重建")));
  assert.ok(sessionNodes(ui).some(n => n.textContent.includes("未知模型")));
  assert.ok(!sessionNodes(ui).some(n => JSON.stringify([n.textContent, n.attributes, n.dataset]).includes("private-handle")));
  assert.ok(!JSON.stringify(ui.api.buildDiagnosticReport()).includes("private-handle"));
  const rebuild = sessionButton(ui, "重建");
  rebuild.onclick();
  assert.equal(ui.get("session-confirm").open, true);
  assert.match(html, /释放这个 ACP 会话。下次消息将依据 AstrBot 历史重新建立连接。/);
  ui.get("session-cancel").onclick();
  assert.equal(ui.requests.length, 0);
  rebuild.onclick();
  const posted = ui.get("session-submit").onclick();
  rebuild.onclick();
  await ui.get("session-submit").onclick();
  assert.equal(ui.requests.length, 1);
  assert.deepEqual({...ui.requests[0].body}, {csrf: "test-nonce", instance: TEST_INSTANCE_ID, session_handle: "private-handle", confirm: true});
  assert.equal(ui.requests[0].endpoint, "setup/session-rebuild");
  reply({state: "retired", next_open: "on_request"});
  await posted;
  assert.equal(reads, 2);
  assert.ok(!sessionButton(ui, "重建"));
  ui.api.dispose();
});

test("409 和 404 仅刷新列表，保留具体原因且不重试 POST", async () => {
  for (const [code, label] of [["TOOL_RESULT_PENDING", "正在等待工具结果"], ["FINALIZATION_PENDING", "正在等待工具收尾"],
                               ["BUSY", "会话正在使用或回收"], ["SESSION_NOT_FOUND", "会话已失效"]]) {
    let reads = 0;
    const ui = await boot(base(), {
      apiGet: async ep => ep === "monitor/status" ? monitorPayload() : ep === "monitor/sessions"
        ? sessionData("sample-" + ++reads) : base(),
      apiPost: async () => { throw new Error("[AGY:" + code + "] 操作失败。"); },
    });
    await sessionButton(ui, "查看当前会话").onclick();
    sessionButton(ui, "重建").onclick();
    await ui.get("session-submit").onclick();
    assert.equal(reads, 2);
    assert.equal(ui.requests.length, 1);
    assert.ok(sessionNodes(ui).some(n => n.textContent.includes(label)));
    ui.api.dispose();
  }
});

test("收起、切页、隐藏、重载和失权使旧确认及迟到 GET 失效", async () => {
  for (const action of ["collapse", "tab", "hidden", "pagehide", "reload", "forbidden"]) {
    let resolveOld, reads = 0, denied = false;
    const ui = await boot(base(), {apiGet: async ep => {
      if (ep === "monitor/status") {
        if (denied) throw new Error("[AGY:FORBIDDEN] 管理员会话已失效。");
        return monitorPayload();
      }
      if (ep !== "monitor/sessions") return base();
      if (++reads === 1) return new Promise(resolve => { resolveOld = resolve; });
      return sessionData("fresh");
    }});
    const toggle = sessionButton(ui, "查看当前会话");
    const old = toggle.onclick();
    toggle.onclick();
    await toggle.onclick();
    const staleButton = sessionButton(ui, "重建");
    staleButton.onclick();
    if (action === "collapse") toggle.onclick();
    if (action === "tab") ui.get("tab-btn-models").onclick();
    if (action === "hidden") { ui.doc.hidden = true; ui.handlers.visibilitychange(); }
    if (action === "pagehide") ui.handlers.pagehide({persisted: true});
    if (action === "reload") ui.api.render({...base(), csrf: "new-load"});
    if (action === "forbidden") { denied = true; await ui.api.refreshMonitor(); }
    assert.equal(ui.get("session-confirm").open, false, action);
    staleButton.onclick();
    await ui.get("session-submit").onclick();
    resolveOld(sessionData("old"));
    await old;
    assert.equal(ui.requests.length, 0);
    assert.ok(!sessionButton(ui, "重建"));
    ui.api.dispose();
  }
});

test("dashboard language tables cover all marked labels and preserve template slots", () => {
  assert.deepEqual(Object.keys(zh), Object.keys(en));
  for (const [, key] of html.matchAll(/data-i18n(?:-aria-label|-title|-placeholder)?="(ui\d+)"/g)) {
    assert.ok(zh[key] && en[key], key);
  }
  assert.equal(detectLanguage("zh-Hant-TW"), "zh-CN");
  assert.equal(detectLanguage("fr-FR"), "en-US");
});

test("English renders the setup flow, changes live, and persists without a request", async () => {
  const store = new Map();
  const localStorage = {getItem: k => store.get(k), setItem: (k,v) => store.set(k,v)};
  const status = base();
  status.report = {...status.report, status: "blocked", error_code: "NOT_INSTALLED"};
  let ui = await boot(status, {language: "en-GB", localStorage});
  assert.equal(ui.doc.documentElement.lang, "en-US");
  assert.equal(ui.get("check-badge").textContent, "CLI not found");
  assert.equal(ui.get("theme-toggle").textContent, "Theme: Auto");
  assert.equal(t("untranslated-raw-string"), "untranslated-raw-string");
  assert.equal(t("constructor"), "constructor");
  const count = ui.getRequests.length;
  ui.get("language-select").value = "zh-CN";
  ui.get("language-select").onchange();
  assert.equal(ui.getRequests.length, count);
  assert.equal(ui.requests.length, 0);
  assert.equal(store.get(languageKey), "zh-CN");
  assert.equal(ui.get("check-badge").textContent, "\u672a\u627e\u5230 CLI");
  ui.api.dispose();
  ui = await boot(status, {language: "en-GB", localStorage});
  assert.equal(ui.doc.documentElement.lang, "zh-CN");
});

test("language toggling keeps the current tab and model identifiers", async () => {
  const data = base();
  data.report.models = [{id: "gemini-id", name: "\u542f\u7528"}];
  const ui = await boot(data, {language: "en-US"});
  ui.api.switchTab("models");
  ui.get("open-add-model").onclick();
  assert.equal(ui.get("modal-form-title").textContent, "Add model");
  ui.get("model").value = "gemini-id";
  assert.equal(ui.get("model").value, "gemini-id");
  assert.equal(ui.get("model").children[1].text, "\u542f\u7528");
  ui.get("language-select").value = "zh-CN";
  ui.get("language-select").onchange();
  assert.equal(ui.get("tab-models").hidden, false);
  assert.equal(ui.get("modal-form").hidden, false);
  assert.equal(ui.get("model").value, "gemini-id");
  assert.equal(ui.get("modal-form-title").textContent, "\u6dfb\u52a0\u6a21\u578b");
});

test("native host locale covers the schema without changing configuration values", () => {
  const schema = JSON.parse(readFileSync(new URL("../_conf_schema.json", import.meta.url), "utf8"));
  const locale = JSON.parse(readFileSync(new URL("../.astrbot-plugin/i18n/en-US.json", import.meta.url), "utf8"));
  assert.deepEqual(Object.keys(locale.config).sort(), Object.keys(schema).sort());
  for (const [key, fields] of Object.entries(locale.config)) {
    assert.ok(fields.description, key);
    if (schema[key].hint) assert.ok(fields.hint, key);
    assert.ok(Object.keys(fields).every(field => ["description", "hint"].includes(field)), key);
  }
  for (const [zhText, enText] of Object.entries(reportMessages)) {
    const slots = text => [...text.matchAll(/\{(\d+)\}/g)].map(x => x[1]).sort();
    assert.deepEqual(slots(zhText), slots(enText), enText);
  }
});

test("English diagnostics translate headings but keep technical records and redaction", async () => {
  const data = base();
  data.providers = [
    {id: "test-private-provider-01", model: "gemini-3.8-flash-low", enabled: true, tools_mode: "chat"},
    {id: "test-private-provider-02", model: "test-private-model-alias", enabled: false},
  ];
  data.report.status = "blocked";
  data.report.error_code = "AUTH";
  data.report.exit_code = 17;
  const ui = await boot(data, {language: "en-US"});
  const english = ui.api.buildDiagnosticReport();
  assert.match(english, /Antigravity ACP redacted diagnostic report/);
  assert.match(english, /\[Environment check\]/);
  assert.match(english, /Error code: AUTH .*exit_code=17/);
  const readCount = ui.getRequests.length;
  ui.get("language-select").value = "zh-CN";
  ui.get("language-select").onchange();
  const chinese = ui.api.buildDiagnosticReport();
  assert.match(chinese, /\u8131\u654f\u8bca\u65ad\u62a5\u544a/);
  const records = text => text.split("\n").filter(line => line.includes(" | model="));
  assert.equal(records(chinese).length, 2);
  assert.deepEqual(records(english), records(chinese));
  assert.match(english, /model=gemini-3\.8-flash-low/);
  assert.doesNotMatch(english, /test-private-/);
  assert.doesNotMatch(chinese, /test-private-/);
  assert.equal(ui.getRequests.length, readCount);
  assert.equal(ui.requests.length, 0);
});

test("official agy usage enables persistent auto-refresh, syncs across tabs, pauses when hidden, and deduplicates cache", async () => {
  const store = new Map();
  const localStorage = {getItem: k => store.get(k), setItem: (k, v) => store.set(k, v)};
  const timer = timersFixture();
  const freshNow = () => new Date(Date.now() - 5_000).toISOString();
  const officialQuota = (name = "官方模型", overrides = {}) => ({
    schema_version: 1, source: "official_cli", login_env: "env-a", cli_revision: 1,
    cli_version: "1.5.25", capability: "supported", query_method: "usage_subcommand",
    auto_refresh_supported: true, cache_ttl_seconds: 60, retry_mode: "none",
    retry_after_seconds: null, consecutive_failures: 0,
    fetched_at: freshNow(), stale: false, error: null,
    groups: [{
      name,
      models_shared: ["Gemini 4"],
      buckets: [{id: "w", name: "Weekly Limit Remaining", window: "weekly", remaining_fraction: 0.85, reset_time: null}],
    }],
    ...overrides,
  });

  let currentQuota = officialQuota("第一轮");
  let postCount = 0;
  const ui = await boot(base(), {
    localStorage,
    ...timer,
    apiGet: async ep => ep === "monitor/quota" ? currentQuota : ep.startsWith("monitor/daily/") ? dailySample(90, "m") : base(),
    apiPost: async ep => {
      if (ep === "setup/quota-refresh") {
        postCount++;
        currentQuota = officialQuota("刷新后");
        return currentQuota;
      }
      return base();
    },
  });
  await flushRequests();

  assert.equal(ui.get("quota-source-tag").hidden, false);
  assert.equal(ui.get("quota-source-tag").textContent, "官方 agy usage");
  assert.equal(ui.get("quota-auto-switch").checked, true);
  assert.equal(ui.get("quota-auto-switch").disabled, false);
  assert.equal(ui.get("quota-interval-60").getAttribute("aria-pressed"), "true");
  assert.match(ui.get("quota-refresh-status").textContent, /每 60 秒/);
  assert.equal(postCount, 0);

  // 切换刷新间隔至 120s 与 300s 并持久化，再通过 storage 事件同步另一标签页更改
  ui.get("quota-interval-120").onclick();
  assert.equal(store.get("agy-acp.quota.auto_interval"), "120");
  assert.equal(ui.get("quota-interval-120").getAttribute("aria-pressed"), "true");
  assert.match(ui.get("quota-refresh-status").textContent, /每 120 秒/);

  store.set("agy-acp.quota.auto_interval", "300");
  ui.host.dispatch("storage", {key: "agy-acp.quota.auto_interval"});
  assert.equal(ui.get("quota-interval-300").getAttribute("aria-pressed"), "true");
  assert.match(ui.get("quota-refresh-status").textContent, /每 300 秒/);

  // 切回 60s；自动轮询先读 monitor/quota，若其他标签页刚刷新过则直接复用缓存且 0 POST
  ui.get("quota-interval-60").onclick();
  currentQuota = officialQuota("其他标签已刷新", {fetched_at: new Date().toISOString()});
  const readsBeforeTick = quotaReads(ui);
  const autoEntry = [...timer.timers].find(([, t]) => t.delay > 10_000 && t.delay <= 60_000);
  assert.ok(autoEntry, "Expected active auto-refresh timer");
  timer.timers.delete(autoEntry[0]);
  autoEntry[1].callback();
  await flushRequests();
  assert.equal(quotaReads(ui), readsBeforeTick + 1);
  assert.equal(postCount, 0);
  assert.ok(quotaHasGroup(ui, "其他标签已刷新"));

  // 当缓存已陈旧时，自动轮询发起 force=false 查询
  currentQuota = officialQuota("陈旧缓存", {stale: true, fetched_at: new Date(Date.now() - 120_000).toISOString()});
  const nextAuto = [...timer.timers].find(([, t]) => t.delay > 10_000 && t.delay <= 60_000);
  assert.ok(nextAuto);
  timer.timers.delete(nextAuto[0]);
  nextAuto[1].callback();
  await flushRequests();
  assert.equal(postCount, 1);
  assert.ok(quotaHasGroup(ui, "刷新后"));

  // 关闭自动刷新开关持久化并清空自动定时器；隐藏页面/切走 Tab 清空定时器
  ui.get("quota-auto-switch").checked = false;
  ui.get("quota-auto-switch").onchange();
  assert.equal(store.get("agy-acp.quota.auto_refresh"), "false");
  assert.equal(ui.get("quota-interval-60").disabled, true);
  assert.match(ui.get("quota-refresh-status").textContent, /自动刷新已关闭/);

  ui.get("quota-auto-switch").checked = true;
  ui.get("quota-auto-switch").onchange();
  await flushRequests();
  ui.doc.hidden = true;
  ui.handlers.visibilitychange();
  assert.equal(timer.timers.size, 0);

  // 销毁页面移除 storage 监听并清空所有定时器
  ui.api.dispose();
  assert.equal(ui.host.listenerCount("storage"), 0);
  assert.equal(timer.timers.size, 0);
});

test("legacy CLI disables auto-refresh, reset boundary fires once without looping, and transient failures keep same-env cache", async () => {
  const timer = timersFixture();
  const fetchedMs = Date.now() - 5_000;
  const resetFuture = new Date(Date.now() + 20_000).toISOString();
  const baseQuota = (overrides = {}) => ({
    schema_version: 1, source: "official_cli", login_env: "env-a", cli_revision: 1,
    cli_version: "1.5.21", capability: "supported", query_method: "legacy_slash_usage",
    auto_refresh_supported: false, cache_ttl_seconds: 60, retry_mode: "none",
    retry_after_seconds: null, consecutive_failures: 0,
    fetched_at: new Date(fetchedMs).toISOString(), stale: false, error: null,
    groups: [{
      name: "旧版组",
      models_shared: ["M1", "M2", "M3", "M4"],
      buckets: [{id: "b1", name: "Weekly Limit Remaining", window: "weekly", remaining_fraction: null, reset_time: "not-a-date"}],
    }],
    ...overrides,
  });

  let snap = baseQuota();
  let postError = null;
  let postCalls = 0;
  let postResponse = null;
  const ui = await boot(base(), {
    ...timer,
    apiGet: async ep => ep === "monitor/quota" ? snap : ep.startsWith("monitor/daily/") ? dailySample(90, "m") : base(),
    apiPost: async ep => {
      if (ep === "setup/quota-refresh") {
        postCalls++;
        if (postError) throw postError;
        if (postResponse) snap = postResponse;
        return snap;
      }
      return base();
    },
  });
  await flushRequests();

  // 旧版 CLI 显示来源标签并禁用自动刷新，且未知额度绝不显示 0%
  assert.equal(ui.get("quota-source-tag").textContent, "旧版 /usage");
  assert.equal(ui.get("quota-auto-switch").disabled, true);
  assert.equal(ui.get("quota-interval-60").disabled, true);
  assert.match(ui.get("quota-refresh-status").textContent, /旧版 \/usage 手动查询/);
  const bodyTexts = collectNodes(ui.get("quota-body")).map(n => n.textContent).filter(Boolean);
  assert.ok(bodyTexts.includes("未知"));
  assert.ok(!bodyTexts.includes("0%"));
  assert.ok(bodyTexts.includes("重置时间：未知"));

  // 英文切换：未知 -> Unknown、来源标签与诊断报告同步翻译
  ui.get("language-select").value = "en-US";
  ui.get("language-select").onchange();
  assert.equal(ui.get("quota-source-tag").textContent, "Legacy /usage");
  const enBodyTexts = collectNodes(ui.get("quota-body")).map(n => n.textContent).filter(Boolean);
  assert.ok(enBodyTexts.includes("Unknown"));
  assert.match(ui.api.buildDiagnosticReport(), /Query method: legacy_slash_usage · Auto-refresh supported=否/);
  ui.get("language-select").value = "zh-CN";
  ui.get("language-select").onchange();

  // 升级至支持自动刷新的版本，并保持刷新中不替换卡片 DOM
  snap = baseQuota({
    cli_version: "1.5.25", query_method: "usage_subcommand", auto_refresh_supported: true,
    groups: [{
      name: "新版组",
      models_shared: ["Gemini 4"],
      buckets: [{id: "b1", name: "5h", window: "5h", remaining_fraction: 0.75, reset_time: resetFuture}],
    }],
  });
  ui.api.renderQuota(snap);
  const gridBefore = ui.get("quota-body").children[0];
  const resetTimerEntry = [...timer.timers].find(([, t]) => t.delay >= 18_000 && t.delay <= 25_000);
  assert.ok(resetTimerEntry, "Expected one-shot reset trigger timer");

  // 触发重置定时器（服务端缓存为旧的 stale/到期快照 -> 触发一次 POST；即使 POST 返回仍含过期 reset_time <= fetched_at，也绝不循环）
  const expiredReset = new Date(Date.now() - 1_000).toISOString();
  snap = baseQuota({
    cli_version: "1.5.25", query_method: "usage_subcommand", auto_refresh_supported: true,
    stale: true,
    groups: [{
      name: "新版组",
      models_shared: ["Gemini 4"],
      buckets: [{id: "b1", name: "5h", window: "5h", remaining_fraction: 0.75, reset_time: resetFuture}],
    }],
  });
  postResponse = baseQuota({
    cli_version: "1.5.25", query_method: "usage_subcommand", auto_refresh_supported: true,
    fetched_at: new Date().toISOString(),
    groups: [{
      name: "新版组",
      models_shared: ["Gemini 4"],
      buckets: [{id: "b1", name: "5h", window: "5h", remaining_fraction: 0.75, reset_time: expiredReset}],
    }],
  });
  timer.timers.delete(resetTimerEntry[0]);
  resetTimerEntry[1].callback();
  await flushRequests();
  assert.equal(postCalls, 1);
  assert.ok(![...timer.timers.values()].some(t => t.delay >= 2000 && t.delay < 5_000), "Expired reset_time must not loop");

  // 刷新进行中及返回相同 groups 时不重建 .quota-groups DOM（零闪烁）
  const pendingDefer = deferred();
  const prevApiPost = ui.bridge.apiPost;
  ui.bridge.apiPost = async ep => ep === "setup/quota-refresh" ? pendingDefer.promise : base();
  const gridStable = ui.get("quota-body").children[0];
  const inflight = ui.api.refreshQuotaManual();
  assert.equal(ui.get("quota-badge").textContent, "更新中");
  assert.equal(ui.get("quota-body").children[0], gridStable);
  pendingDefer.resolve(postResponse);
  await inflight;
  assert.equal(ui.get("quota-body").children[0], gridStable);
  ui.bridge.apiPost = prevApiPost;

  // 暂态 HTTP 失败保留同一环境下的最后有效数据并标记数据过期
  postError = new Error("[AGY:QUOTA_UNAVAILABLE] 额度服务暂不可用");
  await ui.api.refreshQuotaManual();
  assert.equal(ui.get("quota-badge").textContent, "数据过期");
  assert.equal(ui.get("quota-card").dataset.stale, "true");
  assert.ok(quotaHasGroup(ui, "新版组"));
  assert.match(ui.get("quota-meta").textContent, /保留上次有效额度/);

  // AUTH 未登录时显示「未登录」、清空旧数据并停止自动刷新定时器
  postError = null;
  ui.api.renderQuota({
    schema_version: 1, source: "official_cli", login_env: "env-a", cli_revision: 1,
    cli_version: "1.5.25", capability: "supported", query_method: "usage_subcommand",
    auto_refresh_supported: true, retry_mode: "manual", retry_after_seconds: null,
    fetched_at: null, stale: true, groups: [], error: {code: "AUTH", message: "auth"},
  });
  assert.equal(ui.get("quota-badge").textContent, "未登录");
  assert.ok(!quotaHasGroup(ui, "新版组"));
  assert.match(ui.get("quota-refresh-status").textContent, /手动点击/);
  assert.ok(![...timer.timers.values()].some(t => t.delay >= 60_000));
  ui.api.dispose();
  assert.equal(timer.timers.size, 0);
});

test("account login_env switch invalidates old cache, late responses are dropped, and transient errors back off", async () => {
  const timer = timersFixture();
  const makeSnap = (env, name, overrides = {}) => ({
    schema_version: 1, source: "official_cli", login_env: env, cli_revision: 1, env_revision: 1,
    cli_version: "1.5.25", capability: "supported", query_method: "usage_subcommand",
    auto_refresh_supported: true, cache_ttl_seconds: 60, retry_mode: "none",
    retry_after_seconds: null, consecutive_failures: 0,
    fetched_at: new Date().toISOString(), stale: false, error: null,
    groups: [{name, models_shared: ["Gemini 4"], buckets: [{id: "b", name: "5h", window: "5h", remaining_fraction: 0.9, reset_time: null}]}],
    ...overrides,
  });

  let status = {
    ...base(),
    quota_diagnostic: {
      cli_revision: 1, env_revision: 1, capability: "supported", cli_version: "1.5.25",
      query_method: "usage_subcommand", auto_refresh_supported: true, retry_mode: "none",
      fetched_at: new Date().toISOString(), stale: false, groups_count: 1, error_code: null,
    },
  };
  const ui = await boot(status, {
    ...timer,
    apiGet: async ep => ep === "monitor/quota" ? makeSnap("env-a", "账号A额度") : ep.startsWith("monitor/daily/") ? dailySample(90, "m") : status,
    apiPost: async ep => {
      if (ep === "setup/quota-refresh") throw new Error("[AGY:QUOTA_UNAVAILABLE] 暂不可用");
      return status;
    },
  });
  await flushRequests();
  assert.ok(quotaHasGroup(ui, "账号A额度"));

  // 连续 2 次暂态 HTTP 失败保留同环境旧数据并触发指数退避（60s -> 120s）
  await ui.api.refreshQuotaManual();
  assert.ok(quotaHasGroup(ui, "账号A额度"));
  assert.match(ui.get("quota-refresh-status").textContent, /约 60 秒后自动重试/);
  await ui.api.refreshQuotaManual();
  assert.match(ui.get("quota-refresh-status").textContent, /约 120 秒后自动重试/);

  // 切走监控页暂停定时器，切回监控页恢复
  ui.get("tab-btn-setup").onclick();
  assert.ok(![...timer.timers.values()].some(t => t.delay >= 60_000));
  ui.get("tab-btn-monitor").onclick();
  await flushRequests();

  // env_revision 递增后立即作废旧账号A缓存，并拒绝迟到旧账号A响应
  const lateDefer = deferred();
  ui.bridge.apiPost = async ep => ep === "setup/quota-refresh" ? lateDefer.promise : status;
  const inflightOld = ui.api.refreshQuotaManual();
  status = {
    ...status,
    quota_diagnostic: {...status.quota_diagnostic, env_revision: 2, fetched_at: null, groups_count: null},
  };
  await ui.api.poll();
  assert.ok(!quotaHasGroup(ui, "账号A额度"));
  lateDefer.resolve(makeSnap("env-a", "迟到账号A", {env_revision: 1}));
  await inflightOld;
  assert.ok(!quotaHasGroup(ui, "迟到账号A"));

  // 同环境/同 CLI 下其他标签页或命令刷新使 quota_diagnostic.fetched_at 变化时，不清空卡片到「未查询」，改为只读 GET 同步
  let syncedSnap = makeSnap("env-b", "账号B初版", {env_revision: 2});
  ui.bridge.apiGet = async ep => ep === "monitor/quota" ? syncedSnap : ep.startsWith("monitor/daily/") ? dailySample(90, "m") : status;
  ui.api.renderQuota(syncedSnap);
  assert.ok(quotaHasGroup(ui, "账号B初版"));
  syncedSnap = makeSnap("env-b", "账号B后台更新", {env_revision: 2, fetched_at: new Date(Date.now() + 5_000).toISOString()});
  status = {
    ...status,
    quota_diagnostic: {...status.quota_diagnostic, env_revision: 2, fetched_at: syncedSnap.fetched_at, groups_count: 1},
  };
  await ui.api.poll();
  await flushRequests();
  assert.ok(quotaHasGroup(ui, "账号B后台更新"));
  ui.api.dispose();
});

test("review fixes: status polls do not bypass interval/off/legacy, preserve cooldown deadlines, block stale revisions, survive blocked localStorage, keep open drawers, and reject out-of-range fractions", async () => {
  const timer = timersFixture();
  const baseMs = Date.now();
  const makeOfficial = (overrides = {}) => ({
    schema_version: 1, source: "official_cli", login_env: "env-a", cli_revision: 1, env_revision: 1,
    cli_version: "1.5.25", capability: "supported", query_method: "usage_subcommand",
    auto_refresh_supported: true, cache_ttl_seconds: 60, retry_mode: "none",
    retry_after_seconds: null, consecutive_failures: 0,
    fetched_at: new Date(baseMs).toISOString(), stale: false, error: null,
    groups: [{
      name: "Gemini 组",
      models_shared: ["M1", "M2", "M3", "M4"],
      buckets: [
        {id: "w", name: "Weekly Limit Remaining", window: "weekly", remaining_fraction: 0.5, reset_time: null},
        {id: "neg", name: "Daily Limit Remaining", window: "daily", remaining_fraction: -0.1, reset_time: null},
        {id: "over", name: "Monthly Limit Remaining", window: "monthly", remaining_fraction: 1.1, reset_time: null},
      ],
    }],
    ...overrides,
  });

  // P2-2: window.localStorage getter 抛 SecurityError 时仍能挂载运行
  let currentStatus = {
    ...base(),
    quota_diagnostic: {
      cli_revision: 1, env_revision: 1, capability: "supported", cli_version: "1.5.25",
      query_method: "usage_subcommand", auto_refresh_supported: true, retry_mode: "none",
      fetched_at: new Date(baseMs).toISOString(), stale: false, groups_count: 1, error_code: null,
    },
  };
  let currentQuota = makeOfficial();
  let postCount = 0;

  const elements = new Map([...html.matchAll(/<([\w-]+)([^>]*)\bid="([^"]+)"([^>]*)>/g)]
    .map(([, tag, pre, id, post]) => {
      const el = new Element(tag);
      if (/\bhidden\b/.test(`${pre} ${post}`)) el.hidden = true;
      return [id, el];
    }));
  const page = new Element();
  const host = new Element();
  const bridge = {
    ready: async () => ({}),
    apiGet: async ep => ep === "monitor/quota" ? currentQuota : ep.startsWith("monitor/daily/") ? dailySample(90, "m") : currentStatus,
    apiPost: async ep => {
      if (ep === "setup/quota-refresh") postCount++;
      return currentQuota;
    },
  };
  const blockedWin = {
    AstrBotPluginView: bridge,
    addEventListener: host.addEventListener.bind(host),
    removeEventListener: host.removeEventListener.bind(host),
    get localStorage() { throw new Error("SecurityError: blocked"); },
  };
  const doc = {
    body: new Element("body"), execCommand: () => false, documentElement: new Element("html"),
    getElementById: id => elements.get(id),
    createElement: tag => Object.assign(new Element(tag), {ownerDocument: doc}),
    createElementNS: (_ns, tag) => Object.assign(new Element(tag), {ownerDocument: doc}),
    createTextNode: text => ({tag: "#text", textContent: String(text), children: [], attributes: {}}),
    hidden: false, addEventListener: page.addEventListener.bind(page), removeEventListener: page.removeEventListener.bind(page),
  };
  for (const el of elements.values()) el.ownerDocument = doc;
  const api = await mountSetupPage({
    window: blockedWin, document: doc, navigator: {language: "zh-CN"},
    Option: class {constructor(n, v) {this.text = n; this.value = v;}},
    setTimeout: timer.setTimeout.bind(timer), clearTimeout: timer.clearTimeout.bind(timer),
  });
  await flushRequests();

  // P2-7: -0.1 和 1.1 越界数值渲染为「未知」，绝不显示 0% 或 100%
  const bodyTexts = collectNodes(elements.get("quota-body")).map(n => n.textContent).filter(Boolean);
  assert.ok(bodyTexts.includes("50%"));
  assert.equal(bodyTexts.filter(txt => txt === "未知").length, 2);
  assert.ok(!bodyTexts.includes("0%"));
  assert.ok(!bodyTexts.includes("100%"));

  // P2-5: 展开抽屉并聚焦摘要，在剩余额度由 50% 更新为 40% 后仍保持展开和焦点
  const drawer = collectNodes(elements.get("quota-body")).find(n => n.tag === "details");
  drawer.open = true;
  drawer.children[0].focus();
  api.renderQuota(makeOfficial({
    groups: [{
      name: "Gemini 组", models_shared: ["M1", "M2", "M3", "M4"],
      buckets: [{id: "w", name: "Weekly Limit Remaining", window: "weekly", remaining_fraction: 0.4, reset_time: null}],
    }],
  }));
  const updatedDrawer = collectNodes(elements.get("quota-body")).find(n => n.tag === "details");
  assert.equal(updatedDrawer.open, true);
  assert.equal(doc.activeElement, updatedDrawer.children[0]);

  // P1-2: 关闭自动刷新或使用 300s 间隔时，setup/status 返回 stale=true 绝不触发 POST
  elements.get("quota-interval-300").onclick();
  currentStatus = {
    ...currentStatus,
    quota_diagnostic: {...currentStatus.quota_diagnostic, stale: true},
  };
  await api.poll();
  await flushRequests();
  assert.equal(postCount, 0);
  assert.equal(elements.get("quota-badge").textContent, "数据过期");

  elements.get("quota-auto-switch").checked = false;
  elements.get("quota-auto-switch").onchange();
  await api.poll();
  await flushRequests();
  assert.equal(postCount, 0);

  // P1-3: 重新启用 60s 自动刷新且处于冷却期时，连续 5s poll() 不得重置/推迟 autoRefreshTimer
  elements.get("quota-interval-60").onclick();
  elements.get("quota-auto-switch").checked = true;
  elements.get("quota-auto-switch").onchange();
  await flushRequests();
  const postCountAfterEnable = postCount;
  currentQuota = makeOfficial({
    retry_mode: "cooldown", retry_after_seconds: 60, stale: true, error: {code: "TIMEOUT", message: "t"},
  });
  currentStatus = {
    ...currentStatus,
    quota_diagnostic: {
      ...currentStatus.quota_diagnostic,
      stale: true, retry_mode: "cooldown", error_code: "TIMEOUT",
    },
  };
  api.renderQuota(currentQuota);
  const cooldownEntry = [...timer.timers].find(([, t]) => t.delay >= 55_000);
  assert.ok(cooldownEntry, "Expected cooldown autoRefreshTimer");
  await api.poll();
  await api.poll();
  await flushRequests();
  assert.ok(timer.timers.has(cooldownEntry[0]), "5s status polls must preserve existing cooldown timer");

  // P2-1: 较低 env_revision 的迟到 setup/status 不得清掉已接受的较高 env_revision 额度
  api.renderQuota(makeOfficial({env_revision: 3, groups: [{name: "最新环境组", buckets: []}]}));
  api.render({
    ...currentStatus,
    quota_diagnostic: {...currentStatus.quota_diagnostic, env_revision: 2, fetched_at: null, groups_count: null},
  }, 1);
  assert.ok(collectNodes(elements.get("quota-body")).some(n => n.textContent === "最新环境组"));
  assert.equal(postCount, postCountAfterEnable);

  api.dispose();
});

test("quota auto refresh retries once when the server cooldown reaches zero", async (t) => {
  const timer = timersFixture();
  let now = Date.now();
  t.mock.method(Date, "now", () => now);
  const failed = {
    schema_version: 1, source: "official_cli", login_env: "env-a", cli_revision: 1, env_revision: 1,
    cli_version: "1.5.25", capability: "supported", query_method: "usage_subcommand",
    auto_refresh_supported: true, cache_ttl_seconds: 60, fetched_at: null, groups: [], stale: true,
    retry_mode: "cooldown", retry_after_seconds: 60, consecutive_failures: 1,
    error: {code: "TIMEOUT", message: "timed out"},
  };
  const status = base();
  let quota = failed;
  const ui = await boot(status, {
    ...timer,
    apiGet: async endpoint => endpoint === "monitor/quota" ? quota : status,
    apiPost: async () => ({
      ...failed, fetched_at: new Date(now).toISOString(), stale: false, retry_mode: "none",
      error: null, retry_after_seconds: null, consecutive_failures: 0,
    }),
  });
  t.after(() => ui.api.dispose());
  await flushRequests();
  const posts = () => ui.requests.filter(({endpoint}) => endpoint === "setup/quota-refresh");
  assert.equal(posts().length, 0);
  const tick = [...timer.timers].find(([, task]) => task.delay === 60_000);
  assert.ok(tick, "Server cooldown schedules a quota check");
  const [id, {delay, callback}] = tick;
  now += delay;
  quota = {...failed, retry_after_seconds: 0};
  timer.timers.delete(id);
  callback();
  await flushRequests();
  assert.deepEqual(posts(), [{endpoint: "setup/quota-refresh", body: {csrf: status.csrf, force: false}}]);
});

test("delta review fixes: clock skew avoids 1s loop, POST backoff survives GET cache, mid-GET 300s switch skips POST, late login.busy keeps quota, and account switch resets drawer", async (t) => {
  const timer = timersFixture();
  let fakeNow = Date.now();
  t.mock.method(Date, "now", () => fakeNow);
  const baseMs = fakeNow;
  const makeSnap = (overrides = {}) => ({
    schema_version: 1, source: "official_cli", login_env: "env-a", cli_revision: 1, env_revision: 1,
    cli_version: "1.5.25", capability: "supported", query_method: "usage_subcommand",
    auto_refresh_supported: true, cache_ttl_seconds: 60, retry_mode: "none",
    retry_after_seconds: null, consecutive_failures: 0,
    fetched_at: new Date(baseMs - 600_000).toISOString(), stale: false, error: null,
    groups: [{
      name: "共享同名池", models_shared: ["M1", "M2", "M3", "M4"],
      buckets: [{id: "w", name: "Weekly Limit Remaining", window: "weekly", remaining_fraction: 0.7, reset_time: null}],
    }],
    ...overrides,
  });

  // 1. 浏览器时钟比服务端快 10 分钟且选择 300s：确认只做一次刷新并按 300s 调度，绝不每秒发 POST
  let currentQuota = makeSnap();
  let currentStatus = {
    ...base(),
    quota_diagnostic: {
      cli_revision: 1, env_revision: 1, capability: "supported", cli_version: "1.5.25",
      query_method: "usage_subcommand", auto_refresh_supported: true, retry_mode: "none",
      fetched_at: currentQuota.fetched_at, stale: false, groups_count: 1, error_code: null,
    },
  };
  let postError = null;
  let postCount = 0;
  let getDelay = null;
  const store = new Map([
    ["agy-acp.quota.auto_refresh", "true"],
    ["agy-acp.quota.auto_interval", "300"],
  ]);
  const ui = await boot(currentStatus, {
    localStorage: {getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, v)},
    ...timer,
    apiGet: async ep => {
      if (ep === "monitor/quota") {
        if (getDelay) await getDelay.promise;
        return currentQuota;
      }
      if (ep.startsWith("monitor/daily/")) return dailySample(90, "m");
      return currentStatus;
    },
    apiPost: async ep => {
      if (ep === "setup/quota-refresh") {
        postCount++;
        if (postError) throw postError;
        return currentQuota;
      }
      return currentStatus;
    },
  });
  await flushRequests();

  const firstTick = [...timer.timers].find(([, t]) => t.delay >= 1000 && t.delay < 5000);
  assert.ok(firstTick, "Clock skew ahead initially triggers one check tick");
  fakeNow += firstTick[1].delay;
  timer.timers.delete(firstTick[0]);
  firstTick[1].callback();
  await flushRequests();
  assert.equal(postCount, 1);
  // 即使服务端后续将 stale 翻转为 true，也不应出现 1s 周期循环，应保持 ~300s 定时器
  assert.ok(![...timer.timers.values()].some(t => t.delay < 5000), "Must schedule ~300s after fresh POST instead of 1s loop");
  const skewTimer = [...timer.timers].find(([, t]) => t.delay >= 295_000);
  assert.ok(skewTimer);

  // 2. P1-3: 连续 HTTP POST 失败时，中间 GET monitor/quota 返回 stale 缓存不得把退避清回 60s
  ui.get("quota-interval-60").onclick();
  currentQuota = makeSnap({stale: true, fetched_at: new Date(fakeNow - 120_000).toISOString()});
  postError = new Error("[AGY:QUOTA_UNAVAILABLE] 503");
  const failTick1 = [...timer.timers].find(([, t]) => t.delay === 1000 || t.delay >= 55_000);
  fakeNow += failTick1[1].delay;
  timer.timers.delete(failTick1[0]);
  failTick1[1].callback();
  await flushRequests();
  assert.equal(postCount, 2);
  const backoff1 = [...timer.timers].find(([, t]) => t.delay >= 55_000 && t.delay <= 65_000);
  assert.ok(backoff1, "First HTTP failure uses 60s backoff");
  fakeNow += backoff1[1].delay;
  timer.timers.delete(backoff1[0]);
  backoff1[1].callback();
  await flushRequests();
  assert.equal(postCount, 3);
  const backoff2 = [...timer.timers].find(([, t]) => t.delay >= 115_000 && t.delay <= 125_000);
  assert.ok(backoff2, "Second consecutive HTTP failure doubles to 120s despite GET cache succeeding");
  postError = null;

  // 3. P1-2: 自动 GET 等待期间把间隔从 60s 切到 300s，旧 GET 返回后不发 POST
  currentQuota = makeSnap({stale: true, fetched_at: new Date(fakeNow - 90_000).toISOString()});
  ui.api.quota.invalidateQuota({clearDiagnostic: true, detachPost: true, repaint: false});
  ui.api.quota.acceptSetupDiagnostic(currentStatus.quota_diagnostic, ui.api.quota.nextRequest());
  getDelay = deferred();
  const postBeforeAuto = postCount;
  const autoTickDuringSwitch = [...timer.timers].find(([, t]) => t.delay >= 1000 && t.delay <= 65_000);
  assert.ok(autoTickDuringSwitch);
  fakeNow += autoTickDuringSwitch[1].delay;
  timer.timers.delete(autoTickDuringSwitch[0]);
  autoTickDuringSwitch[1].callback();
  await flushRequests();
  ui.get("quota-interval-300").onclick();
  getDelay.resolve();
  getDelay = null;
  await flushRequests();
  assert.equal(postCount, postBeforeAuto, "Switching 60s -> 300s mid-GET must not send POST");

  // 4. P2-5 & P2-1: 切账号不继承同名折叠抽屉，迟到旧 login.busy=true 不得清掉较新 POST 额度
  ui.api.renderQuota(makeSnap({env_revision: 4, login_env: "env-a", fetched_at: new Date().toISOString()}));
  const drawerA = collectNodes(ui.get("quota-body")).find(n => n.tag === "details");
  drawerA.open = true;
  // 先到达较高版本新账号 B 的 POST 结果
  ui.api.renderQuota(makeSnap({env_revision: 5, login_env: "env-b", fetched_at: new Date().toISOString()}));
  const drawerB = collectNodes(ui.get("quota-body")).find(n => n.tag === "details");
  assert.equal(drawerB.open, false, "Account switch must not inherit open drawer of same-named group");

  // 再到达旧请求序号的 login.busy=true 状态响应
  ui.api.render({
    ...currentStatus,
    login: {busy: true, state: "waiting", owned: true, owner: "admin", ticket: "old-t"},
    quota_diagnostic: {...currentStatus.quota_diagnostic, env_revision: 4, fetched_at: null, groups_count: null},
  }, 1);
  assert.ok(quotaHasGroup(ui, "共享同名池"), "Late login.busy=true with older env_revision must not wipe newer quota");

  ui.api.dispose();
});

test("risk notice opens once, defers on Later or Escape and gates only creation and enabling", async () => {
  const data = {...base(), risk_notice: {version: 1, acknowledged: false, terms_url: "https://antigravity.google/terms"},
    providers: [{id: "disabled", enabled: false, model: "other"}, {id: "enabled", enabled: true, model: "active"}]};
  const ui = await boot(data);
  const dialog = ui.get("risk-confirm");
  assert.equal(dialog.open, true);
  assert.equal(ui.get("risk-submit").disabled, true);
  await ui.get("risk-submit").click();
  assert.equal(ui.requests.length, 0);
  assert.equal(ui.get("open-add-model").disabled, true);
  assert.equal(ui.get("apply").disabled, true);
  const button = label => collectNodes(ui.get("configured")).find(n => n.tag === "button" && n.textContent === label);
  assert.equal(button("启用").disabled, true);
  assert.equal(button("停用").disabled, false);
  ui.get("risk-later").click();
  assert.equal(dialog.open, false);
  assert.equal(ui.get("risk-banner").hidden, false);
  await ui.api.poll();
  assert.equal(dialog.open, false);
  ui.get("risk-review").click();
  assert.equal(dialog.open, true);
  dialog.dispatch("cancel");
  await ui.api.poll();
  assert.equal(dialog.open, false);
  assert.equal(ui.get("risk-banner").hidden, false);
  assert.equal(ui.requests.length, 0);
  ui.get("risk-review").click();
  const read = ui.get("risk-read");
  read.checked = true;
  read.dispatch("change");
  assert.equal(ui.get("risk-submit").disabled, false);
  ui.bridge.apiPost = async () => { throw new Error("PRIVATE_DETAILS"); };
  await ui.get("risk-submit").click();
  assert.equal(ui.get("risk-error").hidden, false);
  assert.equal(dialog.open, true);
  assert.doesNotMatch(ui.get("risk-error").textContent + ui.get("error").textContent, /PRIVATE_DETAILS/);
  const accepted = {...data, risk_notice: {...data.risk_notice, acknowledged: true}};
  ui.bridge.apiPost = async (endpoint, body) => {
    assert.equal(endpoint, "setup/risk-ack");
    assert.deepEqual(body, {version: 1, accepted: true, csrf: data.csrf});
    return accepted;
  };
  await ui.get("risk-submit").click();
  assert.equal(dialog.open, false);
  assert.equal(ui.get("risk-banner").hidden, true);
  assert.equal(ui.get("open-add-model").disabled, false);
  assert.equal(button("启用").disabled, false);
  ui.api.render(accepted);
  assert.equal(dialog.open, false);
  assert.equal((await boot(accepted)).get("risk-confirm").open, false);
});

test("risk terms link is fixed and both languages cover personal use, restrictions and limits", () => {
  assert.match(html, /href="https:\/\/antigravity\.google\/terms" target="_blank" rel="noopener noreferrer"/);
  for (let i = 121; i <= 132; i++) assert.ok(zh["ui" + i] && en["ui" + i]);
  assert.match(zh.ui127, /不能保证账号不被限制或封禁/);
  assert.match(en.ui125, /verification.*restrict.*disable/);
  assert.match(en.ui126, /personal use.*own account.*terms and quotas.*share credentials.*high-frequency.*automation.*stop retrying/);
  assert.match(en.ui127, /limits requests locally.*stops retries.*redacted diagnostics.*cannot guarantee/);
});

test("traffic summary and redacted risk report handle old snapshots, missing fields and English labels", async () => {
  const ui = await boot();
  assert.match(ui.api.buildDiagnosticReport(), /\[请求节流与风险信号（近 24 小时）\]\n- 未知/);
  const data = monitorPayload();
  const row = data.instances[0];
  const cardText = () => collectNodes(ui.get("monitor-instances")).map(node => node.textContent).join("\n");
  ui.api.renderMonitor(data);
  assert.match(cardText(), /近 24h 实发 未知 .*风险信号 未知/);
  assert.match(ui.api.buildDiagnosticReport(), /风险信号=未知/);
  row.provider_id = "PRIVATE_INSTANCE";
  row.summary.total_turns = 7;
  row.summary.traffic = {requests_sent: 5, requests_short_circuited: 2, peak_hourly_requests: 4,
    cli_retry_turns: 2, max_cli_retry_attempt: 3, fast_abort_turns: 1, risk_signals: []};
  Object.assign(row.pool, {active_requests: 1, max_concurrent: 2, waiting_callers: 3, max_pending: 16, queue_timeout: 60});
  ui.api.renderMonitor(data);
  assert.match(ui.api.buildDiagnosticReport(), /风险信号=无/);
  row.summary.traffic.risk_signals = [
    {code: "POLICY", count: 2, first_at: "2026-11-16T00:00:00+00:00", last_at: "2026-11-16T01:00:00Z"},
    {code: "AUTH", count: 1, first_at: "PRIVATE_TIME", last_at: null, message: "PRIVATE_MESSAGE"},
  ];
  ui.api.renderMonitor(data);
  assert.match(cardText(), /近 24h 实发 5 · 峰值\/时 4 · 重试 2 · 风险信号 3/);
  const report = ui.api.buildDiagnosticReport();
  assert.match(report, /实发=5 · 短路=2 · 峰值\/时=4 · 重试轮次=2 · 最大档=3 · 快速中止=1/);
  assert.match(report, /并发请求=1\/2 · 会话=1\/8 · 等待=3\/16 · 排队超时（秒）=60/);
  assert.match(report, /风险信号=POLICY × 2 · 首次=2026-11-16T00:00:00Z · 末次=2026-11-16T01:00:00Z/);
  assert.doesNotMatch(report, /PRIVATE/);
  ui.get("language-select").value = "en-US";
  ui.get("language-select").onchange();
  const section = ui.api.buildDiagnosticReport().split("[Request throttling and risk signals (last 24 hours)]")[1].split("[Persisted failures")[0];
  assert.match(section, /Sent=5.*Short-circuited=2.*Peak\/hour=4/);
  assert.match(section, /Risk signal=AUTH × 1 · First=Unknown/);
  assert.doesNotMatch(section, /[\u4e00-\u9fff]|PRIVATE/);
  assert.match(cardText(), /Last 24h · Sent 5 .*Risk signals 3/);
  row.summary.traffic.risk_signals = [{code: "PRIVATE_CODE", count: "PRIVATE_COUNT"}];
  row.pool.max_pending = "PRIVATE_LIMIT";
  assert.doesNotMatch(ui.api.buildDiagnosticReport(), /PRIVATE/);
});
