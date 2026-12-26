/* Project connector reviews and exact per-operation approvals. Server data stays text. */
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

  let available = false, engineState = 'checking', activeProject = null, actionBusy = false;
  let statusPromise = null, lastStatus = -Infinity, catalogSeq = 0, approvalSeq = 0;
  let lastApprovals = -Infinity, approvalFlight = false, approvalSignature = '';
  let approvals = [], catalog = null, catalogLoading = false, approvalsError = '';
  let opener = null;

  const notice = button('', () => openPanel(notice), 'engine-v2-notice');
  notice.id = 'engine-v2-notice'; notice.hidden = true; notice.setAttribute('aria-haspopup', 'dialog');
  composerStatus.insertAdjacentElement('afterend', notice);

  const dialog = node('dialog', undefined, 'workspace-dialog engine-v2-dialog');
  dialog.id = 'engine-v2-dialog'; dialog.setAttribute('aria-labelledby', 'engine-v2-heading');
  dialog.hidden = true;
  const title = node('h2', 'Operation approvals'); title.id = 'engine-v2-heading';
  const scopeLabel = node('p');
  const titleBlock = node('div'); titleBlock.append(title, scopeLabel);
  const close = button('Close', () => dialog.close());
  const header = node('div', undefined, 'dialog-heading'); header.append(titleBlock, close);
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
  const catalogList = $('connector-reviews');
  const diagnosticsList = $('connector-diagnostics');
  dialog.append(header, refreshLine, failure, approvalSection);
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
    activeProject = pid;
    // Epoch-bound UI: a late response from another workspace must not replace these lists.
    ++catalogSeq; ++approvalSeq; approvalFlight = false; lastApprovals = -Infinity;
    approvalSignature = ''; approvals = []; catalog = null; catalogLoading = false; approvalsError = '';
    feedback.textContent = ''; failure.textContent = '';
    renderApprovals(); renderCatalog(); updateVisibility();
    if ($('plugin-dialog').open && pid && available) loadCatalog();
  }
  function isAwaiting(row) { return row.state === 'pending' && row.run_state === 'awaiting_approval'; }
  function pendingCount() { return approvals.filter(isAwaiting).length; }
  function updateVisibility() {
    const count = pendingCount();
    const awaiting = composerStatus.textContent.startsWith('Waiting for your approval');
    $('engine-status').textContent = engineState === 'ready' ? 'Engine V2' :
      engineState === 'disabled' ? 'Compatibility mode' : engineState === 'checking' ? 'Checking engine…' : 'Engine unavailable';
    const retry=$('retry-engine');
    if(retry)retry.hidden=!['unknown','unavailable'].includes(engineState);
    dialog.hidden = !available;
    // Available even while generation is busy: a run may need user approval.
    notice.hidden = !available || (!count && !approvalsError && !awaiting);
    notice.textContent = count ? `Review ${count} pending operation${count === 1 ? '' : 's'}` : 'Check operation approvals';
    notice.classList.toggle('has-pending', count > 0 || !!approvalsError || awaiting);
    notice.disabled = !projectReady() || actionBusy;
    scopeLabel.textContent = 'Workspace: ' + (project()?.name || activeProject || 'Loading…');
    refreshButton.disabled = !available || !projectReady() || actionBusy || catalogLoading;
    close.disabled = actionBusy;
    document.querySelectorAll('button[data-engine-action]').forEach(el => { el.disabled = actionBusy || globalThis.CrewWorkspace?.mutating || el.dataset.valid !== 'true'; });
    if (!available && dialog.open) dialog.close();
  }
  function setAvailable(value) {
    if (value !== available) {
      available = value;
      if (!value) {
        ++catalogSeq; ++approvalSeq;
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
        const value = await json('/api/engine-v2/status',{signal:AbortSignal.timeout(6000)});
        if(value?.enabled===false)engineState='disabled';
        else if(value?.enabled===true && value?.available===true)engineState='ready';
        else if(value?.enabled===true && value?.available===false)engineState='unavailable';
        else engineState='unknown';
        setAvailable(engineState==='ready');
      } catch { engineState='unknown';setAvailable(false); }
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
    if (dialog.open) { failure.textContent = message; failure.focus(); } else if ($('plugin-dialog').open) $('plugin-error').textContent = message;
  }
  async function reloadPanel() {
    if (actionBusy || !available) return;
    failure.textContent = ''; feedback.textContent = 'Refreshing…';
    const pid = activeProject;
    await loadApprovals(true);
    if (pid === activeProject && available) feedback.textContent = failure.textContent || approvalsError ? 'Refresh incomplete.' : '';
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
    const visiblyExact=String(text).replace(/[\u202a-\u202e\u2066-\u2069\u200b-\u200f\ufeff]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
    const pre = node('pre', visiblyExact, 'engine-v2-json');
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
  const skillFilter = $('skill-filter');
  const skillInventory = $('skill-inventory');
  const skillMetrics = $('skill-metrics');
  const skillStatus = {
    available:'General skill', reviewed:'Ready · reviewed tools', review_required:'Review required',
    unavailable:'Connection unavailable', not_connected:'Not connected', unbound:'Awaiting provisioning',
    pin_mismatch:'Skill update required'
  };
  const skillTitle = name => name.replace(/-/g,' ').replace(/\b\w/g,c=>c.toUpperCase());
  function renderSkills() {
    if (!skillInventory || !skillMetrics) return;
    skillInventory.replaceChildren(); skillMetrics.replaceChildren();
    if (!$('plugin-dialog').open) return;
    if (catalogLoading) { skillInventory.append(node('p','Checking skills and tool access…')); return; }
    if (!catalog || catalog.skill_inventory_error || !Array.isArray(catalog.skills)) {
      skillInventory.append(node('p','Skill inventory unavailable. Reopen Skills & Tools to retry.'));
      return;
    }
    const rows = catalog.skills.filter(s=>s && known(s.name) && known(s.version));
    const liveIds = new Set(listOf(catalog.tools).filter(t=>t?.live === true && known(t.server_id)).map(t=>t.server_id));
    const reviewedTools = listOf(catalog.tools).filter(t=>t?.live === true && t.status==='reviewed').length;
    for (const [label,value] of [['Installed skills',rows.length],['Live connections',liveIds.size],['Reviewed tools',reviewedTools]]) {
      const metric=node('div',undefined,'skill-metric');
      metric.append(node('strong',String(value)),node('span',label)); skillMetrics.append(metric);
    }
    const query=(skillFilter?.value || '').trim().toLowerCase();
    let shown=0;
    for (const skill of rows) {
      const connections=listOf(skill.connections);
      const tools=connections.flatMap(c=>listOf(c.tools));
      const title=skillTitle(skill.name);
      if (query && ![title,skill.name,skill.description,skillStatus[skill.status],...tools.map(t=>t.name)].join(' ').toLowerCase().includes(query)) continue;
      shown++;
      const card=node('details',undefined,'skill-card');
      const summary=node('summary',undefined,'skill-summary');
      const identity=node('div',undefined,'skill-identity');
      identity.append(node('strong',title),node('span','v'+skill.version));
      const badge=node('span',skillStatus[skill.status] || 'Status unknown','skill-status');
      badge.dataset.state=skill.status || '';
      summary.append(identity,badge); card.append(summary);
      const body=node('div',undefined,'skill-body');
      body.append(node('p',skill.description || ''));
      if (skill.kind==='mcp') {
        const count=tools.filter(t=>t.status==='reviewed').length;
        if(tools.length) body.append(node('p',count+' of '+tools.length+' available tools reviewed','connector-count'));
        else if(skill.expected_tools) body.append(node('p',skill.expected_tools+' catalogued tools · no current tool access','connector-count'));
        if(skill.setup_hint && !connections.some(c=>c.live)) body.append(node('p',skill.setup_hint,'connector-count'));
        for (const connection of connections) {
          const items=listOf(connection.tools);
          const group=node('div',undefined,'skill-tool-group');
          group.append(node('strong',connection.live ? 'Current tool access' : 'Connector offline'));
          const ul=node('ul');
          for (const tool of items) {
            const li=node('li'); li.append(node('span',tool.name),node('span',tool.status.replace(/_/g,' ')));
            ul.append(li);
          }
          if(items.length)group.append(ul);
          body.append(group);
        }
        const action=button(connections.length?'Manage connection':'Connect a tool',()=>{
          const target=connections.length ? [...document.querySelectorAll('[data-server-id]')].find(el=>el.dataset.serverId===connections[0].server_id) || $('connections-heading') : $('mcp-add');
          if(!target)return;
          if(target.tagName==='DETAILS')target.open=true;
          if(!connections.length && skill.setup_endpoint) {
            const endpoint=$('mcp-endpoint'), token=$('mcp-token');
            if(endpoint && !endpoint.value && !token?.value) endpoint.value=skill.setup_endpoint;
          }
          target.scrollIntoView({block:'start'});
          const focus=target.querySelector('summary,button,input');
          if(focus) focus.focus({preventScroll:true});
        });
        if(skill.status!=='unbound' && skill.status!=='pin_mismatch') body.append(action);
      }
      card.append(body);skillInventory.append(card);
    }
    if (!shown) skillInventory.append(node('p',query?'No matching skills.':'No skills enabled for this project.'));
  }
  skillFilter?.addEventListener('input',renderSkills);

  function renderCatalog() {
    const cards = [...document.querySelectorAll('[data-server-id]')];
    for (const card of cards) card.querySelector('.connector-review')?.replaceChildren();
    catalogList.replaceChildren(); diagnosticsList.replaceChildren();
    renderSkills();
    if (!$('plugin-dialog').open) return;
    if (catalogLoading) catalogList.append(node('p', 'Checking connector permissions…'));
    if (!catalog) {
      if (!catalogLoading) catalogList.append(node('p', available ? 'Permissions unavailable. Reopen Skills & Tools to retry.' : 'Connector permissions unavailable until Engine V2 is ready.'));
      return;
    }
    const groups = new Map();
    for (const row of listOf(catalog.tools)) {
      if (!row || typeof row !== 'object' || !known(row.server_id)) continue;
      if (!groups.has(row.server_id)) groups.set(row.server_id, []);
      groups.get(row.server_id).push(row);
    }
    for (const [serverId, rows] of groups) {
      // Only verified catalog entries are reviewed; never derive permissions
      // from unverified discovery output. Unknown connectors stay in diagnostics.
      const container = cards.find(el => el.dataset.serverId === serverId)?.querySelector('.connector-review');
      if (!container) {
        // A verified operator-provisioned connector may not use the direct
        // connection API. Unavailable/stale records remain diagnostic only.
        if(!rows.some(row=>validReview(row) && row.status!=='unavailable')){
          diagnosticsList.append(node('p',serverId+' · connector unavailable.'));
          continue;
        }
        const card=node('section',undefined,'connector-card');
        card.append(node('h4',serverId),node('p','Configured connector'));
        const review=node('div',undefined,'connector-review');card.append(review);catalogList.append(card);
        renderConnector(review,serverId,rows);
      }else renderConnector(container, serverId, rows);
    }
    for (const card of cards) {
      const container = card.querySelector('.connector-review');
      if (container && !container.children.length) container.append(node('p','No verified tools available for this connection.'));
    }
    const diag = listOf(catalog.diagnostics).filter(row=>row?.server_id!=='migration');
    if (diag.length) {
      const ul = node('ul', undefined, 'engine-v2-diagnostics');
      for (const d of diag) ul.append(node('li', typeof d === 'object' && d !== null ? [d.server_id, d.name || d.tool_name, d.reason].filter(Boolean).join(' · ') || format(d) : String(d)));
      diagnosticsList.append(ul);
    }
    if (!diagnosticsList.children.length) diagnosticsList.append(node('p','No connector diagnostics reported.'));
  }
  function renderConnector(container, serverId, rows) {
    const reviewed=rows.filter(row=>row.status==='reviewed').length;
    const availableRows=new Set(rows.filter(row=>['unreviewed','review_required','revoked'].includes(row.status) && validReview(row)));
    container.append(node('p', `${reviewed} of ${rows.length} tools reviewed`, 'connector-count'));
    const details=node('details',undefined,'engine-v2-disclosure');
    details.append(node('summary',availableRows.size ? `Review tools · ${availableRows.size} need review` : 'Manage tool access'));
    const checks=[];
    for (const row of rows) {
      const item=card(row.tool_name || 'Unnamed tool', row.risk === 'read' ? 'Read-only' : row.risk === 'approval_required' ? 'Approval for every operation' : 'Unknown risk · cannot grant', row.status);
      if (row.description) item.append(node('p', row.description));
      if (availableRows.has(row)) {
        const label=node('label',undefined,'connector-checkbox'), check=node('input');check.type='checkbox';
        check.setAttribute('aria-label','Select '+row.tool_name+' for review');
        label.append(check,node('span','Grant this tool'));checks.push({row,check});item.append(label);
        check.onchange=()=>updateBatch();
      }
      const advanced=node('details',undefined,'engine-v2-disclosure');
      const advancedSummary=node('summary','Exact schema and revisions');
      advanced.append(advancedSummary);
      // The catalog can contain hundreds of large schemas. Keep the exact
      // advanced data available on demand, not serialized/rendered in every
      // closed disclosure. Native details preserves keyboard and focus behavior.
      advanced.addEventListener('toggle',()=>{
        if(advanced.open){
          if(advanced.children.length>1)return;
          const fragment=document.createDocumentFragment();
          fragment.append(facts([
            ['Exact tool alias',row.tool_alias],['Schema SHA-256',row.schema_digest],['Connector revision',row.connector_revision],['Grant revision',row.grant_revision],['Risk',row.risk]
          ]));
          if(row.input_schema && typeof row.input_schema==='object')fragment.append(jsonBlock(format(row.input_schema),'Exact tool input schema'));
          advanced.append(fragment);
        }else{
          while(advanced.lastElementChild!==advancedSummary)advanced.lastElementChild.remove();
        }
      });
      item.append(advanced);
      if (['reviewed','review_required','unavailable'].includes(row.status) && known(row.grant_revision))
        item.append(action('Revoke access',true,()=>reviewTool(row,'revoke')));
      details.append(item);
    }
    const batch=action('Review selected tools',false,()=>reviewBatch(serverId, checks.filter(x=>x.check.checked).map(x=>x.row)), 'primary');
    const selectAll=button('Select all reviewable tools',()=>{
      for(const {check} of checks)check.checked=true;
      updateBatch();
    });
    function updateBatch(){
      const n=checks.filter(x=>x.check.checked).length;
      batch.dataset.valid=String(n>0);
      batch.disabled=n===0 || actionBusy || catalogLoading;
      batch.textContent=n ? `Review ${n} selected tool${n===1?'':'s'}` : 'Review selected tools';
    }
    if(checks.length){
      const actions=node('div',undefined,'tool-actions');actions.append(selectAll,batch);details.append(actions);
    }
    container.append(details);
  }
  async function reviewBatch(serverId,rows) {
    const pid=activeProject;
    if(!available || actionBusy || globalThis.CrewWorkspace?.mutating || catalogLoading || pid!==projectId() || !rows.length ||
      rows.some(row=>row.server_id!==serverId || !catalog?.tools.includes(row) || !validReview(row)))return;
    const names=rows.map(row=>`${row.tool_name} — ${row.risk==='read'?'read-only':'each operation requires approval'}`);
    if(!confirm(`Grant these selected tools to ${project()?.name || pid}?
${names.join('\n')}`))return;
    await mutate(pid,'review-connector',{
      project_id:pid,server_id:serverId,tools:rows.map(row=>({
        tool_name:row.tool_name,schema_digest:row.schema_digest,connector_revision:row.connector_revision,
        expected_risk:row.risk,expected_revision:row.grant_revision??null
      }))
    },'Tool access reviewed.');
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
    if (!available || actionBusy || globalThis.CrewWorkspace?.mutating || catalogLoading || pid !== projectId() || !catalog?.tools.includes(row)) return;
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
    for (const row of [...approvals].sort((a,b)=>Number(isAwaiting(b))-Number(isAwaiting(a)))) {
      const item = card(row.tool_name || 'Unknown tool', row.server_id || 'Unknown connector', row.state === 'completed' && known(row.execution_status) ? row.execution_status : row.state);
      if (row.state === 'completed') {
        if (row.execution_status === 'provider_error') item.append(node('p', row.provider_error || 'Provider returned an error.', 'engine-v2-error'));
        else if (row.execution_status === 'provider_acknowledged' || !known(row.execution_status) || ['job_queued','job_pending','job_running','job_starting','job_in_progress','job_initializing'].includes(row.execution_status))
          item.append(node('p', 'Approval and dispatch completed. Terminal job outcome must be verified separately in tool activity.', 'engine-v2-subtitle'));
        else item.append(node('p', 'Approval completed; the displayed state is the provider receipt.', 'engine-v2-subtitle'));
      }
      item.append(node('p','Exact operation arguments','engine-v2-risk'),jsonBlock(exactArguments(row),'Exact operation arguments'));
      item.append(facts([['Operation SHA-256',row.digest]]));
      const record=node('details',undefined,'engine-v2-disclosure');
      record.append(node('summary','Operation identity and revisions'),facts([
        ['Project ID',row.project_id],['Run ID',row.run_id],['Run state',readable(row.run_state)],['Operation ID',row.operation_id],
        ['Schema SHA-256',row.schema_digest],['Connector revision',row.connector_revision],['Grant revision',row.grant_revision],['Arguments SHA-256',row.arguments_digest]
      ]));
      item.append(record);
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
    if (approved && (!known(row.arguments_json) || !validDigest(row.arguments_digest) || !validDigest(row.schema_digest) || !known(row.connector_revision) || !known(row.grant_revision))) return;
    if (!window.confirm(`${approved ? 'Approve' : 'Reject'} this exact operation?\n${row.server_id} / ${row.tool_name}\nRun: ${row.run_id}\nOperation: ${row.operation_id}\nFull SHA-256: ${row.digest}`)) return;
    await mutate(pid, 'approvals/' + encodeURIComponent(row.run_id) + '/' + encodeURIComponent(row.operation_id) + '/decision', {
      project_id:pid, digest:row.digest, approved
    }, approved ? 'Exact operation approved. Execution outcome will be reported separately.' : 'Operation rejected.');
  }
  async function mutate(pid, path, body, message) {
    if (actionBusy || globalThis.CrewWorkspace?.mutating || !available || pid !== projectId()) return;
    const toolDialog=$('plugin-dialog').open;
    if(toolDialog)globalThis.CrewWorkspace.setToolMutation(true);
    actionBusy = true; failure.textContent = ''; feedback.textContent = 'Saving decision…';
    if ($('plugin-dialog').open) $('plugin-error').textContent='Saving review…';
    updateVisibility();
    try {
      await post(path, body);
      if (pid !== projectId() || !available) return;
      feedback.textContent = message;
      if ($('plugin-dialog').open) $('plugin-error').textContent=message;
    } catch (error) {
      if (pid === projectId() && available) {
        feedback.textContent = 'Action was not confirmed.';
        showError(error.message + ' Review the refreshed state before retrying.');
      }
    } finally {
      if (pid === projectId() && available) {
        // Never retry a write automatically, including after transport failures.
        await Promise.all([$('plugin-dialog').open ? loadCatalog() : Promise.resolve(), loadApprovals(true)]);
      }
      actionBusy = false;
      if(toolDialog)globalThis.CrewWorkspace.setToolMutation(false);
      updateVisibility();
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
    engine: () => available && projectReady() && projectId() === activeProject ? 'v2' : null,
    async prepare() {
      syncProject();
      await checkStatus(true);
      syncProject();
      if(this.engine()==='v2')return 'v2';
      if(engineState==='disabled')return 'graph';
      throw Error('Engine V2 is not ready. Your draft is kept; retry the engine connection.');
    },
    async retryStatus() {
      await checkStatus(true);
      syncProject();
      if(available)await loadApprovals(true);
      return engineState;
    },
    async refreshCatalog() { syncProject(); await checkStatus(true); syncProject(); await loadCatalog(); },
    renderConnectors: () => { renderCatalog(); updateVisibility(); }, refresh
  };
  new MutationObserver(updateVisibility).observe(composerStatus,{childList:true,subtree:true,characterData:true});
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  window.addEventListener('online', refresh);
  setInterval(refresh, 4000);
  refresh();
})();
