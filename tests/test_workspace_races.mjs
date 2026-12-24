// Deterministic delayed-response regressions against the actual workspace client.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {setImmediate} from 'node:timers/promises';
import {randomUUID} from 'node:crypto';
import test from 'node:test';
import vm from 'node:vm';
const source=readFileSync(new URL('../static/workspace.js',import.meta.url),'utf8');
const tick=()=>setImmediate();
const response=body=>({json:async()=>body});
class Element {
  constructor(tag='div'){Object.assign(this,{tag,children:[],listeners:{},dataset:{},value:'',textContent:'',checked:false,disabled:false});}
  get options(){return this.children;}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=[];this.append(...items);}
  querySelectorAll(){return this.children.flatMap(x=>[x,...x.querySelectorAll()]).filter(x=>['input','button'].includes(x.tag));}
  addEventListener(kind,fn){this.listeners[kind]=fn;}
  setAttribute(k,v){this[k]=v;}
  click(){if(!this.disabled)return this.onclick?.();}
  showModal(){this.open=true;}
  close(){this.open=false;}
  focus(){}
}
async function client(search='',savedSelection=null){
  const elements=new Map(),element=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  // Preserve the real dialog ancestry so mutation() reaches plugin controls.
  element('plugin-dialog').append(element('plugin-list'),element('mcp-direct-list'),element('mcp-direct-form'),element('package-connector'));element('mcp-direct-form').append(element('mcp-endpoint'),element('mcp-token'));
  const settings={plugins:['files','web','python'],context:4096,output_tokens:1024,context_mode:'strict',file_ids:[],model:'fixture'};
  const projects=['personal','p1','p2'].map(id=>({id,name:id,instructions:id,settings:{...settings}}));
  const lab={element,requests:[],runs:[],intercept:null,replacedUrls:[]};let context;const session=new Map();if(savedSelection)session.set('crew.chat-selection.v1',JSON.stringify(savedSelection));
  const browserHistory={replaceState(_state,_title,path){lab.replacedUrls.push(path);}};
  const api=async(path,options={})=>{
    lab.requests.push({path,options});const held=lab.intercept?.(path,options);if(held)return held;
    const u=new URL(path,'https://fixture.invalid');
    if(u.pathname==='/api/projects')return response(projects);
    if(u.pathname==='/api/mcp/direct')return response([]);
    if(u.pathname==='/api/plugins')return response([{key:'github',id:'github',name:'GitHub',version:'builtin',runtime:'builtin',description:'GitHub read access',access:'Read only'}]);
    if(u.pathname==='/api/github/status')return response({configured:true,connected:true,account:'fixture-owner',repository_count:1,install_url:'https://github.com/apps/fixture/installations/new'});
    if(u.pathname==='/api/runs')return response(options.method==='POST'?{...lab.saved,id:'saved'}:lab.runs);
    if(u.pathname==='/api/runs/saved')return response(lab.saved);
    throw Error('Unexpected request '+path);
  };
  const ui={api,history:async()=>{if(lab.historyGate)await lab.historyGate;},reset(){},status(text){element('status').textContent=text;},
    connectionControls(){},cid:()=>lab.openedChat?.id||null,openChat:async(id,options)=>{lab.openedChat={id,options};},setBusy(value){context.CrewWorkspace.setBusy(value);},showRun(run){lab.shown=run;},showDurableChat:async run=>{lab.shown=run;},renderMarkdown(){}};
  context=vm.createContext({document:{getElementById:element,createElement:tag=>new Element(tag),querySelectorAll:()=>[],hidden:false,addEventListener(){}},
    CrewChatUI:ui,CrewResearch:{reset(){},refresh:async()=>{},snapshot:()=>({file_ids:[]}),render(){}},
    crypto:{randomUUID},Date:class extends Date{static now(){return lab.now??0;}},TextEncoder,confirm:()=>true,setInterval(fn,ms){if(ms===750)lab.chatTick=fn;if(ms===2000)lab.activityTick=fn;},URL,URLSearchParams,AbortSignal,history:browserHistory,window:{history:browserHistory,addEventListener(){},location:{search,pathname:'/',assign(path){lab.navigated=path;}}},sessionStorage:{getItem:k=>session.get(k),setItem:(k,v)=>session.set(k,v),removeItem:k=>session.delete(k)}});
  vm.runInContext(source,context);await tick();
  lab.switch=async id=>{element('project-select').value=id;await element('project-select').onchange();};
  lab.workspace=context.CrewWorkspace;lab.session=session;lab.pollChat=()=>lab.chatTick();
  lab.showRuns=async()=>{element('runs-open').onclick();await tick();};
  return lab;
}
const saved={id:'saved',project_id:'personal',state:'completed',updated:1,request:{content:'submitted'},plan:{plugins:[],files:[]},response:'done',evidence:{},metrics:{}};

