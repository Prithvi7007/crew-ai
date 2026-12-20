// Drive the real client through UI handlers with controlled fetches and timers.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {setImmediate} from 'node:timers/promises';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/app.js', import.meta.url), 'utf8');
const response = (body, status = 200) => ({ok: status < 400, status, json: async () => body});
const turn = () => setImmediate();

class Element {
  constructor(tag = 'div') {
    Object.assign(this, {tag, children: [], dataset: {}, listeners: {}, value: '',
      innerHTML: '', textContent: '', className: '', classList: {add() {}, remove() {}}});
  }
  get options() { return this.children; }
  append(...nodes) { for (const node of nodes) { if (typeof node === 'object') node.parent = this; this.children.push(node); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(node => node !== this); }
  querySelector(selector) {
    if (selector === 'form' || selector === 'p') return this[selector] ??= new Element(selector);
    return null;
  }
  querySelectorAll(selector) { return this.children.filter(node => node.tag === selector); }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  focus() {}
  setAttribute(name, value) { this[name] = value; }
  showModal() { this.open = true; }
  close() { this.open = false; }
}

async function client() {
  const elements = new Map();
  const element = id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
  const timers = new Map();
  let timerId = 0, committed = false, title = 'Saved conversation';
  const lab = {element, timers, intercept: null, mutations: []};
  const nativeHistory = {replaceState() {}};
  lab.nativeHistory = nativeHistory;
  lab.health = {gateway: 'online', build: {version: 'fixture', revision: 'fixture'},
    ollama: {state: 'ready', reason: null, last_success_at: 100, models: [{name: 'fixture-model', size: 1}]},
    inference: {state: 'idle', active: null, queued: []}};
  const fetch = async (path, options = {}) => {
    const intercepted = lab.intercept?.(path, options);
    if (intercepted) return intercepted;
    const url = new URL(path, 'https://fixture.invalid');
    if (url.pathname === '/api/status') return response({version: 'fixture', revision: 'fixture'});
    if (url.pathname === '/api/models') return response([{name: 'fixture-model', size: 1}]);
    if (url.pathname === '/api/health') return response(lab.health);
    if (/^\/api\/conversations\/c[12]$/.test(url.pathname)) {
      const id = url.pathname.split('/').pop();
      if (options.method === 'PATCH') { lab.mutations.push(id); title = JSON.parse(options.body).title; committed = true; }
      if (options.method === 'DELETE') { lab.mutations.push(id); committed = true; return response(null, 204); }
      return response({id, title: id === 'c1' ? title : 'Other conversation', model: 'fixture-model', messages: []});
    }
    assert.equal(url.pathname, '/api/conversations');
    return committed ? response({detail: 'History offline'}, 503) : response([{id: 'c1', title}, {id: 'c2', title: 'Other conversation'}]);
  };
  const context = vm.createContext({
    document: {getElementById: element, createElement: tag => new Element(tag),
      querySelectorAll: () => [element('dlg-rename'), element('dlg-delete')], hidden: false,
      addEventListener() {}},
    fetch, AbortController, AbortSignal, history: nativeHistory,
    setInterval: callback => { lab.healthTick = callback; return 1; },
    setTimeout: callback => { timers.set(++timerId, callback); return timerId; },
    clearTimeout: id => timers.delete(id)
  });
  vm.runInContext(source, context);
  lab.browserHistory = () => context.history;
  await turn();
  await element('history').children[0].onclick();
  lab.poll = () => vm.runInContext('pollHealth()', context);
  lab.setWorkspace=value=>{context.CrewWorkspace=value;};
  lab.setEngine=value=>{context.CrewEngineV2=value;};
  lab.setEngine({prepare:async()=>'graph'});
  lab.input = query => { element('history-search').value = query; element('history-search').listeners.input(); };
  lab.runTimers = async () => {
    const queued = [...timers.entries()];
    for (const [id, callback] of queued) { timers.delete(id); callback(); }
    await turn();
  };
  lab.openDialog = name => element(name === 'rename' ? 'btn-rename' : 'btn-delete').onclick();
  lab.submit = async name => {
    if (name === 'rename') element('rename-input').value = 'Saved renamed';
    await element('dlg-' + name).querySelector('form').onsubmit({preventDefault() {}});
    return element('status').textContent;
  };
  lab.mutate = async name => { lab.openDialog(name); return lab.submit(name); };
  return lab;
}

test('chat history refresh preserves the native browser History object', async () => {
  const lab = await client();
  assert.equal(lab.browserHistory(), lab.nativeHistory);
  assert.equal(typeof lab.browserHistory().replaceState, 'function');
});

test('automatic health recovery preserves draft, selected chat, search and feedback', async () => {
  const lab = await client();
  lab.element('prompt').value = 'Keep my draft';
  lab.element('history-search').value = 'Saved';
  lab.element('status').textContent = 'Conversation renamed; history refresh failed';
  lab.health.ollama = {state: 'unavailable', reason: 'connection_failed', models: [], last_success_at: 100};
  await lab.poll();
  assert.equal(lab.element('send').disabled, true);
  assert.match(lab.element('health-summary').textContent, /Gateway online.*unavailable/i);
  lab.health.ollama = {state: 'ready', models: [{name: 'fixture-model', size: 1}], last_success_at: 110};
  await lab.poll();
  assert.equal(lab.element('send').disabled, false);
  assert.equal(lab.element('prompt').value, 'Keep my draft');
  assert.equal(lab.element('history-search').value, 'Saved');
  assert.equal(lab.element('conv-title').textContent, 'Saved conversation');
  assert.equal(lab.element('status').textContent, 'Conversation renamed; history refresh failed');
});

test('older health failure cannot undo a successful manual reconnect', async () => {
  const lab = await client();
  let finish;
  const held = new Promise(resolve => { finish = resolve; });
  lab.intercept = path => path === '/api/health' ? held : undefined;
  const old = lab.poll();
  await lab.element('retry').onclick();
  finish(response({gateway: 'online', ollama: {state: 'unavailable', reason: 'connection_failed', models: []},
    inference: {state: 'idle', active: null, queued: []}}));
  await old;
  assert.equal(lab.element('send').disabled, false);
  assert.match(lab.element('health-summary').textContent, /Ollama connected/);
});

test('manual reconnect labels an empty model list as reachable with no models', async () => {
  const lab = await client();
  lab.intercept = path => path === '/api/models' ? response([]) : undefined;
  await lab.element('retry').onclick();
  assert.equal(lab.element('send').disabled, true);
  assert.match(lab.element('health-summary').textContent, /No models installed/);
  assert.doesNotMatch(lab.element('health-summary').textContent, /unavailable/i);
});

test('failed or cancelled submission preserves a newer unsent draft', async () => {
  const lab = await client();
  let finish;
  const held = new Promise(resolve => { finish = resolve; });
  let submitted;
  lab.setWorkspace({background:()=>false,submitChat:async chat=>{submitted=chat;await held;}});
  lab.element('model').value = 'fixture-model';
  lab.element('prompt').value = 'Original request';
  const sending = lab.element('form').onsubmit({preventDefault() {}});
  lab.element('prompt').value = 'A newer unsent draft';
  finish(response({detail: 'Request cancelled'}, 503));
  await sending;
  assert.equal(submitted.content,'Original request');
  assert.equal(submitted.model,'fixture-model');
  assert.equal(lab.element('prompt').value, 'A newer unsent draft');
});

test('engine preflight freezes model and settings and leaves newer draft intact',async()=>{
  const lab=await client();let submitted=null,finish;
  let options={context:4096,output_tokens:512};
  const gate=new Promise(resolve=>{finish=resolve;});
  lab.setWorkspace({background:()=>false,settings:()=>({...options}),submitChat:async(chat,settings)=>{submitted={chat,settings};}});
  lab.setEngine({prepare:()=>gate});
  lab.element('prompt').value='original';lab.element('model').value='fixture-model';
  // The previous turn has completed, but this submission has not passed its
  // engine handshake. Never let the old completion status survive the click.
  lab.element('status').textContent='Saved to history';
  const sending=lab.element('form').onsubmit({preventDefault(){}});
  assert.equal(lab.element('status').textContent,'Checking engine…');
  assert.equal(lab.element('send').disabled,true);
  assert.equal(submitted,null);
  options.context=8192;lab.element('prompt').value='new draft';
  finish('v2');await sending;
  assert.equal(submitted.chat.content,'original');
  assert.equal(submitted.settings.context,4096);
  assert.equal(lab.element('prompt').value,'new draft');
  assert.equal(lab.element('send').disabled,false);
});

test('engine handshake failure retains the draft and offers retry rather than submitting compatibility mode',async()=>{
  const lab=await client();let submitted=null;
  lab.setWorkspace({background:()=>false,submitChat:async chat=>{submitted=chat;}});
  lab.setEngine({prepare:async()=>{throw Error('Engine V2 is not ready. Your draft is kept.');},retryStatus:async()=>'ready'});
  lab.element('prompt').value='Keep this draft';
  await lab.element('form').onsubmit({preventDefault(){}});
  assert.equal(submitted,null);
  assert.equal(lab.element('prompt').value,'Keep this draft');
  assert.match(lab.element('status').textContent,/Engine V2 is not ready/);
  assert.equal(lab.element('retry-engine').hidden,false);
  await lab.element('retry-engine').onclick();
  assert.match(lab.element('status').textContent,/Engine V2 connected/);
  lab.setEngine({prepare:async()=>'v2'});
  await lab.element('form').onsubmit({preventDefault(){}});
  assert.equal(submitted.content,'Keep this draft');
  assert.equal(submitted.execution_engine,'v2');
});

for (const operation of ['rename', 'delete']) {
  test(`${operation} targets the chat named when its dialog opened`, async () => {
    const lab = await client();
    let finishOpen;
    const opening = new Promise(resolve => { finishOpen = resolve; });
    lab.intercept = (path, options) => path === '/api/conversations/c2' && !options.method ? opening : undefined;
    const lateOpen = lab.element('history').children[1].onclick();
    lab.openDialog(operation);
    finishOpen(response({id: 'c2', title: 'Other conversation', model: 'fixture-model', messages: []}));
    await lateOpen;
    await lab.submit(operation);
    assert.deepEqual(lab.mutations, ['c1']);
  });

  test(`pending search cannot overwrite committed ${operation} feedback`, async () => {
    const lab = await client();
    lab.input('Saved');
    const committedStatus = await lab.mutate(operation);
    assert.match(committedStatus, /Conversation (renamed|deleted); history refresh failed/);
    await lab.runTimers();
    assert.equal(lab.element('status').textContent, committedStatus);
    assert.equal(lab.timers.size, 0);
    assert.equal(lab.element('history-search').value, 'Saved');
  });

  test(`older search failure cannot overwrite committed ${operation} feedback`, async () => {
    const lab = await client();
    let rejectOlder;
    const older = new Promise(resolve => { rejectOlder = () => resolve(response({detail: 'Stale search failure'}, 503)); });
    let intercepted = false;
    lab.intercept = path => {
      if (path.includes('?q=Saved') && !intercepted) { intercepted = true; return older; }
    };
    lab.input('Saved');
    await lab.runTimers();
    assert.ok(intercepted);
    const committedStatus = await lab.mutate(operation);
    rejectOlder();
    await turn();
    assert.equal(lab.element('status').textContent, committedStatus);
  });
}


// Exercise the renderer from the actual app source without a browser or an
// HTML parser. Element creation is recorded; no raw-HTML sink is permitted.
test('Markdown renderer builds only safe DOM and copies exact fenced code', async () => {
  let copied;
  class MarkdownElement {
    constructor(tag) { this.tag = tag; this.children = []; this.textContent = ''; }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    set innerHTML(_) { throw new Error('Unsafe HTML sink'); }
  }
  const context = vm.createContext({
    document: {createElement: tag => new MarkdownElement(tag)},
    navigator: {clipboard: {writeText: async text => { copied = text; }}},
    URL
  });
  const from = source.indexOf('function appendInline(');
  const to = source.indexOf('function turn(role,');
  assert.ok(from >= 0 && to > from);
  vm.runInContext(source.slice(from, to), context);
  const render = vm.runInContext('renderMarkdown', context);
  const body = new MarkdownElement('div');
  const fence = String.fromCharCode(96).repeat(3);
  const rawCode = 'print("<script>")\n  # indent';
  const input = [
    '## Results', '', '**bold** and ' + String.fromCharCode(96) + 'inline' + String.fromCharCode(96), '',
    '| Name | Score |', '| --- | ---: |', '| Qwen | 42 |', '',
    '<img src=x onerror=alert(1)>', '[bad](javascript:alert(1))',
    '![remote](https://example.test/pixel)', '[safe](https://example.test/path)', '',
    fence + 'python', rawCode, fence, '', '- One', '- Two'
  ].join('\n');
  const nodes = root => [root, ...root.children.filter(x => typeof x === 'object').flatMap(nodes)];
  render(body, input, false);
  assert.equal(nodes(body).filter(x => x.tag === 'button').length, 0);
  render(body, input);
  const all = nodes(body);
  assert.ok(all.some(x => x.tag === 'h2'));
  assert.ok(all.some(x => x.tag === 'strong' && x.textContent === 'bold'));
  assert.ok(all.some(x => x.tag === 'table'));
  assert.equal(all.filter(x => x.tag === 'li').length, 2);
  assert.ok(!all.some(x => ['img', 'script', 'iframe', 'object', 'embed'].includes(x.tag)));
  const links = all.filter(x => x.tag === 'a');
  assert.equal(links.length, 1);
  assert.equal(links[0].href, 'https://example.test/path');
  assert.equal(links[0].rel, 'noopener noreferrer');
  assert.equal(all.find(x => x.tag === 'pre').children[0].textContent, rawCode);
  await all.find(x => x.tag === 'button').onclick();
  assert.equal(copied, rawCode);
  render(body, fence + 'python\n' + rawCode);
  assert.equal(nodes(body).filter(x => x.tag === 'button').length, 0);
});
