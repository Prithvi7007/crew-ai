const $ = id => document.getElementById(id);
let cid = null, busy = false, connected = false;
let searchSeq = 0, currentQuery = '', renamePending = false, deletePending = false;
let selectedTitle = '';
let chatViewSeq = 0, durableView = null, chatOpening = false, chatRestoreFailed=false;
const scoped = path => globalThis.CrewWorkspace?.url(path) || path;
let connectionSeq = 0, healthPending = false, activitySignature = '';
const welcome = $('messages').innerHTML;

async function api(path, opts = {}) {
  const response = await fetch(path, opts);
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try { message = (await response.json()).detail || message; } catch {}
    const error = Error(message);
    error.status = response.status;
    throw error;
  }
  return response;
}
function status(text) { $('status').textContent = text; }
function updateToolbar() {
  const t = $('conv-toolbar');
  if (cid) {
    t.hidden = false;
    $('conv-title').textContent = selectedTitle;
  } else {
    t.hidden = true;
  }
  const dis = busy || !cid;
  $('btn-rename').disabled = dis;
  $('btn-delete').disabled = dis;
}
let followTail=true;
const chatMessages=$('messages');
function scroll(force=false) {
  if(force)followTail=true;
  if(followTail)chatMessages.scrollTop=chatMessages.scrollHeight;
  const jump=$('jump-to-bottom');if(jump)jump.hidden=followTail;
}
chatMessages.addEventListener('scroll',()=>{
  followTail=chatMessages.scrollHeight-chatMessages.clientHeight-chatMessages.scrollTop<80;
  const jump=$('jump-to-bottom');if(jump)jump.hidden=followTail;
});
if($('jump-to-bottom'))$('jump-to-bottom').onclick=()=>scroll(true);
function sidebarEntry(id) {
  return [...$('history').querySelectorAll('button')].find(button => button.dataset.conversationId === id);
}
function removeSidebarEntry(id) { sidebarEntry(id)?.remove(); }