test('project creation/switch label matches the selected workspace and Personal retains legacy URLs',async()=>{
  const lab=await client();await lab.switch('p1');assert.equal(lab.element('project-select').value,'p1');
  assert.match(lab.workspace.url('/api/files'),/project_id=p1/);await lab.switch('personal');
  assert.equal(lab.workspace.url('/api/conversations/c1'),'/api/conversations/c1');
});

test('delayed background submission keeps a newer draft',async()=>{
  const lab=await client();await lab.switch('p1');lab.saved=saved;
  let finish;const held=new Promise(resolve=>{finish=resolve;});
  lab.intercept=(path,opts)=>path==='/api/runs'&&opts.method==='POST'?held:undefined;
  lab.element('prompt').value='submitted';const sending=lab.workspace.submit({model:'fixture',content:'submitted'});
  lab.element('prompt').value='new unsent draft';finish(response(saved));await sending;
  assert.equal(lab.element('prompt').value,'new unsent draft');
});

test('delayed retry cannot submit the previous prompt into a new project',async()=>{
  const lab=await client();await lab.switch('p1');lab.runs=[{id:'old',title:'Old run',model:'fixture',state:'completed',created:1}];
  await lab.showRuns();let finish;const held=new Promise(resolve=>{finish=resolve;});
  lab.intercept=path=>path.startsWith('/api/runs/old')?held:undefined;
  const retry=lab.element('run-list').children[0].children.find(x=>x.textContent.startsWith('Retry'));
  const retrying=retry.onclick();lab.element('runs-dialog').close();await lab.switch('p2');
  finish(response({...saved,id:'old'}));await retrying;
  assert.equal(lab.requests.filter(r=>r.options.method==='POST').length,0);
  assert.equal(lab.workspace.project.id,'p2');assert.equal(lab.shown,undefined);
});

test('delayed comparison cannot open results in a different project',async()=>{
  const lab=await client();await lab.switch('p1');lab.runs=['a','b'].map(id=>({id,title:id,model:'fixture',state:'completed',created:1}));
  await lab.showRuns();for(const row of lab.element('run-list').children){row.children[0].checked=true;row.children[0].onchange();}
  let finish;const held=new Promise(resolve=>{finish=resolve;});lab.intercept=path=>path.startsWith('/api/runs/compare')?held:undefined;
  const comparing=lab.element('runs-compare').onclick();lab.element('runs-dialog').close();await lab.switch('p2');
  finish(response({runs:[saved,saved]}));await comparing;
  assert.notEqual(lab.element('compare-dialog').open,true);assert.equal(lab.workspace.project.id,'p2');
});

test('project switch clears memory list and drafts; stale old-project Save cannot dispatch',async()=>{
  const lab=await client();await lab.switch('p1');
  let reject;
  const delayed=new Promise((_resolve,fail)=>{reject=fail;});
  lab.intercept=path=>{
    if(path.startsWith('/api/memory?')&&path.includes('project_id=p1'))
      return response({items:[{key:'PRIVATE A',id:'old',origin:'manual',text:'Old note',kind:'fact',version:1}],next:null});
    if(path.startsWith('/api/memory?')&&path.includes('project_id=p2'))return delayed;
  };
  lab.element('memory-open').onclick();await tick();
  const old=lab.element('memory-list').children[0];
  assert.equal(old.children[0].textContent,'PRIVATE A');
  const save=old.children.find(el=>el.textContent==='Save correction');
  lab.element('memory-key').value='Unsaved A';lab.element('memory-text').value='A draft';
  lab.element('memory-dialog').close();await lab.switch('p2');
  lab.element('memory-open').onclick();
  assert.equal(lab.element('memory-list').children.length,0);
  assert.equal(lab.element('memory-key').value,'');assert.equal(lab.element('memory-text').value,'');
  await save.onclick();
  assert.equal(lab.requests.filter(r=>r.path.includes('/api/memory/old')&&r.options.method==='PATCH').length,0);
  reject(Error('B unavailable'));await tick();
  assert.equal(lab.element('memory-list').children.length,0);
  assert.match(lab.element('memory-error').textContent,/B unavailable/);
});

