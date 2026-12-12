import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
const code=readFileSync(new URL('../static/disclosure.js',import.meta.url),'utf8');
function lab(){
  const listeners=new Map();
  const menus=Array.from({length:3},()=>({open:false,focusCount:0,matches:s=>s==='details[data-popover]',contains(node){return node?.owner===this;},querySelector(){return {focus:()=>{this.focusCount++;}};}}));
  const root={querySelectorAll:()=>menus,addEventListener:(kind,fn)=>listeners.set(kind,fn),removeEventListener:(kind,fn)=>{if(listeners.get(kind)===fn)listeners.delete(kind);}};
  const context=vm.createContext({});vm.runInContext(code,context);
  const cleanup=context.bindDisclosureMenus(root);
  return {menus,listeners,cleanup,fire:(kind,event)=>listeners.get(kind)?.(event)};
}
test('opening a menu closes others, including clicks originating in SVG descendants',()=>{
  const l=lab();l.menus[0].open=true;l.menus[1].open=true;
  l.fire('toggle',{target:l.menus[1]});assert.equal(l.menus[0].open,false);assert.equal(l.menus[1].open,true);
  l.fire('click',{target:{owner:l.menus[1],tagName:'use'}});assert.equal(l.menus[1].open,true);
});
test('outside click closes disclosures without stealing focus or changing native keyboard events',()=>{
  const l=lab();l.menus[0].open=true;l.fire('click',{target:{tagName:'button'}});
  assert.equal(l.menus[0].open,false);assert.equal(l.menus[0].focusCount,0);
  l.menus[1].open=true;l.fire('keydown',{key:'Enter',preventDefault(){throw Error('native keyboard behavior intercepted');}});
  assert.equal(l.menus[1].open,true);
});
test('Escape closes the current menu and focuses its summary; cleanup detaches listeners',()=>{
  const l=lab();l.menus[2].open=true;let prevented=false;
  l.fire('keydown',{key:'Escape',preventDefault(){prevented=true;}});
  assert.equal(l.menus[2].open,false);assert.equal(l.menus[2].focusCount,1);assert.equal(prevented,true);
  l.cleanup();assert.equal(l.listeners.size,0);
});
