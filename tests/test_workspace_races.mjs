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
async function client(search=''){
  const elements=new Map(),element=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  // Preserve the real dialog ancestry so mutation() reaches plugin controls.
  element('plugin-dialog').append(element('plugin-list'),element('mcp-manager'));element('mcp-manager').append(element('mcp-direct-list'),element('mcp-connection-list'));element('mcp-manager').hidden=true;element('plugin-dialog').append(element('mcp-write-panel'));element('mcp-write-panel').append(element('mcp-write-list'));element('mcp-write-panel').hidden=true;
  const settings={plugins:['files','web','python'],context:4096,output_tokens:1024,context_mode:'strict',file_ids:[],model:'fixture'};
  const projects=['personal','p1','p2'].map(id=>({id,name:id,instructions:id,settings:{...settings}}));
  const lab={element,requests:[],runs:[],intercept:null,replacedUrls:[]};let context;const session=new Map();
  const browserHistory={replaceState(_state,_title,path){lab.replacedUrls.push(path);}};
  const api=async(path,options={})=>{
    lab.requests.push({path,options});const held=lab.intercept?.(path,options);if(held)return held;
    const u=new URL(path,'https://fixture.invalid');
    if(u.pathname==='/api/projects')return response(projects);
    if(u.pathname==='/api/plugins')return response([{key:'github',id:'github',name:'GitHub',version:'builtin',runtime:'builtin',description:'GitHub read access',access:'Read only'}]);
    if(u.pathname==='/api/github/status')return response({configured:true,connected:true,account:'fixture-owner',repository_count:1,install_url:'https://github.com/apps/fixture/installations/new'});
    if(u.pathname==='/api/runs')return response(options.method==='POST'?{...lab.saved,id:'saved'}:lab.runs);
    if(u.pathname==='/api/runs/saved')return response(lab.saved);
    throw Error('Unexpected request '+path);
  };
  const ui={api,history:async()=>{},reset(){},status(text){element('status').textContent=text;},
    connectionControls(){},cid:()=>null,setBusy(value){context.CrewWorkspace.setBusy(value);},showRun(run){lab.shown=run;},showDurableChat:async run=>{lab.shown=run;},renderMarkdown(){}};
  context=vm.createContext({document:{getElementById:element,createElement:tag=>new Element(tag),querySelectorAll:()=>[],hidden:false,addEventListener(){}},
    CrewChatUI:ui,CrewResearch:{reset(){},refresh:async()=>{},snapshot:()=>({file_ids:[]}),render(){}},
    crypto:{randomUUID},Date:class extends Date{static now(){return lab.now??0;}},TextEncoder,confirm:()=>true,setInterval(fn,ms){if(ms===750)lab.chatTick=fn;},URL,URLSearchParams,AbortSignal,history:browserHistory,window:{history:browserHistory,addEventListener(){},location:{search,pathname:'/',assign(path){lab.navigated=path;}}},sessionStorage:{getItem:k=>session.get(k),setItem:(k,v)=>session.set(k,v),removeItem:k=>session.delete(k)}});
  vm.runInContext(source,context);await tick();
  lab.switch=async id=>{element('project-select').value=id;await element('project-select').onchange();};
  lab.workspace=context.CrewWorkspace;lab.session=session;lab.pollChat=()=>lab.chatTick();
  lab.showRuns=async()=>{element('runs-open').onclick();await tick();};
  return lab;
}
const saved={id:'saved',state:'completed',updated:1,request:{content:'submitted'},plan:{plugins:[],files:[]},response:'done',evidence:{},metrics:{}};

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
  const section=lab.element('plugin-list').children[0];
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
  const section=lab.element('plugin-list').children[0];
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

test('persistent server errors pause polling and explicit retry reuses original request key',async()=>{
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
  lab.now=100000;await lab.pollChat();
  assert.equal(bodies.length,4);
  assert.equal(JSON.parse(lab.session.get('crew.pending-chat.v1')).key,bodies[0].request_key);
  failed=false;lab.element('chat-reconnect').onclick();await tick();
  assert.equal(bodies.length,5);
  assert.deepEqual(bodies[4],bodies[0]);
  assert.equal(lab.session.has('crew.pending-chat.v1'),false);
  assert.equal(lab.element('chat-reconnect').hidden,true);
});