test('old built-in tool checkbox is not actionable after a project switch',async()=>{
  const lab=await client();await lab.switch('p1');
  let finish;const delayed=new Promise(resolve=>{finish=resolve;});
  const plugin={key:'web',name:'Web',version:'builtin',runtime:'builtin',description:'Search',access:'Read'};
  lab.intercept=path=>{
    if(path==='/api/plugins?project_id=p1')return response([plugin]);
    if(path==='/api/plugins?project_id=p2')return delayed;
  };
  await lab.element('plugins-open').onclick();
  const checkbox=lab.element('plugin-list').children[0].children[0].children[0];
  lab.element('plugin-dialog').close();await lab.switch('p2');
  const opening=lab.element('plugins-open').onclick();
  assert.equal(lab.element('plugin-list').children.some(el=>el.className==='plugin-card'),false);
  await checkbox.onchange();
  assert.equal(lab.requests.filter(r=>r.path.startsWith('/api/projects/')&&r.options.method==='PATCH').length,0);
  finish(response([]));await opening;
});

test('a slow sidebar history refresh never holds the terminal run polling lock',async()=>{
  const lab=await client();lab.saved={...saved,chat_view:true,conversation_id:'conversation'};
  let releaseHistory;lab.historyGate=new Promise(resolve=>{releaseHistory=resolve;});
  lab.element('prompt').value='first';const first=lab.workspace.submitChat({model:'fixture',content:'first'});
  await tick();
  assert.equal(lab.shown.id,'saved');assert.equal(lab.session.has('crew.pending-chat.v1'),false);
  lab.element('status').textContent='Saved to history';
  lab.element('prompt').value='follow-up';
  await lab.workspace.submitChat({model:'fixture',content:'follow-up',conversation_id:'conversation'});
  const posts=lab.requests.filter(r=>r.path==='/api/runs'&&r.options.method==='POST');
  assert.equal(posts.length,2);
  const body=JSON.parse(posts[1].options.body);
  assert.equal(body.chat.conversation_id,'conversation');assert.equal(body.chat.content,'follow-up');
  assert.equal(lab.session.has('crew.pending-chat.v1'),false);
  releaseHistory();await first;lab.historyGate=null;
  await lab.pollChat();
  assert.equal(lab.requests.filter(r=>r.path==='/api/runs'&&r.options.method==='POST').length,2);
});

test('durable normal chat retries a lost acknowledgement with the exact same key and preserves a newer draft',async()=>{
  const lab=await client();lab.saved={...saved,chat_view:true,conversation_id:'conversation'};
  let first=true;const bodies=[];
  lab.intercept=(path,opts)=>{
    if(path==='/api/runs'&&opts.method==='POST'){
      bodies.push(JSON.parse(opts.body));if(first){first=false;return Promise.reject(Error('offline'));}
      return response(lab.saved);
    }
  };
  lab.element('prompt').value='submitted';await lab.workspace.submitChat({model:'fixture',content:'submitted'});
  assert.equal(bodies.length,1);assert.match(lab.element('status').textContent,/reconnecting/);
  const stored=JSON.parse(lab.session.get('crew.pending-chat.v1'));assert.equal(stored.key,bodies[0].request_key);
  assert.equal(stored.chat.content,'submitted');
  lab.element('prompt').value='A newer unsent draft';await lab.pollChat();
  assert.equal(bodies.length,2);assert.deepEqual(bodies[0],bodies[1]);
  assert.equal(lab.shown.id,'saved');assert.equal(lab.element('prompt').value,'A newer unsent draft');
  assert.equal(lab.session.has('crew.pending-chat.v1'),false);
});


test('GitHub OAuth return selects the authorized workspace and clears callback parameters',async()=>{
  const lab=await client('?github=connected&project_id=p2');
  await tick();
  assert.equal(lab.workspace.project.id,'p2');
  assert.equal(lab.element('project-select').value,'p2');
  assert.deepEqual(lab.replacedUrls,['/']);
  assert.equal(lab.element('plugin-dialog').open,true);
  assert.match(lab.element('plugin-error').textContent,/GitHub connected/);
  assert.ok(lab.requests.some(r=>r.path==='/api/github/status?project_id=p2'));
  const section=lab.element('mcp-direct-list').children.find(el=>el.className==='connector-card');
  assert.ok(section.children.some(x=>x.textContent.includes('fixture-owner')));
});


test('OAuth return explains missing installations without displaying arbitrary callback text',async()=>{
  const missing=await client('?github=error&github_reason=install_required&project_id=p2');
  await tick();
  assert.equal(missing.workspace.project.id,'p2');
  assert.match(missing.element('plugin-error').textContent,/No authorized repositories/);
  assert.deepEqual(missing.replacedUrls,['/']);
  const unknown=await client('?github=error&github_reason=private-token&project_id=personal');
  await tick();
  assert.match(unknown.element('plugin-error').textContent,/Connection failed/);
  assert.doesNotMatch(unknown.element('plugin-error').textContent,/private-token/);
});

