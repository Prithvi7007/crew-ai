import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';

const dir=new URL('../static/',import.meta.url);
const source=readFileSync(new URL('bai-theme.js',dir),'utf8');
const sheet=readFileSync(new URL('bai-tokens.css',dir),'utf8');

function themeLab({saved=null,systemDark=false,storageThrows=false}={}) {
  const doc={documentElement:{dataset:{}}};
  const callbacks={};
  const control={value:'',addEventListener(type,fn){callbacks[type]=fn;}};
  const media={matches:systemDark,addEventListener(type,fn){callbacks['media-'+type]=fn;}};
  const storage={getItem(k){assert.equal(k,'bai.appearance.theme');if(storageThrows)throw Error('blocked');return saved;},
    setItem(k,v){assert.equal(k,'bai.appearance.theme');if(storageThrows)throw Error('blocked');saved=v;}};
  const ctx=vm.createContext({});
  vm.runInContext(source,ctx);
  ctx.BaiTheme.mount({document:doc,control,media,storage});
  return {doc,control,media,change(value){control.value=value;callbacks.change();},
    system(dark){media.matches=dark;callbacks['media-change']();},saved:()=>saved};
}
test('system theme follows system and explicit choice persists without project data',()=>{
  const l=themeLab({systemDark:false});
  assert.equal(l.doc.documentElement.dataset.theme,'light');
  assert.equal(l.control.value,'system');
  l.system(true);assert.equal(l.doc.documentElement.dataset.theme,'dark');
  l.change('light');assert.equal(l.saved(),'light');
  l.system(true);assert.equal(l.doc.documentElement.dataset.theme,'light');
  l.change('system');assert.equal(l.doc.documentElement.dataset.theme,'dark');
});
test('invalid or blocked local preferences fall back to system safely',()=>{
  for(const l of [themeLab({saved:'invalid',systemDark:true}),themeLab({storageThrows:true,systemDark:true})]){
    assert.equal(l.control.value,'system');assert.equal(l.doc.documentElement.dataset.theme,'dark');
    l.change('light');assert.equal(l.doc.documentElement.dataset.theme,'light');
  }
});
function tokens(mode){
  const body=sheet.match(new RegExp(':root\\[data-theme="'+mode+'"\\]\\s*\\{([^}]+)\\}'))[1];
  return Object.fromEntries([...body.matchAll(/(--[a-z-]+):\s*(#[0-9a-fA-F]{6})\s*;/g)].map(m=>[m[1],m[2]]));
}
function lum(c){
  const rgb=[1,3,5].map(i=>parseInt(c.slice(i,i+2),16)/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
  return .2126*rgb[0]+.7152*rgb[1]+.0722*rgb[2];
}
function contrast(a,b){let x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);}
test('both palettes meet intended text and control contrast on solid surfaces',()=>{
  for(const mode of ['light','dark']){
    const t=tokens(mode);
    for(const back of ['--bg','--panel','--raised']){
      for(const fore of ['--text','--muted','--accent','--ok','--warn','--error']){
        assert.ok(contrast(t[fore],t[back])>=4.5,mode+' '+fore+' / '+back);
      }
      assert.ok(contrast(t['--functional-border'],t[back])>=3,mode+' border / '+back);
    }
    assert.ok(contrast(t['--accent-text'],t['--accent'])>=4.5);
  }
});
test('native file chooser uses theme foreground and raised surface rather than the legacy dark palette',()=>{
  const shell=readFileSync(new URL('bai-shell.css',dir),'utf8');
  const rule=shell.match(/input\[type=file\]::file-selector-button\s*\{([^}]+)\}/);
  assert.ok(rule,'theme override is required for the native file selector');
  assert.match(rule[1],/color:\s*var\(--text\)/);
  assert.match(rule[1],/background:\s*var\(--raised\)/);
});
