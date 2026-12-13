export function mountRiskNotice({dom: {$}, store, action}) {
  const dialog = $("risk-confirm"), checkbox = $("risk-read"), submit = $("risk-submit");
  let shown = false;

  function syncButton() {
    const version = store.setup?.risk_notice?.version;
    submit.disabled = !checkbox.checked || store.actionPending || store.resyncing
      || !Number.isInteger(version) || version < 1;
  }

  function open() {
    if (dialog.open || store.setup?.risk_notice?.acknowledged !== false) return;
    shown = true;
    checkbox.checked = false;
    $("risk-error").hidden = true;
    $("risk-banner").hidden = true;
    syncButton();
    dialog.showModal();
  }

  function later() {
    if (dialog.open) dialog.close();
    $("risk-banner").hidden = store.setup?.risk_notice?.acknowledged !== false;
  }

  function render() {
    if (store.setup?.risk_notice?.acknowledged !== false) {
      later();
      return;
    }
    if (!shown) open();
    $("risk-banner").hidden = dialog.open;
    syncButton();
  }

  dialog.oncancel = event => {
    event.preventDefault();
    later();
  };
  $("risk-review").onclick = open;
  $("risk-later").onclick = later;
  checkbox.onchange = syncButton;
  submit.onclick = async () => {
    if (!dialog.open || !checkbox.checked || submit.disabled || !store.isLive()) return;
    $("risk-error").hidden = true;
    await action("risk-ack", {version: store.setup.risk_notice.version, accepted: true});
    if (store.isLive() && dialog.open) $("risk-error").hidden = false;
  };
  return {render, later};
}