test('legacy write-permission returns request reconnection without permission downgrades',async()=>{
  const lab=await client('?github=error&github_reason=write_permissions&project_id=personal');
  await tick();
  assert.match(lab.element('plugin-error').textContent,/Reconnect GitHub/);
  assert.doesNotMatch(lab.element('plugin-error').textContent,/remove write|requires read-only/i);
});

test('GitHub connection action validates navigation and allows retry on failure',async()=>{
  const lab=await client();
  await lab.element('plugins-open').onclick();
  const section=lab.element('mcp-direct-list').children.find(el=>el.className==='connector-card');
  const connect=section.children.find(x=>x.tag==='button'&&/connect github/i.test(x.textContent));
  let finish;const held=new Promise(resolve=>{finish=resolve;});
  lab.intercept=(path)=>path==='/api/github/connect'?held:undefined;
  const connecting=connect.click();
  assert.equal(connect.disabled,true);
  assert.equal(lab.element('plugins-open').disabled,true);
  await connect.click();
  assert.equal(lab.requests.filter(r=>r.path==='/api/github/connect').length,1);
  finish(response({url:'https://evil.example/login/oauth/authorize'}));await connecting;
  assert.equal(lab.navigated,undefined);
  assert.match(lab.element('plugin-error').textContent,/Invalid GitHub authorization destination/);
  assert.equal(connect.disabled,false);
  assert.equal(lab.element('plugins-open').disabled,false);
  lab.intercept=(path)=>path==='/api/github/connect'?response({url:'https://github.com/login/oauth/authorize?state=fixture'}):undefined;
  await connect.click();
  assert.equal(lab.navigated,'https://github.com/login/oauth/authorize?state=fixture');
});

test('disconnected GitHub 409 stops chat retry and retains draft',async()=>{
  const lab=await client();
  lab.intercept=(path,opts)=>path==='/api/runs'&&opts.method==='POST'
    ?Promise.reject(Object.assign(Error('Connect GitHub and select repositories in workspace Plugins first.'),{status:409})):undefined;
  lab.element('prompt').value='List my GitHub repositories';
  await lab.workspace.submitChat({model:'fixture',content:'List my GitHub repositories'});
  assert.match(lab.element('status').textContent,/Connect GitHub/);
  assert.equal(lab.element('prompt').value,'List my GitHub repositories');
  assert.equal(lab.session.has('crew.pending-chat.v1'),false);
  await lab.pollChat();
  assert.equal(lab.requests.filter(r=>r.path==='/api/runs'&&r.options.method==='POST').length,1);
});

test('persistent server errors back off but automatic recovery keeps the original request key',async()=>{
  const lab=await client();
  lab.saved={...saved,chat_view:true,conversation_id:'conversation'};
  const bodies=[];let failed=true;
  lab.intercept=(path,opts)=>{
    if(path==='/api/runs'&&opts.method==='POST'){
      bodies.push(JSON.parse(opts.body));
      return failed?Promise.reject(Object.assign(Error('Unavailable'),{status:503})):response(lab.saved);
    }
  };
  lab.element('prompt').value='submitted';
  await lab.workspace.submitChat({model:'fixture',content:'submitted'});
  for(let n=1;n<=3;n++){lab.now=n*10000;await lab.pollChat();}
  assert.equal(bodies.length,4);
  assert.equal(lab.element('chat-reconnect').hidden,false);
  assert.match(lab.element('status').textContent,/HTTP 503/);
  await lab.pollChat();
  assert.equal(bodies.length,4,'backoff prevents a tight loop');
  for(let n=4;n<=8;n++){lab.now=n*10000;await lab.pollChat();}
  assert.equal(bodies.length,9,'no permanent retry cutoff');
  assert.equal(JSON.parse(lab.session.get('crew.pending-chat.v1')).key,bodies[0].request_key);
  failed=false;lab.now=90000;await lab.pollChat();
  assert.equal(bodies.length,10);
  for(const body of bodies)assert.deepEqual(body,bodies[0]);
  assert.equal(lab.session.has('crew.pending-chat.v1'),false);
  assert.equal(lab.element('chat-reconnect').hidden,true);
});


