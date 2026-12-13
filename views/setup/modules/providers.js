import {getLanguage, t} from "./i18n.js";
import {formatPanelError} from "./api.js";
import {EXPLICIT_EFFORTS, VALID_EFFORTS, effortLabels, formatEffortBadge, globalEffortText, monitorCount, toolsModeLabels} from "./formatters.js";

export function mountProviders({document, Option, dom: {$, badge, dialogs, el}, store, api, action, showError, recover, copyText}) {
  let editingProviderId = null, editingOrigin = null, formModalOpen = false, impactContext = null, impactSeq = 0;
  let cachedModels = [], cachedEffortsByModel = {}, modelSignature = "", effortSignature = "", providerSignature = "";

  function variantOf(model) {
    return cachedModels.find(row => row.id === model && row.base_model && EXPLICIT_EFFORTS.includes(row.effort));
  }

  function selectionOf(model, effort) {
    const variant = variantOf(model);
    return variant ? [variant.base_model, effort === "default" ? variant.effort : effort] : [model, effort];
  }

  function syncEffortOptions(selectedModel, preferredValue) {
    const configured = store.setup?.providers?.find(p => p.id === editingProviderId);
    const variant = variantOf(selectedModel);
    const cached = Object.hasOwn(cachedEffortsByModel, selectedModel) ? cachedEffortsByModel[selectedModel] : null;
    const validEfforts = variant ? [variant.effort] : ["default", ...(Array.isArray(cached) ? cached : EXPLICIT_EFFORTS)
      .filter(e => EXPLICIT_EFFORTS.includes(e))];
    const configuredEffort = configured && [configured.model, variantOf(configured.model)?.base_model].includes(selectedModel)
      ? configured.thought_level : undefined;
    if (!variant && EXPLICIT_EFFORTS.includes(configuredEffort) && !validEfforts.includes(configuredEffort)) {
      validEfforts.push(configuredEffort);
    }
    const effortKey = JSON.stringify([getLanguage(), selectedModel, validEfforts, store.setup?.global_effort]);
    const previous = preferredValue ?? $("effort").value;
    if (effortSignature !== effortKey) {
      $("effort").replaceChildren(...validEfforts.map(e => new Option(
        e === "default" ? globalEffortText(store.setup?.global_effort) : t(effortLabels[e]), e,
      )));
      effortSignature = effortKey;
    }
    const target = validEfforts.includes(previous) ? previous : validEfforts[0];
    if ($("effort").value !== target) $("effort").value = target;
  }

  function syncFormValidation() {
    const m = $("model").value;
    const e = $("effort").value;
    const mode = $("tools-mode").value;
    const providers = store.setup?.providers || [];
    const editingRow = editingProviderId ? providers.find(p => p.id === editingProviderId) : null;

    $("form-model-warn").hidden = !(editingRow && editingRow.model !== m);
    const [model, effort] = selectionOf(m, e);
    const dup = providers.some(p => {
      const [existingModel, existingEffort] = selectionOf(p.model, p.thought_level || "default");
      return p.id !== editingProviderId && existingModel === model && existingEffort === effort
        && (p.tools_mode || "inherit") === mode;
    });
    $("form-dup-warn").hidden = !dup;

    const busy = store.actionPending || store.resyncing || Boolean(store.setup?.busy) || store.setup?.login?.busy;
    const passed = store.setup?.report?.status === "passed" && store.setup?.risk_notice?.acknowledged !== false;
    const allowedModel = cachedModels.some(model => model.id === m) || editingRow?.model === m;
    const allowSubmit = !busy && Boolean(m) && allowedModel && !dup && (editingProviderId ? Boolean(editingRow) : passed);
    $("apply").disabled = !allowSubmit;
  }

  function openAddModal(trigger = $("open-add-model")) {
    if (!store.isLive() || !store.setup) return;
    closeImpactModal(false);
    editingProviderId = null;
    fillModelOptions();
    formModalOpen = true;
    $("modal-form-title").textContent = t("添加模型");
    $("form-id-row").hidden = true;
    $("use-default-row").hidden = false;
    $("use-default").checked = false;
    $("tools-mode").value = "chat";
    syncEffortOptions($("model").value, "default");
    syncFormValidation();
    dialogs.open("modal-form", $("model").disabled ? "modal-close" : "model", trigger);
  }

  function openEditModal(providerId, trigger) {
    if (!store.isLive() || !store.setup) return;
    const row = (store.setup.providers || []).find(p => p.id === providerId);
    if (!row) return;
    closeImpactModal(false);
    editingProviderId = providerId;
    editingOrigin = {
      model: row.model,
      thought_level: row.thought_level || "default",
      tools_mode: row.tools_mode || "inherit",
    };
    formModalOpen = true;
    $("modal-form-title").textContent = t("编辑模型");
    $("form-id-row").hidden = false;
    $("form-id-val").textContent = providerId;
    $("use-default-row").hidden = true;

    fillModelOptions(row);
    $("model").disabled = false;
    const effort = VALID_EFFORTS.includes(row.thought_level) ? row.thought_level : "default";
    const variant = variantOf(row.model);
    if (variant && effort !== "default" && effort !== variant.effort) {
      $("model").value = variant.base_model;
    }
    syncEffortOptions($("model").value, effort);
    $("tools-mode").value = ["chat", "inherit", "tools"].includes(row.tools_mode) ? row.tools_mode : "inherit";
    syncFormValidation();
    dialogs.open("modal-form", $("model").disabled ? "modal-close" : "model", trigger);
  }

  function closeFormModal(restore = true) {
    formModalOpen = false;
    dialogs.close("modal-form", restore);
    editingProviderId = null;
    editingOrigin = null;
    // 保留项只属于当前编辑目标。
    fillModelOptions();
  }

  function closeImpactModal(restore = true) {
    ++impactSeq;
    impactContext = null;
    dialogs.close("modal-impact", restore);
  }

  function invalidateCatalog() {
    cachedModels = [];
    cachedEffortsByModel = {};
    modelSignature = effortSignature = providerSignature = "";
    $("model").value = "";
    $("effort").value = "default";
    $("tools-mode").value = "chat";
    $("use-default").checked = false;
    closeFormModal(false);
    closeImpactModal(false);
    $("configured").replaceChildren();
  }

  function routingSignature() {
    return JSON.stringify(store.setup?.routing || null);
  }

  function currentImpact(ticket) {
    return store.isLive() && !store.resyncing && !document.hidden && store.isCurrent(ticket)
      && ticket.csrf === store.setup?.csrf && ticket.impactSeq === impactSeq && store.activeTab === ticket.tab
      && ticket.routingSig === routingSignature()
      && store.setup?.providers?.some(p => p.id === ticket.providerId && p.model === ticket.model && p.enabled === ticket.enabled);
  }

  function renderImpact(impact, {op, model}) {
    $("impact-title").textContent = op === "delete" ? t("删除 {0}", [model]) : t("停用 {0}", [model]);
    const refs = impact.references || {};
    $("impact-kv").replaceChildren(...[
      [t("全局默认引用"), impact.requires_migration ? t("是") : t("否")],
      [t("Fallback 引用"), t("{0} 处", [monitorCount(refs.fallback)])],
      [t("辅助配置引用"), t("{0} 处", [monitorCount(refs.auxiliary)])],
      [t("已观测会话绑定"), t("{0} 个", [monitorCount(refs.observed_session_overrides)])],
    ].map(([k, v]) => {
      const line = el("div", "impact-row");
      line.append(el("span", "small", k), el("strong", "", v));
      return line;
    }));
    const migWrap = $("impact-mig-wrap");
    const migSelect = $("impact-mig-select");
    if (impact.requires_migration) {
      const previousChoice = migSelect.value;
      const candidates = Array.isArray(impact.replacement_candidates) ? impact.replacement_candidates : [];
      migSelect.replaceChildren(
        ...candidates.map(c => new Option(
          c.is_acp ? `${c.model} (${t(effortLabels[c.thought_level]) || c.thought_level} · ${c.id})` : `${c.model} (${c.id})`,
          c.id,
        )),
        new Option(t("置空默认（可能触发隐式回退）"), "__NONE__"),
      );
      if (previousChoice === "__NONE__" || candidates.some(c => c.id === previousChoice)) migSelect.value = previousChoice;
      migWrap.hidden = false;
    } else {
      migSelect.replaceChildren();
      migWrap.hidden = true;
    }
    const btn = $("impact-confirm");
    btn.className = `btn ${op === "delete" ? "btn-danger-soft" : "btn-warn-soft"}`;
    btn.textContent = op === "delete" ? t("确认删除") : t("确认停用");
  }

  async function openImpactModal(providerId, op, trigger) {
    if (!store.isLive() || store.resyncing || document.hidden || !store.setup?.csrf || store.actionPending
      || !["delete", "disable"].includes(op)) return;
    const row = (store.setup.providers || []).find(p => p.id === providerId);
    if (!row) return;
    closeImpactModal(false);
    closeFormModal(false);
    const ticket = {
      ...store.ticket(), providerId, op, impactSeq, tab: store.activeTab,
      model: row.model, enabled: row.enabled, routingSig: routingSignature(),
    };
    try {
      const resp = await api.post("setup/provider-impact", {csrf: ticket.csrf, provider_id: providerId}, {readOnly: true});
      if (!currentImpact(ticket)) return;
      const impact = resp?.impact;
      if (typeof impact?.requires_migration !== "boolean") throw new Error("impact schema");

      renderImpact(impact, ticket);
      impactContext = {ticket, impact};
      dialogs.open("modal-impact", "impact-cancel", trigger);
    } catch (error) {
      if (!currentImpact(ticket)) return;
      showError(formatPanelError(error, t("读取影响范围失败。")));
      recover(error);
    }
  }

  function fillModelOptions(retained = null) {
    const signature = JSON.stringify([getLanguage(), cachedModels, retained?.model]);
    if (modelSignature !== signature) {
      const previous = $("model").value;
      const options = cachedModels.map(m => new Option(m.name, m.id));
      if (retained?.model && !cachedModels.some(m => m.id === retained.model)) {
        options.unshift(new Option(t("{0}（当前配置，未在缓存目录中）", [retained.model]), retained.model));
      }
      $("model").replaceChildren(new Option(options.length ? t("请选择模型") : t("先完成环境检测"), ""), ...options);
      const preferred = [previous, store.setup?.report.selected_model, store.setup?.providers?.[0]?.model]
        .find(id => cachedModels.some(m => m.id === id));
      if (preferred) $("model").value = preferred;
      modelSignature = signature;
    }
    if (retained) $("model").value = retained.model || "";
  }

  function renderProviders(data, busy, {cliChanged = false} = {}) {
    const r = data.report, passed = r.status === "passed";
    if (cliChanged && formModalOpen) closeFormModal(false);
    if (impactContext && !currentImpact(impactContext.ticket)) {
      closeImpactModal(false);
      showError(t("路由或实例状态已变化，请重新查看影响后再确认。"));
    }
    if (editingProviderId) {
      const liveRow = data.providers.find(row => row.id === editingProviderId);
      const changed = !liveRow || !editingOrigin
        || liveRow.model !== editingOrigin.model
        || (liveRow.thought_level || "default") !== editingOrigin.thought_level
        || (liveRow.tools_mode || "inherit") !== editingOrigin.tools_mode;
      if (changed) {
        closeFormModal();
        showError(t("实例配置已更新，请重新打开编辑。"));
      }
    }
    if (r.error_code === "CLI_CHANGED" || cliChanged) {
      cachedModels = [];
      cachedEffortsByModel = {};
      modelSignature = "";
      effortSignature = "";
    }
    if (r.error_code !== "CLI_CHANGED") {
      if (Array.isArray(r.models) && r.models.length) cachedModels = r.models;
      else if (Array.isArray(data.cached_models)) cachedModels = data.cached_models;
      else if (!busy && r.status === "blocked" && ["NOT_INSTALLED", "COMMAND_NOT_FOUND", "AUTH", "NO_MODELS"].includes(r.error_code)) {
        cachedModels = [];
      }
      if (data.efforts_by_model && typeof data.efforts_by_model === "object") {
        cachedEffortsByModel = {...data.efforts_by_model};
      }
      if (r.selected_model && Array.isArray(r.efforts)) {
        cachedEffortsByModel[r.selected_model] = r.efforts;
      }
    }
    const models = cachedModels;

    // 弹窗打开期间不覆盖用户正在编辑的表单选项
    const modalOpen = formModalOpen;
    if (!modalOpen) fillModelOptions();
    const selected = $("model").value;
    if (!modalOpen) {
      syncEffortOptions(selected, cliChanged ? "default" : undefined);
    }
    $("model").disabled = busy || (!models.length && !editingProviderId);
    $("effort").disabled = busy || !selected;
    if (!$("tools-mode").value) $("tools-mode").value = "chat";
    $("tools-mode").disabled = busy || !selected;
    $("use-default").disabled = busy;
    $("refresh-catalog").disabled = busy;
    const riskPending = data.risk_notice?.acknowledged === false;
    $("open-add-model").disabled = busy || riskPending || !passed || !models.length;
    syncFormValidation();

    badge("model-badge", models.length ? t("{0} 个可用", [models.length]) : t("等待登录"), passed ? "ready" : "");
    const configured = data.providers;
    badge("finish-badge", data.result?.applied || data.result?.provider_id ? t("已保存") : configured.length ? t("{0} 项", [configured.length]) : t("等待配置"), configured.length ? "ready" : "");
    $("finish-hint").textContent = data.result?.default_selected
      ? t("已同步设为全局默认模型。")
      : data.result?.provider_id && data.action_error ? t("实例已保存；全局默认切换未确认，请核对路由。")
      : data.result?.model_changed ? t("已更新底层模型，将在下轮对话重建会话。")
      : "";

    const providerKey = JSON.stringify([getLanguage(), configured, data.global_effort, busy, riskPending, cachedModels]);
    if (providerSignature !== providerKey) {
      if (!configured.length) {
        $("configured").replaceChildren(el("p", "small", passed ? t("尚未添加模型，点击右上角「添加模型」。") : t("请先在「环境与认证」完成登录。")));
      } else {
        $("configured").replaceChildren(...configured.map(row => {
          const wrapper = el("div", "provider");
          const pHead = el("div", "provider-head");
          const titleGroup = el("div", "provider-title-group");
          titleGroup.append(el("strong", "", row.model || row.id));
          if (row.is_default) {
            const defBadge = el("span", "badge", t("默认"));
            defBadge.dataset.state = "primary";
            titleGroup.append(defBadge);
          }
          const statusBadge = el("span", "badge", row.enabled === true ? t("已启用") : row.enabled === false ? t("已停用") : t("状态未知"));
          if (row.enabled) statusBadge.dataset.state = "ready";
          titleGroup.append(statusBadge);
          if (row.config_drifted) {
            const driftBadge = el("span", "badge", t("需同步"));
            driftBadge.dataset.state = "warn";
            titleGroup.append(driftBadge);
          }

          const actions = el("div", "provider-actions");
          if (row.config_drifted) {
            const repairBtn = el("button", "btn btn-warn-soft btn-sm", t("修复"));
            repairBtn.type = "button";
            repairBtn.disabled = busy;
            repairBtn.addEventListener("click", () => action("provider-repair", {provider_id: row.id}));
            actions.append(repairBtn);
          }
          if (!row.is_default) {
            const defBtn = el("button", "btn btn-sm", t("设为默认"));
            defBtn.type = "button";
            defBtn.disabled = busy || !row.enabled;
            defBtn.addEventListener("click", () => action("provider-default", {provider_id: row.id, confirm: true}));
            actions.append(defBtn);
          }
          const editBtn = el("button", "btn btn-ghost btn-sm", t("编辑"));
          editBtn.type = "button";
          editBtn.disabled = busy;
          editBtn.addEventListener("click", () => openEditModal(row.id, editBtn));
          actions.append(editBtn);

          const toggleBtn = el("button", "btn btn-ghost btn-sm", row.enabled ? t("停用") : t("启用"));
          toggleBtn.type = "button";
          toggleBtn.disabled = busy || (!row.enabled && riskPending);
          toggleBtn.addEventListener("click", () => {
            if (row.enabled) openImpactModal(row.id, "disable", toggleBtn);
            else action("provider-toggle", {provider_id: row.id, enabled: true, confirm: true});
          });
          actions.append(toggleBtn);

          const delBtn = el("button", "btn btn-danger-soft btn-sm", t("删除"));
          delBtn.type = "button";
          delBtn.disabled = busy;
          delBtn.addEventListener("click", () => openImpactModal(row.id, "delete", delBtn));
          actions.append(delBtn);

          pHead.append(titleGroup, actions);

          const meta = el("div", "provider-meta");
          const metaLeft = el("span", "");
          const [, effort] = selectionOf(row.model, row.thought_level || "default");
          metaLeft.append(
            `${formatEffortBadge(effort, data.global_effort)} · ${t(toolsModeLabels[row.tools_mode]) || t("跟随总闸")} · `,
            el("code", "", row.id),
          );
          const copyBtn = el("button", "btn btn-ghost btn-sm", t("复制 /agy use"));
          copyBtn.type = "button";
          copyBtn.addEventListener("click", () => copyText(`/agy use ${row.id}`, copyBtn));
          meta.append(metaLeft, copyBtn);

          wrapper.append(pHead, meta);
          return wrapper;
        }));
      }
      providerSignature = providerKey;
    }
  }

  $("refresh-catalog").onclick = () => action("check");
  $("open-add-model").onclick = () => openAddModal();
  $("modal-close").onclick = () => closeFormModal();
  $("modal-cancel").onclick = () => closeFormModal();
  $("impact-close").onclick = () => closeImpactModal();
  $("impact-cancel").onclick = () => closeImpactModal();

  $("model").onchange = () => {
    syncEffortOptions($("model").value, "default");
    syncFormValidation();
  };
  $("effort").onchange = syncFormValidation;
  $("tools-mode").onchange = syncFormValidation;
  $("model-form").onsubmit = event => {
    event.preventDefault();
    syncFormValidation();
    if (!store.isLive() || $("apply").disabled) return;
    const payload = {
      model: $("model").value,
      effort: $("effort").value,
      tools_mode: $("tools-mode").value || "chat",
    };
    if (editingProviderId) {
      const targetId = editingProviderId;
      closeFormModal();
      action("provider-update", {provider_id: targetId, ...payload});
    } else {
      const useDefault = $("use-default").checked;
      closeFormModal();
      action("apply", {...payload, use_default: useDefault, create_only: true});
    }
  };
  $("impact-confirm").onclick = () => {
    if (!impactContext || store.actionPending || !currentImpact(impactContext.ticket)) {
      closeImpactModal();
      return;
    }
    const {ticket: {providerId, op}, impact} = impactContext;
    const payload = {provider_id: providerId, confirm: true, force_confirm: true};
    if (impact.requires_migration) {
      const chosen = $("impact-mig-select").value;
      payload.migrate_default_to = chosen === "__NONE__" ? "" : chosen;
    }
    closeImpactModal();
    if (op === "delete") action("provider-delete", payload);
    else action("provider-toggle", {...payload, enabled: false});
  };

  function refreshLocale() {
    if (impactContext) renderImpact(impactContext.impact, impactContext.ticket);
    if (!formModalOpen) return;
    $("modal-form-title").textContent = editingProviderId ? t("\u7f16\u8f91\u6a21\u578b") : t("\u6dfb\u52a0\u6a21\u578b");
  }

  return {refreshLocale, renderProviders, invalidateCatalog, closeFormModal, closeImpactModal, openImpactModal, openEditModal};
}
