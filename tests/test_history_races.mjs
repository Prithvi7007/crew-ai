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
  showModal() { this.open = true; }
  close() { this.open = false; }
}

async function client() {
  const elements = new Map();
  const element = id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
  const timers = new Map();
  let timerId = 0, committed = false, title = 'Saved conversation';
  const lab = {element, timers, intercept: null, mutations: []};
  const fetch = async (path, options = {}) => {
    const intercepted = lab.intercept?.(path, options);
    if (intercepted) return intercepted;
    const url = new URL(path, 'https://fixture.invalid');
    if (url.pathname === '/api/status') return response({version: 'fixture', revision: 'fixture'});
    if (url.pathname === '/api/models') return response([{name: 'fixture-model', size: 1}]);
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
      querySelectorAll: () => [element('dlg-rename'), element('dlg-delete')]},
    fetch, AbortController,
    setTimeout: callback => { timers.set(++timerId, callback); return timerId; },
    clearTimeout: id => timers.delete(id)
  });
  vm.runInContext(source, context);
  await turn();
  await element('history').children[0].onclick();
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
