/* Scheduled tasks are server-backed. Describing a schedule only creates a draft. */
(() => {
  'use strict';
  const $=id=>document.getElementById(id), ui=globalThis.CrewChatUI;
  const dialog=$('tasks-dialog');
  const node=(tag,text,cls)=>{
    const el=document.createElement(tag);
    if(text!==undefined)el.textContent=text;
    if(cls)el.className=cls;
    return el;
  };
  const send=(method,body)=>({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const currentProject=()=>globalThis.CrewWorkspace?.project?.id || 'personal';
  const path=(suffix='',pid=currentProject())=>'/api/tasks'+suffix+'?project_id='+encodeURIComponent(pid);
  const getJson=async(url,options)=> (await ui.api(url,options)).json();
  let seq=0, busy=false, editing=null, tasks=[];
  const opened=()=>dialog.open;
  const message=text=>{$('tasks-feedback').textContent=text;};
  const timezone=()=>Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const dateString=seconds=> {
    if(!seconds)return '—';
    const date=new Date(seconds*1000);
    return Number.isNaN(date.valueOf())?'—':date.toLocaleString();
  };
  const weekdays=['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
  const stateName=value=>String(value||'pending').replaceAll('_',' ');
  function scheduleText(schedule) {
    if(!schedule)return 'Schedule unavailable';
    const when=schedule.kind==='once'?schedule.date:schedule.kind==='weekly'?'Every '+weekdays[schedule.weekday]:'Every day';
    return when+' at '+schedule.time+' · '+schedule.timezone;
  }
  function toggleBusy(value) {
    busy=value;
    for(const el of dialog.querySelectorAll('input,select,textarea,button'))el.disabled=value;
    $('task-save').disabled=value || !$('task-model').value;
  }
  const button=(title,action,cls)=>{
    const el=node('button',title,cls);el.type='button';el.disabled=busy;el.onclick=action;return el;
  };
  function populateModels(saved='') {
    const current=$('model').value;
    const models=[...$('model').options].map(option=>option.value).filter(Boolean);
    if(saved && !models.includes(saved))models.unshift(saved);
    if(!models.length && current)models.push(current);
    const choices=$('task-model');choices.replaceChildren();
    for(const model of models){const option=node('option',globalThis.CrewModelLabel?.(model)||'Other model');option.value=model;choices.append(option);}
    if(!models.length){const option=node('option','No model available');option.value='';choices.append(option);}
    choices.value=saved || current || models[0] || '';
    $('task-save').disabled=busy || !choices.value;
  }
  function kindChanged(){
    const kind=$('task-kind').value;
    $('task-date-label').hidden=kind!=='once';$('task-date').required=kind==='once';
    $('task-weekday-label').hidden=kind!=='weekly';
  }
  $('task-kind').onchange=kindChanged;
  function resetForm(){
    editing=null;$('task-form').hidden=true;$('task-draft-form').hidden=true;
    $('task-request').value='';
  }
  function fillForm(task=null,{draft=false}={}) {
    editing=!draft&&task?.id?task:null;
    $('task-form-heading').textContent=editing?'Edit task':draft?'Review task draft':'New task';
    $('task-edit-hint').hidden=!editing;
    $('task-title').value=task?.title||'';
    $('task-prompt').value=task?.prompt||'';
    populateModels(task?.model||'');
    const schedule=task?.schedule||{};
    $('task-kind').value=schedule.kind||'daily';
    $('task-time').value=schedule.time||'09:00';
    $('task-date').value=schedule.date||'';
    $('task-weekday').value=String(schedule.weekday??0);
    $('task-timezone').value=schedule.timezone||timezone();
    $('task-draft-form').hidden=!!editing;
    $('task-form').hidden=false;kindChanged();
    $('task-title').focus();
  }
  function bodyFromForm(){
    const kind=$('task-kind').value;
    const schedule={kind,time:$('task-time').value,timezone:$('task-timezone').value.trim()};
    if(kind==='once')schedule.date=$('task-date').value;
    if(kind==='weekly')schedule.weekday=Number($('task-weekday').value);
    const body={title:$('task-title').value.trim(),prompt:$('task-prompt').value.trim(),model:$('task-model').value,schedule};
    if(!body.title || !body.prompt)throw Error('Enter a name and instructions.');
    return body;
  }
  async function refresh(){
    const own=++seq,pid=currentProject();
    try{
      const result=await getJson(path('',pid));
      if(own!==seq || !opened() || pid!==currentProject())return;
      if(!Array.isArray(result.tasks))throw Error('Task list response is invalid.');
      tasks=result.tasks;render();
      if(!$('tasks-feedback').textContent || $('tasks-feedback').textContent==='Loading tasks…')message('');
    }catch(error){if(own===seq && opened() && pid===currentProject())message(error.message);}
  }
  async function mutate(action,success,onComplete){
    if(busy)return;const pid=currentProject();toggleBusy(true);message('Saving…');let confirmed=false;
    try{
      await action();confirmed=true;
      if(pid!==currentProject() || !opened())return;
      if(onComplete)onComplete();
      message(success);
      await refresh();
    }catch(error){
      if(pid===currentProject() && opened())message(confirmed?success+' Refresh failed.':error.message);
    }finally{toggleBusy(false);}
  }
  function status(task){
    if(!task.enabled)return 'Paused';
    if(task.next_run_at)return 'Scheduled';
    if(task.last_run)return stateName(task.last_run.status);
    return 'No future runs';
  }
  function render(){
    const list=$('task-list');list.replaceChildren();
    if(!tasks.length){list.append(node('p','No scheduled tasks. Create one to run a prompt later.'));return;}
    for(const task of tasks){
      const card=node('article',undefined,'task-card');
      const head=node('div',undefined,'task-head');
      const badge=node('span',status(task),'task-state');
      badge.dataset.state=task.enabled?'enabled':'paused';
      head.append(node('h3',task.title),badge);card.append(head);
      card.append(node('p',scheduleText(task.schedule)),node('p',task.next_run_at?'Next run: '+dateString(task.next_run_at):'No future occurrence scheduled.'));
      if(task.last_run)card.append(node('p','Latest run: '+stateName(task.last_run.status)+' · '+dateString(task.last_run.due_at)));
      const details=node('details');details.append(node('summary','Instructions'),node('p',task.prompt),node('small',globalThis.CrewModelLabel?.(task.model)||'Other model'));
      card.append(details);
      const actions=node('div',undefined,'tool-actions');
      actions.append(button('Edit',()=>fillForm(task)), button(task.enabled?'Pause':'Resume',()=>{
        mutate(()=>getJson(path('/'+encodeURIComponent(task.id)),send('PATCH',{enabled:!task.enabled})),task.enabled?'Task paused. Already queued work may continue.':'Task resumed.');
      }), button('Delete',()=>{
        if(confirm('Delete this task? Previously launched runs remain in activity.'))mutate(
          ()=>ui.api(path('/'+encodeURIComponent(task.id)),{method:'DELETE'}),'Task deleted.',()=>{if(editing?.id===task.id)resetForm();});
      }));
      const history=node('details');history.className='task-history';
      history.append(node('summary','Run history'));
      const content=node('div');history.append(content);
      history.addEventListener('toggle',()=>{if(history.open)loadHistory(task,content);});
      card.append(actions,history);list.append(card);
    }
  }
  async function loadHistory(task,target){
    const pid=currentProject();target.replaceChildren(node('p','Loading history…'));
    try{
      const result=await getJson(path('/'+encodeURIComponent(task.id)+'/runs',pid));
      if(!target.isConnected || !opened() || pid!==currentProject())return;
      target.replaceChildren();
      if(!Array.isArray(result.runs))throw Error('Task history response is invalid.');
      for(const run of result.runs){
        const row=node('section',undefined,'task-run');
        row.append(node('strong',stateName(run.status)),node('p','Scheduled: '+dateString(run.due_at)));
        if(run.error)row.append(node('p',run.error,'task-error'));
        if(run.next_attempt_at)row.append(node('small','Next attempt: '+dateString(run.next_attempt_at)));
        if(run.skipped_count)row.append(node('p',run.skipped_count+' overlapping or missed occurrence(s) skipped.'));
        if(run.analysis_run_id)row.append(button('Open run',()=>globalThis.CrewWorkspace.openRun(run.analysis_run_id)));
        else if(task.enabled && ['failed','waiting_provider','retrying'].includes(run.status))row.append(button('Retry occurrence',()=>{
          if(confirm('Retry this scheduled occurrence? A linked run has not been created.'))mutate(()=>getJson(path('/'+encodeURIComponent(task.id)+'/runs/'+encodeURIComponent(run.id)+'/retry',pid),{method:'POST'}),'Retry requested.');
        }));
        target.append(row);
      }
      if(!result.runs.length)target.append(node('p','No runs yet.'));
    }catch(error){if(target.isConnected && opened() && pid===currentProject())target.replaceChildren(node('p',error.message,'task-error'));}
  }
  $('tasks-open').onclick=()=>{
    if(busy)return; resetForm();dialog.showModal();message('Loading tasks…');$('task-list').replaceChildren();refresh();
  };
  $('tasks-refresh').onclick=()=>{if(!busy){message('Loading tasks…');refresh();}};
  $('task-new').onclick=()=>fillForm();
  $('task-cancel').onclick=()=>{if(!busy)resetForm();};
  $('task-model').onchange=()=>{$('task-save').disabled=!$('task-model').value;};
  $('task-form').onsubmit=event=>{
    event.preventDefault();if(busy)return;
    let body;
    try{body=bodyFromForm();}catch(error){message(error.message);return;}
    const id=editing?.id;
    if(!id)body.project_id=currentProject();
    mutate(()=>getJson(id?path('/'+encodeURIComponent(id)):'/api/tasks',send(id?'PATCH':'POST',body)),
      id?'Task updated.':'Task scheduled.',resetForm);
  };
  $('task-draft-form').onsubmit=async event=>{
    event.preventDefault();if(busy)return;
    const pid=currentProject(), request=$('task-request').value.trim(),model=$('task-model').value;
    if(!model){message('Select an available model first.');return;}
    toggleBusy(true);message('Preparing draft…');
    try{
      const result=await getJson('/api/tasks/draft',send('POST',{request,project_id:pid,timezone:$('task-timezone').value.trim()||timezone(),model}));
      if(pid!==currentProject() || !opened())return;
      if(!result.draft)throw Error('No task draft was returned.');
      fillForm(result.draft,{draft:true});message('Review the instructions and schedule, then save.');
    }catch(error){if(pid===currentProject() && opened())message(error.message);}
    finally{toggleBusy(false);}
  };
  dialog.addEventListener('cancel',event=>{if(busy)event.preventDefault();});
  dialog.addEventListener('close',()=>{++seq;resetForm();});
  const close=dialog.querySelector('[data-close]');
  close.onclick=()=>{if(!busy)dialog.close();};
})();