test('an acknowledged request retains identity through unknown state, wrong project and transient 404',async()=>{
  const lab=await client();lab.saved={...saved,chat_view:true,conversation_id:'conversation'};
  const reads=[];let posts=0;
  const outcomes=[Object.assign(Error('Temporarily missing'),{status:404}),
    {...lab.saved,project_id:'p2'},{...lab.saved,state:'unknown'},lab.saved];
  lab.intercept=(path,opts)=>{
    if(path==='/api/runs'&&opts.method==='POST'){posts++;return response(lab.saved);}
    if(path==='/api/runs/saved?compact=true'){
      reads.push(path);
      const next=outcomes.shift();
      return next instanceof Error?Promise.reject(next):response(next);
    }
  };
  lab.element('prompt').value='submitted';
  await lab.workspace.submitChat({model:'fixture',content:'submitted'});
  for(let n=1;n<=2;n++){
    assert.equal(JSON.parse(lab.session.get('crew.pending-chat.v1')).id,'saved');
    assert.equal(lab.shown,undefined);
    lab.now=n*10000;await lab.pollChat();
  }
  assert.equal(lab.shown,undefined);
  const pending=JSON.parse(lab.session.get('crew.pending-chat.v1'));
  assert.equal(pending.id,'saved');
  assert.equal(lab.element('chat-reconnect').hidden,false);
  lab.element('chat-reconnect').onclick();await tick();
  assert.equal(lab.shown.id,'saved');
  assert.equal(lab.session.has('crew.pending-chat.v1'),false);
  assert.equal(posts,1);assert.equal(reads.length,4);
});


test('direct connection clears credentials and does not grant tool access',async()=>{
  const lab=await client(),token='fixture-direct-secret';
  let connected=false,posted,disconnected=false;
  const connector={id:'direct-1234567890abcdef',endpoint:'https://fixture.invalid/mcp',name:'Fixture',tools:[]};
  lab.intercept=(path,opts)=>{
    if(path==='/api/mcp/direct'&&opts.method==='POST'){posted=JSON.parse(opts.body);connected=true;return response(connector);}
    if(path==='/api/mcp/direct')return response(connected?[connector]:[]);
    if(path==='/api/mcp/direct/'+connector.id&&opts.method==='DELETE'){disconnected=true;connected=false;return response({});}
  };
  await lab.element('plugins-open').onclick();
  lab.element('mcp-endpoint').value=connector.endpoint;lab.element('mcp-token').value=token;
  await lab.element('mcp-direct-form').onsubmit({preventDefault(){}});
  assert.deepEqual(posted,{endpoint:connector.endpoint,token});
  assert.equal(lab.element('mcp-token').value,'');
  assert.equal(lab.requests.filter(x=>x.path.includes('/review')||x.path.includes('/api/mcp/write')).length,0);
  const section=lab.element('mcp-direct-list').children.find(el=>el.dataset.serverId===connector.id);
  const actions=section.children.find(x=>x.className==='tool-actions');
  actions.children.find(x=>x.textContent==='Disconnect').onclick();await tick();
  assert.equal(disconnected,true);assert.match(lab.element('plugin-error').textContent,/Disconnected/);
  assert.equal(lab.requests.filter(x=>x.options.method==='PATCH').length,0);
});

test('confirmed connector mutations survive failed list refresh',async()=>{
  const lab=await client();let connected=false,failRefresh=false,mutations=0;
  const connector={id:'direct-1234567890abcdef',endpoint:'https://fixture.invalid/mcp',name:'Fixture',tools:[]};
  lab.intercept=(path,opts)=>{
    if(path==='/api/mcp/direct'&&opts.method==='POST'){connected=true;mutations++;failRefresh=true;return response(connector);}
    if(path==='/api/mcp/direct')return failRefresh?Promise.reject(Error('offline')):response(connected?[connector]:[]);
    if(path==='/api/mcp/direct/'+connector.id&&opts.method==='DELETE'){connected=false;mutations++;failRefresh=true;return response({});}
  };
  await lab.element('plugins-open').onclick();
  lab.element('mcp-endpoint').value=connector.endpoint;lab.element('mcp-token').value='fixture-secret';
  await lab.element('mcp-direct-form').onsubmit({preventDefault(){}});
  assert.match(lab.element('plugin-error').textContent,/^Connected\..*Refresh failed/);
  failRefresh=false;await lab.element('plugins-open').onclick();
  const section=lab.element('mcp-direct-list').children.find(el=>el.dataset.serverId===connector.id);
  section.children.find(x=>x.className==='tool-actions').children.find(x=>x.textContent==='Disconnect').onclick();await tick();
  assert.match(lab.element('plugin-error').textContent,/^Disconnected\. Refresh failed/);
  assert.equal(mutations,2);
});