test('managed MCP UI clears credentials and requires separate project grant',async()=>{
  const lab=await client();let connected=false;const token='fixture-secret-for-mcp';
  const tool={key:'mcp:warehouse:stock:epoch',id:'stock',name:'warehouse: stock',version:'epoch',runtime:'mcp_read',description:'Reviewed stock',access:'Read only'};
  let posted,disconnected=false;
  lab.intercept=(path,opts)=>{
    if(path==='/api/mcp/connections')return response([{id:'warehouse',connected,needs_reconnect:false,approved_tools:1}]);
    if(path==='/api/mcp/connections/warehouse/connect'){
      assert.equal(opts.method,'POST');posted=JSON.parse(opts.body);connected=true;return response({tools:[tool]});
    }
    if(path==='/api/mcp/connections/warehouse'&&opts.method==='DELETE'){connected=false;disconnected=true;return response({connected:false});}
    if(path==='/api/plugins')return response(connected?[tool]:[]);
  };
  await lab.element('plugins-open').onclick();
  await lab.element('mcp-manage').onclick();
  const form=lab.element('mcp-connection-list').children[0].children.find(x=>x.tag==='form');
  assert.equal(form.children[0].type,'password');form.children[0].value=token;
  await form.onsubmit({preventDefault(){}});
  assert.deepEqual(posted,{token});assert.equal(form.children[0].value,'');
  assert.equal(lab.element('plugin-list').children[0].children[0].children[0].checked,false);
  assert.equal(lab.requests.filter(x=>x.path.startsWith('/api/projects/')&&x.options.method==='PATCH').length,0);
  const section=lab.element('mcp-connection-list').children[0];
  await section.children.find(x=>x.textContent==='Disconnect').onclick();
  assert.equal(disconnected,true);
  assert.match(lab.element('plugin-error').textContent,/Disconnected/);
  lab.element('plugin-dialog').listeners.close();
  assert.equal(lab.element('mcp-manager').hidden,true);
  assert.equal(lab.element('mcp-connection-list').children.length,0);
});

test('managed MCP mutation acknowledgement survives a failed refresh',async()=>{
  const lab=await client();let connected=false,failRefresh=false,mutations=0;
  lab.intercept=(path,opts)=>{
    if(path==='/api/mcp/connections')return failRefresh?Promise.reject(Error('offline')):response([{id:'warehouse',connected,needs_reconnect:false,approved_tools:1}]);
    if(path==='/api/mcp/connections/warehouse/connect'){connected=true;mutations++;failRefresh=true;return response({connected:true});}
    if(path==='/api/mcp/connections/warehouse'&&opts.method==='DELETE'){connected=false;mutations++;failRefresh=true;return response({connected:false});}
  };
  await lab.element('plugins-open').onclick();await lab.element('mcp-manage').onclick();
  const form=lab.element('mcp-connection-list').children[0].children.find(x=>x.tag==='form');
  form.children[0].value='fixture-secret';
  await form.onsubmit({preventDefault(){}});
  assert.match(lab.element('plugin-error').textContent,/^Connected\. Refresh failed/);
  failRefresh=false;lab.element('plugin-dialog').listeners.close();await lab.element('plugins-open').onclick();await lab.element('mcp-manage').onclick();
  const section=lab.element('mcp-connection-list').children[0];
  await section.children.find(x=>x.textContent==='Disconnect').onclick();
  assert.match(lab.element('plugin-error').textContent,/^Disconnected\. Refresh failed/);
  assert.equal(mutations,2);
});


