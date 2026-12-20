/* Engine V2 is an optional project-scoped UI. Server data is rendered as text. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  const button = (text, action, cls) => {
    const el = node('button', text, cls); el.type = 'button'; el.onclick = action;
    return el;
  };
  const known = value => typeof value === 'string' && value.length > 0;
  const validDigest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
  const project = () => globalThis.CrewWorkspace?.project;
  const projectId = () => project()?.id || null;
  const projectReady = () => globalThis.CrewWorkspace?.ready === true;
  const query = (path, pid) => '/api/engine-v2/' + path + '?project_id=' + encodeURIComponent(pid);
  const json = async (path, options = {}) => {
    const response = await globalThis.CrewChatUI.api(path, {cache:'no-store', ...options});
    return response.json();
  };
  const post = (path, body) => json('/api/engine-v2/' + path, {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
  });
  const scope = document.querySelector('.workspace-actions');
  const composerStatus = $('status');
  if (!scope || !composerStatus || !globalThis.CrewChatUI) return;

  let available = false, activeProject = null, optedIn = null, actionBusy = false;
  let statusPromise = null, lastStatus = -Infinity, catalogSeq = 0, approvalSeq = 0;
  let lastApprovals = -Infinity, approvalFlight = false, approvalSignature = '';
  let approvals = [], catalog = null, catalogLoading = false, approvalsError = '';
  let opener = null;

  const launch = button('Engine V2', () => openPanel(launch));
  launch.id = 'engine-v2-open'; launch.hidden = true; launch.setAttribute('aria-haspopup', 'dialog');
  const launchIcon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  launchIcon.setAttribute('class', 'icon'); launchIcon.setAttribute('aria-hidden', 'true');
  const iconUse = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  iconUse.setAttribute('href', '/assets/icons.svg#sliders-horizontal'); launchIcon.append(iconUse);
  const launchLabel = node('span', 'Engine V2'); launch.replaceChildren(launchIcon, launchLabel);
  scope.append(launch);
  const notice = button('', () => openPanel(notice), 'engine-v2-notice');
  notice.id = 'engine-v2-notice'; notice.hidden = true; notice.setAttribute('aria-haspopup', 'dialog');
  composerStatus.insertAdjacentElement('afterend', notice);

  const dialog = node('dialog', undefined, 'workspace-dialog engine-v2-dialog');
  dialog.id = 'engine-v2-dialog'; dialog.setAttribute('aria-labelledby', 'engine-v2-heading');
  dialog.hidden = true;
  const title = node('h2', 'Engine V2'); title.id = 'engine-v2-heading';
  const scopeLabel = node('p');
  const titleBlock = node('div'); titleBlock.append(title, scopeLabel);
  const close = button('Close', () => dialog.close());
  const header = node('div', undefined, 'dialog-heading'); header.append(titleBlock, close);
  const opt = node('input'); opt.id = 'engine-v2-opt-in'; opt.type = 'checkbox';
  const optText = node('span');
  optText.append(node('strong', 'Use Engine V2 for new runs'), node('small', 'Off by default. Applies to future chats and analysis runs in this workspace until you turn it off or leave the workspace. Existing runs keep their engine.'));
  const optLabel = node('label', undefined, 'engine-v2-option'); optLabel.append(opt, optText);
  opt.onchange = () => {
    optedIn = available && projectReady() && opt.checked && projectId() === activeProject ? activeProject : null;
    updateVisibility();
  };
  const refreshButton = button('Refresh', () => reloadPanel());
  const refreshLine = node('div', undefined, 'engine-v2-toolbar');
  const feedback = node('p', '', 'engine-v2-feedback'); feedback.setAttribute('role', 'status');
  const failure = node('p', '', 'engine-v2-error'); failure.setAttribute('role', 'alert'); failure.tabIndex = -1;
  refreshLine.append(refreshButton, feedback);

  const section = (heading, id, text) => {
    const out = node('section', undefined, 'engine-v2-section');
    const h = node('h3', heading); h.id = id; out.setAttribute('aria-labelledby', h.id);
    const content = node('div');
    out.append(h, node('p', text), content); return [out, content];
  };
  const [approvalSection, approvalList] = section('Operation approvals', 'engine-v2-approvals-title',
    'Review the exact arguments and operation digest. Approving one operation does not approve future operations.');
  const [catalogSection, catalogList] = section('Project tool catalog', 'engine-v2-catalog-title',
    'Discovery does not grant access. Review each tool for this project. Tools requiring approval also require a separate decision for each operation.');
  const diagnostics = node('details', undefined, 'engine-v2-disclosure');
  const diagnosticsSummary = node('summary', 'Discovery diagnostics'); const diagnosticsList = node('div');
  diagnostics.append(diagnosticsSummary, diagnosticsList); catalogSection.append(diagnostics);
  const [migrationSection, migrationList] = section('V1 migration preview', 'engine-v2-migration-title',
    'Read-only dry run. Nothing is copied or granted; even matching V1 tools need explicit V2 review.');
  dialog.append(header, optLabel, refreshLine, failure, approvalSection, catalogSection, migrationSection);
  document.body.append(dialog);
  dialog.addEventListener('cancel', event => { if (actionBusy) event.preventDefault(); });
  dialog.addEventListener('close', () => {
    if (opener?.isConnected && !opener.hidden && opener.getClientRects().length) opener.focus();
    else if ($('sidebar-toggle') && available) $('sidebar-toggle').focus();
    opener = null;
  });

  function syncProject() {
    const pid = projectId();
    if (activeProject === pid) return;
    activeProject = pid; optedIn = null;
    // Epoch-bound UI: a late response from another workspace must not replace these lists.
    ++catalogSeq; ++approvalSeq; approvalFlight = false; lastApprovals = -Infinity;
    approvalSignature = ''; approvals = []; catalog = null; catalogLoading = false; approvalsError = '';
    feedback.textContent = ''; failure.textContent = '';
    renderApprovals(); renderCatalog(); updateVisibility();
    if (dialog.open && pid && available) loadCatalog();
  }
  function isAwaiting(row) { return row.state === 'pending' && row.run_state === 'awaiting_approval'; }
  function pendingCount() { return approvals.filter(isAwaiting).length; }
  function updateVisibility() {
    const count = pendingCount();
    launch.hidden = !available; launch.disabled = !projectReady() || actionBusy;
    launchLabel.textContent = 'Engine V2' + (count ? ' · ' + count + ' pending' : '');
    dialog.hidden = !available;
    // The composer entry remains usable while generation is busy: the run may require approval.
    notice.hidden = !available || (!count && (!optedIn || optedIn !== activeProject) && !approvalsError);
    notice.textContent = count ? `Engine V2 · Review ${count} pending operation${count === 1 ? '' : 's'}` :
      approvalsError ? 'Engine V2 · Check operation approvals' : 'Engine V2 · On for new runs';
    notice.classList.toggle('has-pending', count > 0 || !!approvalsError);
    notice.disabled = !projectReady() || actionBusy;
    opt.checked = available && !!activeProject && optedIn === activeProject;
    opt.disabled = !available || !projectReady() || actionBusy;
    scopeLabel.textContent = 'Workspace: ' + (project()?.name || activeProject || 'Loading…');
    refreshButton.disabled = !available || !projectReady() || actionBusy || catalogLoading;
    close.disabled = actionBusy;
    dialog.querySelectorAll('button[data-engine-action]').forEach(el => { el.disabled = actionBusy || el.dataset.valid !== 'true'; });
    if (!available && dialog.open) dialog.close();
  }
  function setAvailable(value) {
    if (value !== available) {
      available = value;
      if (!value) {
        optedIn = null; ++catalogSeq; ++approvalSeq;
        catalog = null; approvalSignature = ''; approvals = []; approvalsError = '';
        catalogLoading = false; approvalFlight = false; lastApprovals = -Infinity;
        renderApprovals(); renderCatalog();
      }
    }
    updateVisibility();
  }
  async function checkStatus(force = false) {
    if (statusPromise) return statusPromise;
    if (!force && Date.now() - lastStatus < 15000) return available;
    lastStatus = Date.now();
    statusPromise = (async () => {
      try {
        const value = await json('/api/engine-v2/status');
        setAvailable(value?.enabled === true && value?.available === true);
      } catch { setAvailable(false); }
      return available;
    })();
    try { return await statusPromise; }
    finally { statusPromise = null; }
  }
  async function openPanel(trigger) {
    syncProject();
    if (!available || !projectReady() || actionBusy) return;
    // Explicit revalidation avoids presenting cached tools when the operator disables V2.
    if (!await checkStatus(true) || !projectReady()) return;
    syncProject(); opener = trigger;
    if ($('navigation-dialog')?.open) $('navigation-dialog').close();
    if (!dialog.open) dialog.showModal();
    await reloadPanel();
  }
  function showError(message) {
    failure.textContent = message; if (dialog.open) failure.focus();
  }
  async function reloadPanel() {
    if (actionBusy || !available) return;
    failure.textContent = ''; feedback.textContent = 'Refreshing…';
    const pid = activeProject;
    await Promise.all([loadCatalog(), loadApprovals(true)]);
    if (pid === activeProject && available) feedback.textContent = failure.textContent || approvalsError ? 'Refresh incomplete.' : 'Project tools and approvals refreshed.';
  }
  function facts(pairs) {
    const out = node('dl', undefined, 'engine-v2-facts');
    for (const [label, value] of pairs) {
      out.append(node('dt', label), node('dd', value === null || value === undefined ? '—' : String(value)));
    }
    return out;
  }
  function format(value) {
    try { return JSON.stringify(value, null, 2) ?? 'Unavailable'; } catch { return 'Unavailable'; }
  }
  function jsonBlock(text, label) {
    const pre = node('pre', text, 'engine-v2-json');
    pre.tabIndex = 0; pre.setAttribute('role', 'region'); pre.setAttribute('aria-label', label);
    return pre;
  }
  function action(text, valid, handler, cls) {
    const el = button(text, handler, cls); el.dataset.engineAction = 'true';
    el.dataset.valid = String(valid); el.disabled = !valid || actionBusy; return el;
  }
  function readable(value) { return known(value) ? value.replaceAll('_', ' ') : 'Unavailable'; }
  function listOf(value) { return Array.isArray(value) ? value : []; }
  function card(heading, sub, state) {
    const out = node('article', undefined, 'engine-v2-card');
    const top = node('div', undefined, 'engine-v2-card-head'); const name = node('div');
    name.append(node('h4', heading), node('p', sub, 'engine-v2-subtitle'));
    const status = node('span', readable(state), 'engine-v2-state');
    status.dataset.state = state;
    top.append(name, status); out.append(top); return out;
  }
  function validReview(row) {
    return known(row.server_id) && known(row.tool_name) && validDigest(row.schema_digest) &&
      known(row.connector_revision) && ['read', 'approval_required'].includes(row.risk) &&
      (row.grant_revision === null || known(row.grant_revision)) && !!row.input_schema &&
      typeof row.input_schema === 'object' && row.input_schema.type === 'object';
  }
  function renderCatalog() {
    catalogList.replaceChildren(); diagnosticsList.replaceChildren(); migrationList.replaceChildren();
    if (catalogLoading) catalogList.append(node('p', 'Loading verified catalog…'));
    if (!catalog) {
      if (!catalogLoading) catalogList.append(node('p', 'Catalog not loaded. Refresh to view project tools.'));
      diagnosticsSummary.textContent = 'Discovery diagnostics'; diagnostics.hidden = true;
      migrationList.append(node('p', 'Refresh to load the migration preview.')); return;
    }
    const rows = listOf(catalog.tools);
    if (!rows.length) catalogList.append(node('p', 'No tools in the verified catalog for this project.'));
    for (const row of rows) {
      if (!row || typeof row !== 'object') continue;
      const status = row.status;
      const item = card(row.tool_name || 'Unnamed tool', row.server_id || 'Unknown connector', status);
      item.append(node('p', row.description || 'No tool description supplied.'));
      const risk = row.risk === 'read' ? 'Read-only' : row.risk === 'approval_required' ? 'Requires operation approval' : 'Unknown · cannot grant';
      item.append(node('p', risk, 'engine-v2-risk'));
      const details = node('details', undefined, 'engine-v2-disclosure');
      details.append(node('summary', 'Review exact tool details'), facts([
        ['Server ID', row.server_id], ['Tool name', row.tool_name], ['Schema SHA-256', row.schema_digest],
        ['Connector revision', row.connector_revision], ['Grant revision', row.grant_revision], ['Risk', row.risk]
      ]));
      if (row.input_schema && typeof row.input_schema === 'object') {
        details.append(node('p', 'Input schema'), jsonBlock(format(row.input_schema), 'Exact tool input schema'));
      }
      const active = status === 'reviewed';
      const reviewable = ['unreviewed', 'review_required', 'revoked'].includes(status) && !!row.input_schema;
      const revocable = (active || ['review_required', 'unavailable'].includes(status)) && known(row.grant_revision);
      const actions = node('div', undefined, 'engine-v2-actions');
      if (reviewable) actions.append(action(row.risk === 'read' ? 'Grant reviewed read access' : 'Grant subject to operation approval', validReview(row) && !catalogLoading,
        () => reviewTool(row, 'review'), 'engine-v2-primary'));
      if (revocable) actions.append(action('Revoke grant', known(row.server_id) && known(row.tool_name) && !catalogLoading,
        () => reviewTool(row, 'revoke')));
      details.append(actions); item.append(details); catalogList.append(item);
    }
    const diag = listOf(catalog.diagnostics);
    diagnostics.hidden = false; diagnosticsSummary.textContent = `Discovery diagnostics · ${diag.length}`;
    if (!diag.length) diagnosticsList.append(node('p', 'No diagnostics reported.'));
    else {
      const ul = node('ul', undefined, 'engine-v2-diagnostics');
      for (const d of diag) ul.append(node('li', typeof d === 'object' && d !== null ? [d.server_id, d.name || d.tool_name, d.reason].filter(Boolean).join(' · ') || format(d) : String(d)));
      diagnosticsList.append(ul);
    }
    const items = listOf(catalog.migration);
    if (!items.length) migrationList.append(node('p', diag.some(d => d?.server_id === 'migration') ?
      'Migration preview could not be verified. See discovery diagnostics.' : 'No V1 grants to review in the migration preview.'));
    for (const row of items) {
      if (!row || typeof row !== 'object') continue;
      const item = card(row.tool_name || row.legacy_key || 'Legacy grant', row.server_id || 'Unmapped connector', row.status);
      item.append(node('p', row.reason || 'No equivalence identified.'), facts([
        ['V1 grant', row.legacy_key], ['V2 schema SHA-256', row.schema_digest]
      ])); migrationList.append(item);
    }
  }
  async function loadCatalog() {
    const pid = activeProject;
    if (!available || !pid || !projectReady()) return;
    const own = ++catalogSeq; catalogLoading = true; catalog = null; renderCatalog(); updateVisibility();
    try {
      const result = await json(query('catalog', pid));
      if (own !== catalogSeq || pid !== projectId() || !available) return;
      if (!result || !Array.isArray(result.tools)) throw Error('Invalid catalog response.');
      catalog = result;
    } catch (error) {
      if (own === catalogSeq && pid === projectId() && available) showError('Catalog unavailable: ' + error.message);
    } finally {
      if (own === catalogSeq) { catalogLoading = false; renderCatalog(); updateVisibility(); }
    }
  }
  async function reviewTool(row, operation) {
    const pid = activeProject;
    if (!available || actionBusy || catalogLoading || pid !== projectId() || !catalog?.tools.includes(row)) return;
    if (operation === 'review' && !validReview(row)) return;
    if (operation === 'revoke' && !known(row.grant_revision)) return;
    const scopeText = `${project()?.name || pid}\n${row.server_id} / ${row.tool_name}`;
    const message = operation === 'revoke' ? `Revoke this project's Engine V2 grant?\n${scopeText}\nGrant revision: ${row.grant_revision}` :
      `Grant this reviewed tool to the project?\n${scopeText}\nRisk: ${row.risk}\nSchema SHA-256: ${row.schema_digest}\nConnector revision: ${row.connector_revision}`;
    if (!window.confirm(message)) return;
    await mutate(pid, 'review', {
      project_id:pid, server_id:row.server_id, tool_name:row.tool_name, schema_digest:row.schema_digest ?? null,
      connector_revision:row.connector_revision ?? null, expected_risk:row.risk ?? null,
      expected_revision:row.grant_revision ?? null, action:operation
    }, operation === 'revoke' ? 'Grant revoked.' : 'Project review saved.');
  }
  function exactArguments(row) {
    if (known(row.arguments_json)) return row.arguments_json;
    // Older payloads can still be displayed, but only a server-provided exact
    // JSON string is eligible for approval (JS numbers may round on parse).
    return row.arguments && typeof row.arguments === 'object' ? format(row.arguments) : 'Exact arguments unavailable.';
  }
  function renderApprovals() {
    approvalList.replaceChildren();
    if (approvalsError) { approvalList.append(node('p', approvalsError, 'engine-v2-error')); return; }
    if (!approvals.length) {
      approvalList.append(node('p', approvalSignature ? 'No operation approvals returned for this workspace.' : 'Operation approvals have not been verified yet. Refresh to check.'));
      return;
    }
    for (const row of approvals) {
      const item = card(row.tool_name || 'Unknown tool', row.server_id || 'Unknown connector', row.state);
      item.append(facts([
        ['Project ID', row.project_id], ['Run ID', row.run_id], ['Run state', readable(row.run_state)], ['Operation ID', row.operation_id],
        ['Schema SHA-256', row.schema_digest], ['Connector revision', row.connector_revision], ['Grant revision', row.grant_revision],
        ['Arguments SHA-256', row.arguments_digest], ['Full operation SHA-256', row.digest]
      ]));
      item.append(node('p', 'Exact operation arguments', 'engine-v2-risk'), jsonBlock(exactArguments(row), 'Exact operation arguments'));
      if (isAwaiting(row)) {
        const valid = row.project_id === activeProject && known(row.server_id) && known(row.tool_name) && known(row.run_id) && known(row.operation_id) && validDigest(row.digest);
        const canApprove = valid && known(row.arguments_json) && validDigest(row.arguments_digest) && validDigest(row.schema_digest) && known(row.connector_revision) && known(row.grant_revision);
        if (!canApprove) item.append(node('p', 'Exact review data is incomplete; approval is disabled. Refresh before deciding.', 'engine-v2-error'));
        const actions = node('div', undefined, 'engine-v2-actions');
        actions.append(action('Reject operation', valid, () => decide(row, false)), action('Approve exact operation', canApprove, () => decide(row, true), 'engine-v2-primary'));
        item.append(actions);
      } else if (row.state === 'pending') item.append(node('p', 'This run is not currently awaiting approval. No decision can be made here.'));
      else if (row.state === 'unknown') item.append(node('p', 'External outcome unknown. Inspect the service before retrying.', 'engine-v2-error'));
      approvalList.append(item);
    }
  }
  async function loadApprovals(force = false) {
    const pid = activeProject;
    if (!available || !pid || !projectReady() || (!force && (approvalFlight || Date.now() - lastApprovals < 3000))) return;
    const own = ++approvalSeq; approvalFlight = true; lastApprovals = Date.now();
    try {
      const result = await json(query('approvals', pid));
      if (own !== approvalSeq || pid !== projectId() || !available) return;
      if (!result || !Array.isArray(result.approvals)) throw Error('Invalid approvals response.');
      const next = result.approvals.filter(row => row && typeof row === 'object' && row.project_id === pid);
      const signature = JSON.stringify(next);
      if (signature !== approvalSignature || approvalsError) {
        approvals = next; approvalsError = ''; approvalSignature = signature; renderApprovals(); updateVisibility();
      }
    } catch (error) {
      if (own === approvalSeq && pid === projectId() && available) {
        approvalsError = 'Cannot verify operation approvals: ' + error.message;
        approvals = []; approvalSignature = ''; renderApprovals(); updateVisibility();
      }
    } finally { if (own === approvalSeq) approvalFlight = false; }
  }
  async function decide(row, approved) {
    const pid = activeProject;
    if (!available || actionBusy || pid !== projectId() || row.project_id !== pid || !approvals.includes(row) || !isAwaiting(row) || !validDigest(row.digest)) return;
    if (approved && !known(row.arguments_json)) return;
    if (!window.confirm(`${approved ? 'Approve' : 'Reject'} this exact operation?\n${row.server_id} / ${row.tool_name}\nRun: ${row.run_id}\nOperation: ${row.operation_id}\nFull SHA-256: ${row.digest}`)) return;
    await mutate(pid, 'approvals/' + encodeURIComponent(row.run_id) + '/' + encodeURIComponent(row.operation_id) + '/decision', {
      project_id:pid, digest:row.digest, approved
    }, approved ? 'Exact operation approved. Execution outcome will be reported separately.' : 'Operation rejected.');
  }
  async function mutate(pid, path, body, message) {
    if (actionBusy || !available || pid !== projectId()) return;
    actionBusy = true; failure.textContent = ''; feedback.textContent = 'Saving decision…'; updateVisibility();
    try {
      await post(path, body);
      if (pid !== projectId() || !available) return;
      feedback.textContent = message;
    } catch (error) {
      if (pid === projectId() && available) {
        feedback.textContent = 'Action was not confirmed.';
        showError(error.message + ' Review the refreshed state before retrying.');
      }
    } finally {
      if (pid === projectId() && available) {
        // Never retry a write automatically, including after transport failures.
        await Promise.all([loadCatalog(), loadApprovals(true)]);
      }
      actionBusy = false; updateVisibility();
      if (dialog.open && pid === projectId()) {
        if (failure.textContent) failure.focus(); else refreshButton.focus();
      }
    }
  }
  async function refresh() {
    syncProject();
    if (document.hidden) return;
    if (!await checkStatus()) return;
    syncProject(); updateVisibility();
    if (!actionBusy) await loadApprovals();
  }
  globalThis.CrewEngineV2 = {
    engine: () => available && projectReady() && !!activeProject && projectId() === activeProject && optedIn === activeProject ? 'v2' : null,
    refresh
  };
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  window.addEventListener('online', refresh);
  setInterval(refresh, 4000);
  refresh();
})();