test('pasted package credential is submitted once, erased, and not granted automatically',async()=>{
  const lab=await client(),secret='fixture-google-maps-secret';let submitted;
  lab.intercept=(path,opts)=>{
    if(path==='/api/mcp/direct/package'){
      submitted=JSON.parse(opts.body);return response({id:'direct-1234567890abcdef'});
    }
  };
  await lab.element('plugins-open').onclick();
  const details=lab.element('package-connector').children[0],form=details.children.find(x=>x.tag==='form');
  const field=form.children[0].children[0];
  const config={mcpServers:{maps:{command:'npx',args:['-y','@cablate/mcp-google-map','--stdio'],env:{GOOGLE_MAPS_API_KEY:secret}}}};
  field.value=JSON.stringify(config);await form.onsubmit({preventDefault(){}});
  assert.deepEqual(submitted,{config});
  assert.equal(field.value,'');
  assert.equal(lab.requests.filter(x=>x.path==='/api/mcp/direct/package').length,1);
  assert.equal(lab.requests.filter(x=>x.path.includes('/review')||x.path.includes('/api/mcp/write')).length,0);
});


// Engine V2 connector review and exact approval UI fixtures.
{
const source=readFileSync(new URL('../static/engine-v2.js',import.meta.url),'utf8');
const tick=()=>setImmediate();
const digest='a'.repeat(64);
class Element {
  constructor(tag='div',text='') {
    Object.assign(this,{tag,children:[],dataset:{},listeners:{},textContent:text,hidden:false,disabled:false,checked:false,open:false,isConnected:true,className:''});
    this.classList={toggle:()=>{}};
  }
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=[];this.append(...items);}
  setAttribute(k,v){this[k]=v;}
  addEventListener(k,v){this.listeners[k]=v;}
  insertAdjacentElement(_where,element){this.append(element);}
  showModal(){this.open=true;}
  close(){this.open=false;this.listeners.close?.();}
  focus(){}
  getClientRects(){return [1];}
  querySelectorAll(selector){
    let items=this.children.flatMap(x=>[x,...x.querySelectorAll('*')]);
    if(selector==='*')return items;
    if(selector==='[data-server-id]')return items.filter(x=>x.dataset.serverId);
    if(selector==='button[data-engine-action]')return items.filter(x=>x.tag==='button'&&x.dataset.engineAction);
    if(selector==='.connector-review')return items.filter(x=>x.className==='connector-review');
    return [];
  }
  querySelector(selector){return this.querySelectorAll(selector)[0];}
}
async function fixture(engineStatus={enabled:true,available:true}){
  const root=new Element(), nodes={}, get=id=>nodes[id] ||= new Element();
  for(const id of ['status','engine-status','sidebar-toggle','plugin-dialog','plugin-error','connector-reviews','connector-diagnostics','navigation-dialog'])root.append(get(id));
  const remote=new Element('section');remote.dataset.serverId='example';
  const reviews=new Element();reviews.className='connector-review';remote.append(reviews);root.append(remote);
  const row={server_id:'example',tool_name:'write',schema_digest:digest,connector_revision:'r1',risk:'approval_required',grant_revision:null,
    description:'Change an external value',input_schema:{type:'object'},status:'unreviewed'};
  const approval={project_id:'personal',server_id:'example',tool_name:'write',run_id:'run',operation_id:'operation',state:'pending',run_state:'awaiting_approval',
    digest,arguments_digest:digest,schema_digest:digest,connector_revision:'r1',grant_revision:'g1',arguments_json:'{"value":"<script>untrusted</script>"}'};
  const lab={confirm:false,requests:[],row,approval,remote,reviews,root,mutating:false,engineStatus};
  const response=body=>({json:async()=>body});
  let context;
  const api=async(path,opts={})=>{
    lab.requests.push({path,opts});
    if(path.endsWith('/status')){if(lab.engineStatus instanceof Error)throw lab.engineStatus;return response(lab.engineStatus);}
    if(path.includes('catalog?'))return response({tools:[row],diagnostics:[],migration:[{legacy_key:'hidden'}]});
    if(path.includes('approvals?'))return response({approvals:[approval]});
    if(path.endsWith('/review-connector')){row.status='reviewed';row.grant_revision='g1';return response({});}
    if(path.endsWith('/decision')){approval.state='completed';return response({});}
    throw Error(path);
  };
  const document={getElementById:id=>nodes[id]||root.querySelectorAll('*').find(x=>x.id===id),querySelector:()=>root,createElement:tag=>new Element(tag),
    querySelectorAll:selector=>root.querySelectorAll(selector),body:root,hidden:false,addEventListener(){}};
  const workspace={project:{id:'personal',name:'Personal'},ready:true,get mutating(){return lab.mutating;},setToolMutation(v){lab.mutating=v;}};
  context=vm.createContext({document,CrewChatUI:{api},CrewWorkspace:workspace,window:{addEventListener(){},confirm:()=>lab.confirm},
    confirm:()=>lab.confirm,MutationObserver:class{observe(){}},Date,AbortSignal,setInterval(){}});
  vm.runInContext(source,context);await tick();await context.CrewEngineV2.refresh();
  lab.get=id=>document.getElementById(id);lab.engine=context.CrewEngineV2;
  lab.find=(base,text)=>base.querySelectorAll('*').find(el=>el.textContent===text);
  return lab;
}
test('one engine defaults to V2, connector grant requires explicit reviewed payload',async()=>{
  const lab=await fixture();
  assert.equal(lab.engine.engine(),'v2');assert.equal(lab.get('engine-status').textContent,'Engine V2');
  assert.equal(lab.get('engine-v2-opt-in'),undefined);
  lab.get('plugin-dialog').open=true;await lab.engine.refreshCatalog();
  const select=lab.reviews.querySelectorAll('*').find(el=>el.tag==='input'&&el.type==='checkbox');
  assert.equal(select.checked,false);
  select.checked=true;select.onchange();
  const review=lab.find(lab.reviews,'Review 1 selected tool');
  await review.onclick();assert.equal(lab.requests.filter(x=>x.path.endsWith('/review-connector')).length,0);
  lab.confirm=true;await review.onclick();
  const posts=lab.requests.filter(x=>x.path.endsWith('/review-connector'));
  assert.equal(posts.length,1);
  assert.deepEqual(JSON.parse(posts[0].opts.body),{project_id:'personal',server_id:'example',tools:[{
    tool_name:'write',schema_digest:digest,connector_revision:'r1',expected_risk:'approval_required',expected_revision:null
  }]});
  assert.equal(lab.row.status,'reviewed');
  assert.equal(lab.requests.filter(x=>x.path.endsWith('/decision')).length,0);
});
test('exact approval is readable as text and separate from grants; cancellation sends no decision',async()=>{
  const lab=await fixture();
  const notice=lab.get('engine-v2-notice');assert.equal(notice.hidden,false);
  await notice.onclick();
  const dialog=lab.get('engine-v2-dialog');
  assert.equal(dialog.open,true);
  const exact=dialog.querySelectorAll('*').find(el=>el.tag==='pre'&&el['aria-label']==='Exact operation arguments');
  assert.equal(exact.textContent,lab.approval.arguments_json);
  const approve=lab.find(dialog,'Approve exact operation');
  assert.equal(approve.disabled,false);await approve.onclick();
  assert.equal(lab.requests.filter(x=>x.path.endsWith('/decision')).length,0);
  lab.confirm=true;await approve.onclick();
  const posts=lab.requests.filter(x=>x.path.endsWith('/decision'));
  assert.equal(posts.length,1);
  assert.equal(posts[0].path,'/api/engine-v2/approvals/run/operation/decision');
  assert.deepEqual(JSON.parse(posts[0].opts.body),{project_id:'personal',digest,approved:true});
  assert.equal(lab.approval.state,'completed');
});