test('direct MCP discovery and review remain separate from write execution',async()=>{
  const lab=await client(),token='fixture-direct-secret',fingerprint='f'.repeat(64);
  const connector={id:'direct-1234567890abcdef',endpoint:'http://127.0.0.1:8777/mcp',tools:[{
    name:'crew_write_file',description:'Write development file',read_allowed:false,fingerprint,
    parameters:{type:'object',properties:{repository:{type:'string'},path:{type:'string'}},required:['repository','path'],additionalProperties:false},review:null
  }]};
  let connected=false,posted,reviewed,enabled;
  lab.intercept=(path,opts)=>{
    if(path==='/api/mcp/connections')return response([]);
    if(path==='/api/mcp/direct'&&opts.method==='POST'){
      posted=JSON.parse(opts.body);connected=true;return response(connector);
    }
    if(path==='/api/mcp/direct')return response(connected?[connector]:[]);
    if(path==='/api/mcp/direct/'+connector.id+'/review'){
      reviewed=JSON.parse(opts.body);connector.tools[0].review={mode:reviewed.mode,project:reviewed.project_id,fixed:{}};return response(connector);
    }
    if(path==='/api/mcp/direct/'+connector.id+'/enable-bridge'){
      enabled=JSON.parse(opts.body);return response(connector);
    }
  };
  await lab.element('plugins-open').onclick();await lab.element('mcp-manage').onclick();
  const form=lab.element('mcp-direct-list').children[0];
  form.children.find(x=>x.textContent==='Use Development Bridge').onclick();
  form.children[1].value=token;
  await form.onsubmit({preventDefault(){}});
  assert.deepEqual(posted,{endpoint:connector.endpoint,token});
  assert.equal(form.children[1].value,'');
  assert.equal(reviewed,undefined);
  const section=lab.element('mcp-direct-list').children[1];
  const card=section.children.find(x=>x.className==='plugin-card');
  assert.equal(card.children.some(x=>x.tag==='select'),false);
  card.children.find(x=>x.textContent==='Enable with approval').onclick();
  await tick();
  assert.deepEqual(reviewed,{name:'crew_write_file',mode:'approval',project_id:'personal',fingerprint,repository:null});
  assert.equal(enabled,undefined);
  const refreshed=lab.element('mcp-direct-list').children[1];
  refreshed.children.find(x=>x.textContent==='Enable all Bridge tools').onclick();
  await tick();
  assert.deepEqual(enabled,{project_id:'personal'});
  assert.equal(lab.requests.filter(x=>x.path.includes('/api/mcp/write/proposals')&&x.options.method==='POST').length,0);
  assert.equal(lab.requests.filter(x=>x.path.startsWith('/api/projects/')&&x.options.method==='PATCH').length,0);
});

test('write proposals show exact arguments and require a separate explicit approval',async()=>{
  const lab=await client(),digest='a'.repeat(64);
  let proposal={id:'1'.repeat(48),state:'pending',description:'Scoped edit',tool_name:'crew_write_file_scoped',arguments:{path:'notes.md',content:'<script>untrusted</script>'},digest,expires:2000};
  const approved=[];
  lab.intercept=(path,opts)=>{
    if(path==='/api/mcp/write/grants?project_id=personal')return Promise.resolve(response([{key:'scoped'}]));
    if(path==='/api/mcp/write/proposals?project_id=personal')return Promise.resolve(response([proposal]));
    if(path==='/api/mcp/write/proposals/'+proposal.id+'/approve?project_id=personal'){
      approved.push(JSON.parse(opts.body));proposal={...proposal,state:'acknowledged',result_digest:'b'.repeat(64),result_text:'{"job_id":"fixture-job","message":"<script>untrusted</script>"}'};return Promise.resolve(response(proposal));
    }
  };
  await lab.element('mcp-writes').onclick();
  const card=lab.element('mcp-write-list').children[0];
  const detail=card.children.find(e=>e.tag==='details'),button=card.children.find(e=>e.tag==='button');
  assert.equal(button.disabled,true);
  assert.match(detail.children.find(e=>e.tag==='pre').textContent,/<script>untrusted<\/script>/);
  assert.equal(approved.length,0);
  detail.open=true;detail.listeners.toggle();assert.equal(button.disabled,false);
  await button.click();assert.deepEqual(approved,[{digest}]);
  assert.equal(lab.element('mcp-write-list').children[0].children.some(e=>e.tag==='button'),false);
  const returned=lab.element('mcp-write-list').children[0].children.find(e=>e.tag==='details'&&e.children[0].textContent==='Provider response (untrusted output)');
  assert.match(returned.children.find(e=>e.tag==='pre').textContent,/fixture-job/);
});
