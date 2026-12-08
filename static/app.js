const $ = id => document.getElementById(id);
let cid = null, busy = false, controller = null, connected = false;
let searchSeq = 0, currentQuery = '', renamePending = false, deletePending = false;
let selectedTitle = '';
const welcome = $('messages').innerHTML;

async function api(path, opts = {}) {
  const response = await fetch(path, opts);
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try { message = (await response.json()).detail || message; } catch {}
    throw Error(message);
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
async function connect() {
  $('retry').disabled = true;
  $('send').disabled = true;
  try {
    const build = await (await api('/api/status')).json();
    $('build').textContent = `v${build.version} · ${build.revision.slice(0, 12)}`;
    const list = await (await api('/api/models')).json();
    const selected = $('model').value;
    list.sort((a, b) => (a.size ?? Infinity) - (b.size ?? Infinity));
    $('model').replaceChildren();
    for (const model of list) {
      const option = document.createElement('option');
      option.value = model.name;
      option.textContent = model.name;
      $('model').append(option);
    }
    if (!list.length) throw Error('No installed models');
    if (list.some(model => model.name === selected)) $('model').value = selected;
    connected = true;
    $('dot').classList.add('online');
    $('connection').textContent = 'Ollama connected';
    status('');
  } catch (error) {
    connected = false;
    $('dot').classList.remove('online');
    $('connection').textContent = 'Ollama unavailable';
    status(error.message);
  } finally {
    $('send').disabled = !connected || busy;
    $('retry').disabled = busy;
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
      (error.name === 'AbortError' ? 'Stopped. Refresh history to confirm whether the turn completed.' : error.message));
    if (!completed) {
      output.body.textContent += '\n[Incomplete response — refresh history to confirm saved state]';
      $('prompt').value = content;
    }
  } finally {
    controller = null;
    setBusy(false);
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