test('engine status fails closed until V2 is available; explicit operator disable is compatibility mode',async()=>{
  for(const status of [new Error('offline'),{enabled:true,available:false},{enabled:true}]){
    const lab=await fixture(status);
    assert.equal(lab.get('engine-status').textContent,'Engine unavailable');
    assert.equal(lab.engine.engine(),null);
    await assert.rejects(lab.engine.prepare(),/Engine V2 is not ready/);
    lab.engineStatus={enabled:true,available:true};
    assert.equal(await lab.engine.retryStatus(),'ready');
    assert.equal(await lab.engine.prepare(),'v2');
  }
  const disabled=await fixture({enabled:false,available:false});
  assert.equal(disabled.get('engine-status').textContent,'Compatibility mode');
  assert.equal(await disabled.engine.prepare(),'graph');
});

}


test('project-change research reset removes previous files and capabilities, preserves same-project file listing',async()=>{
  const source=readFileSync(new URL('../static/research.js',import.meta.url),'utf8');
  const elements=new Map(),element=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  const requests=[];
  let project={id:'p1',settings:{plugins:['files','web']}},holdB,failB;
  const delayed=new Promise((_resolve,fail)=>{failB=fail;});holdB=delayed;
  const fetch=async(path,options={})=>{
    requests.push({path,options});
    if(path.includes('project_id=p1')){
      if(path.startsWith('/api/capabilities'))return {ok:true,json:async()=>({upload_bytes:1048576,search:true})};
      if(path.startsWith('/api/files'))return {ok:true,json:async()=>[{id:'file-A',name:'Private A.csv',size:14}]};
    }
    if(path.includes('project_id=p2'))return holdB;
    throw Error('Unexpected '+path);
  };
  const workspace={get project(){return project;},url:path=>path+(path.includes('?')?'&':'?')+'project_id='+project.id,setUploading(){}};
  const context=vm.createContext({document:{getElementById:element,createElement:tag=>new Element(tag)},CrewWorkspace:workspace,fetch,confirm:()=>true,URL});
  vm.runInContext(source,context);await tick();
  const item=element('file-list').children[0];
  assert.match(item.children[0].children[1].textContent,/Private A/);
  const oldRemove=item.children.find(el=>el.textContent==='Delete');
  context.CrewResearch.reset();
  assert.match(element('file-list').children[0].children[0].children[1].textContent,/Private A/);
  project={id:'p2',settings:{plugins:['files','web']}};
  context.CrewResearch.reset({projectChanged:true});
  assert.equal(element('file-list').children[0].textContent,'Upload files to use them in a message.');
  assert.equal(element('file-picker').disabled,true);
  assert.equal(element('web-search').disabled,true);
  const refresh=context.CrewResearch.refresh();
  await oldRemove.onclick();
  assert.equal(requests.filter(r=>r.options.method==='DELETE').length,0);
  failB(Error('B unavailable'));await refresh;
  assert.equal(element('file-picker').disabled,true);
  assert.equal(element('web-search').disabled,true);
});

