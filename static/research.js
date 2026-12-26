/* Research UI uses text nodes exclusively. Tool output is untrusted data. */
(() => {
  const byId = id => document.getElementById(id);
  let selected = new Set(), files = [], pending = false, busy = false, capabilities = {};
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  let refreshSeq=0;
  const scoped = path => globalThis.CrewWorkspace?.url(path) || path;
  const projectId=()=>globalThis.CrewWorkspace?.project?.id || 'personal';
  const enabled = key => !globalThis.CrewWorkspace || globalThis.CrewWorkspace.project.settings.plugins.includes(key);
  const updateUpload = value => globalThis.CrewWorkspace?.setUploading(value);
  const feedback = text => { byId('file-feedback').textContent = text; };
  async function request(path, options) {
    const r = await fetch(path, options);
    if (!r.ok) {
      let text = `Request failed (${r.status})`;
      try { text = (await r.json()).detail || text; } catch {}
      throw Error(text);
    }
    return r;
  }
  function controls() {
    const mode = byId('tool-mode');
    const off = mode?.value === 'off';
    const status=byId('mcp-availability');
    if(status)status.textContent=mode?.value!=='auto'?'Connected tools are available only in Auto mode.':
      'Auto uses connected tools after project review. Manage access under Tools.';
    if (mode) mode.disabled = busy || pending;
    byId('file-picker').disabled = pending || busy || !enabled('files') || !Number.isFinite(capabilities.upload_bytes);
    byId('web-search').disabled = off || busy || !capabilities.search || !enabled('web');
    byId('github-read').disabled = off || busy || pending || !capabilities.github || !enabled('github');
    if(byId('github-read').disabled)byId('github-read').checked=false;
    byId('allow-python').disabled = off || busy || !capabilities.python || !(enabled('python') || globalThis.CrewWorkspace?.project.settings.plugins.some(p=>p.includes('@')));
    byId('file-tools').setAttribute('aria-busy', String(pending));
    for (const el of byId('file-list').querySelectorAll('input,button')) el.disabled = pending || busy;
    byId('file-summary').textContent = `Files · ${selected.size} selected`;
    if(!capabilities.search || !enabled('web'))byId('web-search').checked=false;
    if(!capabilities.python || !(enabled('python') || globalThis.CrewWorkspace?.project.settings.plugins.some(p=>p.includes('@'))))byId('allow-python').checked=false;
    globalThis.CrewShell?.filesChanged(selected.size,busy);globalThis.CrewShell?.refreshTools();
  }
  byId('tool-mode')?.addEventListener('change', controls);
  function renderFiles() {
    byId('file-list').replaceChildren();
    selected = new Set([...selected].filter(id => files.some(f => f.id === id)));
    const pid=projectId();
    for (const file of files) {
      const li = node('li');
      const label = node('label');
      const input = node('input'); input.type = 'checkbox'; input.checked = selected.has(file.id);
      input.setAttribute('aria-label', `Use ${file.name}`);
      input.onchange = () => { if(pid!==projectId() || !li.isConnected)return;input.checked ? selected.add(file.id) : selected.delete(file.id); controls(); };
      label.append(input, node('span', `${file.name} · ${Math.ceil(file.size / 1024)} KB`));
      const download = node('a', 'Download'); download.href = scoped('/api/files/' + encodeURIComponent(file.id));
      download.download = file.name; download.setAttribute('aria-label', `Download ${file.name}`);
      const remove = node('button', 'Delete'); remove.type = 'button';
      remove.setAttribute('aria-label', `Delete file ${file.name}`);
      remove.onclick = async () => {
        if(pid!==projectId() || !li.isConnected || pending || busy)return;
        if (!confirm(`Delete ${file.name}? Excerpts already saved in chats will remain.`)) return;
        if(pid!==projectId() || !li.isConnected)return;
        pending = true; updateUpload(true); controls();
        try {
          await request(scoped('/api/files/' + encodeURIComponent(file.id)), {method: 'DELETE'});
          files = files.filter(f => f.id !== file.id); selected.delete(file.id);
          renderFiles(); feedback('File deleted. Saved chat excerpts remain.');
        } catch (error) { feedback(error.message); }
        finally { pending = false; updateUpload(false); controls(); }
      };
      const indexed=Boolean(file.knowledge && file.knowledge.status==='indexed');
      const index=node('button',indexed?'Remove from knowledge':'Add to knowledge');
      index.type='button';index.setAttribute('aria-pressed',String(indexed));
      index.setAttribute('aria-label',(indexed?'Remove from knowledge: ':'Add to knowledge: ')+file.name);
      index.onclick=async()=>{
        if(pid!==projectId() || !li.isConnected || pending || busy || !enabled('files'))return;
        pending=true;updateUpload(true);controls();
        try {
          const response=await request(scoped('/api/files/'+encodeURIComponent(file.id)+'/index'),{method:indexed?'DELETE':'POST'});
          if(pid!==projectId())return;
          file.knowledge=indexed?null:await response.json();
          renderFiles();feedback(indexed?'Removed from future knowledge retrieval.':'Indexed locally. Relevant excerpts may be used in Auto mode.');
        } catch(error){feedback(error.message);}
        finally {pending=false;updateUpload(false);controls();}
      };
      li.append(label,download,index,remove); byId('file-list').append(li);
    }
    if (!files.length) byId('file-list').append(node('li', 'Upload files to use them in a message.'));
    controls();
  }
  byId('file-picker').onchange = async event => {
    pending = true; updateUpload(true); controls();
    const chosen = [...event.target.files];
    let failure = false;
    for (const file of chosen) {
      if (file.size > capabilities.upload_bytes) {
        feedback(`${file.name} exceeds this server's upload size.`); failure = true; break;
      }
      feedback(`Uploading and extracting ${file.name}…`);
      try {
        const saved = await (await request(scoped('/api/files?name=' + encodeURIComponent(file.name)),
          {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file})).json();
        files.unshift(saved); selected.add(saved.id); renderFiles();
      } catch (error) { feedback(`${file.name}: ${error.message}`); failure = true; break; }
    }
    if (!failure) feedback('Files ready. Selected excerpts will be included with your next message.');
    event.target.value = ''; pending = false; updateUpload(false); controls();
  };
  byId('files-refresh').onclick = () => refresh();
  byId('tools-retry').onclick = () => refresh();
  async function refresh(restore) {
    if (busy) return;
    const own=++refreshSeq;
    pending = true; controls();
    try {
      const [caps,items] = await Promise.all([
        request(scoped('/api/capabilities')).then(r=>r.json()), request(scoped('/api/files')).then(r=>r.json())]);
      if(own!==refreshSeq)return;
      capabilities=caps;files=items;
      if(restore)selected=new Set(restore);
      byId('research-notice').textContent = `PDF, text, Markdown, CSV and code · ${Math.floor(capabilities.upload_bytes / 1048576)} MB per file. ` +
        (capabilities.search ? 'Built-in web search is best-effort and sends queries to search engines. ' : 'Web search is not connected. ') +
        (capabilities.python ? `Python runs offline in a disposable container (${capabilities.runner?.seconds ?? 'server-defined'} seconds/run,  ${capabilities.auto_progress ? 'Auto: progress-based calls; Manual: bounded calls' : capabilities.python_calls+' default calls/turn'}).` : 'Python runner is not ready.');
      byId('tools-error').hidden=true;
      renderFiles(); feedback('');
    } catch (error) { if(own===refreshSeq){
      const message=error.message + ' Refresh tools to retry.';
      feedback(message);byId('research-notice').textContent=message;
      byId('tools-error-message').textContent='Could not refresh files and tools: '+error.message;
      byId('tools-error').hidden=false;
    } }
    finally { if(own===refreshSeq){pending = false; controls();} }
  }
  function safeWeb(value) {
    try {
      const u = new URL(value);
      return ['https:', 'http:'].includes(u.protocol) && !u.username && !u.password ? u.href : null;
    } catch { return null; }
  }
  function renderWriteProposals(parent,evidence){
    const proposals=evidence.write_proposals || [];
    let section=parent.querySelector('.write-proposal-evidence');
    if(!proposals.length){section?.remove();return;}
    if(!section){section=node('section',undefined,'write-proposal-evidence');section.append(node('strong','Historical operation record'));parent.append(section);}
    const pid=globalThis.CrewWorkspace?.project?.id || 'personal';
    for(const proposal of proposals){
      if(!proposal.proposal_id || !proposal.digest)continue;
      let card=[...section.querySelectorAll('.approval-card')].find(el=>el.dataset.proposalId===proposal.proposal_id);
      if(card){card.refreshApproval?.();continue;}
      card=node('section',undefined,'approval-card');card.dataset.proposalId=proposal.proposal_id;
      const state=node('p','Loading exact approved operation…'),detail=node('details');
      const heading=node('summary','Review exact arguments and SHA-256');detail.append(heading);
      const args=node('pre'),digest=node('p'),receipt=node('pre');
      detail.append(args,digest);receipt.hidden=true;
      const reconciliation=node('details'),reconSummary=node('summary','Reconcile verified outcome'),reconHint=node('p','Independently inspect the operation target first. This records your verification only; it never executes or retries a write.');
      const outcome=node('select');for(const [value,label] of [['','Select verified outcome'],['not_applied','Verified not applied'],['applied','Verified applied']]){const opt=node('option',label);opt.value=value;outcome.append(opt);}
      const verification=node('textarea');verification.placeholder='Describe the independent evidence (for example, a checked branch URL or exact read-back result).';verification.maxLength=2000;verification.setAttribute('aria-label','Independent verification evidence');
      const settle=node('button','Record verified outcome');settle.type='button';settle.disabled=true;
      reconciliation.append(reconSummary,reconHint,outcome,verification,settle);reconciliation.hidden=true;
      card.append(state,detail,receipt,reconciliation);section.append(card);
      let latest=null,pending=false,loading=false;
      const url='/api/mcp/write/proposals/'+encodeURIComponent(proposal.proposal_id)+'?project_id='+encodeURIComponent(pid);
      const current=()=>card.isConnected && (globalThis.CrewWorkspace?.project?.id || 'personal')===pid;
      function update(row){
        if(!current() || row.id!==proposal.proposal_id || row.digest!==proposal.digest || row.project_id!==pid)return;
        latest=row;state.textContent=row.tool_name+' · '+row.state;
        args.textContent=JSON.stringify(row.arguments,null,2).replace(/[\u202a-\u202e\u2066-\u2069\u200b-\u200f\ufeff]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
        digest.textContent='SHA-256: '+row.digest+' · expires '+new Date(row.expires*1000).toLocaleString();
        receipt.hidden=!(row.result_text||row.reconciliation_text);
        receipt.textContent=[row.result_text,row.reconciliation_text?'User-verified '+row.reconciliation_outcome+': '+row.reconciliation_text:''].filter(Boolean).join('\n\n');
        reconciliation.hidden=row.state!=='unknown';checkReconcile();
        if(row.state==='pending')state.textContent+=' · Historical proposal; cannot execute in this chat.';
      }
      card.refreshApproval=async()=>{
        if(loading || pending || !current())return;
        if(latest && !['pending','dispatching_or_unknown','unknown'].includes(latest.state))return;
        loading=true;try{update(await (await request(url,{cache:'no-store'})).json());}catch(e){state.textContent='Approval status unavailable: '+e.message;}finally{loading=false;}
      };

      function checkReconcile(){settle.disabled=pending || !latest || latest.state!=='unknown' || !outcome.value || verification.value.trim().length<10 || !detail.open;}
      detail.addEventListener('toggle',checkReconcile);outcome.addEventListener('change',checkReconcile);verification.addEventListener('input',checkReconcile);
      settle.onclick=async()=>{
        if(settle.disabled || !current())return;
        if(!confirm('Record your independently verified outcome? This does not execute or resume the old write. New writes still need fresh approval.'))return;
        pending=true;checkReconcile();
        try{const target='/api/mcp/write/proposals/'+encodeURIComponent(proposal.proposal_id)+'/reconcile?project_id='+encodeURIComponent(pid);
          update(await (await request(target,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({digest:proposal.digest,outcome:outcome.value,verification:verification.value.trim()})})).json());}
        catch(e){state.textContent='Reconciliation failed: '+e.message;latest=null;}
        finally{pending=false;await card.refreshApproval();if(latest)update(latest);}
      };
      card.refreshApproval();
    }
  }
  function renderSources(parent, evidence) {
    renderWriteProposals(parent,evidence);
    parent.querySelector('.research-sources')?.remove();
    parent.querySelector('.verification-status')?.remove();
    parent.querySelector('.operation-overview')?.remove();
    const plan=evidence.adaptive_plan;
    if (Array.isArray(plan?.steps) && plan.steps.length) {
      const overview=node('details',undefined,'operation-overview');
      const complete=plan.steps.filter(step=>step.state==='complete').length;
      const label=plan.complete?'Operations verified':plan.state==='blocked'?'Operations incomplete':'Operations in progress';
      overview.append(node('summary',label+' · '+complete+'/'+plan.steps.length));
      const list=node('ul');
      for(const step of plan.steps){
        const item=node('li'),name=node('span',step.goal,'operation-name');
        if(step.tool || step.label)name.append(node('small',[step.tool,step.label].filter(Boolean).join(' · ')));
        const state=node('span',String(step.state||'pending').replaceAll('_',' '),'operation-state');
        state.dataset.state=step.state||'pending';
        item.append(name,state);list.append(item);
      }
      overview.append(list);
      if(plan.coverage_missing?.length && plan.state==='blocked')overview.append(node('p','Unverified: '+plan.coverage_missing.join('; '),'tool-warning'));
      parent.append(overview);
    }
    const verification=evidence.verification;
    if(verification?.status==='no_result')parent.append(node('p','No external result was returned. This response is not grounded by an external result.','verification-status tool-warning'));
    if (!evidence.sources?.length && !evidence.warnings?.length && !evidence.tool_receipts?.length && !verification) return;
    const details = node('details', undefined, 'research-sources');
    const count=evidence.sources?.length||0;
    details.append(node('summary', count? `Sources & tool activity · ${count}`:'Tool activity'));
    if(count)details.append(node('p', 'These excerpts were supplied to the model. Check that they support its claims.', 'source-note'));
    if(verification?.status==='not_used')details.append(node('p','No external tool result was gathered for this turn.','source-note'));
    if(verification?.status==='returned')details.append(node('p','An external result was returned. This alone does not verify the model’s answer.','source-note'));
    if(verification?.note)details.append(node('p',verification.note,'source-note'));
    for(const receipt of evidence.tool_receipts||[]){
      const row=node('div',undefined,'source-card');
      const name=receipt.tool_name||receipt.kind||'Tool';
      row.append(node('b',[receipt.label,name,receipt.status].filter(Boolean).join(' · ')));details.append(row);
    }
    for (const warning of evidence.warnings || []) details.append(node('p', warning, 'tool-warning'));
    for (const source of evidence.sources || []) {
      const card = node('section', undefined, 'source-card');
      card.append(node('b', `[${source.label}] ${source.name} · ${source.locator}`));
      const href = source.kind === 'file' ? scoped('/api/files/' + encodeURIComponent(source.source_id)) : safeWeb(source.url);
      if (href) {
        const link = node('a', source.kind === 'file' ? 'Download file' : source.url);
        link.href = href;
        if (source.kind === 'web') { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
        else link.download = source.name;
        card.append(link);
      }
      if(source.knowledge_ref)card.append(node('small','Project knowledge · indexed version '+source.knowledge_ref.version+' · local retrieval'));
      if (source.retrieved) card.append(node('small', `Retrieved ${new Date(source.retrieved).toLocaleString()}`));
      card.append(node('pre', source.text)); details.append(card);
    }
    parent.append(details);
  }
  function renderArtifacts(parent,evidence) {
    parent.querySelector('.artifact-results')?.remove();
    const artifacts=evidence.artifacts || [];
    if(!Array.isArray(artifacts) || !artifacts.length)return;
    const panel=node('section',undefined,'artifact-results');
    panel.setAttribute('aria-label','Generated files');
    panel.append(node('h3','Generated files'));
    for(const item of artifacts) {
      if(!item || typeof item.filename!=='string' || !/^[a-f0-9]{64}$/.test(item.artifact_id))continue;
      const card=node('div',undefined,'artifact-card');
      const text=node('div',undefined,'artifact-info');
      text.append(node('strong',item.filename));
      const ready=item.lifecycle==='ready' && Number.isSafeInteger(item.byte_size) && item.byte_size>0 && /^[a-f0-9]{64}$/.test(item.sha256);
      text.append(node('small',ready?Math.ceil(item.byte_size/1024)+' KB · verified bytes'+(item.version>1?' · v'+item.version:''):(item.availability_reason || 'File unavailable')));
      const extension=/\.([a-z0-9]{1,8})$/i.exec(item.filename)?.[1];
      const format=extension?.toUpperCase().slice(0,5)||'FILE';
      card.append(node('span',format,'artifact-format'),text);
      if(ready) {
        const link=node('a','Download');
        link.href=scoped('/api/artifacts/'+encodeURIComponent(item.artifact_id)+'/download');
        link.download=item.filename;
        link.setAttribute('aria-label','Download '+item.filename);
        const actions=node('div',undefined,'artifact-actions');actions.append(link);
        if(['text/plain','text/csv','text/markdown','application/json','application/pdf'].includes(item.media_type)){
          const pid=projectId(),reuse=node('button','Use in chat');reuse.type='button';
          reuse.onclick=async()=>{
            if(pid!==projectId() || !card.isConnected || busy || pending || !enabled('files'))return;
            pending=true;updateUpload(true);controls();reuse.disabled=true;
            const status=node('small','Preparing file…');status.setAttribute('role','status');text.append(status);
            try{
              const saved=await (await request(scoped('/api/artifacts/'+encodeURIComponent(item.artifact_id)+'/reuse'),{method:'POST'})).json();
              if(pid!==projectId())return;
              if(!files.some(f=>f.id===saved.id))files.unshift(saved);
              selected.add(saved.id);renderFiles();status.textContent='Selected for your next message.';
              reuse.textContent='Selected';reuse.setAttribute('aria-pressed','true');
            }catch(error){status.textContent=error.message;}
            finally{pending=false;updateUpload(false);controls();reuse.disabled=false;}
          };
          actions.append(reuse);
        }
        if(item.media_type==='application/vnd.openxmlformats-officedocument.presentationml.presentation'){
          const inspect=node('button','Inspect slides');inspect.type='button';
          const preview=node('section',undefined,'artifact-inspection');preview.hidden=true;
          preview.setAttribute('aria-live','polite');inspect.setAttribute('aria-expanded','false');
          const pid=projectId();
          inspect.onclick=async()=>{
            if(pid!==projectId()||!card.isConnected)return;
            if(!preview.hidden){preview.hidden=true;inspect.setAttribute('aria-expanded','false');return;}
            preview.hidden=false;inspect.setAttribute('aria-expanded','true');inspect.disabled=true;
            preview.replaceChildren(node('p','Reading verified presentation…'));
            try{
              const data=await (await request(scoped('/api/artifacts/'+encodeURIComponent(item.artifact_id)+'/inspection'),{cache:'no-store'})).json();
              if(pid!==projectId()||!card.isConnected)return;
              preview.replaceChildren(node('strong',data.slide_count+' slides'),
                node('p','Extracted local slide text. This does not verify layout, images or factual accuracy.','source-note'));
              if(data.approved_slide_count!=null)preview.append(node('p',
                data.slide_count_matches?'Matches the approved '+data.approved_slide_count+'-slide request.':
                'Review required: approved '+data.approved_slide_count+' slides, received '+data.slide_count+'.',
                data.slide_count_matches?'source-note':'tool-warning'));
              const list=node('ul');
              for(const slide of data.slides||[])list.append(node('li','Slide '+slide.number+' — '+(slide.has_text?slide.text+(slide.text_truncated?'…':''):'No extractable text')));
              preview.append(list);
            }catch(error){preview.replaceChildren(node('p','Slide inspection unavailable: '+error.message,'tool-warning'));}
            finally{inspect.disabled=false;}
          };
          actions.append(inspect);card.append(actions,preview);
        }else card.append(actions);
      }
      panel.append(card);
    }
    if(panel.children.length>1){
      const before=parent.querySelector(':scope > .operation-receipts, :scope > .response-actions, :scope > .research-sources');
      if(before)parent.insertBefore(panel,before);else parent.append(panel);
    }
  }
  function renderPython(parent, result, running = false) {
    parent.querySelector('.python-running')?.remove();
    const details = node('details', undefined, 'python-result' + (running ? ' python-running' : ''));
    details.open = true;
    const state = running ? 'Running…' : result.timed_out ? 'Timed out' :
      result.exit_code === 0 ? (result.document_validation ? (result.document_validation.accepted.length ? 'Document verified' : 'No verified document') : 'Completed') : result.exit_code === null ? 'Unavailable' : `Exit ${result.exit_code}`;
    details.append(node('summary', (result.plugin?.key || 'Python') + ' · ' + state));
    if(result.plugin)details.append(node('p', 'Plugin SHA-256: '+result.plugin.digest));
    const inspection=node('details',undefined,'execution-code');inspection.append(node('summary','View Python code'));
    const code = node('pre'); code.append(node('code', result.code)); inspection.append(code);details.append(inspection);
    if (!running) {
      details.append(node('b', 'Standard output'), node('pre', result.stdout || '(empty)'));
      if (result.stderr) details.append(node('b', 'Standard error'), node('pre', result.stderr));
      if (result.truncated) details.append(node('p', 'Output reached the runner resource limit.', 'tool-warning'));
      if(result.document_validation){const v=result.document_validation;details.append(node('p',v.accepted.length?'Structurally verified: '+v.accepted.map(x=>x.toUpperCase()).join(', ')+'. Content accuracy and visual quality are not guaranteed.':'No requested document passed verification.',v.accepted.length?'source-note':'tool-warning'));if(v.rejected.length)details.append(node('p','Rejected files: '+v.rejected.join(', '),'tool-warning'));}
      if(result.managed_artifacts && result.artifacts?.length){
        details.append(node('p','Generated files are available in the verified files section after the run is saved.','source-note'));
      }
      for (const artifact of result.managed_artifacts?[]:(result.artifacts || [])) {
        const button = node('button', `Download ${artifact.name} (${artifact.size} bytes)`); button.type = 'button';
        button.onclick = () => {
          try {
            const bytes = Uint8Array.from(atob(artifact.data), c => c.charCodeAt(0));
            const url = URL.createObjectURL(new Blob([bytes], {type: 'application/octet-stream'}));
            const link = node('a'); link.href = url; link.download = artifact.name.replace(/[\/\\\x00-\x1f]/g, '_');
            link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
          } catch { button.textContent = 'Download failed — reopen the saved chat to retry'; }
        };
        details.append(button);
        if(artifact.sha256)details.append(node('small','Artifact SHA-256: '+artifact.sha256));
      }
    }
    parent.append(details);
  }
  function renderContext(parent,allocation){
    parent.querySelector('.context-result')?.remove();
    const details=node('details',undefined,'metrics context-result');details.append(node('summary',`Context usage${allocation.omitted_messages ? ' · '+allocation.omitted_messages+' messages omitted' : ''}`),node('p',`Input estimate ${allocation.input_bytes}/${allocation.budget_bytes} UTF-8 bytes · ${allocation.omitted_messages} historical messages omitted · not tokenizer counts`));if(allocation.generation){const g=allocation.generation;details.append(node('p',`Auto allocation: ${g.context.toLocaleString()} context tokens · up to ${g.output_tokens.toLocaleString()} output tokens per model call · summary history`));if(!g.metadata_verified)details.append(node('p','Model metadata unavailable; conservative context fallback used.','tool-warning'));}parent.append(details);
  }
  function renderMemory(parent,memory) {
    const old=parent.querySelector('.memory-result');
    const wasOpen=old?.open || false;
    old?.remove();
    if(!memory || (!memory.capture_status && !(memory.used||[]).length && !(memory.saved||[]).length && !(memory.episodes||[]).length && !memory.episodic_retrieval && !memory.summary && !(memory.warnings||[]).length && !Object.keys(memory.capture_metrics||{}).length && !Object.keys(memory.summary_metrics||{}).length))return;
    const details=node('details',undefined,'memory-result');
    details.open=wasOpen;
    const capturePending=memory.capture_status==='queued' || memory.capture_status==='running';
    const captureLabel=capturePending?' · capture pending':memory.capture_status==='skipped'?' · capture skipped':memory.capture_status==='failed'?' · capture failed':'';
    details.append(node('summary',`Memory · ${(memory.used||[]).length} used · ${(memory.saved||[]).length} saved${(memory.episodes||[]).length ? ' · '+memory.episodes.length+' past exchanges' : ''}${captureLabel}`));
    if(capturePending)details.append(node('p','Your response is saved. Automatic memory capture runs when inference is idle.'));
    for(const [label,items] of [['Recalled project facts',memory.used||[]],['Saved from your message',memory.saved||[]]]) {
      if(!items.length)continue;details.append(node('b',label));const list=node('ul');
      for(const item of items)list.append(node('li',item.key+': '+item.text));details.append(list);
    }
    if((memory.episodes||[]).length){
      details.append(node('b','Relevant past conversations'));
      const list=node('ul');
      for(const episode of memory.episodes){
        const item=node('li');
        item.append(node('p',episode.user_text||''));
        if(episode.answer)item.append(node('small','Prior reply: '+episode.answer));
        const open=node('button','Open source chat','episode-source');
        open.type='button';
        const sourceProject=projectId();
        open.onclick=()=>{
          const ui=globalThis.CrewChatUI;
          if(projectId()!==sourceProject || !ui)return;
          if(!ui.canNavigate()){ui.status('Finish or stop the current response before opening another chat.');return;}
          ui.openChat(episode.conversation_id);
        };
        item.append(open);
        list.append(item);
      }
      details.append(list);
    }
    if(memory.episodic_retrieval){
      const e=memory.episodic_retrieval;
      details.append(node('small',(e.method==='semantic'?'Past conversations: semantic retrieval ('+e.indexed+'/'+e.total+' indexed)':e.method==='disabled'?'Past conversations: disabled':'Past conversations: semantic unavailable')+(e.reason?' · '+e.reason:'')));
    }
    if(memory.summary)details.append(node('p','Earlier conversation summary (model-generated'+(memory.summary.truncated?', shortened':'')+'): '+memory.summary.summary),node('small',`Source messages ${memory.summary.from_message_id}–${memory.summary.through_message_id}`));
    if(memory.retrieval){
      const r=memory.retrieval;
      const recallLabel=r.method==='semantic'?'Recall: local semantic retrieval ('+r.indexed+'/'+r.total+' notes indexed)':r.method==='disabled'?'Recall: disabled':r.method==='unavailable'?'Recall: semantic unavailable':'Recall: historical retrieval method';
      details.append(node('small',recallLabel+(r.reason?' · '+r.reason:'')));
    }
    for(const warning of memory.warnings||[])details.append(node('p',warning,'tool-warning'));
    if(Object.keys(memory.summary_metrics||{}).length || Object.keys(memory.capture_metrics||{}).length)details.append(node('small',`Memory tokens: summary ${memory.summary_metrics?.prompt_eval_count||0} in / ${memory.summary_metrics?.eval_count||0} out · capture ${memory.capture_metrics?.prompt_eval_count||0} in / ${memory.capture_metrics?.eval_count||0} out`));
    if(memory.capture_s || memory.maintenance_s)details.append(node('small',`Memory maintenance: ${((memory.capture_s||0)+(memory.maintenance_s||0)).toFixed(2)}s`));
    parent.append(details);
    const ref=memory.capture_ref;
    if(capturePending && ref && typeof ref.conversation_id==='string' && Number.isSafeInteger(ref.message_id)){
      const project=globalThis.CrewWorkspace?.project.id;
      const url=scoped('/api/conversation-memory/'+encodeURIComponent(ref.conversation_id)+'/captures/'+encodeURIComponent(ref.message_id));
      const active=()=>details.isConnected && globalThis.CrewWorkspace?.project.id===project;
      let delay=750;
      async function refreshCapture(){
        if(!active())return;
        if(document.hidden){setTimeout(refreshCapture,1500);return;}
        try{
          const r=await fetch(url,{cache:'no-store',signal:AbortSignal.timeout(5000)});
          if(!active())return;
          if(r.status===404){
            renderMemory(parent,{...memory,capture_status:'skipped',warnings:[...(memory.warnings||[]),'Memory capture no longer exists.']});
            return;
          }
          if(!r.ok)throw Error('Memory status unavailable');
          const updated=await r.json();
          if(!active())return;
          if(updated.capture_status==='queued' || updated.capture_status==='running'){
            delay=1000;
          }else{
            renderMemory(parent,updated);
            return;
          }
        }catch{
          delay=Math.min(delay*2,15000);
        }
        if(active())setTimeout(refreshCapture,delay);
      }
      setTimeout(refreshCapture,delay);
    }
  }
  globalThis.CrewResearch = {
    snapshot() {
      if (pending) throw Error('Wait for file upload or extraction to finish.');
      const tool_mode = byId('tool-mode')?.value || 'manual';
      return {tool_mode, execution_engine:'graph', file_ids: tool_mode !== 'off' && enabled('files') ? [...selected] : [], web_search: tool_mode !== 'off' && byId('web-search').checked && !!capabilities.search && enabled('web'),
        python: tool_mode !== 'off' && byId('allow-python').checked && !byId('allow-python').disabled && !!capabilities.python,
        github: tool_mode !== 'off' && byId('github-read').checked && !byId('github-read').disabled && !!capabilities.github};
    },
    refresh,
    setBusy(value) { busy = value; controls(); },
    reset({projectChanged=false}={}) { ++refreshSeq; pending=false;if(projectChanged){files=[];capabilities={};}selected.clear();byId('web-search').checked=false;byId('allow-python').checked=false;byId('github-read').checked=false;renderFiles(); },
    refreshApprovals(parent){for(const card of parent.querySelectorAll('.approval-card'))card.refreshApproval?.();},
    render(parent, evidence) {
      if(evidence.context)renderContext(parent,evidence.context);
      renderMemory(parent,evidence.memory);
      renderSources(parent, evidence);
      renderArtifacts(parent,evidence);
      for (const result of evidence.python || []) renderPython(parent, result);
    },
    event(parent, item) {
      if (item.type === 'memory')renderMemory(parent,item.memory);
      if (item.type === 'context')renderContext(parent,item.allocation);
      if (item.type === 'sources') {renderSources(parent,item.evidence);renderArtifacts(parent,item.evidence);}
      if (item.type === 'tool_start') renderPython(parent, {code: item.code,plugin:item.plugin}, true);
      if (item.type === 'tool_result') renderPython(parent, item.result);
    }
  };
  refresh();
})();
