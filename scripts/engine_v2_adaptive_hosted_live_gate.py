"""Real Qwen4 against the previously validated public MCP integrations.

Each provider/mode gets an independent loopback profile. Reuse the existing
strict content/receipt/approval assertions, not mocked tools or model output.
No production credentials or provider mutations are authorized.
"""
import json, os, subprocess, sys, types
from pathlib import Path
from uuid import uuid4

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT.parent))
from live_model_contract import evidence_since, install_observer

def serve():
    import betelgeuse_backend as backend
    import uvicorn
    trace=Path(os.environ['HOME'])/'provider-completions.jsonl'
    install_observer(backend,trace,os.environ['BETELGEUSE_MODEL_FILENAME'])
    sys.argv=['uvicorn','app:app',*sys.argv[2:]]
    uvicorn.main()

if len(sys.argv)>1 and sys.argv[1]=='--serve':
    serve()
    raise SystemExit

import live_release_acceptance as live
from live_v0185_acceptance import test_exa, verify_synthesis, test_multi_mcp
from live_v0186_acceptance import test_flights

class ThinkingProfile(live.Profile):
    def __init__(self, directory, name, thinking):
        super().__init__(directory,name)
        self.thinking=thinking
    def chat(self,prompt,*,conversation=None,project=live.PROJECT,mode='off',
             allow_pending=False,context=8192,output_tokens=512,web_search=False):
        chat={'model':live.MODEL,'content':prompt,'project_id':project,
              'execution_engine':'v2','tool_mode':mode,'context':max(context,16384),
              'output_tokens':max(output_tokens,2048),'context_mode':'summary',
              'think':self.thinking,'generation_mode':'manual','web_search':web_search}
        if conversation:chat['conversation_id']=conversation
        queued=self.call('POST','/api/runs',{'request_key':uuid4().hex,'chat':chat})
        live.check(queued['plan']['engine']=='v2','Run did not freeze V2')
        return self.wait_run(queued['id'],project,allow_pending=allow_pending)

def launcher(args,**kwargs):
    live.check(args[:4]==[sys.executable,'-m','uvicorn','app:app'],'Unexpected hosted profile launch')
    return subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--serve',*args[4:]],**kwargs)

def main():
    os.umask(0o077)
    run=Path(sys.argv[1]).resolve()
    live.check(run.name.startswith('crew-native-validation-') and (ROOT.parent/'VERSION').read_text().strip()=='0.22.0','Wrong isolated candidate')
    live.check(ROOT.parent==run/'source','Wrong candidate source path')
    report=run/'hosted-live-pass.json'
    live.check(not report.exists() and not (run/'hosted').exists(),'Do not replay hosted fixture')
    # Same private loopback Qwen4 and embedding endpoints as native gate.
    import httpx
    with httpx.Client(timeout=10,trust_env=False) as c:
        models=c.get(live.PROVIDER+'/v1/models').json()['data']
        live.check(len(models)==1 and Path(models[0]['id'].replace(chr(92),'/')).name==live.MODEL_FILENAME,'Wrong actual Qwen4')
    root=run/'hosted';root.mkdir(mode=0o700)
    live.subprocess=types.SimpleNamespace(Popen=launcher,DEVNULL=subprocess.DEVNULL,TimeoutExpired=subprocess.TimeoutExpired)
    results=[]
    for thinking in (False,True):
        for name in ('Exa','FlightMapWorld','DeepWiki multi-step','Microsoft Learn'):
            key=name.lower().replace(' ','-')+'-'+str(thinking).lower()
            profile=ThinkingProfile(root/key,key,thinking)
            try:
                if name=='Exa':test_exa(profile,live.EMBED_URL)
                elif name=='FlightMapWorld':test_flights(profile,live.EMBED_URL)
                else:
                    profile.start(live.EMBED_URL);profile.settings()
                    state={};allowed={}
                    if name=='DeepWiki multi-step':test_multi_mcp(profile,state,allowed)
                    else:live.test_connector(profile,*live.HOSTED[1],state,allowed)
                    live.check(bool(state.get('connector_runs')),'No acknowledged live connector run')
                    for rid in state['connector_runs']:verify_synthesis(profile.wait_run(rid))
                    profile.verify_read_only(allowed)
                proof=evidence_since(profile.directory/'provider-completions.jsonl',0,thinking)
                results.append({'provider':name,'thinking':thinking,'state':'passed','model_contract':proof})
                print('PASS actual '+name+' thinking='+str(thinking),flush=True)
            finally:profile.stop()
    with report.open('x') as f:json.dump({'crew_revision':(run/'candidate.sha').read_text().strip(),'model':live.MODEL,'results':results},f,indent=2)
    print('CREW_AI_V0220_HOSTED_MCP_LIVE_GATE_PASSED',flush=True)

if __name__=='__main__':main()