test('opening an ordinary completed Activity run restores its saved conversation rather than a one-run snapshot',async()=>{
  const lab=await client();
  lab.saved={...saved,chat_view:true,conversation_id:'orion'};
  await lab.workspace.openRun('saved');
  assert.equal(lab.openedChat.id,'orion');
  assert.equal(lab.shown,undefined);
});

test('late Activity response cannot replace a new ordinary foreground turn',async()=>{
  const lab=await client();
  lab.saved={...saved,chat_view:true,conversation_id:'orion'};
  let finish;
  const delayed=new Promise(resolve=>{finish=resolve;});
  lab.intercept=path=>path==='/api/runs/old'?delayed:undefined;
  const opening=lab.workspace.openRun('old');
  await tick();
  await lab.workspace.submitChat({content:'follow-up',conversation_id:'orion'});
  assert.equal(lab.shown.id,'saved');
  finish(response({...saved,id:'old',conversation_id:'wrong',chat_view:true}));
  await opening;
  assert.equal(lab.shown.id,'saved');
  assert.equal(lab.openedChat,undefined);
});

test('reload restores exact session selection but explicit New stays blank and another project cannot inherit the ID',async()=>{
  const lab=await client('',{project:'p1',id:'orion'});
  await tick();
  assert.equal(lab.workspace.project.id,'p1');
  assert.equal(lab.openedChat.id,'orion');
  assert.equal(lab.openedChat.options.restore,true);
  await lab.switch('p2');
  assert.deepEqual(JSON.parse(lab.session.get('crew.chat-selection.v1')),{project:'p2',id:null,explicitNew:false});
  const blank=await client('',{project:'p1',id:null,explicitNew:true});
  await tick();
  assert.equal(blank.workspace.project.id,'p1');
  assert.equal(blank.openedChat,undefined);
});

test('late selected-run polling cannot replace an active or completed foreground view',async()=>{
  const lab=await client();
  const old={...saved,id:'old',chat_view:false,updated:1,request:{content:'old background'}};
  lab.saved={...saved,chat_view:true,conversation_id:'orion'};
  lab.intercept=path=>path==='/api/runs/old'?response(old):undefined;
  await lab.workspace.openRun('old');
  assert.equal(lab.shown.id,'old');
  lab.runs=[{...old,updated:2}];
  let finish,requested=false;
  const delayed=new Promise(resolve=>{finish=resolve;});
  lab.intercept=path=>{if(path==='/api/runs/old'){requested=true;return delayed;}};
  const polling=lab.activityTick();
  await tick();
  assert.ok(requested);
  await lab.workspace.submitChat({content:'foreground turn',conversation_id:'orion'});
  assert.equal(lab.shown.id,'saved');
  finish(response({...old,updated:2}));
  await polling;
  assert.equal(lab.shown.id,'saved');
});

