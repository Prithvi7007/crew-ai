/* Projects, plugin consent and durable run views. All supplied content stays text. */
(() => {
  const $ = id => document.getElementById(id), ui = globalThis.CrewChatUI;
  const node = (tag,text) => Object.assign(document.createElement(tag),text===undefined?{}:{textContent:text});
  let project = {id:'personal',settings:{plugins:['files','web','python']}}, projects = [], epoch = 0;
  let ready = false, busy = false, uploading = false, creating = false, selectedRun = null, runVersion = '', runViewEpoch=0;
  let mutating=false;
  let polling = false, submitKey = null, submittedBody = '', grantsPending = false;
  const drafts = new Map(), compared = new Set();
  const url = (path,id=project.id) => id==='personal' ? path : path+(path.includes('?')?'&':'?')+'project_id='+encodeURIComponent(id);
  const json = async (path,options) => (await ui.api(path,options)).json();
  const send = (method,body) => ({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const error = (id,e) => { $(id).textContent=e.message; };
  function controls() {
    for (const id of ['project-select','project-new','project-settings','plugins-open','tasks-open','memory-open','background-run','output-tokens','generation-mode']) $(id).disabled=busy || uploading || mutating || !ready;
    if($('activity-open'))$('activity-open').disabled=busy || uploading || mutating || !ready;
    ui.connectionControls();
  }
  function mutation(value){
    mutating=value;controls();
    for(const el of $('plugin-dialog').querySelectorAll('input,button'))el.disabled=value || el.dataset.permanentDisabled==='true' || (el.dataset.engineAction==='true' && el.dataset.valid!=='true');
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
  async function switchProject(id,restore=false) {
    if (busy || uploading) return;
    drafts.set(project.id,$('prompt').value);
    const next=projects.find(p=>p.id===id);if (!next) return;
    const wasReady=ready;const own=++epoch;detach();compared.clear();project=next;$('project-select').value=id;globalThis.CrewShell?.projectChanged(project);
    ready=false;resetMemoryView();resetToolsAndRuns();globalThis.CrewEngineV2?.refresh();controls();ui.reset();$('history-search').value='';$('prompt').value=drafts.get(id)||'';
    $('context').value=String(project.settings.context);$('output-tokens').value=String(project.settings.output_tokens);
    $('think').checked=project.settings.think;globalThis.CrewShell?.syncMode();$('background-run').checked=false;applyModel();estimate();
    globalThis.CrewResearch.reset({projectChanged:true});
    try {
      await Promise.all([ui.history(),globalThis.CrewResearch.refresh(project.settings.file_ids)]);
      if (own!==epoch)return;
      ready=true;controls();if(wasReady)ui.status('');
      if(!restore)rememberChat(null);
      await recoverChat(restore);
      await poll();
    } catch(e) { if (own===epoch) { ready=true;controls();ui.status(e.message);if(!restore)rememberChat(null);await recoverChat(restore); } }
  }
  $('project-select').onchange=()=>switchProject($('project-select').value);
  function editProject(create) {
    creating=create;$('project-heading').textContent=create?'Create project':'Project settings';
    $('project-name').value=create?'':project.name;$('project-instructions').value=create?'':project.instructions;
    $('context-mode').value=create?'summary':project.settings.context_mode;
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
      if (creating) await switchProject(next.id);else {project=next;renderProjects();globalThis.CrewShell?.projectChanged(project);ui.status('Settings saved');}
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
      if(mutating || project.id!==pid || !$('plugin-dialog').open)return;mutation(true);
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
        if(mutating || project.id!==pid || !$('plugin-dialog').open || !confirm('Disconnect this workspace from GitHub? Existing chat evidence is retained.'))return;
        mutation(true);
        try{await json(url('/api/github/disconnect',pid),send('POST',{}));await globalThis.CrewResearch.refresh();await renderConnections();await globalThis.CrewEngineV2?.refreshCatalog();}
        catch(e){error('plugin-error',e);}finally{mutation(false);}
      };
      section.append(disconnect);
      const revoke=node('a','Revoke authorization in GitHub');revoke.href='https://github.com/settings/apps/authorizations';revoke.target='_blank';revoke.rel='noopener noreferrer';section.append(revoke);
    }
  }
  let pluginSeq=0;
  async function renderPlugins() {
    const own=++pluginSeq,pid=project.id;
    $('plugin-list').replaceChildren(node('p','Loading built-in tools…'));
    const catalog=await json(url('/api/plugins',pid));
    if(own!==pluginSeq || pid!==project.id || !$('plugin-dialog').open)return;
    $('plugin-list').replaceChildren();
    for(const plugin of catalog.filter(p=>!p.key.startsWith('mcp:')&&p.key!=='github')) {
      const section=node('section');section.className='plugin-card';
      const label=node('label'), checkbox=node('input');checkbox.type='checkbox';checkbox.disabled=mutating;checkbox.checked=project.settings.plugins.includes(plugin.key);
      checkbox.setAttribute('aria-label','Enable '+plugin.name+' '+plugin.version);
      checkbox.onchange=async()=>{
        if(grantsPending || mutating || pid!==project.id || own!==pluginSeq || !$('plugin-dialog').open)return;grantsPending=true;mutation(true);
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
      const details=node('details');details.append(node('summary',plugin.runtime==='builtin'?'Tool details':'Inspect code, schema and SHA-256'));
      details.append(node('pre',JSON.stringify(plugin,null,2)));section.append(details);
      if(plugin.runtime==='isolated_python') {
        const remove=node('button','Uninstall version');remove.type='button';remove.onclick=async()=>{
          if(!confirm('Uninstall '+plugin.key+'? Existing runs retain their frozen version.'))return;
          if(mutating || pid!==project.id || own!==pluginSeq || !$('plugin-dialog').open)return;mutation(true);
          try {await ui.api('/api/plugins/'+encodeURIComponent(plugin.id)+'/'+encodeURIComponent(plugin.version),{method:'DELETE'});await listProjects();project=projects.find(p=>p.id===project.id);await renderPlugins();await globalThis.CrewResearch.refresh();}
          catch(e) {error('plugin-error',e);}finally{mutation(false);}
        };section.append(remove);
      }
      $('plugin-list').append(section);
    }
  }
  // One connector surface. Discovery changes no project grants; V2 reviews
  // are handled by the exact verified catalog and never by legacy grant IDs.
  let connectorSeq=0;
  function resetToolsAndRuns(){
    ++pluginSeq;++connectorSeq;
    $('plugin-list').replaceChildren();$('mcp-direct-list').replaceChildren();
    $('mcp-token').value='';$('mcp-endpoint').value='';packageInput.value='';
    if($('plugin-dialog').open)$('plugin-dialog').close();
    $('run-list').replaceChildren();$('comparison').replaceChildren();
    $('runs-error').textContent='';listSignature='';
    if($('runs-dialog').open)$('runs-dialog').close();
    if($('compare-dialog').open)$('compare-dialog').close();
  }
  const status=$('plugin-error');
  const makeButton=(text,click)=>{
    const b=node('button',text);b.type='button';b.disabled=mutating;b.onclick=click;return b;
  };
  async function updateConnection(action,message){
    if(mutating)return;
    mutation(true);status.textContent='Working…';let confirmed=false;
    try{
      await action();confirmed=true;
      await Promise.all([renderConnections(),globalThis.CrewResearch.refresh()]);
      await globalThis.CrewEngineV2?.refreshCatalog();
      status.textContent=message;
    }catch(e){status.textContent=confirmed?message+' Refresh failed; reopen Tools.':e.message;}
    finally{mutation(false);}
  }
  async function renderConnections(){
    const own=++connectorSeq,pid=project.id,list=$('mcp-direct-list');
    list.replaceChildren(node('p','Loading connections…'));
    const results=await Promise.allSettled([json('/api/mcp/direct'),json(url('/api/github/status',pid))]);
    if(own!==connectorSeq || pid!==project.id || !$('plugin-dialog').open)return;
    list.replaceChildren();
    const [remote,github]=results;
    if(remote.status==='fulfilled'){
      for(const connector of remote.value){
        const card=node('section');card.className='connector-card';card.dataset.serverId=connector.id;
        const top=node('div');top.className='connector-head';
        let host=connector.name||connector.endpoint||connector.id;
        if(!connector.name)try{host=new URL(host).hostname||host;}catch{}
        top.append(node('h4',host),node('small','Connected'));
        card.append(top,node('p',connector.transport==='stdio'?'Reviewed package':connector.endpoint||''));
        const actions=node('div');actions.className='tool-actions';
        actions.append(makeButton('Sync',()=>updateConnection(
          ()=>json('/api/mcp/direct/'+encodeURIComponent(connector.id)+'/refresh',send('POST',{})),
          'Synced. Changed tools require review.')),makeButton('Disconnect',()=>{
          if(confirm('Disconnect this server? Future tool calls and pending operations will be unavailable.'))updateConnection(
            ()=>json('/api/mcp/direct/'+encodeURIComponent(connector.id),{method:'DELETE'}),'Disconnected.');
        }));
        card.append(actions);
        const review=node('div');review.className='connector-review';card.append(review);list.append(card);
      }
    }else list.append(node('p','Remote connector list unavailable.'));
    if(github.status==='fulfilled' && github.value.configured){
      const card=node('section');card.className='connector-card';card.append(node('h4','GitHub'));
      await githubConnection(card,pid);
      // Access to native GitHub reads is an explicit project-level setting.
      if(own!==connectorSeq || pid!==project.id || !$('plugin-dialog').open)return;
      const label=node('label');label.className='connector-checkbox';
      const checkbox=node('input');checkbox.type='checkbox';checkbox.checked=project.settings.plugins.includes('github');
      checkbox.dataset.permanentDisabled=String(!github.value.connected);checkbox.disabled=mutating || !github.value.connected;checkbox.setAttribute('aria-label','Enable GitHub reads');
      checkbox.onchange=async()=>{
        if(pid!==project.id || own!==connectorSeq || !$('plugin-dialog').open)return;
        const enabled=checkbox.checked;
        await updateConnection(async()=>{
          const plugins=project.settings.plugins.filter(k=>k!=='github');
          if(enabled)plugins.push('github');
          project=await json('/api/projects/'+encodeURIComponent(pid),send('PATCH',{settings:{plugins}}));
          projects=projects.map(p=>p.id===project.id?project:p);
        },'GitHub project access saved.');
      };
      label.append(checkbox,node('span','Allow read access in this workspace'));card.append(label);list.append(card);
    }
    if(!list.children.length)list.append(node('p','No tools connected.'));
    globalThis.CrewEngineV2?.renderConnectors();
    if(remote.status==='rejected')throw Error('Connection list unavailable.');
  }
  $('plugins-open').onclick=async()=>{
    status.textContent='';$('mcp-token').value='';$('plugin-dialog').showModal();
    const results=await Promise.allSettled([renderConnections(),renderPlugins(),globalThis.CrewEngineV2?.refreshCatalog()]);
    if(results.some(value=>value.status==='rejected'))status.textContent='Some tools could not be loaded. Reopen Tools to retry.';
  };
  $('mcp-direct-form').onsubmit=async e=>{
    e.preventDefault();if(mutating)return;
    const payload=send('POST',{endpoint:$('mcp-endpoint').value.trim(),token:$('mcp-token').value});$('mcp-token').value='';
    try{
      await updateConnection(()=>json('/api/mcp/direct',{...payload,signal:AbortSignal.timeout(50000)}),'Connected. Review the discovered tools before enabling access.');
    }finally{payload.body='';}
    if(status.textContent.startsWith('Connected.')){$('mcp-endpoint').value='';$('mcp-token').value='';$('mcp-add').open=false;}
  };
  const packageForm=node('form');packageForm.className='mcp-direct-form';
  const packageLabel=node('label','Package configuration (JSON)');
  const packageInput=node('textarea');packageInput.rows=4;packageInput.required=true;packageInput.maxLength=25000;
  packageInput.placeholder='Paste an allowlisted MCP package configuration';
  packageInput.setAttribute('autocomplete','off');packageInput.setAttribute('spellcheck','false');
  packageLabel.append(packageInput);
  const packageSubmit=node('button','Connect package');packageSubmit.type='submit';
  packageForm.append(packageLabel,node('p','Only operator-provisioned packages can connect. Arbitrary commands are not executed.'),packageSubmit);
  const packageDetails=node('details');packageDetails.append(node('summary','Connect a package'),packageForm);$('package-connector').append(packageDetails);
  packageForm.onsubmit=async event=>{
    event.preventDefault();if(mutating)return;
    const raw=packageInput.value;packageInput.value='';
    let config;
    try{config=JSON.parse(raw);}catch{status.textContent='Enter a valid JSON configuration. The input was cleared.';return;}
    const payload=send('POST',{config});
    try{await updateConnection(()=>json('/api/mcp/direct/package',{...payload,signal:AbortSignal.timeout(50000)}),'Connected. Review the discovered tools before enabling access.');}
    finally{payload.body='';config=null;}
    if(status.textContent.startsWith('Connected.')){packageDetails.open=false;$('mcp-add').open=false;}
  };
  $('plugin-dialog').addEventListener('close',()=>{
    ++connectorSeq;++pluginSeq;
    $('plugin-list').replaceChildren();$('mcp-direct-list').replaceChildren();
    packageInput.value='';packageDetails.open=false;
    $('mcp-token').value='';
    $('mcp-add').open=false;
  });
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
  function resetMemoryView(){
    ++memorySeq;memoryNext=null;
    $('memory-list').replaceChildren();$('memory-more').hidden=true;
    $('memory-key').value='';$('memory-text').value='';$('memory-kind').value='fact';$('memory-error').textContent='';
    if($('memory-dialog').open)$('memory-dialog').close();
  }
  async function loadMemory(append=false) {
    const own=++memorySeq,pid=project.id;
    $('memory-error').textContent='Loading memories…';$('memory-more').disabled=true;
    if(!append){$('memory-list').replaceChildren();$('memory-more').hidden=true;memoryNext=null;}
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
    if(memoryBusy || pid!==project.id || !$('memory-dialog').open)return;memoryBusy=true;
    $('memory-dialog').querySelectorAll('button,input,textarea,select').forEach(el=>{el.disabled=true;});
    try{await action();if(pid===project.id){$('memory-key').value='';$('memory-text').value='';await loadMemory();}}
    catch(e){if(pid===project.id)$('memory-error').textContent=e.message;}
    finally{memoryBusy=false;$('memory-dialog').querySelectorAll('button,input,textarea,select').forEach(el=>{el.disabled=false;});}
  }
  $('memory-open').onclick=()=>{resetMemoryView();$('memory-search').value='';$('memory-dialog').showModal();loadMemory();};
  $('memory-search').oninput=()=>loadMemory();$('memory-more').onclick=()=>loadMemory(true);
  $('memory-dialog').addEventListener('cancel',event=>{if(memoryBusy)event.preventDefault();});
  $('memory-dialog').addEventListener('close',()=>{++memorySeq;});
  $('memory-form').onsubmit=e=>{e.preventDefault();const pid=project.id;changeMemory(()=>json(url('/api/memory',pid),send('POST',{key:$('memory-key').value,text:$('memory-text').value,kind:$('memory-kind').value})),pid);};
  $('memory-clear').onclick=()=>{const pid=project.id;if(confirm('Forget all saved memories and clear past-chat recall in this workspace? Past chats and run evidence remain.'))changeMemory(()=>ui.api(url('/api/memory',pid),{method:'DELETE'}),pid);};
  function detach(){++runViewEpoch;selectedRun=null;runVersion='';}
  async function showSelectedRun(run){
    // Ordinary completed chats are conversations, not immutable one-run snapshots.
    // Open the canonical transcript and stop activity polling this view.
    if(run.chat_view){
      detach();
      if(run.state==='completed' && run.conversation_id){await ui.openChat(run.conversation_id);return;}
      if(['queued','running','awaiting_approval'].includes(run.state) && !pendingChat){
        pendingChat={project:project.id,key:run.id,id:run.id};saveChat();ui.setBusy(true);await pollChat();return;
      }
      if(!pendingChat){await ui.showDurableChat(run);return;}
    }
    ui.showRun(run);runVersion=String(run.updated);
  }
  async function openRun(id,internal=false) {
    if(!internal && (busy || ui.canNavigate?.()===false))return;
    const own=epoch,view=++runViewEpoch;selectedRun=id;runVersion='';if($('runs-dialog').open)$('runs-dialog').close();if($('tasks-dialog').open)$('tasks-dialog').close();
    try {const run=await json(url('/api/runs/'+encodeURIComponent(id)),{cache:'no-store'});if(own!==epoch || view!==runViewEpoch || selectedRun!==id || (!internal && (busy || ui.canNavigate?.()===false)))return;await showSelectedRun(run);}
    catch(e){if(own===epoch && view===runViewEpoch)ui.status(e.message);}
  }
  async function renderRuns(runs) {
    const pid=project.id,ownEpoch=epoch;
    const current=()=>project.id===pid && epoch===ownEpoch && $('runs-dialog').open;
    $('run-list').replaceChildren();
    if(!runs.length)$('run-list').append(node('p','No background runs in this project yet.'));
    for(const run of runs) {
      const row=node('section');row.className='run-card';
      const choose=node('input');choose.type='checkbox';choose.checked=compared.has(run.id);choose.setAttribute('aria-label','Compare '+run.title);
      choose.onchange=()=>{if(!current())return;choose.checked?compared.add(run.id):compared.delete(run.id);};
      const open=node('button',run.title+' · '+run.state);open.type='button';open.onclick=()=>{if(current())openRun(run.id);};
      row.append(choose,open,node('small',(globalThis.CrewModelLabel?.(run.model)||'Other model')+' · '+new Date(run.created*1000).toLocaleString()));
      if(['queued','running','awaiting_approval'].includes(run.state)) {
        const cancel=node('button','Cancel run');cancel.type='button';cancel.onclick=async()=>{
          if(!current())return;cancel.disabled=true;try{await ui.api(url('/api/runs/'+run.id+'/cancel',pid),{method:'POST'});await poll(true);}catch(e){error('runs-error',e);cancel.disabled=false;}
        };row.append(cancel);
      } else {
        if(run.unknown_tool_outcome)row.append(node('small','Tool outcome unknown. Check the external target before starting a new run.'));
        if(run.resumable){const resume=node('button','Resume saved steps');resume.type='button';resume.onclick=async()=>{if(!current())return;resume.disabled=true;try{await ui.api(url('/api/runs/'+run.id+'/resume',pid),{method:'POST'});await poll(true);}catch(e){error('runs-error',e);resume.disabled=false;}};row.append(resume);}
        const retry=node('button','Retry with current instructions and plugins');retry.type='button';retry.onclick=async()=>{
          if(!current())return;retry.disabled=true;const own=epoch,targetProject=pid;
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
    polling=true;const own=epoch,id=project.id,view=selectedRun,viewEpoch=runViewEpoch;
    try {
      const runs=await json(url('/api/runs',id));if(own!==epoch)return;
      globalThis.CrewEngineV2?.refresh();
      const signature=JSON.stringify(runs);
      const runLabel=$('runs-label');
      runLabel.textContent='Activity & runs'+(runs.some(r=>['queued','running','awaiting_approval'].includes(r.state))?' · active':'');
      if($('runs-dialog').open && (force || signature!==listSignature)){await renderRuns(runs);listSignature=signature;}
      const changed=runs.find(r=>r.id===view);
      if(view && changed && viewEpoch===runViewEpoch && !busy && ui.canNavigate?.()!==false && String(changed.updated)!==runVersion) {
        const run=await json(url('/api/runs/'+view,id));
        if(own!==epoch || viewEpoch!==runViewEpoch || selectedRun!==view || busy || ui.canNavigate?.()===false)return;await showSelectedRun(run);
        if(run.state==='completed')await ui.history();
      }
    } catch(e){if(own===epoch){if($('runs-dialog').open)error('runs-error',e);else if(view)ui.status(e.message);}}
    finally {polling=false;}
  }
  let inboxSequence=0;
  async function refreshInbox(){
    const pid=project.id,seq=++inboxSequence;
    const current=()=>seq===inboxSequence && pid===project.id && $('runs-dialog').open;
    $('inbox-settings').replaceChildren();$('inbox-list').replaceChildren();
    $('inbox-feedback').textContent='Loading notifications…';
    try {
      const data=await json(url('/api/activity/inbox',pid));
      if(!current())return;
      $('inbox-feedback').textContent='';
      const labels={file_ready:'File ready',job_completed:'Provider job reported a terminal state'};
      for(const item of data.subscriptions || []){
        if(!Object.hasOwn(labels,item.kind))continue;
        const row=node('div');row.className='inbox-row';
        const label=node('span',labels[item.kind]+(item.paused?' · Review needed':''));
        const button=node('button',item.paused?'Review & resume':item.enabled?'Turn off':'Turn on');
        button.type='button';button.setAttribute('aria-label',button.textContent+' notifications: '+labels[item.kind]);
        button.onclick=async()=>{
          if(!current())return;
          button.disabled=true;
          try {await json(url('/api/activity/subscriptions/'+item.kind,pid),send('POST',{enabled:item.paused||!item.enabled}));if(current())await refreshInbox();}
          catch(e){if(current())$('inbox-feedback').textContent=e.message;}
          finally{button.disabled=false;}
        };
        row.append(label,button);$('inbox-settings').append(row);
      }
      for(const n of data.notifications || []){
        if(!Object.hasOwn(labels,n.kind)||!/^[a-f0-9]{64}$/.test(n.id))continue;
        const row=node('div');row.className='inbox-row';
        row.append(node('span',labels[n.kind]+' · '+new Date(n.created*1000).toLocaleString()));
        if(!n.acknowledged){
          const ack=node('button','Mark read');ack.type='button';
          ack.onclick=async()=>{
            if(!current())return;ack.disabled=true;
            try{await ui.api(url('/api/activity/inbox/'+n.id+'/ack',pid),{method:'POST'});if(current())await refreshInbox();}
            catch(e){if(current())$('inbox-feedback').textContent=e.message;}
            finally{ack.disabled=false;}
          };row.append(ack);
        }else row.append(node('small','Read'));
        $('inbox-list').append(row);
      }
      if(!$('inbox-list').children.length)$('inbox-list').append(node('p','No notifications.'));
    }catch(e){if(current())$('inbox-feedback').textContent=e.message;}
  }

  $('runs-open').onclick=()=>{if($('tasks-dialog').open)$('tasks-dialog').close();$('runs-error').textContent='';$('run-list').replaceChildren();listSignature='';$('runs-dialog').showModal();poll(true);refreshInbox();};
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
        for(const [label,value] of Object.entries({Model:globalThis.CrewModelLabel?.(run.request.model)||'Other model',Context:run.request.context+' tokens',Output:run.request.output_tokens+' tokens',Think:run.request.think?'On':'Off',Files:run.plan.files.map(f=>f.name).join(', ')||'None',Plugins:run.plan.plugins.map(p=>p.name+' '+p.version).join(', ')||'None'})){facts.append(node('dt',label),node('dd',String(value)));}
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
  const CHAT_KEY='crew.pending-chat.v1', SELECTION_KEY='crew.chat-selection.v1';
  // This pointer is per tab/session and stores only server identifiers. An
  // explicit null conversation is a New-chat choice, not permission to reopen
  // some unrelated recent conversation. Never use shared localStorage.
  let selection=null;
  try{
    const saved=JSON.parse(sessionStorage.getItem(SELECTION_KEY)||'null');
    if(saved && typeof saved.project==='string' && (saved.id===null || (typeof saved.id==='string' && saved.id)))selection=saved;
  }catch{}
  function rememberChat(id,explicitNew=false){
    selection={project:project.id,id:id||null,explicitNew};
    try{sessionStorage.setItem(SELECTION_KEY,JSON.stringify(selection));}catch{}
  }
  function forgetChat(id){if(selection?.project===project.id && selection.id===id)rememberChat(null);}

  let pendingChat=null,chatPolling=false,chatFailures=0,nextChatRetry=0;
  const activeRunStates=new Set(['queued','running','awaiting_approval']);
  const terminalRunStates=new Set(['completed','failed','cancelled','interrupted']);
  function resetChatRetry(){
    chatFailures=0;nextChatRetry=0;$('chat-reconnect').hidden=true;
  }
  function retrySavedChat(phase,error){
    // The server owns run lifetime. Never abandon an acknowledged request
    // because a transport failure or display error exceeded a retry count.
    chatFailures++;
    const delay=chatFailures===1?0:Math.min(8000,1000*2**Math.min(3,chatFailures-2));
    nextChatRetry=Date.now()+delay;
    $('chat-reconnect').hidden=false;
    const reason=phase==='view'?'Saved request received; recovering conversation display':
      'Connection interrupted';
    ui.status(reason+(error.status?' (HTTP '+error.status+')':'')+
      ' · reconnecting to saved request… Your request key is preserved.');
  }
  $('chat-reconnect').onclick=()=>{resetChatRetry();pollChat();};
  try{const saved=JSON.parse(sessionStorage.getItem(CHAT_KEY)||'null');if(saved && typeof saved.project==='string' && typeof saved.key==='string' && (saved.id || saved.chat))pendingChat=saved;}catch{}
  function saveChat(){
    try{if(pendingChat)sessionStorage.setItem(CHAT_KEY,JSON.stringify(pendingChat));else sessionStorage.removeItem(CHAT_KEY);}catch{}
  }
  function clearChat(){pendingChat=null;resetChatRetry();saveChat();ui.setBusy(false);}
  async function pollChat(){
    if(chatPolling || Date.now()<nextChatRetry || !pendingChat || !ready || document.hidden || pendingChat.project!==project.id)return;
    chatPolling=true;
    const active=pendingChat;let phase='submit';
    const current=()=>pendingChat===active && active.project===project.id;
    try{
      if(!active.id){
        ui.status('Saving request to server…');
        const run=await json('/api/runs',{...send('POST',{request_key:active.key,chat:active.chat,chat_view:true}),signal:AbortSignal.timeout(15000)});
        if(!current())return;
        if(typeof run.id!=='string' || !run.id || (run.project_id && run.project_id!==active.project))throw Error('Saved request identity does not match.');
        if($('prompt').value.trim()===active.chat.content)$('prompt').value='';
        active.id=run.id;delete active.chat;saveChat();
      }
      phase='fetch';
      // A lost cancellation acknowledgement must not prevent reading the run
      // status. Retry cancellation only while the same run is still active.
      let cancelError=null;
      if(active.cancel){
        try{
          await json(url('/api/runs/'+encodeURIComponent(active.id)+'/cancel',active.project),{method:'POST',signal:AbortSignal.timeout(15000)});
          if(!current())return;
          active.cancel=false;saveChat();
        }catch(e){if(!current())return;cancelError=e;}
      }
      const run=await json(url('/api/runs/'+encodeURIComponent(active.id)+'?compact=true',active.project),{signal:AbortSignal.timeout(15000),cache:'no-store'});
      if(!current())return;
      if(run.id!==active.id || run.project_id!==active.project)throw Error('Saved request identity does not match.');
      if(!activeRunStates.has(run.state) && !terminalRunStates.has(run.state))throw Error('Unknown saved request state.');
      phase='view';
      if(await ui.showDurableChat(run)===false)return;
      if(!current())return;
      if(terminalRunStates.has(run.state)){
        if(run.state==='cancelled' && !$('prompt').value)$('prompt').value=run.request.content;
        clearChat();
        // Sidebar refresh is presentation work, not part of the polling lock.
        // A slow history list must not prevent submission of the next draft.
        if(run.state==='completed')void ui.history().catch(()=>{});
      }else if(cancelError){
        retrySavedChat('fetch',cancelError);
      }else resetChatRetry();
    }catch(e){
      if(!current())return;
      // Only a definitive rejection before acknowledgement can release the
      // original draft. With an acknowledged ID, keep polling that ID even
      // after a 4xx, never create or dispatch another request automatically.
      if(phase==='submit' && !active.id && e.status>=400 && e.status<500 && ![408,429].includes(e.status)){
        if(active.chat && !$('prompt').value)$('prompt').value=active.chat.content;
        ui.status(e.message+' · Check activity in Tasks before resubmitting.');clearChat();
      }else retrySavedChat(phase,e);
    }finally{chatPolling=false;}
  }
  async function submitChat(chat,frozenSettings=settings()){
    if(pendingChat)return;
    detach();
    pendingChat={project:project.id,key:crypto.randomUUID(),chat:{...chat,...frozenSettings}};
    saveChat();ui.setBusy(true);ui.status('Saving request to server…');await pollChat();
  }
  async function resumeChat(id,button){
    if(pendingChat || busy)return;
    const pid=project.id,own=epoch;button.disabled=true;ui.setBusy(true);
    try{
      await json(url('/api/runs/'+encodeURIComponent(id)+'/resume',pid),{method:'POST',signal:AbortSignal.timeout(15000)});
      if(own!==epoch)return;
      pendingChat={project:pid,key:id,id};saveChat();await pollChat();
    }catch(e){if(own===epoch){ui.status(e.message+' · Check activity in Tasks before retrying.');ui.setBusy(false);button.disabled=false;}}
  }
  function cancelChat(){
    if(!pendingChat)return;
    pendingChat.cancel=true;saveChat();resetChatRetry();ui.status('Cancellation requested…');pollChat();
  }
  async function recoverChat(restore){
    if(pendingChat && pendingChat.project===project.id){ui.setBusy(true);await pollChat();return;}
    if(selection?.project===project.id){
      if(restore && selection.id)await ui.openChat(selection.id,{restore:true});
      return; // Explicit New or a restored selection is never replaced by activity.
    }
    if(!restore)return;
    // A new browser tab has no session pointer. Reattach to a running
    // ordinary chat, never to a separate explicit background analysis.
    const id=project.id,own=epoch;
    try{
      const runs=await json(url('/api/runs',id),{signal:AbortSignal.timeout(10000),cache:'no-store'});
      if(own!==epoch || pendingChat || selection || ui.cid() || $('prompt').value.trim() || ui.canNavigate?.()===false)return;
      const run=runs.find(r=>r.chat_view && ['queued','running','awaiting_approval'].includes(r.state));
      if(run){pendingChat={project:id,key:run.id,id:run.id};saveChat();ui.setBusy(true);await pollChat();}
    }catch{}
  }
  async function submit(chat,frozenSettings=settings()) {
    const own=epoch,draft=chat.content,body=JSON.stringify({...chat,...frozenSettings});
    if(body!==submittedBody || !submitKey){submitKey=crypto.randomUUID();submittedBody=body;}
    ui.setBusy(true);ui.status('Saving run to server…');
    try {
      const run=await json('/api/runs',send('POST',{request_key:submitKey,chat:JSON.parse(body)}));
      submitKey=null;submittedBody='';if(own!==epoch)return;
      if($('prompt').value===draft)$('prompt').value='';await openRun(run.id,true);ui.status('Run saved. You can refresh or switch projects.');
    } catch(e){if(own===epoch)ui.status(e.message+' · Your draft is kept. Retry uses the same request key.');}
    finally {ui.setBusy(false);}
  }
  function estimate(){const s=settings();if(s.generation_mode==='auto'){$('context-notice').textContent='Full capacity: the server uses the verified provider context (up to 256K with Betelgeuse), subject to operator limits, sharing capacity between input, history and output. Edit a token setting to switch to Manual.';return;}$('context-notice').textContent=`New message: ${new TextEncoder().encode($('prompt').value).length} UTF-8 bytes · input budget: ${Math.max(0,(s.context-s.output_tokens)*3)} bytes after output reserve. History, instructions and tool evidence are counted when the run starts. This is a byte estimate, not tokenizer counts or verified model allocation.`;}
  for(const id of ['context','output-tokens'])$(id).addEventListener('input',()=>{if($('generation-mode'))$('generation-mode').value='manual';estimate();});$('prompt').addEventListener('input',estimate);$('generation-mode')?.addEventListener('change',estimate);estimate();
  globalThis.CrewWorkspace={url,settings,submit,submitChat,cancelChat,resumeChat,applyModel,openRun,background:()=>$('background-run').checked,
    get ready(){return ready;},get project(){return project;},get mutating(){return mutating;},setToolMutation:mutation,
    setBusy(value){busy=value;controls();},setUploading(value){uploading=value;controls();},
    detach,rememberChat,forgetChat};
  setInterval(()=>poll(),2000);
  setInterval(()=>pollChat(),750);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden){pollChat();poll();}});
  window.addEventListener('online',()=>{if(pendingChat)resetChatRetry();pollChat();poll();});
  window.addEventListener('pageshow',()=>{pollChat();});
  const oauthReturn=new URLSearchParams(window.location.search);
  listProjects().then(async()=>{
    if(pendingChat && !projects.some(p=>p.id===pendingChat.project))clearChat();
    const pid=oauthReturn.get('project_id'),result=oauthReturn.get('github');
    const reason=oauthReturn.get('github_reason');
    const failures=new Map([
      ['credentials','GitHub rejected the app credentials. Check the Client ID and secret on the server.'],
      ['redirect_uri','The registered callback URL does not match. Check GitHub App redirect settings.'],
      ['authorization_expired','Authorization expired or was invalid. Start a new connection from Tools.'],
      ['cancelled','GitHub authorization was cancelled. Connect again when ready.'],
      ['token_expiry','Enable expiring user access tokens in the GitHub App settings, then reconnect.'],
      ['install_required','No authorized repositories were found. Install the app on selected repositories, then reconnect.'],
      ['write_permissions','The GitHub connector has been updated. Reconnect GitHub to refresh authorization.'],
      ['repository_limit','Select at most 50 repositories in GitHub installation settings, then reconnect.'],
      ['storage_error','CREW AI could not save the authorization. Ask the server administrator to check credential storage.'],
      ['network_error','CREW AI could not reach GitHub. Retry the connection.'],
      ['provider_error','GitHub authorization failed. Check the installation and app settings, then reconnect.'],
    ]);
    const selectedProject=(selection?.id || selection?.explicitNew) && projects.some(p=>p.id===selection.project)?selection.project:null;
    await switchProject(result && projects.some(p=>p.id===pid)?pid:(pendingChat?.project || selectedProject || 'personal'),true);
    if(result==='connected'||result==='error'){
      window.history.replaceState(null,'',window.location.pathname);
      await $('plugins-open').onclick();
      $('plugin-error').textContent=result==='connected'?'GitHub connected. Auto mode can use approved repositories.':(failures.get(reason)||'Connection failed. Check app installation, selected repositories and server configuration.');
    }
  }).catch(e=>{ui.status(e.message+' · Reload to retry project loading.');});
})();
