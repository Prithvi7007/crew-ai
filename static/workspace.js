/* Projects, plugin consent and durable run views. All supplied content stays text. */
(() => {
  const $ = id => document.getElementById(id), ui = globalThis.CrewChatUI;
  const node = (tag,text) => Object.assign(document.createElement(tag),text===undefined?{}:{textContent:text});
  let project = {id:'personal',settings:{plugins:['files','web','python']}}, projects = [], epoch = 0;
  let ready = false, busy = false, uploading = false, creating = false, selectedRun = null, runVersion = '';
  let mutating=false;
  let polling = false, submitKey = null, submittedBody = '', grantsPending = false;
  const drafts = new Map(), compared = new Set();
  const url = (path,id=project.id) => id==='personal' ? path : path+(path.includes('?')?'&':'?')+'project_id='+encodeURIComponent(id);
  const json = async (path,options) => (await ui.api(path,options)).json();
  const send = (method,body) => ({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const error = (id,e) => { $(id).textContent=e.message; };
  function controls() {
    for (const id of ['project-select','project-new','project-settings','plugins-open','runs-open','memory-open','background-run','output-tokens','generation-mode']) $(id).disabled=busy || uploading || mutating || !ready;
    ui.connectionControls();
  }
  function mutation(value){
    mutating=value;controls();
    for(const el of $('plugin-dialog').querySelectorAll('input,button'))el.disabled=value;
  }
  function settings() {
    return {project_id:project.id,context:Number($('context').value),output_tokens:Number($('output-tokens').value),
      think:$('think').checked,context_mode:project.settings.context_mode || 'strict',generation_mode:$('generation-mode')?.value || 'manual'};
  }
  function applyModel() {
    if (project.settings.model && [...$('model').options].some(o=>o.value===project.settings.model)) $('model').value=project.settings.model;
  }
  function renderProjects() {
    $('project-select').replaceChildren();
    for (const p of projects) { const option=node('option',p.name);option.value=p.id;$('project-select').append(option); }
    $('project-select').value=project.id;
  }
  async function listProjects() { projects=await json('/api/projects');renderProjects(); }
  async function switchProject(id) {
    if (busy || uploading) return;
    drafts.set(project.id,$('prompt').value);
    const next=projects.find(p=>p.id===id);if (!next) return;
    const wasReady=ready;const own=++epoch;selectedRun=null;runVersion='';compared.clear();project=next;$('project-select').value=id;globalThis.CrewShell?.projectChanged(project);
    ready=false;globalThis.CrewEngineV2?.refresh();controls();ui.reset();$('history-search').value='';$('prompt').value=drafts.get(id)||'';
    $('context').value=String(project.settings.context);$('output-tokens').value=String(project.settings.output_tokens);
    $('think').checked=project.settings.think;$('background-run').checked=false;applyModel();estimate();
    globalThis.CrewResearch.reset();
    try {
      await Promise.all([ui.history(),globalThis.CrewResearch.refresh(project.settings.file_ids)]);
      if (own!==epoch)return;
      ready=true;controls();if(wasReady)ui.status('');
      await recoverChat();
      await poll();
    } catch(e) { if (own===epoch) { ready=true;controls();ui.status(e.message); } }
  }
  $('project-select').onchange=()=>switchProject($('project-select').value);
  function editProject(create) {
    creating=create;$('project-heading').textContent=create?'Create project':'Project settings';
    $('project-name').value=create?'':project.name;$('project-instructions').value=create?'':project.instructions;
    $('context-mode').value=create?'strict':project.settings.context_mode;
    $('project-memory-mode').value=create?'auto':(project.settings.memory_mode||'auto');$('project-error').textContent='';
    $('project-remove').hidden=create || project.id==='personal';$('project-dialog').showModal();$('project-name').focus();
  }
  $('project-new').onclick=()=>editProject(true);$('project-settings').onclick=()=>editProject(false);
  $('project-form').onsubmit=async e=>{
    e.preventDefault();const form=e.currentTarget; if (form.dataset.pending==='true')return;
    form.dataset.pending='true';form.querySelectorAll('button').forEach(b=>{b.disabled=true;});
    try {
      let next=project;
      if (creating) next=await json('/api/projects',send('POST',{name:$('project-name').value.trim()}));
      const current=creating ? next.settings : {...project.settings,...settings(),model:$('model').value,file_ids:globalThis.CrewResearch.snapshot().file_ids};
      delete current.project_id;delete current.generation_mode;
      next=await json('/api/projects/'+encodeURIComponent(next.id),send('PATCH',{
        name:$('project-name').value.trim(),instructions:$('project-instructions').value,
        settings:{...current,context_mode:$('context-mode').value,memory_mode:$('project-memory-mode').value}}));
      await listProjects();$('project-dialog').close();
      if (creating) await switchProject(next.id);else {project=next;renderProjects();globalThis.CrewShell?.projectChanged(project);ui.status('Project settings saved for future runs');}
    } catch(e) { error('project-error',e); }
    finally {form.dataset.pending='false';form.querySelectorAll('button').forEach(b=>{b.disabled=false;});}
  };
  $('project-remove').onclick=async()=>{
    if (!confirm('Delete this project, its conversations, files and run history? This cannot be undone.'))return;
    try { await ui.api('/api/projects/'+encodeURIComponent(project.id),{method:'DELETE'});$('project-dialog').close();await listProjects();await switchProject('personal'); }
    catch(e) {error('project-error',e);}
  };
  document.querySelectorAll('[data-close]').forEach(b=>{b.onclick=()=>{if(mutating || $('project-form').dataset.pending==='true' || memoryBusy)return;$(b.dataset.close).close();};});
  $('plugin-dialog').addEventListener('cancel',e=>{if(mutating)e.preventDefault();});
  $('project-dialog').addEventListener('cancel',e=>{if($('project-form').dataset.pending==='true')e.preventDefault();});
  async function githubConnection(section, pid) {
    let status;
    try {status=await json(url('/api/github/status',pid));}
    catch(e){section.append(node('p','GitHub connection status unavailable.'));return;}
    if(project.id!==pid)return;
    if(!status.configured){section.append(node('p','GitHub App setup is required on the server.'));return;}
    const connectionStatus=node('p',status.connected ? 'Connected as '+status.account+' · '+status.repository_count+' repositories' : 'Not connected');
    connectionStatus.setAttribute('role','status');section.append(connectionStatus);
    if(!status.connected) section.append(node('p','First install the app on selected repositories using the link below, then connect from this browser.'));
    const manage=node('a','Install / manage repositories on GitHub');
    manage.href=status.install_url;manage.target='_blank';manage.rel='noopener noreferrer';section.append(manage);
    const connect=node('button',status.connected?'Reconnect GitHub':'Connect GitHub');connect.type='button';
    connect.onclick=async()=>{
      if(mutating)return;mutation(true);
      $('plugin-error').textContent='';connectionStatus.textContent='Opening GitHub authorization…';
      try {
        const data=await json(url('/api/github/connect',pid),{...send('POST',{}),signal:AbortSignal.timeout(15000)});
        const target=new URL(data.url);
        if(target.origin!=='https://github.com' || target.pathname!=='/login/oauth/authorize' || target.username || target.password)throw Error('Invalid GitHub authorization destination.');
        connectionStatus.textContent='Continue authorization on GitHub. Return here in the same browser.';
        window.location.assign(target.href);
      }catch(e){
        connectionStatus.textContent='Connection could not start. Try Connect GitHub again.';
        error('plugin-error',e);mutation(false);
      }
    };
    section.append(connect);
    if(status.connected){
      const disconnect=node('button','Disconnect GitHub');disconnect.type='button';
      disconnect.onclick=async()=>{
        if(mutating || !confirm('Disconnect this workspace from GitHub? Existing chat evidence is retained.'))return;
        mutation(true);
        try{await json(url('/api/github/disconnect',pid),send('POST',{}));await globalThis.CrewResearch.refresh();await renderPlugins();}
        catch(e){error('plugin-error',e);}finally{mutation(false);}
      };
      section.append(disconnect);
      const revoke=node('a','Revoke authorization in GitHub');revoke.href='https://github.com/settings/apps/authorizations';revoke.target='_blank';revoke.rel='noopener noreferrer';section.append(revoke);
    }
  }
  async function renderPlugins() {
    const catalog=await json(url('/api/plugins',project.id));$('plugin-list').replaceChildren();
    for(const key of project.settings.plugins)if(key.startsWith('mcp:')&&!catalog.some(p=>p.key===key))
      catalog.push({key,name:'Unavailable MCP grant',version:'stale',runtime:'mcp_read',description:'Refresh the connector or disable this outdated grant.',access:'No calls allowed'});
    for(const plugin of catalog) {
      const section=node('section');section.className='plugin-card';
      const label=node('label'), checkbox=node('input');checkbox.type='checkbox';checkbox.disabled=mutating;checkbox.checked=project.settings.plugins.includes(plugin.key);
      checkbox.setAttribute('aria-label','Enable '+plugin.name+' '+plugin.version);
      checkbox.onchange=async()=>{
        if(grantsPending || mutating)return;grantsPending=true;mutation(true);
        for(const el of $('plugin-list').querySelectorAll('input,button'))el.disabled=true;
        try {
          const plugins=project.settings.plugins.filter(k=>k!==plugin.key);
          if(checkbox.checked)plugins.push(plugin.key);
          project=await json('/api/projects/'+encodeURIComponent(project.id),send('PATCH',{settings:{plugins}}));
          projects=projects.map(p=>p.id===project.id?project:p);$('plugin-error').textContent='Grants saved for future runs.';
          await globalThis.CrewResearch.refresh();
        } catch(e) {error('plugin-error',e);}
        finally {grantsPending=false;mutation(false);await renderPlugins();}
      };
      label.append(checkbox,node('strong',plugin.name+' · '+plugin.version));section.append(label,node('p',plugin.description),node('small',plugin.access));
      const details=node('details');details.append(node('summary',plugin.runtime==='builtin'?'Tool details':plugin.runtime==='mcp_read'?'Inspect pinned schema and SHA-256':'Inspect code, schema and SHA-256'));
      details.append(node('pre',JSON.stringify(plugin,null,2)));section.append(details);
      if(plugin.runtime==='isolated_python') {
        const remove=node('button','Uninstall version');remove.type='button';remove.onclick=async()=>{
          if(!confirm('Uninstall '+plugin.key+'? Existing runs retain their frozen version.'))return;
          if(mutating)return;mutation(true);
          try {await ui.api('/api/plugins/'+encodeURIComponent(plugin.id)+'/'+encodeURIComponent(plugin.version),{method:'DELETE'});await listProjects();project=projects.find(p=>p.id===project.id);await renderPlugins();await globalThis.CrewResearch.refresh();}
          catch(e) {error('plugin-error',e);}finally{mutation(false);}
        };section.append(remove);
      }
      $('plugin-list').append(section);
      if(plugin.key==='github')await githubConnection(section,project.id);
    }
  }
  $('plugins-open').onclick=async()=>{
    $('plugin-error').textContent='';$('plugin-dialog').showModal();
    try {await renderPlugins();}catch(e){error('plugin-error',e);}
  };
  async function renderDirectMcp() {
    const list=$('mcp-direct-list');
    if(!list)return;
    list.replaceChildren();
    const form=node('form');form.className='mcp-direct-form';
    const endpoint=node('input');endpoint.type='url';endpoint.required=true;endpoint.placeholder='https://example.com/mcp';
    endpoint.setAttribute('aria-label','MCP server URL');
    const token=node('input');token.type='password';token.placeholder='Bearer token (private Bridge: optional)';token.autocomplete='off';token.maxLength=4096;token.setAttribute('aria-label','MCP server bearer token');
    const local=node('button','Use Development Bridge');local.type='button';local.onclick=()=>{endpoint.value='http://127.0.0.1:8777/mcp';token.value='';};
    const add=node('button','Add MCP server');add.type='submit';
    form.append(endpoint,token,local,add);list.append(form);
    const status=$('plugin-error');
    async function update(action,message){
      if(mutating)return;
      mutation(true);status.textContent='Working…';
      let confirmed=false;
      try{await action();confirmed=true;await renderDirectMcp();await renderPlugins();if(!$('mcp-write-panel').hidden)await renderWriteApprovals();await globalThis.CrewResearch.refresh();status.textContent=message;}
      catch(e){if(confirmed)status.textContent=message+' Refresh failed; reopen Plugins.';else error('plugin-error',e);}finally{mutation(false);}
    }
    form.onsubmit=async e=>{
      e.preventDefault();if(mutating)return;
      const payload=send('POST',{endpoint:endpoint.value.trim(),token:token.value});token.value='';
      try{await update(()=>json('/api/mcp/direct',{...payload,signal:AbortSignal.timeout(50000)}),'Connected. Review and enable individual tools.');}
      finally{payload.body='';}
    };
    const connectors=await json('/api/mcp/direct');
    for(const connector of connectors){
      const section=node('section');section.className='mcp-connection';
      section.append(node('strong',connector.endpoint),node('p',connector.tools.length+' supported tools discovered. Disabled until reviewed.'));
      const refresh=node('button','Refresh tools');refresh.type='button';
      refresh.onclick=()=>update(()=>json('/api/mcp/direct/'+encodeURIComponent(connector.id)+'/refresh',send('POST',{})),'Discovery refreshed. Changed tools require review.');
      const remove=node('button','Disconnect server');remove.type='button';
      remove.onclick=()=>{if(confirm('Disconnect this MCP server? Future reads and pending writes become unavailable.'))update(()=>json('/api/mcp/direct/'+encodeURIComponent(connector.id),{method:'DELETE'}),'Disconnected. Existing grants cannot dispatch.');};
      section.append(refresh,remove);
      const isBridge=connector.endpoint==='http://127.0.0.1:8777/mcp';
      if(isBridge){
        const enable=node('button','Enable all Bridge tools');enable.type='button';
        enable.onclick=()=>{if(confirm('Enable the displayed Development Bridge tools in '+project.name+'? Read-only tools may run directly. Every other operation requires exact approval, with repository access enforced by the Bridge. Existing single-repository reviews in this project will be replaced.'))update(async()=>{
          await json('/api/mcp/direct/'+encodeURIComponent(connector.id)+'/enable-bridge',{...send('POST',{project_id:project.id}),signal:AbortSignal.timeout(50000)});
          await listProjects();project=projects.find(p=>p.id===project.id);
        },'Bridge tools enabled for this project. Mutating actions require exact approval.');};
        section.append(enable);
      }
      for(const tool of connector.tools){
        const card=node('section');card.className='plugin-card';
        const mode=tool.review?.mode||'off';
        card.append(node('strong',tool.name),node('p',tool.description),node('small',mode==='approval'?'Approval required in '+tool.review.project:mode==='read'?'Reviewed read; enable in project tool list':'Disabled'));
        const details=node('details');details.append(node('summary','Inspect tool arguments'),node('pre',JSON.stringify(tool.parameters,null,2)));card.append(details);
        const change=(next,repository=null)=>update(()=>json('/api/mcp/direct/'+encodeURIComponent(connector.id)+'/review',{...send('POST',{name:tool.name,mode:next,project_id:project.id,fingerprint:tool.fingerprint,repository}),signal:AbortSignal.timeout(50000)}),next==='read'?'Read reviewed. Enable the tool for this project below.':next==='approval'?'Write proposal tool enabled for this project. Each action still needs approval.':'Tool revoked.');
        if(tool.read_allowed){
          const read=node('button','Review as read');read.type='button';
          read.onclick=()=>{if(confirm('Allow '+tool.name+' to run without a per-call approval when enabled in a project? Review its arguments first.'))change('read');};card.append(read);
        }
        if(!tool.read_allowed){
          let scope=null;
          if(tool.parameters.properties.repository && !isBridge && tool.name.startsWith('crew_')){
            scope=node('select');scope.setAttribute('aria-label','Repository for '+tool.name);
            const blank=node('option','Choose repository');blank.value='';scope.append(blank);
            for(const repo of ['crew_games','crew-dev-bridge','wedding','career-intelligence','bolt-ai']){const opt=node('option',repo);opt.value=repo;scope.append(opt);}
            scope.value=tool.review?.fixed?.repository||'';card.append(scope);
          }
          const approval=node('button','Enable with approval');approval.type='button';
          approval.onclick=()=>{if(scope&&!scope.value){status.textContent='Choose a development repository first.';return;}
            if(confirm('Enable proposals for '+tool.name+' in this project? Each exact action must be approved before it executes.'+(isBridge&&tool.parameters.properties.repository?' Any repository authorized by the Bridge may be proposed.':'')))change('approval',scope?.value||null);};card.append(approval);
        }
        if(mode!=='off'){const off=node('button','Revoke');off.type='button';off.onclick=()=>change('off');card.append(off);}
        section.append(card);
      }
      list.append(section);
    }
  }
  async function renderMcpConnections() {
    // The direct and legacy catalogs are independent. An unavailable direct
    // endpoint must not hide or block existing managed connectors.
    try{await renderDirectMcp();}
    catch(e){$('mcp-direct-list')?.append(node('p','Direct server catalog unavailable. Existing managed connectors can still be used.'));}
    const list=$('mcp-connection-list');
    list.replaceChildren();
    const connections=await json('/api/mcp/connections');
    if(!connections.length){
      list.append(node('p','No managed MCP connectors have been approved on the server.'));
      return;
    }
    for(const connector of connections){
      const section=node('section');section.className='mcp-connection';
      const head=node('div');head.className='mcp-connection-head';
      const label=node('strong',connector.id);
      const status=node('span',connector.connected?'Connected':connector.needs_reconnect?'Reconnect required':'Not connected');
      status.className='mcp-connection-status';status.setAttribute('role','status');
      head.append(label,status);section.append(head,node('p',String(connector.approved_tools)+' operator-approved tool(s); discovery may match fewer'));
      const form=node('form');form.className='mcp-connect-form';
      const field=node('input');field.type='password';field.required=true;field.maxLength=4096;field.autocomplete='off';
      field.placeholder='Bearer credential';field.setAttribute('aria-label','Bearer credential for '+connector.id);
      const connect=node('button',connector.connected?'Replace credential':'Connect');connect.type='submit';
      form.append(field,connect);
      form.onsubmit=async e=>{
        e.preventDefault();
        if(mutating || !field.value)return;
        if(connector.connected && !confirm('Replace this credential? Existing project grants for this connection become unavailable until reviewed again.'))return;
        const payload=send('POST',{token:field.value});field.value='';
        mutation(true);$('plugin-error').textContent='Testing authenticated discovery…';
        let confirmed=false;
        try{
          await json('/api/mcp/connections/'+encodeURIComponent(connector.id)+'/connect',{...payload,signal:AbortSignal.timeout(160000)});
          confirmed=true;
          await renderMcpConnections();await renderPlugins();await globalThis.CrewResearch.refresh();
          $('plugin-error').textContent='Connected. Inspect and enable the reviewed tools for this project.';
        }catch(e){$('plugin-error').textContent=confirmed?'Connected. Refresh failed; reopen Plugins to review tools.':'Connection not confirmed. Refresh connections and check the credential and reviewed connector.';}
        finally{payload.body='';mutation(false);}
      };
      section.append(form);
      if(connector.connected || connector.needs_reconnect){
        const disconnect=node('button','Disconnect');disconnect.type='button';
        disconnect.onclick=async()=>{
          if(mutating || !confirm('Disconnect this MCP server for all projects? Existing grants become unavailable. An already in-flight read may finish.'))return;
          mutation(true);
          let confirmed=false;
          try{
            await json('/api/mcp/connections/'+encodeURIComponent(connector.id),{method:'DELETE'});
            confirmed=true;
            await renderMcpConnections();await renderPlugins();await globalThis.CrewResearch.refresh();
            $('plugin-error').textContent='Disconnected. Existing tool grants cannot dispatch.';
          }catch(e){$('plugin-error').textContent=confirmed?'Disconnected. Refresh failed; reopen Plugins.':'Disconnect not confirmed. Refresh connection status.';}
          finally{mutation(false);}
        };
        section.append(disconnect);
      }
      list.append(section);
    }
  }
  if($('mcp-manage'))$('mcp-manage').onclick=async()=>{
    if(mutating)return;
    const panel=$('mcp-manager');
    panel.hidden=!panel.hidden;$('mcp-manage').setAttribute('aria-expanded',String(!panel.hidden));
    if(panel.hidden){$('mcp-connection-list').replaceChildren();$('mcp-direct-list').replaceChildren();return;}
    mutation(true);
    try{await renderMcpConnections();}catch(e){$('plugin-error').textContent='Connection catalog unavailable.';}
    finally{mutation(false);}
  };
  const writeUrl=(path,pid)=>path+'?project_id='+encodeURIComponent(pid);
  let writeSeq=0;
  async function renderWriteApprovals(){
    const own=++writeSeq,pid=project.id,panel=$('mcp-write-panel'),list=$('mcp-write-list'),status=$('mcp-write-status');
    status.textContent='Loading proposals…';
    const [grants,proposals]=await Promise.all([
      json(writeUrl('/api/mcp/write/grants',pid)),
      json(writeUrl('/api/mcp/write/proposals',pid))
    ]);
    if(own!==writeSeq || pid!==project.id || panel.hidden)return;
    list.replaceChildren();
    status.textContent=grants.length?grants.length+' approval-enabled tool(s). Ask the model in Auto mode to prepare an action.':'No write scopes configured for this project. Writes are disabled.';
    for(const proposal of proposals){
      const card=node('section');card.className='plugin-card';
      card.append(node('strong',proposal.tool_name),node('p',proposal.description),node('p','State: '+proposal.state));
      const detail=node('details');detail.append(node('summary','Review exact arguments and SHA-256'));
      const review=node('pre',JSON.stringify(proposal.arguments,null,2).replace(/[\u202a-\u202e\u2066-\u2069\u200b-\u200f\ufeff]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0')));review.className='mcp-write-review';
      detail.append(review,node('p','Digest: '+proposal.digest),node('p','Expires: '+new Date(proposal.expires*1000).toLocaleString()));
      if(proposal.result_digest)detail.append(node('p','Acknowledgement digest: '+proposal.result_digest));
      if(proposal.result_text){const result=node('details');result.append(node('summary','Provider response (untrusted output)'),node('pre',proposal.result_text));card.append(result);}
      card.append(detail);
      if(proposal.state==='pending'){
        const approve=node('button','Approve exact write once');approve.type='button';approve.disabled=true;
        detail.addEventListener('toggle',()=>{approve.disabled=!detail.open || mutating;});
        approve.onclick=async()=>{
          if(mutating || pid!==project.id || own!==writeSeq || !detail.open)return;
          if(!confirm('Execute this exact write once? Review the displayed arguments and SHA-256 before confirming. An unknown result must not be retried.'))return;
          mutation(true);
          try{
            const result=await json(writeUrl('/api/mcp/write/proposals/'+encodeURIComponent(proposal.id)+'/approve',pid),
              {...send('POST',{digest:proposal.digest}),signal:AbortSignal.timeout(160000)});
            status.textContent=result.state==='acknowledged'?'Provider acknowledged the approved write. Review the actual target before further changes.':'Write outcome uncertain. Inspect target; do not retry.';
          }catch(e){status.textContent='Approval result unavailable: '+e.message+'. Refresh status before taking further action.';}
          finally{mutation(false);await renderWriteApprovals().catch(e=>{status.textContent='Refresh failed; do not repeat approval: '+e.message;});}
        };
        card.append(approve);
      }else if(['unknown','dispatching_or_unknown'].includes(proposal.state)){
        card.append(node('p','An unresolved write may have changed the target. Do not retry; reconcile it first.'));
      }
      list.append(card);
    }
    if(!proposals.length)list.append(node('p','No proposals yet.'));
  }
  if($('mcp-writes'))$('mcp-writes').onclick=async()=>{
    if(mutating)return;
    const panel=$('mcp-write-panel');panel.hidden=!panel.hidden;$('mcp-writes').setAttribute('aria-expanded',String(!panel.hidden));
    if(panel.hidden){++writeSeq;$('mcp-write-list').replaceChildren();return;}
    try{await renderWriteApprovals();}catch(e){$('mcp-write-status').textContent=e.message;}
  };
  if($('mcp-write-refresh'))$('mcp-write-refresh').onclick=async()=>{
    if(mutating)return;
    try{await renderWriteApprovals();}catch(e){$('mcp-write-status').textContent=e.message;}
  };
  $('plugin-dialog').addEventListener('close',()=>{
    if($('mcp-write-panel')){++writeSeq;$('mcp-write-panel').hidden=true;$('mcp-writes').setAttribute('aria-expanded','false');$('mcp-write-list').replaceChildren();}
    if($('mcp-manager')){$('mcp-manager').hidden=true;$('mcp-manage').setAttribute('aria-expanded','false');$('mcp-connection-list').replaceChildren();$('mcp-direct-list').replaceChildren();}
  });
  if($('mcp-refresh'))$('mcp-refresh').onclick=async()=>{
    if(mutating)return;mutation(true);
    try {
      const servers=await json('/api/mcp/servers');
      for(const server of servers)await json('/api/mcp/servers/'+encodeURIComponent(server.id)+'/discover',send('POST',{}));
      await renderPlugins();
      $('plugin-error').textContent=servers.length?'Discovered tools. Inspect and enable each tool for this project.':'No MCP servers configured by the operator.';
    }catch(e){error('plugin-error',e);}finally{mutation(false);await renderPlugins();}
  };
  $('plugin-example').onclick=async()=>{
    if(mutating)return;mutation(true);
    try{await json('/api/plugins',send('POST',await json('/api/plugins/example')));await renderPlugins();$('plugin-error').textContent='Forecast baseline installed. Inspect and enable it for this project.';}catch(e){error('plugin-error',e);}finally{mutation(false);}
  };
  $('plugin-file').onchange=async e=>{
    const file=e.target.files[0];if(!file || mutating)return;mutation(true);
    try {const manifest=JSON.parse(await file.text());await json('/api/plugins',send('POST',manifest));await renderPlugins();$('plugin-error').textContent='Installed. Inspect the code and enable this version for your project.';}
    catch(e2){error('plugin-error',e2);}finally{e.target.value='';mutation(false);}
  };
  let memoryBusy=false,memorySeq=0,memoryNext=null;
  async function loadMemory(append=false) {
    const own=++memorySeq,pid=project.id;
    $('memory-error').textContent='Loading memories…';$('memory-more').disabled=true;
    const query='/api/memory?q='+encodeURIComponent($('memory-search').value.trim())+(append && memoryNext ? '&after='+memoryNext : '');
    try {
      const result=await json(url(query,pid));
      if(own!==memorySeq || pid!==project.id || !$('memory-dialog').open)return;
      if(!append)$('memory-list').replaceChildren();
      for(const item of result.items) {
        const card=node('section');card.className='memory-card';card.append(node('h3',item.key));
        const text=node('textarea');text.value=item.text;text.rows=3;text.maxLength=4000;text.setAttribute('aria-label','Memory '+item.key);
        const kind=node('select');kind.setAttribute('aria-label','Memory type '+item.key);
        for(const value of ['fact','preference','decision','constraint']){const option=node('option',value==='preference'?'Preference · apply across responses':value+' · recall when relevant');option.value=value;kind.append(option);}kind.value=item.kind||'fact';
        const provenance=node('small',item.origin==='automatic' ? `From chat ${item.source_conversation_id} · message ${item.source_message_id}` : 'Saved or corrected by you');
        const save=node('button','Save correction');save.type='button';save.onclick=()=>changeMemory(()=>json(url('/api/memory/'+item.id,pid),send('PATCH',{version:item.version,text:text.value,kind:kind.value})),pid);
        const forget=node('button','Forget');forget.type='button';forget.setAttribute('aria-label','Forget '+item.key);
        forget.onclick=()=>{if(confirm('Forget this saved memory for future responses? Past chats and run evidence remain.'))changeMemory(()=>ui.api(url('/api/memory/'+item.id+'?version='+item.version,pid),{method:'DELETE'}),pid);};
        card.append(kind,text,provenance);
        if(item.origin==='automatic' && item.source_conversation_id){const source=node('button','Open source chat');source.type='button';source.onclick=()=>{if(memoryBusy || pid!==project.id)return;$('memory-dialog').close();ui.openChat(item.source_conversation_id);};card.append(source);}
        card.append(save,forget);$('memory-list').append(card);
      }
      memoryNext=result.next;$('memory-more').hidden=memoryNext===null;
      $('memory-error').textContent=(!$('memory-list').children.length?'No saved memories in this workspace.':'');
    } catch(e){if(own===memorySeq && pid===project.id)$('memory-error').textContent=e.message;}
    finally{if(own===memorySeq)$('memory-more').disabled=false;}
  }
  async function changeMemory(action,pid=project.id) {
    if(memoryBusy)return;memoryBusy=true;
    $('memory-dialog').querySelectorAll('button,input,textarea,select').forEach(el=>{el.disabled=true;});
    try{await action();if(pid===project.id){$('memory-key').value='';$('memory-text').value='';await loadMemory();}}
    catch(e){if(pid===project.id)$('memory-error').textContent=e.message;}
    finally{memoryBusy=false;$('memory-dialog').querySelectorAll('button,input,textarea,select').forEach(el=>{el.disabled=false;});}
  }
  $('memory-open').onclick=()=>{$('memory-search').value='';$('memory-dialog').showModal();loadMemory();};
  $('memory-search').oninput=()=>loadMemory();$('memory-more').onclick=()=>loadMemory(true);
  $('memory-dialog').addEventListener('cancel',event=>{if(memoryBusy)event.preventDefault();});
  $('memory-dialog').addEventListener('close',()=>{++memorySeq;});
  $('memory-form').onsubmit=e=>{e.preventDefault();const pid=project.id;changeMemory(()=>json(url('/api/memory',pid),send('POST',{key:$('memory-key').value,text:$('memory-text').value,kind:$('memory-kind').value})),pid);};
  $('memory-clear').onclick=()=>{const pid=project.id;if(confirm('Forget all saved memories in this workspace? Past chats and run evidence remain.'))changeMemory(()=>ui.api(url('/api/memory',pid),{method:'DELETE'}),pid);};
  async function openRun(id) {
    const own=epoch;selectedRun=id;runVersion='';$('runs-dialog').close();
    try {const run=await json(url('/api/runs/'+encodeURIComponent(id)));if(own!==epoch || selectedRun!==id)return;ui.showRun(run);runVersion=String(run.updated);}
    catch(e){if(own===epoch)ui.status(e.message);}
  }
  async function renderRuns(runs) {
    $('run-list').replaceChildren();
    if(!runs.length)$('run-list').append(node('p','No background runs in this project yet.'));
    for(const run of runs) {
      const row=node('section');row.className='run-card';
      const choose=node('input');choose.type='checkbox';choose.checked=compared.has(run.id);choose.setAttribute('aria-label','Compare '+run.title);
      choose.onchange=()=>{choose.checked?compared.add(run.id):compared.delete(run.id);};
      const open=node('button',run.title+' · '+run.state);open.type='button';open.onclick=()=>openRun(run.id);
      row.append(choose,open,node('small',run.model+' · '+new Date(run.created*1000).toLocaleString()));
      if(['queued','running','awaiting_approval'].includes(run.state)) {
        const cancel=node('button','Cancel run');cancel.type='button';cancel.onclick=async()=>{
          cancel.disabled=true;try{await ui.api(url('/api/runs/'+run.id+'/cancel'),{method:'POST'});await poll(true);}catch(e){error('runs-error',e);cancel.disabled=false;}
        };row.append(cancel);
      } else {
        if(run.unknown_tool_outcome)row.append(node('small','Tool outcome unknown. Check the external target before starting a new run.'));
        if(run.resumable){const resume=node('button','Resume saved steps');resume.type='button';resume.onclick=async()=>{resume.disabled=true;try{await ui.api(url('/api/runs/'+run.id+'/resume'),{method:'POST'});await poll(true);}catch(e){error('runs-error',e);resume.disabled=false;}};row.append(resume);}
        const retry=node('button','Retry with current instructions and plugins');retry.type='button';retry.onclick=async()=>{
          retry.disabled=true;const own=epoch,targetProject=project.id;
          try {
            const old=await json(url('/api/runs/'+run.id,targetProject));
            if(own!==epoch)return;
            if(old.unknown_tool_outcome && !confirm('A previous tool dispatch may have changed the external target. Verify its outcome before retrying. Have you checked the external target and confirmed that a new run is safe?')){retry.disabled=false;return;}
            if(!confirm('Start a new linked run with the previous message, model, context and files, plus current project instructions and enabled plugin versions?')){retry.disabled=false;return;}
            const saved=await json('/api/runs',send('POST',{request_key:crypto.randomUUID(),parent_run_id:old.id,chat:{...old.request,project_id:targetProject}}));
            if(own!==epoch)return;compared.clear();await openRun(saved.id);
          } catch(e){if(own===epoch)error('runs-error',e);retry.disabled=false;}
        };row.append(retry);
      }
      $('run-list').append(row);
    }
  }
  let listSignature='';
  async function poll(force=false) {
    if(polling || !ready || document.hidden)return;
    polling=true;const own=epoch,id=project.id,view=selectedRun;
    try {
      const runs=await json(url('/api/runs',id));if(own!==epoch)return;
      globalThis.CrewEngineV2?.refresh();
      const signature=JSON.stringify(runs);
      const runLabel=$('runs-label');
      runLabel.textContent='Runs'+(runs.some(r=>['queued','running','awaiting_approval'].includes(r.state))?' · active':'');
      if($('runs-dialog').open && (force || signature!==listSignature)){await renderRuns(runs);listSignature=signature;}
      const changed=runs.find(r=>r.id===view);
      if(view && changed && String(changed.updated)!==runVersion) {
        const run=await json(url('/api/runs/'+view,id));
        if(own!==epoch || selectedRun!==view)return;ui.showRun(run);runVersion=String(run.updated);
        if(run.state==='completed')await ui.history();
      }
    } catch(e){if(own===epoch){if($('runs-dialog').open)error('runs-error',e);else if(view)ui.status(e.message);}}
    finally {polling=false;}
  }
  $('runs-open').onclick=()=>{$('runs-error').textContent='';$('runs-dialog').showModal();poll(true);};
  $('runs-compare').onclick=async()=>{
    if(compared.size!==2){$('runs-error').textContent='Select exactly two runs to compare.';return;}
    const own=epoch;
    try {
      const [left,right]=[...compared],result=await json(url('/api/runs/compare?left='+encodeURIComponent(left)+'&right='+encodeURIComponent(right)));
      if(own!==epoch)return;
      $('comparison').replaceChildren();
      for(const run of result.runs) {
        const section=node('section');section.append(node('h3',run.request.content),node('p',run.state+' · '+run.id));
        const facts=node('dl');
        for(const [label,value] of Object.entries({Model:run.request.model,Context:run.request.context+' tokens',Output:run.request.output_tokens+' tokens',Think:run.request.think?'On':'Off',Files:run.plan.files.map(f=>f.name).join(', ')||'None',Plugins:run.plan.plugins.map(p=>p.name+' '+p.version).join(', ')||'None'})){facts.append(node('dt',label),node('dd',String(value)));}
        section.append(facts);
        if(run.plan.instructions)section.append(node('p',run.plan.instructions));
        const details=node('details');details.append(node('summary','Inspect recorded settings and versions'),node('pre',JSON.stringify({settings:run.request,files:run.plan.files,plugins:run.plan.plugins.map(p=>({key:p.key,digest:p.digest})),context:run.evidence.context,metrics:run.metrics,error:run.error},null,2)));section.append(details);
        const body=node('div');ui.renderMarkdown(body,run.response);section.append(body);globalThis.CrewResearch.render(section,run.evidence);$('comparison').append(section);
      }
      $('compare-dialog').showModal();
    } catch(e){if(own===epoch)error('runs-error',e);}
  };
  // A normal conversation uses the same durable server queue as analysis.
  // Store the submission only until the server acknowledges it. Afterwards
  // session storage holds identifiers, not conversation text or file bytes.
  const CHAT_KEY='crew.pending-chat.v1';
  let pendingChat=null,chatPolling=false,chatFailures=0,chatPaused=false,nextChatRetry=0;
  const MAX_CHAT_FAILURES=4;
  function resetChatRetry(){
    chatFailures=0;chatPaused=false;nextChatRetry=0;$('chat-reconnect').hidden=true;
  }
  $('chat-reconnect').onclick=()=>{resetChatRetry();pollChat();};
  try{const saved=JSON.parse(sessionStorage.getItem(CHAT_KEY)||'null');if(saved && typeof saved.project==='string' && typeof saved.key==='string' && (saved.id || saved.chat))pendingChat=saved;}catch{}
  function saveChat(){
    try{if(pendingChat)sessionStorage.setItem(CHAT_KEY,JSON.stringify(pendingChat));else sessionStorage.removeItem(CHAT_KEY);}catch{}
  }
  function clearChat(){pendingChat=null;resetChatRetry();saveChat();ui.setBusy(false);}
  async function pollChat(){
    if(chatPolling || chatPaused || Date.now()<nextChatRetry || !pendingChat || !ready || document.hidden || pendingChat.project!==project.id)return;
    chatPolling=true;
    const active=pendingChat;
    try{
      if(!active.id){
        ui.status('Saving request to server…');
        const run=await json('/api/runs',{...send('POST',{request_key:active.key,chat:active.chat,chat_view:true}),signal:AbortSignal.timeout(15000)});
        if(pendingChat!==active)return;
        if($('prompt').value.trim()===active.chat.content)$('prompt').value='';
        active.id=run.id;delete active.chat;saveChat();
      }
      if(active.cancel){
        await json(url('/api/runs/'+encodeURIComponent(active.id)+'/cancel',active.project),{method:'POST',signal:AbortSignal.timeout(15000)});
        active.cancel=false;saveChat();
      }
      const run=await json(url('/api/runs/'+encodeURIComponent(active.id)+'?compact=true',active.project),{signal:AbortSignal.timeout(15000),cache:'no-store'});
      if(pendingChat!==active || active.project!==project.id)return;
      await ui.showDurableChat(run);resetChatRetry();
      if(!['queued','running','awaiting_approval'].includes(run.state)){
        if(run.state==='cancelled' && !$('prompt').value)$('prompt').value=run.request.content;
        clearChat();
        if(run.state==='completed')try{await ui.history();}catch{}
      }
    }catch(e){
      if(pendingChat!==active)return;
      if(e.status>=400 && e.status<500 && e.status!==408 && e.status!==429){
        if(!active.id && active.chat && !$('prompt').value)$('prompt').value=active.chat.content;
        ui.status(e.message+' · Check Runs before resubmitting.');clearChat();
      }else{
        chatFailures++;
        if(chatFailures>=MAX_CHAT_FAILURES){
          chatPaused=true;$('chat-reconnect').hidden=false;
          ui.status('Could not reach the saved request'+(e.status?' (HTTP '+e.status+')':'')+' · Retry connection or use Stop to request cancellation. Your request key is preserved.');
        }else{
          // Preserve the original request key; throttle repeated transport failures.
          // The first retry is immediate so lost acknowledgements recover promptly.
          nextChatRetry=Date.now()+(chatFailures===1?0:Math.min(8000,1000*2**(chatFailures-2)));
          ui.status('Connection interrupted'+(e.status?' (HTTP '+e.status+')':'')+' · reconnecting to saved request… ('+chatFailures+'/'+MAX_CHAT_FAILURES+')');
        }
      }
    }finally{chatPolling=false;}
  }
  async function submitChat(chat){
    if(pendingChat)return;
    pendingChat={project:project.id,key:crypto.randomUUID(),chat:{...chat,...settings()}};
    saveChat();ui.setBusy(true);await pollChat();
  }
  async function resumeChat(id,button){
    if(pendingChat || busy)return;
    const pid=project.id,own=epoch;button.disabled=true;ui.setBusy(true);
    try{
      await json(url('/api/runs/'+encodeURIComponent(id)+'/resume',pid),{method:'POST',signal:AbortSignal.timeout(15000)});
      if(own!==epoch)return;
      pendingChat={project:pid,key:id,id};saveChat();await pollChat();
    }catch(e){if(own===epoch){ui.status(e.message+' · Check Runs before retrying.');ui.setBusy(false);button.disabled=false;}}
  }
  function cancelChat(){
    if(!pendingChat)return;
    pendingChat.cancel=true;saveChat();resetChatRetry();ui.status('Cancellation requested…');pollChat();
  }
  async function recoverChat(){
    if(pendingChat && pendingChat.project===project.id){ui.setBusy(true);await pollChat();return;}
    // A new browser tab has no session pointer. Reattach to a running
    // ordinary chat, never to a separate explicit background analysis.
    const id=project.id,own=epoch;
    try{
      const runs=await json(url('/api/runs',id),{signal:AbortSignal.timeout(10000),cache:'no-store'});
      if(own!==epoch || pendingChat || ui.cid() || $('prompt').value.trim())return;
      const run=runs.find(r=>r.chat_view && ['queued','running','awaiting_approval'].includes(r.state));
      if(run){pendingChat={project:id,key:run.id,id:run.id};saveChat();ui.setBusy(true);await pollChat();}
    }catch{}
  }
  async function submit(chat) {
    const own=epoch,draft=$('prompt').value,body=JSON.stringify({...chat,...settings()});
    if(body!==submittedBody || !submitKey){submitKey=crypto.randomUUID();submittedBody=body;}
    ui.setBusy(true);
    try {
      const run=await json('/api/runs',send('POST',{request_key:submitKey,chat:JSON.parse(body)}));
      submitKey=null;submittedBody='';if(own!==epoch)return;
      if($('prompt').value===draft)$('prompt').value='';await openRun(run.id);ui.status('Run saved. You can refresh or switch projects.');
    } catch(e){if(own===epoch)ui.status(e.message+' · Your draft is kept. Retry uses the same request key.');}
    finally {ui.setBusy(false);}
  }
  function estimate(){const s=settings();if(s.generation_mode==='auto'){$('context-notice').textContent='Full capacity: the server uses the verified provider context (up to 256K with Betelgeuse), subject to operator limits, sharing capacity between input, history and output. Edit a token setting to switch to Manual.';return;}$('context-notice').textContent=`New message: ${new TextEncoder().encode($('prompt').value).length} UTF-8 bytes · input budget: ${Math.max(0,(s.context-s.output_tokens)*3)} bytes after output reserve. History, instructions and tool evidence are counted when the run starts. This is a byte estimate, not tokenizer counts or verified model allocation.`;}
  for(const id of ['context','output-tokens'])$(id).addEventListener('input',()=>{if($('generation-mode'))$('generation-mode').value='manual';estimate();});$('prompt').addEventListener('input',estimate);$('generation-mode')?.addEventListener('change',estimate);estimate();
  globalThis.CrewWorkspace={url,settings,submit,submitChat,cancelChat,resumeChat,applyModel,background:()=>$('background-run').checked,
    get ready(){return ready;},get project(){return project;},
    setBusy(value){busy=value;controls();},setUploading(value){uploading=value;controls();},
    detach(){selectedRun=null;runVersion='';}};
  setInterval(()=>poll(),2000);
  setInterval(()=>pollChat(),750);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden){pollChat();poll();}});
  window.addEventListener('online',()=>{pollChat();poll();});
  window.addEventListener('pageshow',()=>{pollChat();});
  const oauthReturn=new URLSearchParams(window.location.search);
  listProjects().then(async()=>{
    if(pendingChat && !projects.some(p=>p.id===pendingChat.project))clearChat();
    const pid=oauthReturn.get('project_id'),result=oauthReturn.get('github');
    const reason=oauthReturn.get('github_reason');
    const failures=new Map([
      ['credentials','GitHub rejected the app credentials. Check the Client ID and secret on the server.'],
      ['redirect_uri','The registered callback URL does not match. Check GitHub App redirect settings.'],
      ['authorization_expired','Authorization expired or was invalid. Start a new connection from Plugins.'],
      ['cancelled','GitHub authorization was cancelled. Connect again when ready.'],
      ['token_expiry','Enable expiring user access tokens in the GitHub App settings, then reconnect.'],
      ['install_required','No authorized repositories were found. Install the app on selected repositories, then reconnect.'],
      ['write_permissions','The GitHub connector has been updated. Reconnect GitHub to refresh authorization.'],
      ['repository_limit','Select at most 50 repositories in GitHub installation settings, then reconnect.'],
      ['storage_error','CREW AI could not save the authorization. Ask the server administrator to check credential storage.'],
      ['network_error','CREW AI could not reach GitHub. Retry the connection.'],
      ['provider_error','GitHub authorization failed. Check the installation and app settings, then reconnect.'],
    ]);
    await switchProject(result && projects.some(p=>p.id===pid)?pid:(pendingChat?.project || 'personal'));
    if(result==='connected'||result==='error'){
      window.history.replaceState(null,'',window.location.pathname);
      $('plugins-open').click();
      $('plugin-error').textContent=result==='connected'?'GitHub connected. Auto mode can use approved repositories.':(failures.get(reason)||'Connection failed. Check app installation, selected repositories and server configuration.');
    }
  }).catch(e=>{ui.status(e.message+' · Reload to retry project loading.');});
})();
