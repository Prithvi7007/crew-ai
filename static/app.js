const $ = id => document.getElementById(id);
let cid = null, busy = false, controller = null, connected = false;
let searchSeq = 0, currentQuery = '', renamePending = false, deletePending = false;
let selectedTitle = '';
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
function scroll() { $('messages').scrollTop = $('messages').scrollHeight; }
function sidebarEntry(id) {
  return [...$('history').querySelectorAll('button')].find(button => button.dataset.conversationId === id);
}
function removeSidebarEntry(id) { sidebarEntry(id)?.remove(); }

function turn(role, text = '') {
  const element = document.createElement('article');
  element.className = `turn ${role}`;
  const label = document.createElement('div');
  label.className = 'role';
  label.textContent = role === 'user' ? 'YOU' : 'ASSISTANT';
  const body = document.createElement('div');
  body.className = 'body';
  body.textContent = text;
  element.append(label, body);
  $('messages').append(element);
  scroll();
  return { element, body };
}
async function history() {
  clearTimeout(searchTimer);
  currentQuery = $('history-search').value.trim();
  const seq = ++searchSeq;
  const q = currentQuery;
  let items;
  try {
    items = await (await api('/api/conversations' + (q ? '?q=' + encodeURIComponent(q) : ''))).json();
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
    button.onclick = () => openChat(item.id);
    $('history').append(button);
  }
  updateToolbar();
}
async function openChat(id) {
  if (busy) return;
  try {
    const conversation = await (await api('/api/conversations/' + encodeURIComponent(id))).json();
    cid = id;
    selectedTitle = conversation.title;
    $('messages').replaceChildren();
    if ([...$('model').options].some(option => option.value === conversation.model)) {
      $('model').value = conversation.model;
    }
    conversation.messages.forEach(message => turn(message.role, message.content));
    updateToolbar();
    await history();
    status('');
  } catch (error) { status(error.message); }
}
$('new').onclick = () => {
  if (busy) return;
  cid = null;
  selectedTitle = '';
  $('messages').innerHTML = welcome;
  updateToolbar();
  status('');
  history().catch(error => status(error.message));
  $('prompt').focus();
};
$('messages').addEventListener('click', event => {
  if (event.target.dataset.prompt) $('prompt').value = event.target.dataset.prompt;
});
function populateModels(models) {
  const list = [...models].sort((a, b) => (a.size ?? Infinity) - (b.size ?? Infinity));
  const selected = $('model').value;
  if (JSON.stringify([...$('model').options].map(option => option.value)) === JSON.stringify(list.map(model => model.name))) return;
  $('model').replaceChildren();
  for (const model of list) {
    const option = document.createElement('option');
    option.value = model.name;
    option.textContent = model.name;
    $('model').append(option);
  }
  if (list.some(model => model.name === selected)) $('model').value = selected;
}
function connectionControls() {
  $('send').disabled = !connected || busy;
  $('retry').disabled = busy;
  if (connected) $('dot').classList.add('online');
  else $('dot').classList.remove('online');
}
function renderActivity(inference) {
  const requests = [...(inference.active ? [inference.active] : []), ...inference.queued];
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
    label.textContent = `${request.kind === 'development' ? 'Coding task' : 'Chat'} · ${request.model} · ${request.state}`;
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
  connected = upstream.state === 'ready';
  const description = connected ? 'Ollama connected' : upstream.state === 'empty' ? 'No models installed' : 'Desktop connection unavailable';
  $('connection').textContent = description;
  $('health-summary').textContent = `Gateway online · ${description}`;
  $('health-detail').textContent = upstream.state === 'unavailable'
    ? (upstream.reason === 'timeout' ? 'Ollama did not answer the health check in time. ' : 'Ollama could not be reached or returned an invalid response. ') + 'Check desktop Ollama and its SSH tunnel. Automatic checks will retry.'
    : upstream.state === 'empty' ? 'Ollama is reachable. Install a model on the desktop to start chatting.'
    : 'Chat and coding jobs share one inference slot. Waiting chats stay attached to this browser connection.';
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
    $('health-detail').textContent = 'Cannot reach CREW AI. Your draft and displayed history are kept. Automatic checks will retry.';
    $('activity-count').textContent = 'Activity unknown';
    connectionControls();
  } finally {
    healthPending = false;
  }
}
async function connect() {
  const seq = ++connectionSeq;
  let gatewayReached = false;
  $('retry').disabled = true;
  $('send').disabled = true;
  try {
    const build = await (await api('/api/status')).json();
    if (seq !== connectionSeq) return;
    gatewayReached = true;
    $('build').textContent = `v${build.version} · ${build.revision.slice(0, 12)}`;
    const list = await (await api('/api/models')).json();
    if (seq !== connectionSeq) return;
    populateModels(list);
    if (!list.length) {
      connected = false;
      $('connection').textContent = 'No models installed';
      $('health-summary').textContent = 'Gateway online · No models installed';
      $('health-detail').textContent = 'Ollama is reachable. Install a model on the desktop to start chatting.';
      status('No installed models');
      return;
    }
    connected = true;
    $('dot').classList.add('online');
    $('connection').textContent = 'Ollama connected';
    $('health-summary').textContent = 'Gateway online · Ollama connected';
    $('health-detail').textContent = 'Automatic health checks refresh connection and activity every five seconds.';
    status('');
  } catch (error) {
    if (seq !== connectionSeq) return;
    connected = false;
    $('dot').classList.remove('online');
    $('connection').textContent = 'Ollama unavailable';
    $('health-summary').textContent = gatewayReached ? 'Gateway online · Desktop connection unavailable' : 'Gateway unavailable · connection status unknown';
    $('health-detail').textContent = 'Automatic checks will retry. Keep desktop Ollama and its SSH tunnel running.';
    status(error.message);
  } finally {
    if (seq === connectionSeq) connectionControls();
  }
}
$('retry').onclick = async () => {
  await connect();
  try { await history(); } catch (error) { status(error.message); }
};
function setBusy(value) {
  busy = value;
  $('send').disabled = value || !connected;
  $('stop').hidden = !value;
  $('history-search').disabled = value;
  for (const name of ['new', 'model', 'context', 'think', 'retry']) $(name).disabled = value;
  updateToolbar();
}
$('form').onsubmit = async event => {
  event.preventDefault();
  if (busy || !connected) return;
  const content = $('prompt').value.trim();
  if (!content || !$('model').value) return;
  setBusy(true);
  controller = new AbortController();
  $('prompt').value = '';
  $('messages').querySelector('.welcome')?.remove();
  turn('user', content);
  const output = turn('assistant');
  let completed = false;
  let cancelled = false;
  status('Connecting / loading model…');
  try {
    const response = await api('/api/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: cid, model: $('model').value, content,
        context: Number($('context').value), think: $('think').checked }),
      signal: controller.signal
    });
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = '';
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      pending += decoder.decode(value, { stream: true });
      const lines = pending.split('\n');
      pending = lines.pop();
      for (const line of lines) {
        if (!line) continue;
        const item = JSON.parse(line);
        if (item.type === 'queued') {
          status('Waiting for inference slot…');
          pollHealth();
        }
        if (item.type === 'starting') status('Connecting / loading model…');
        if (item.type === 'cancelled') {
          cancelled = true;
          throw Error(item.message || 'Request cancelled. Check saved history.');
        }
        if (item.type === 'delta') {
          output.body.textContent += item.content;
          status('Generating…');
          scroll();
        }
        if (item.type === 'error') throw Error(item.message);
        if (item.type === 'done') {
          completed = true;
          cid = item.conversation_id;
          if (!selectedTitle) selectedTitle = Array.from(content).slice(0, 65).join('');
          updateToolbar();
          const m = item.metrics;
          const label = document.createElement('div');
          label.className = 'metrics';
          label.textContent = `${m.tps ?? '—'} tokens/s · first token ${m.ttft_s}s · total ${m.wall_s}s · load ${m.load_s}s${m.done_reason === 'length' ? ' · output limit reached' : ''}`;
          output.element.append(label);
          status('Saved to history');
        }
      }
    }
    if (!completed) throw Error('Incomplete stream');
    await history();
  } catch (error) {
    status(completed ? 'Saved; history refresh failed.' :
      (cancelled ? 'Request cancelled. Check history if it finished at the same time.' : error.name === 'AbortError' ? 'Stopped. Refresh history to confirm whether the turn completed.' : error.message));
    if (!completed) {
      output.body.textContent += '\n[Incomplete response — refresh history to confirm saved state]';
      if (!$('prompt').value) $('prompt').value = content;
    }
  } finally {
    controller = null;
    setBusy(false);
    pollHealth();
    scroll();
  }
};
$('stop').onclick = () => controller?.abort();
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
    history().catch(error => status(error.message));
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
    const conv = await (await api('/api/conversations/' + encodeURIComponent(targetCid), {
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
    try { await history(); status('Conversation renamed'); }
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
    await api('/api/conversations/' + encodeURIComponent(targetCid), {method: 'DELETE'});
    if (cid === targetCid) {
      cid = null;
      selectedTitle = '';
      $('messages').innerHTML = welcome;
      updateToolbar();
    }
    $('dlg-delete').close();
    deletePending = false;
    $('delete-cancel').disabled = false;
    removeSidebarEntry(targetCid);
    try { await history(); status('Conversation deleted'); }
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

connect();
history().catch(error => status(error.message));
setInterval(pollHealth, 5000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) pollHealth(); });