// Deliberately limited Markdown subset. Model output is never interpreted as HTML.
function appendInline(parent, source) {
  const pattern = /(\x60[^\x60\n]+\x60|\*\*[^*\n]+\*\*|(?<![\p{L}\p{N}_])__[^_\n]+__(?![\p{L}\p{N}_])|\*[^*\n]+\*|(?<![\p{L}\p{N}_])_[^_\n]+_(?![\p{L}\p{N}_])|\[[^\]\n]+\]\([^)\n]+\))/gu;
  let offset = 0;
  for (const match of source.matchAll(pattern)) {
    const token = match[0];
    parent.append(source.slice(offset, match.index));
    if (token.startsWith('[')) {
      // Keep images and unsafe/nonabsolute URLs literal; never embed remote media.
      const parts = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(token);
      let url;
      try { url = new URL(parts[2]); } catch {}
      if (source[match.index - 1] !== '!' && url &&
          ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password &&
          !/[\s\u0000-\u001f\u007f]/.test(parts[2])) {
        const link = document.createElement('a');
        link.href = url.href;
        link.rel = 'noopener noreferrer';
        link.target = '_blank';
        link.textContent = parts[1];
        parent.append(link);
      } else parent.append(token);
    } else {
      const strong = token.startsWith('**') || token.startsWith('__');
      const el = document.createElement(token.charCodeAt(0) === 96 ? 'code' : strong ? 'strong' : 'em');
      const width = strong ? 2 : 1;
      el.textContent = token.slice(width, -width);
      parent.append(el);
    }
    offset = match.index + token.length;
  }
  parent.append(source.slice(offset));
}
function markdownCells(line = '') {
  let text = line.trim();
  if (!text.includes('|')) return null;
  if (text.startsWith('|')) text = text.slice(1);
  if (text.endsWith('|') && !text.endsWith('\\|')) text = text.slice(0, -1);
  const cells = [''];
  for (let i = 0; i < text.length; i++) {
    if (text[i] === '\\' && text[i + 1] === '|') {
      cells[cells.length - 1] += '|'; i++;
    } else if (text[i] === '|') cells.push('');
    else cells[cells.length - 1] += text[i];
  }
  return cells.map(cell => cell.trim());
}
function markdownTable(lines, i) {
  const header = markdownCells(lines[i]);
  const separator = markdownCells(lines[i + 1]);
  return header && separator && header.length === separator.length &&
    separator.every(cell => /^:?-{3,}:?$/.test(cell)) ? {header, separator} : null;
}
const mdFence = /^ {0,3}(\x60{3,}|~{3,})[ \t]*([a-zA-Z0-9_+#.-]*)[ \t]*$/;
const mdHeading = /^ {0,3}(#{1,6})[ \t]+(.+)$/;
const mdList = /^ {0,3}([-+*]|\d{1,9}[.)])[ \t]+(.*)$/;
const mdRule = /^ {0,3}(?:-{3,}|\*{3,}|_{3,})[ \t]*$/;
const mdQuote = /^ {0,3}>[ \t]?/;

function renderMarkdown(body, source, complete = true) {
  body.replaceChildren();
  body.className = 'body markdown';
  const lines = source.replace(/\r\n?/g, '\n').split('\n');
  const add = (tag, text, parent = body) => {
    const el = document.createElement(tag);
    if (text !== undefined) appendInline(el, text);
    parent.append(el);
    return el;
  };
  const indented = line => /^(?: {4}|\t)/.test(line || '');
  const startsBlock = i => !lines[i].trim() || indented(lines[i]) || mdFence.test(lines[i]) ||
    mdHeading.test(lines[i]) || mdList.test(lines[i]) || mdRule.test(lines[i]) ||
    mdQuote.test(lines[i]) || markdownTable(lines, i);
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (indented(line)) {
      const chunks = [];
      while (i < lines.length && indented(lines[i])) {
        chunks.push(lines[i++].replace(/^(?: {4}|\t)/, ''));
      }
      // Backward compatibility for existing indented provider receipts.
      // Render with textContent so JSON identifiers or markup remain literal.
      const pre = add('pre');
      add('code', undefined, pre).textContent = chunks.join('\n');
      continue;
    }
    const fence = mdFence.exec(line);
    if (fence) {
      const marker = fence[1];
      const close = new RegExp('^ {0,3}' + marker[0] + '{' + marker.length + ',}[ \\t]*$');
      const chunks = [];
      i++;
      while (i < lines.length && !close.test(lines[i])) chunks.push(lines[i++]);
      const closed = i < lines.length;
      if (closed) i++;
      const raw = chunks.join('\n');
      const block = add('div'); block.className = 'md-code-block';
      const toolbar = add('div', undefined, block); toolbar.className = 'md-code-toolbar';
      const language = add('span', undefined, toolbar); language.textContent = fence[2] || 'Code';
      if (complete && closed) {
        const copy = add('button', undefined, toolbar);
        copy.type = 'button'; copy.textContent = 'Copy code';
        copy.onclick = async () => {
          try {
            await navigator.clipboard.writeText(raw);
            copy.textContent = 'Copied';
          } catch {
            copy.textContent = 'Copy failed — select code';
          }
        };
      }
      const pre = add('pre', undefined, block);
      add('code', undefined, pre).textContent = raw;
      continue;
    }
    const heading = mdHeading.exec(line);
    if (heading) { add('h' + heading[1].length, heading[2].replace(/[ \t]+#+[ \t]*$/, '')); i++; continue; }
    if (mdRule.test(line)) { add('hr'); i++; continue; }
    const table = markdownTable(lines, i);
    if (table) {
      const wrap = add('div'); wrap.className = 'md-table-scroll';
      const el = add('table', undefined, wrap);
      const head = add('thead', undefined, el);
      const tr = add('tr', undefined, head);
      const cell = (tag, value, index, row) => {
        const node = add(tag, value, row);
        const alignment = table.separator[index];
        node.className = alignment.endsWith(':') ?
          (alignment.startsWith(':') ? 'md-center' : 'md-right') : '';
        if (tag === 'th') node.scope = 'col';
      };
      table.header.forEach((v, j) => cell('th', v, j, tr));
      const tbody = add('tbody', undefined, el);
      i += 2;
      while (i < lines.length && lines[i].trim() && !mdFence.test(lines[i])) {
        const values = markdownCells(lines[i]);
        if (!values || values.length !== table.header.length) break;
        const row = add('tr', undefined, tbody);
        values.forEach((v, j) => cell('td', v, j, row)); i++;
      }
      continue;
    }
    const list = mdList.exec(line);
    if (list) {
      const ordered = /^\d/.test(list[1]);
      const el = add(ordered ? 'ol' : 'ul');
      if (ordered) el.start = parseInt(list[1], 10);
      while (i < lines.length) {
        const item = mdList.exec(lines[i]);
        if (!item || /^\d/.test(item[1]) !== ordered) break;
        add('li', item[2], el); i++;
      }
      continue;
    }
    if (mdQuote.test(line)) {
      const quote = [];
      while (i < lines.length && mdQuote.test(lines[i])) quote.push(lines[i++].replace(mdQuote, ''));
      add('blockquote', quote.join('\n')); continue;
    }
    const paragraph = [lines[i++]];
    while (i < lines.length && !startsBlock(i)) paragraph.push(lines[i++]);
    add('p', paragraph.join('\n'));
  }
}

// Rendering is not the owner of durable execution state. Preserve literal
// response text and report degraded presentation if a renderer fails.
function updatePresentationNotice(row) {
  let notice=row.element.querySelector('.chat-presentation-warning');
  if(!row.markdownWarning && !row.evidenceWarning){notice?.remove();return;}
  if(!notice){
    notice=document.createElement('p');notice.className='chat-presentation-warning muted';
    row.element.append(notice);
  }
  notice.textContent='Some response formatting or tool details could not be displayed. Inspect saved Activity or reopen the conversation.';
}
function renderTurnMarkdown(row,text,complete=true) {
  row.complete=complete;
  const projection=globalThis.CrewProduct?.splitAnswer(text,row.evidence,complete)||{answer:text};
  try{renderMarkdown(row.body,projection.answer,complete);row.markdownWarning=false;
    const priorOpen=row.operationDetails?.open,priorReport=row.operationReport;
    row.operationDetails?.remove();row.operationDetails=null;
    if(projection.report){
      const details=document.createElement('details');details.className='operation-receipts';
      details.open=priorReport===projection.report && priorOpen!=null?priorOpen:projection.reviewRequired;
      row.operationReport=projection.report;
      if(projection.reviewRequired)details.dataset.reviewRequired='true';
      const summary=document.createElement('summary');summary.textContent=projection.label;
      const report=document.createElement('div');renderMarkdown(report,projection.report,true);
      details.append(summary,report);row.body.after(details);row.operationDetails=details;
    }
  }
  catch{row.operationDetails?.remove();row.operationDetails=null;row.body.className='body';row.body.textContent=text;row.markdownWarning=true;}
  if(!row.copyResponse){
    const actions=document.createElement('div');actions.className='response-actions';
    const copy=document.createElement('button');copy.type='button';copy.textContent='Copy response';
    copy.setAttribute('aria-label','Copy response');
    const receipt=document.createElement('span');receipt.setAttribute('role','status');
    copy.onclick=async()=>{
      try{await navigator.clipboard.writeText(row.answerText);receipt.textContent='Copied';}
      catch{receipt.textContent='Could not copy. Select the response text instead.';}
    };
    actions.append(copy,receipt);row.body.after(actions);
    row.copyResponse={actions,receipt};
  }
  if(row.answerText!==text)row.copyResponse.receipt.textContent='';
  row.answerText=text;
  row.copyResponse.actions.hidden=!complete || !text.trim();
  updatePresentationNotice(row);
}
function renderTurnEvidence(row,evidence) {
  row.evidence=evidence;
  if(row.answerText!==undefined)renderTurnMarkdown(row,row.answerText,row.complete);
  const before=new Set(row.element.children);
  try{globalThis.CrewResearch?.render(row.element,evidence);row.evidenceWarning=false;}
  catch{
    // Leave the verified response intact; remove only incomplete new details.
    for(const child of [...row.element.children])if(!before.has(child))child.remove();
    row.evidenceWarning=true;
  }
  updatePresentationNotice(row);
}
// Public execution milestones only. No hidden thinking text, tool arguments,
// model output fragments, or provider credentials are added to this timeline.
function renderWorkActivity(output,run) {
  const live=['queued','running','awaiting_approval'].includes(run.state);
  const events=Array.isArray(run.activity)?run.activity.filter(e=>Number.isInteger(e.seq)&&typeof e.step==='string'):[];
  if(!live&&!events.length)return;
  let details=output.element.querySelector(':scope > .work-activity');
  if(!details){
    details=document.createElement('details');details.className='work-activity';details.open=false;
    const summary=document.createElement('summary');
    const indicator=document.createElement('span');indicator.className='work-indicator';indicator.setAttribute('aria-hidden','true');
    const label=document.createElement('span');label.className='work-label';
    summary.append(indicator,label);
    const list=document.createElement('ol');list.className='work-steps';
    details.append(summary,list);output.element.insertBefore(details,output.body);
  }
  const p=run.model_progress;
  const phase=run.state==='awaiting_approval'?'Waiting for your approval':
    run.state==='queued'?'Waiting for inference slot':
    run.state==='running'?(p?.thinking_chars>0 && !p?.visible_chars?'Thinking…':run.progress||'Working…'):
    run.state==='completed'?'Work completed':run.state==='cancelled'?'Work stopped':'Work activity · '+run.state;
  const label=details.querySelector('.work-label');
  const visible=live?phase+(p?.elapsed_s>=15?' · '+Math.floor(p.elapsed_s)+'s':''):phase+(events.length?' · '+events.length+' steps':'');
  if(label.textContent!==visible)label.textContent=visible;
  const wasLive=details.dataset.live==='true';
  details.dataset.live=String(live);
  details.dataset.state=run.state;
  if(wasLive&&!live)details.open=false;
  const list=details.querySelector('.work-steps');
  const signature=JSON.stringify(events);
  if(list.dataset.signature!==signature){
    const items=events.map(e=>{
      const li=document.createElement('li');li.textContent=e.step;return li;
    });
    list.replaceChildren(...items);
    list.dataset.signature=signature;
    if(live&&details.open)list.scrollTop=list.scrollHeight;
  }
}
function turn(role, text = '') {
  const element = document.createElement('article');
  element.className = `turn ${role}`;
  const label = document.createElement('div');
  label.className = 'role';
  label.textContent = role === 'user' ? 'You' : 'BAI';
  const body = document.createElement('div');
  body.className = 'body';
  element.append(label,body);
  const row={element,body};
  if(role==='assistant')renderTurnMarkdown(row,text);
  else body.textContent=text;
  $('messages').append(element);
  scroll();
  return row;
}
async function refreshHistory() {
  clearTimeout(searchTimer);
  currentQuery = $('history-search').value.trim();
  const seq = ++searchSeq;
  const q = currentQuery,pid=globalThis.CrewWorkspace?.project?.id;
  let items;
  try {
    items = await (await api(scoped('/api/conversations' + (q ? '?q=' + encodeURIComponent(q) : '')))).json();
  } catch (error) {
    if (seq !== searchSeq) return;
    throw error;
  }
  if (seq !== searchSeq) return;
  $('history').replaceChildren();
  if (!items.length && q) {
    const empty = document.createElement('div');
    empty.className = 'no-results';
    empty.textContent = 'No matching conversations';
    $('history').append(empty);
  }
  for (const item of items) {
    const button = document.createElement('button');
    button.dataset.conversationId = item.id;
    button.textContent = item.title;
    button.title = item.title;
    button.className = item.id === cid ? 'active' : '';
    button.onclick = () => { if(pid===globalThis.CrewWorkspace?.project?.id && button.isConnected!==false)return openChat(item.id); };
    $('history').append(button);
  }
  updateToolbar();
}
async function openChat(id,{restore=false}={}) {
  if (busy || submitting) return false;
  durableView=null;
  const seq = ++chatViewSeq;
  const pid=globalThis.CrewWorkspace?.project?.id;
  globalThis.CrewWorkspace?.detach();
  chatOpening=true;connectionControls();
  try {
    const conversation = await (await api(scoped('/api/conversations/' + encodeURIComponent(id)),{cache:'no-store'})).json();
    if (seq !== chatViewSeq || pid!==globalThis.CrewWorkspace?.project?.id) return false;
    if(conversation.id!==id)throw Error('Conversation identity does not match the requested chat.');
    cid = id;chatRestoreFailed=false;
    globalThis.CrewWorkspace?.rememberChat?.(cid);
    selectedTitle = conversation.title;
    $('messages').replaceChildren();followTail=true;
    if ([...$('model').options].some(option => option.value === conversation.model)) {
      $('model').value = conversation.model;
    }
    conversation.messages.forEach(message => {
      const output = turn(message.role, message.content);
      if(message.evidence)renderTurnEvidence(output,message.evidence);
    });
    globalThis.CrewResearch?.reset();
    updateToolbar();
    try{await refreshHistory();}catch{}
    if(seq===chatViewSeq)status($('messages').querySelector('.chat-presentation-warning')?'Some saved response details could not be displayed. Inspect Activity.':'');
    return seq===chatViewSeq;
  } catch (error) { if(seq===chatViewSeq){
    if(restore && !cid && error.status!==404){chatRestoreFailed=true;status(error.message+' · Reopen your saved conversation in history, or choose New chat.');}
    else status(error.message);
    if(error.status===404)globalThis.CrewWorkspace?.forgetChat?.(id);
  }return false; }
  finally{if(seq===chatViewSeq){chatOpening=false;connectionControls();}}
}
$('new').onclick = () => {
  if (busy || submitting) return;
  ++chatViewSeq;durableView=null;chatOpening=false;chatRestoreFailed=false;
  globalThis.CrewWorkspace?.detach();
  cid = null;
  globalThis.CrewWorkspace?.rememberChat?.(null,true);connectionControls();
  selectedTitle = '';
  globalThis.CrewResearch?.reset();
  $('messages').innerHTML = welcome;followTail=true;
  updateToolbar();
  status('');
  refreshHistory().catch(error => status(error.message));
  $('prompt').focus();
};
$('messages').addEventListener('click', event => {
  if (event.target.dataset.prompt) $('prompt').value = event.target.dataset.prompt;
});
// Public product names are presentation-only; API payloads retain exact provider IDs.
const publicModelNames=new Map([['qwen4:latest','M3'],['qwen4','M3']]);
function modelDisplayName(id) {
  return publicModelNames.get(String(id||'').toLowerCase()) || 'Other model';
}
globalThis.CrewModelLabel=modelDisplayName;
function populateModels(models) {
  const list = [...models].sort((a, b) => (a.size ?? Infinity) - (b.size ?? Infinity));
  const selected = $('model').value;
  if (JSON.stringify([...$('model').options].map(option => option.value)) === JSON.stringify(list.map(model => model.name))) return;
  $('model').replaceChildren();
  for (const model of list) {
    const option = document.createElement('option');
    option.value = model.name;
    option.textContent = modelDisplayName(model.name);
    $('model').append(option);
  }
  if (list.some(model => model.name === selected)) $('model').value = selected;
  globalThis.CrewWorkspace?.applyModel();
}
function connectionControls() {
  $('send').disabled = !connected || busy || submitting || chatOpening || chatRestoreFailed || globalThis.CrewWorkspace?.ready === false;
  globalThis.CrewShell?.connection(connected,$('connection').textContent);
  $('retry').disabled = busy;
  if (connected) $('dot').classList.add('online');
  else $('dot').classList.remove('online');
}
function renderActivity(inference) {
  const requests = [...(inference.active ? [inference.active] : []), ...inference.queued];
  $('health-activity').hidden=!requests.length;
  $('health-activity').textContent=String(requests.length);
  $('health-activity').title=requests.length+' inference request(s)';
  $('activity-count').textContent = inference.active
    ? `${inference.active.kind === 'development' ? 'Coding task' : 'Chat'} ${inference.active.state} · ${inference.queued.length} waiting`
    : `${inference.state === 'busy' ? 'Model busy' : 'Idle'} · ${inference.queued.length} waiting`;
  const signature = JSON.stringify(requests);
  if (signature === activitySignature) return;
  activitySignature = signature;
  const focused = document.activeElement?.dataset.requestId;
  $('activity-list').replaceChildren();
  for (const request of requests) {
    const row = document.createElement('li');
    const label = document.createElement('span');
    label.textContent = `${request.kind === 'development' ? 'Coding task' : 'Chat'} · ${modelDisplayName(request.model)} · ${request.state}`;
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.textContent = request.state === 'cancelling' ? 'Cancelling…' : 'Cancel';
    cancel.disabled = request.state === 'cancelling';
    cancel.dataset.requestId = request.id;
    cancel.setAttribute('aria-label', `Cancel ${request.kind} request ${request.id.slice(0, 8)}`);
    cancel.onclick = async () => {
      cancel.disabled = true;
      $('activity-error').textContent = '';
      try {
        const path = request.kind === 'development' ? '/api/dev/tasks/' : '/api/chat/';
        await api(path + encodeURIComponent(request.id) + '/cancel', {method: 'POST'});
        $('activity-error').textContent = 'Cancellation requested. Check saved history if the request finished at the same time.';
      } catch (error) {
        $('activity-error').textContent = error.status === 404 ? 'Request already finished. Check saved history.' : error.message;
      } finally {
        cancel.disabled = false;
        await pollHealth();
      }
    };
    row.append(label, cancel);
    $('activity-list').append(row);
  }
  if (focused) {
    const replacement = [...$('activity-list').querySelectorAll('button')].find(button => button.dataset.requestId === focused);
    (replacement || $('health-toggle')).focus();
  }
}
function renderHealth(data) {
  const upstream = data.ollama;
  const provider = data.provider === 'betelgeuse' ? 'Betelgeuse' : 'Ollama';
  connected = upstream.state === 'ready';
  const description = connected ? `${provider} connected` : upstream.state === 'empty' ? 'No models installed' : 'Desktop connection unavailable';
  $('connection').textContent = description;
  $('health-summary').textContent = `Gateway online · ${description}`;
  $('health-detail').textContent = upstream.state === 'unavailable'
    ? (upstream.reason === 'timeout' ? `${provider} did not answer the health check in time. ` : `${provider} could not be reached or returned an invalid response. `) + `Check desktop ${provider} and its SSH tunnel. Automatic checks will retry.`
    : upstream.state === 'empty' ? `${provider} is reachable. Load a model on the desktop to start chatting.`
    : 'Chat, background runs and coding jobs share one inference slot. Chats and background runs are saved on the server and can be reopened.';
  $('health-last').textContent = upstream.last_success_at
    ? `Last connected ${new Date(upstream.last_success_at * 1000).toLocaleTimeString()}` : 'No successful connection observed yet';
  $('build').textContent = `v${data.build.version} · ${data.build.revision.slice(0, 12)}`;
  if (!busy && connected) populateModels(upstream.models);
  renderActivity(data.inference);
  connectionControls();
}
async function pollHealth() {
  if (healthPending || document.hidden) return;
  healthPending = true;
  const seq = ++connectionSeq;
  try {
    const data = await (await api('/api/health', {signal: AbortSignal.timeout(6000)})).json();
    if (seq !== connectionSeq) return;
    renderHealth(data);
  } catch (error) {
    if (seq !== connectionSeq) return;
    connected = false;
    $('connection').textContent = 'Gateway unavailable';
    $('health-summary').textContent = 'Gateway unavailable · connection status unknown';
    $('health-detail').textContent = 'Cannot reach BAI. Your draft and displayed history are kept. Automatic checks will retry.';
    $('activity-count').textContent = 'Activity unknown';$('health-activity').hidden=true;
    connectionControls();
  } finally {
    healthPending = false;
  }
}
async function connect() {
  const seq = ++connectionSeq;
  let gatewayReached = false;
  let provider = 'Ollama';
  $('retry').disabled = true;
  $('send').disabled = true;
  try {
    const build = await (await api('/api/status')).json();
    if (seq !== connectionSeq) return;
    gatewayReached = true;
    provider = build.provider === 'betelgeuse' ? 'Betelgeuse' : 'Ollama';
    const extended = $('context').querySelector('option[value="262144"]');
    if (extended) { extended.hidden = extended.disabled = !(build.maximum_context >= 262144); }
    $('build').textContent = `v${build.version} · ${build.revision.slice(0, 12)}`;
    const list = await (await api('/api/models')).json();
    if (seq !== connectionSeq) return;
    populateModels(list);
    if (!list.length) {
      connected = false;
      $('connection').textContent = 'No models installed';
      $('health-summary').textContent = 'Gateway online · No models installed';
      $('health-detail').textContent = `${provider} is reachable. Load a model on the desktop to start chatting.`;
      status('No installed models');
      return;
    }
    connected = true;
    $('dot').classList.add('online');
    $('connection').textContent = `${provider} connected`;
    $('health-summary').textContent = `Gateway online · ${provider} connected`;
    $('health-detail').textContent = 'Automatic health checks refresh connection and activity every five seconds.';
    status('');
  } catch (error) {
    if (seq !== connectionSeq) return;
    connected = false;
    $('dot').classList.remove('online');
    $('connection').textContent = `${provider} unavailable`;
    $('health-summary').textContent = gatewayReached ? 'Gateway online · Desktop connection unavailable' : 'Gateway unavailable · connection status unknown';
    $('health-detail').textContent = `Automatic checks will retry. Keep desktop ${provider} and its SSH tunnel running.`;
    status(error.message);
  } finally {
    if (seq === connectionSeq) connectionControls();
  }
}
$('retry').onclick = async () => {
  await connect();
  try { await refreshHistory(); } catch (error) { status(error.message); }
};
function setBusy(value) {
  busy = value;
  globalThis.CrewResearch?.setBusy(value);
  globalThis.CrewWorkspace?.setBusy(value);
  connectionControls();
  $('stop').hidden = !value;
  $('history-search').disabled = value;
  for (const name of ['new', 'model', 'context', 'think', 'retry']) $(name).disabled = value;
  globalThis.CrewShell?.syncMode();
  updateToolbar();
}
let submitting = false;
$('form').onsubmit = async event => {
  event.preventDefault();
  if (busy || submitting || chatOpening || chatRestoreFailed || !connected || globalThis.CrewWorkspace?.ready === false) return;
  const content = $('prompt').value.trim();
  if (!content || !$('model').value) return;
  let tools = {};
  try { tools = globalThis.CrewResearch?.snapshot() || {}; } catch (error) { status(error.message); return; }
  const chat={conversation_id:cid,model:$('model').value,content,...tools};
  const workspace=globalThis.CrewWorkspace, pid=workspace?.project?.id, conversation=cid, view=chatViewSeq;
  workspace?.detach?.(); // Invalidate activity polling before freezing the foreground request.
  const frozenSettings=workspace?.settings?.(), background=workspace?.background();
  submitting=true;connectionControls();
  status('Checking engine…');
  try {
    if(!globalThis.CrewEngineV2?.prepare)throw Error('Engine status unavailable. Reload to retry. Your draft is kept.');
    const engine=await globalThis.CrewEngineV2.prepare();
    if(pid!==globalThis.CrewWorkspace?.project?.id || conversation!==cid || view!==chatViewSeq)return;
    if(busy || !connected){status('Connection unavailable. Your draft is kept.');return;}
    chat.execution_engine=engine;
    if (background) await workspace.submit(chat,frozenSettings);
    else await workspace.submitChat(chat,frozenSettings);
  } catch(error){if(pid===globalThis.CrewWorkspace?.project?.id && conversation===cid && view===chatViewSeq){status(error.message);$('retry-engine').hidden=false;}} finally { submitting=false;connectionControls(); }
};
$('retry-engine').onclick=async()=>{
  const button=$('retry-engine');button.disabled=true;
  try{
    if(!globalThis.CrewEngineV2?.retryStatus)throw Error('Engine check unavailable. Reload to retry.');
    const state=await globalThis.CrewEngineV2.retryStatus();
    status(state==='ready'?'Engine V2 connected. Send your draft when ready.':state==='disabled'?'Compatibility mode available. Send your draft when ready.':'Engine V2 unavailable. Your draft is kept.');
  }catch(error){status(error.message);}
  finally{button.disabled=false;}
};
$('stop').onclick = () => globalThis.CrewWorkspace?.cancelChat();
$('prompt').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $('form').requestSubmit();
  }
});
let searchTimer;
$('history-search').addEventListener('input', () => {
  clearTimeout(searchTimer);
  ++searchSeq;
  searchTimer = setTimeout(() => {
    currentQuery = $('history-search').value.trim();
    refreshHistory().catch(error => status(error.message));
  }, 200);
});

$('btn-rename').onclick = () => {
  if (busy || !cid) return;
  $('dlg-rename').dataset.conversationId = cid;
  $('rename-input').value = selectedTitle;
  $('rename-error').textContent = '';
  $('rename-save').disabled = false;
  $('rename-cancel').disabled = false;
  renamePending = false;
  $('dlg-rename').showModal();
  $('rename-input').focus();
};
$('rename-cancel').onclick = () => {
  if (!renamePending) $('dlg-rename').close();
};
$('dlg-rename').querySelector('form').onsubmit = async (e) => {
  e.preventDefault();
  if (renamePending) return;
  const title = $('rename-input').value.trim();
  const codePointLen = Array.from(title).length;
  if (codePointLen < 1 || codePointLen > 120) {
    $('rename-error').textContent = 'Title must be 1\u2013120 characters';
    return;
  }
  const targetCid = $('dlg-rename').dataset.conversationId;
  renamePending = true;
  $('rename-save').disabled = true;
  $('rename-cancel').disabled = true;
  $('rename-error').textContent = '';
  try {
    const conv = await (await api(scoped('/api/conversations/' + encodeURIComponent(targetCid)), {
      method: 'PATCH', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({title})
    })).json();
    const entry = sidebarEntry(targetCid);
    if (entry) {
      entry.textContent = conv.title;
      entry.title = conv.title;
    }
    if (cid === targetCid) {
      selectedTitle = conv.title;
      $('conv-title').textContent = conv.title;
      updateToolbar();
    }
    $('dlg-rename').close();
    renamePending = false;
    $('rename-cancel').disabled = false;
    try { await refreshHistory(); status('Conversation renamed'); }
    catch (refreshErr) { status('Conversation renamed; history refresh failed: ' + refreshErr.message + '. Use Retry connection to refresh history.'); }
  } catch (error) {
    renamePending = false;
    $('rename-save').disabled = false;
    $('rename-cancel').disabled = false;
    $('rename-error').textContent = error.message;
  }
};

$('btn-delete').onclick = () => {
  if (busy || !cid) return;
  $('dlg-delete').dataset.conversationId = cid;
  const titleText = selectedTitle;
  const para = $('dlg-delete').querySelector('p');
  para.textContent = '';
  para.append('Delete "', titleText, '" and all its messages? This cannot be undone.');
  $('delete-error').textContent = '';
  $('delete-confirm').disabled = false;
  $('delete-cancel').disabled = false;
  deletePending = false;
  $('dlg-delete').showModal();
};
$('delete-cancel').onclick = () => {
  if (!deletePending) $('dlg-delete').close();
};
$('dlg-delete').querySelector('form').onsubmit = async (e) => {
  e.preventDefault();
  if (deletePending) return;
  const targetCid = $('dlg-delete').dataset.conversationId;
  deletePending = true;
  $('delete-confirm').disabled = true;
  $('delete-cancel').disabled = true;
  $('delete-error').textContent = '';
  try {
    await api(scoped('/api/conversations/' + encodeURIComponent(targetCid)), {method: 'DELETE'});
    if (cid === targetCid) {
      cid = null;
      durableView=null;++chatViewSeq;chatOpening=false;
      globalThis.CrewWorkspace?.rememberChat?.(null);connectionControls();
      selectedTitle = '';
      $('messages').innerHTML = welcome;followTail=true;
      updateToolbar();
    }
    $('dlg-delete').close();
    deletePending = false;
    $('delete-cancel').disabled = false;
    removeSidebarEntry(targetCid);
    try { await refreshHistory(); status('Conversation deleted'); }
    catch (refreshErr) { status('Conversation deleted; history refresh failed: ' + refreshErr.message + '. Use Retry connection to refresh history.'); }
    $('prompt').focus();
  } catch (error) {
    deletePending = false;
    $('delete-confirm').disabled = false;
    $('delete-cancel').disabled = false;
    $('delete-error').textContent = error.message;
  }
};

document.querySelectorAll('dialog').forEach(dialog => {
  dialog.addEventListener('cancel', e => {
    if (dialog.id === 'dlg-rename' && renamePending) e.preventDefault();
    if (dialog.id === 'dlg-delete' && deletePending) e.preventDefault();
  });
});

globalThis.CrewChatUI = {
  history: refreshHistory, status, turn, renderMarkdown, api, setBusy, openChat,
  cid:()=>cid, canNavigate:()=>!busy && !submitting,
  reset() { durableView=null;++chatViewSeq; ++searchSeq; chatOpening=false;chatRestoreFailed=false;cid=null;selectedTitle='';$('history').replaceChildren();$('messages').innerHTML=welcome;followTail=true;updateToolbar();connectionControls(); },
  async showDurableChat(run) {
    const finished=run.state==='completed';
    const priorId=run.request.conversation_id;
    if(finished && (!run.conversation_id || (priorId && run.conversation_id!==priorId)))throw Error('Saved response has no matching conversation identity.');
    if(!durableView || durableView.id!==run.id || (finished && !durableView.finished)) {
      const seq=++chatViewSeq,pid=globalThis.CrewWorkspace?.project?.id;
      const target=finished ? run.conversation_id : priorId;
      let conversation=null;
      if(target) conversation=await (await api(scoped('/api/conversations/'+encodeURIComponent(target)),{cache:'no-store',signal:AbortSignal.timeout(15000)})).json();
      if(seq!==chatViewSeq || pid!==globalThis.CrewWorkspace?.project?.id)return false;
      if(target && conversation?.id!==target)throw Error('Saved conversation identity does not match the response.');
      // The committed request and exact answer must exist in the canonical
      // transcript. An older read must not replace a prior assistant turn or
      // release the draft as a new conversation.
      const messages=conversation?.messages || [];
      let answerIndex=-1;
      if(finished){
        for(let i=1;i<messages.length;i++)if(messages[i-1].role==='user' && messages[i-1].content===run.request.content && messages[i].role==='assistant' && messages[i].content===run.response)answerIndex=i;
        if(answerIndex<0)throw Error('Waiting for the committed turn in saved history.');
      }
      $('messages').replaceChildren();followTail=true;
      chatRestoreFailed=false;cid=target || null;
      if(finished || !['queued','running','awaiting_approval'].includes(run.state))globalThis.CrewWorkspace?.rememberChat?.(cid);
      selectedTitle=conversation?.title || '';
      let output;
      for(const [i,message] of messages.entries()) {
        const row=turn(message.role,message.content);
        if(message.evidence)renderTurnEvidence(row,message.evidence);
        if(i===answerIndex)output=row;
      }
      if(!finished || !output) {
        turn('user',run.request.content);
        output=turn('assistant');
      }
      durableView={id:run.id,output,finished};
      updateToolbar();
    }
    const output=durableView.output;
    // Keep card review/focus stable while the run is polled. Avoid repainting unchanged Markdown.
    const response=run.response || '';
    if(durableView.response!==response || durableView.renderedFinished!==finished){
      renderTurnMarkdown(output,response,finished);durableView.response=response;durableView.renderedFinished=finished;
    }
    const evidenceKey=JSON.stringify(run.evidence || {});
    if(durableView.evidenceKey!==evidenceKey){
      for(const child of [...output.element.children].slice(1))if(child!==output.body && child!==output.copyResponse?.actions && !child.classList.contains('write-proposal-evidence') && !child.classList.contains('work-activity'))child.remove();
      renderTurnEvidence(output,run.evidence || {});durableView.evidenceKey=evidenceKey;
    } else {
      try{globalThis.CrewResearch?.refreshApprovals(output.element);}
      catch{output.evidenceWarning=true;}
      updatePresentationNotice(output);
    }
    renderWorkActivity(output,run);
    if(finished) {
      cid=run.conversation_id;globalThis.CrewWorkspace?.rememberChat?.(cid);updateToolbar();
      const m=run.metrics || {};
      const label=document.createElement('details');label.className='metrics';
      label.append(Object.assign(document.createElement('summary'),{textContent:'Response details'}));
      label.append(Object.assign(document.createElement('p'),{textContent:`${m.tps ?? '—'} tokens/s · first token ${m.ttft_s ?? '—'}s · total ${m.wall_s ?? '—'}s · load ${m.load_s ?? '—'}s`}));
      if(!output.element.querySelector('.response-details')){label.classList.add('response-details');output.element.append(label);}
      status('Saved to history'+($('messages').querySelector('.chat-presentation-warning')?' · Some response details could not be displayed.':'') );
    } else if(run.state==='awaiting_approval')status('Waiting for your approval');
    else if(run.state==='queued')status('Waiting for inference slot…');
    else if(run.state==='running'){
      const phase=run.progress==='Generating response'?'Generating…':(run.progress || 'Waiting for inference slot…');
      const p=run.model_progress;
      if(p && (p.elapsed_s>=15 || p.state==='retrying connection')){
        const observed=p.chunks ? (p.silent_s>=15 ? 'no new output for '+p.silent_s+'s' : 'model output received') : 'no model output yet';
        status(phase+' · '+p.state+' · '+p.elapsed_s+'s · '+observed);
      } else status(phase);
    }
    else {
      status(`${run.state} · ${run.error || 'Partial response retained in task activity.'}`);
      if(run.state==='interrupted' && run.resumable){
        const resume=document.createElement('button');resume.type='button';resume.textContent='Resume saved steps';
        resume.onclick=()=>globalThis.CrewWorkspace?.resumeChat(run.id,resume);
        output.element.append(resume);
      }
    }
    scroll();return true;
  },
  showRun(run) {
    durableView=null;++chatViewSeq;chatOpening=false;chatRestoreFailed=false;cid=null;globalThis.CrewWorkspace?.rememberChat?.(null);connectionControls();selectedTitle='';updateToolbar();$('messages').replaceChildren();followTail=true;
    turn('user',run.request.content);
    const output=turn('assistant',run.response || 'Waiting for the inference slot…');
    globalThis.CrewResearch?.render(output.element,run.evidence);
    renderWorkActivity(output,run);
    const details=document.createElement('details');details.append(Object.assign(document.createElement('summary'),{textContent:'Run settings and versions'}));
    const pre=document.createElement('pre');pre.textContent=JSON.stringify({id:run.id,state:run.state,settings:run.request,plan:run.plan,metrics:run.metrics,submitted_revision:run.submitted_revision,application_revision:run.application_revision},null,2);details.append(pre);output.element.append(details);
    status(`${run.state}${run.progress && ['queued','running'].includes(run.state) ? ' · '+run.progress : ''}${run.error ? ' · '+run.error : ''}${run.metrics?.done_reason==='length' ? ' · output limit reached' : ''}`);
  },
  connectionControls
};
connect();
refreshHistory().catch(error => status(error.message));
setInterval(pollHealth, 5000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) pollHealth(); });
