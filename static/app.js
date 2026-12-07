const $ = id => document.getElementById(id);
let cid = null, busy = false, controller = null, connected = false;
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
function scroll() { $('messages').scrollTop = $('messages').scrollHeight; }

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
  const items = await (await api('/api/conversations')).json();
  $('history').replaceChildren();
  for (const item of items) {
    const button = document.createElement('button');
    button.textContent = item.title;
    button.title = item.title;
    button.className = item.id === cid ? 'active' : '';
    button.onclick = () => openChat(item.id);
    $('history').append(button);
  }
}
async function openChat(id) {
  if (busy) return;
  try {
    const conversation = await (await api('/api/conversations/' + encodeURIComponent(id))).json();
    cid = id;
    $('messages').replaceChildren();
    if ([...$('model').options].some(option => option.value === conversation.model)) {
      $('model').value = conversation.model;
    }
    conversation.messages.forEach(message => turn(message.role, message.content));
    await history();
    status('');
  } catch (error) { status(error.message); }
}
$('new').onclick = () => {
  if (busy) return;
  cid = null;
  $('messages').innerHTML = welcome;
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
$('retry').onclick = connect;
function setBusy(value) {
  busy = value;
  $('send').disabled = value || !connected;
  $('stop').hidden = !value;
  for (const name of ['new', 'model', 'context', 'think', 'retry']) $(name).disabled = value;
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
connect();
history().catch(error => status(error.message));
