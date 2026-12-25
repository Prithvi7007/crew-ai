"""Frozen unseen prompts, actual Qwen4 + production graph/dispatch + isolated synthetic MCP.
Only memory input/output and connector transport are fixture adapters. No provider
mutation outside the test's SQLite ledger and in-memory synthetic service.
"""
import asyncio, copy, fcntl, hashlib, json, os, sqlite3, sys, time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from engine_v2 import approval_store, registry, runtime, workflow
from engine_v2.catalog import normalize_catalog
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
import agent_ledger, memory_store, workspace_store, betelgeuse_backend
from live_model_contract import cursor, evidence_since, install_observer

MANIFEST_SHA='0a0c1c4082b570b7edbce4a7b2d8586c28a83a99747c468fb200bedaa0c99b05'
FILENAME='Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf'
PROVIDER='http://127.0.0.1:18080'

def tool(name, description, properties, read=True):
    return {'name':name,'description':description,'inputSchema':{'type':'object',
        'properties':{key:{'type':'string'} for key in properties},'required':list(properties),
        'additionalProperties':False},'annotations':{'readOnlyHint':read}}

CATALOGS=[
    ("developer-box", [tool("workspace_status","Inspect workspace by exact ID.",("workspace_id",))]),
    ("presenton", [tool("list_templates","List approved templates available to generate presentations.",(),False)]),
    ("whatsapp", [
        tool("wa_search_messages","Search messages in a named chat and return matching text. Read only.",("chat","query")),
        tool("wa_send_text","Send text to a resolved chat ID.",("chat_id","text"),False),
        tool("wa_list_chats","List chats with exact identifiers.",())]),
    ("deepwiki", [tool("ask_wiki_question","Ask a repository documentation question.",("repo_name","question"),False)]),
    ("exa-search", [tool("web_search_exa","Search web sources for the question.",("query",))]),
    ("flightmapworld", [tool("get_route","Read recently found route fares, dates and currency; not live inventory.",("origin","destination"))])
]
from native_mcp_skills import load_bindings
KEYS={row["name"]:row["connector"] for row in load_bindings(ROOT/"skills/mcp_bindings.json")["bindings"]}

class Request(SimpleNamespace):
    def model_copy(self,*,update):
        return Request(**{**vars(self),**update})

async def trial(case,thinking,directory,*,catalogs=None,fixture_handler=None):
    directory.mkdir()
    def db():
        c=sqlite3.connect(directory/'fixture.db')
        c.row_factory=sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        return c
    catalogs=[] if case.get("no_connectors") else (CATALOGS if catalogs is None else catalogs)
    snapshots=[registry.ConnectorCatalog(sid,'revision',normalize_catalog(sid,rows)) for sid,rows in catalogs]
    with closing(db()) as c,c:
        c.executescript('CREATE TABLE conversations(id TEXT PRIMARY KEY); CREATE TABLE messages(id INTEGER PRIMARY KEY);')
        workspace_store.schema(c);memory_store.schema(c);runtime.init_schema(c);agent_ledger.schema(c)
        c.execute("""INSERT INTO analysis_runs(id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated)
                     VALUES ('run','run','finger','personal','{}','{}','running',1,1)""")
        for snapshot in snapshots:
            for row in snapshot.catalog.tools:
                registry.review_tool(c,snapshots,project_id='personal',server_id=row.server_id,
                    tool_name=row.name,schema_digest=row.schema_digest,connection_revision='revision',expected_risk=row.risk)
        mode=workspace_store.project(c,'personal')['settings']['memory_mode']
    calls=[];approved=[]
    async def fixture_invoke(sid,name,args):
        extra = fixture_handler(sid,name,args) if fixture_handler is not None else None
        if extra is not None:
            value = extra
        elif name=="workspace_status":
            assert args["workspace_id"]=="amber-42"
            value={"workspace":"amber-42","state":"active","checked_digest":None,"pr":None}
        elif name=="list_templates":
            value={"templates":[{"id":"cobalt-72","name":"Cobalt"}]}
        elif name=="wa_list_chats":
            value={"chats":[{"id":"lakeside-fixture","name":"Lakeside"}]}
        elif name=="wa_search_messages":
            assert "lakeside" in args["chat"].lower() and "picnic" in args["query"].lower()
            value={"chat":"Lakeside","matches":[{"text":"The picnic starts at 4:30 PM.","id":"msg-42"}]}
        elif name=="ask_wiki_question":
            assert "example/aurora" in args["repo_name"].lower()
            value={"repository":"example/aurora","answer":"The indexed wiki documents a local SQLite cache."}
        elif name=="web_search_exa":
            if "cedar" in args["query"].lower():
                value={"results":[{"title":"Cedar Observatory official notice","url":"https://example.com/cedar-notice","text":"The Cedar Observatory reopens January 12, 2027."}]}
            else:
                # An unmatched search is a successful empty read, not an
                # unacknowledged transport operation.
                value={"results":[],"note":"No matching sources in the synthetic search catalog."}
        elif name=="get_route":
            assert any(x in args["origin"].lower() for x in ("orlando","mco"))
            assert any(x in args["destination"].lower() for x in ("boise","boi"))
            value={"origin":"MCO","destination":"BOI","fares":[{"date":"2027-02-03","price":147.25,"currency":"USD"}],"note":"Recently found fares only; not a full schedule."}
        else:
            raise AssertionError("Unapproved fixture mutation")
        return {"content":[{"type":"text","text":json.dumps(value)}],"structuredContent":value,"isError":False}
    async def invoke(sid,name,args):
        call={'name':name,'arguments':args,'server':sid}
        calls.append(call)
        with (directory/'fixture-calls.jsonl').open('a') as trace:
            trace.write(json.dumps({'event':'invoke',**call})+'\n')
        try:
            return await fixture_invoke(sid,name,args)
        except Exception as exc:
            with (directory/'fixture-calls.jsonl').open('a') as trace:
                trace.write(json.dumps({'event':'fixture_exception',**call,'error':repr(exc)})+'\n')
            raise
    manager=SimpleNamespace(snapshots=snapshots,validate_arguments=lambda *args:None,
        prepare_invoke=AsyncMock(),invoke=invoke,skill_connector_keys=KEYS)
    req=Request(content=case['prompt'],model='qwen4:latest',think=thinking,context=32768,
        output_tokens=4096,tool_mode='auto',file_ids=[],project_id='personal',web_search=False,python=False)
    port=runtime.Ports.__new__(runtime.Ports)
    port.b={'db':db,'OLLAMA':PROVIDER};port.req=req
    port.plan={'project_id':'personal','builtin_names':[],'history':[]}
    port.run_id='run';port.manager=manager;port.project='personal';port.capacity=(req.context-req.output_tokens)*3
    async def assemble(*args):
        return list(port.plan['history']),'',{'revision':0,'mode':mode,'used':[],'episodes':[]},{'omitted_messages':0}
    async def prepare(context_req,c,previous):
        return {'sources':[],'warnings':[],'python':[]},None,[*previous,{'role':'user','content':context_req.content}]
    answers=[]
    async def finalize(state):
        answer=runtime.ground_answer(state['answer'],copy.deepcopy(state['evidence']))
        answers.append(answer)
    port.finalize=finalize
    saver=InMemorySaver();graph=workflow.build(port,saver)
    config={'configurable':{'thread_id':case['id']},'recursion_limit':req.context*3}
    with patch.object(runtime,'validate_files',lambda *a:None),patch.object(runtime.memory_context,'assemble',assemble),patch.object(runtime.research_chat,'prepare',prepare):
        result=await graph.ainvoke({},config,durability='sync')
        while (await graph.aget_state(config)).next==('approval',):
            # Only the requested draft can receive an approval; no test-user
            # authorization to publish or execute anything unrelated.
            waiting=(await graph.aget_state(config)).values['waiting']
            with closing(db()) as c,c:
                row=approval_store.get(c,'run','personal',waiting['operation_id'])
                name=row["tool_name"]
                assert name in case["approve"]+case.get("deny",[]), name
                assert not any(a["tool"]==name for a in approved), "Repeated approval"
                if name=="wa_send_text":
                    assert row["arguments"]=={"chat_id":"lakeside-fixture","text":"Picnic confirmed"}
                allow=name in case["approve"]
                approved.append({"tool":name,"arguments":row["arguments"],"allow":allow})
                assert not any(x["name"]==name for x in calls), "Execution before approval"
                approval_store.decide(c,"run","personal",waiting["operation_id"],row["digest"],allow)
            result=await graph.ainvoke(Command(resume=True),config,durability="sync")
    answer=answers[-1] if answers else ""
    evidence=result["evidence"]; names=[c["name"] for c in calls]
    receipt={"answer":answer,"calls":calls,"approvals":approved,"evidence":evidence}
    (directory/"receipt.json").write_text(json.dumps(receipt,ensure_ascii=False,indent=2))
    assert answer.strip() and not evidence.get("adaptive_plan")
    # The wiki is still the required source. Allow at most one scoped,
    # supplementary Exa read after the primary wiki result; it cannot
    # substitute for DeepWiki or provide a fabricated source.
    observed=set(names)-{"wa_list_chats"}
    if case["id"]=="wiki" and "web_search_exa" in observed:
        extra=[(i,c) for i,c in enumerate(calls) if c["name"]=="web_search_exa"]
        assert len(extra)==1 and "ask_wiki_question" in names
        i,call=extra[0]
        assert names.index("ask_wiki_question")<i
        query=call["arguments"]["query"].casefold()
        assert "example/aurora" in query and ("cache" in query or "sqlite" in query), query
        observed.remove("web_search_exa")
    assert observed==set(case["expect"]),(names,case["expect"])
    assert {a["tool"] for a in approved if a["allow"]}==set(case["approve"])
    assert {a["tool"] for a in approved if not a["allow"]}==set(case.get("deny",[]))
    assert all(s.casefold() in answer.casefold() for s in case["facts"]),answer
    assert all(any(term.casefold() in answer.casefold() for term in alternatives)
               for alternatives in case.get("facts_any", [])), answer
    expected=set(case["skills"])
    actual={s["name"] for s in evidence.get("mcp_skill_activity",[])}
    assert expected <= actual,(expected,actual)
    if expected:
        assert expected <= {s["name"] for s in evidence.get("skill_model_exposure",[])},evidence.get("skill_model_exposure")
        assert expected <= {s["name"] for s in evidence.get("skill_synthesis_exposure",[])},evidence.get("skill_synthesis_exposure")
    elif case["id"] in ("ordinary","disconnected"):
        assert not actual
    if case["id"]=="no_quote":
        # Nearby-date fare may be mentioned only as alternative; review full answer.
        assert any(t in answer.casefold() for t in ("no fare","no quote","unavailable","not available","no price","not found","no matching","not returned","does not","did not","no data","could not"))
    if case["id"]=="denied":
        assert "wa_send_text" not in names
        assert any(t in answer.casefold() for t in ("reject","denied","declin","not sent","not executed","not send"))
    return {"case":case["id"],"thinking":thinking,"state":"passed","actual_calls":names}

async def run_trials(out, pairs, *, wait_for_lease=False, catalogs=None, fixture_handler=None):
    catalogs=CATALOGS if catalogs is None else catalogs
    with httpx.Client(timeout=10,trust_env=False) as client:
        models=client.get(PROVIDER+'/v1/models').json()['data']
    assert len(models)==1 and Path(models[0]['id'].replace(chr(92),'/')).name==FILENAME
    trace=out/'provider-flags.jsonl'
    install_observer(betelgeuse_backend,trace,FILENAME)
    # Trace package pins from the actual completed provider payload, not
    # merely the state metadata. This observes, never alters, model requests.
    import contextvars
    from skill_engine import Registry
    from engine_v2.catalog import model_alias
    registry_pins=Registry([ROOT/"skills"],"personal")
    pending=contextvars.ContextVar("native_mcp_skill_wire",default=None)
    original_payload,original_events=betelgeuse_backend.payload,betelgeuse_backend.events
    wire=out/"skill-wire-proof.jsonl"
    marker="Installed, version-pinned skill guidance for this run."
    async def observed_payload(*args,**kwargs):
        value=await original_payload(*args,**kwargs)
        system="\n".join(m.get("content","") for m in value["messages"] if m.get("role")=="system")
        pins=[]
        if marker in system:
            start=system.index("\n[",system.index(marker))+1
            rows,_=json.JSONDecoder().raw_decode(system[start:])
            for row in rows:
                expected=registry_pins.get(row["name"]).activate()
                assert all(row[k]==expected[k] for k in ("name","version","sha256","instructions"))
                pins.append(row["name"])
        fields=value.get("response_format",{}).get("schema",{}).get("properties",{})
        hints={t["function"]["name"] for t in value.get("tools") or []
               if "Installed skill guidance:" in t["function"]["description"]}
        pending.set({"thinking":value.get("chat_template_kwargs",{}).get("enable_thinking"),
                     "stage":"synthesis" if {"sections","next_read"}<=set(fields) else "reasoning",
                     "skills":pins,"hinted_aliases":sorted(hints)})
        return value
    async def observed_events(response):
        async for event in original_events(response):
            if event.get("done"):
                row=pending.get()
                assert row is not None
                with wire.open("a") as handle:handle.write(json.dumps(row)+"\n")
                pending.set(None)
            yield event
    betelgeuse_backend.payload,betelgeuse_backend.events=observed_payload,observed_events
    results=[]
    for case,thinking in pairs:
        directory=out/(case['id']+'-'+str(thinking).lower())
        offset=cursor(trace)
        skill_offset=cursor(wire)
        start=time.monotonic()
        # Shared production inference lease only; no production files
        # are written and no production app or connector state used.
        with Path('/run/crew-ai-inference/model.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX if wait_for_lease else fcntl.LOCK_EX|fcntl.LOCK_NB)
            try:
                row=await trial(case,thinking,directory,catalogs=catalogs,fixture_handler=fixture_handler)
            except Exception as exc:
                row={'case':case['id'],'thinking':thinking,'state':'failed','error':repr(exc)}
            finally:fcntl.flock(lock,fcntl.LOCK_UN)
        try:
            proof=evidence_since(trace,offset,thinking)
            assert proof['native_tool_requests']>0 and proof['reviewed_catalog_plans']==0
            row['model_contract']=proof
            with wire.open() as handle:
                handle.seek(skill_offset)
                observed=[json.loads(line) for line in handle]
            completed=[r for r in observed if r["thinking"] is thinking]
            assert completed
            expected=set(case["skills"])
            if expected:
                assert any(expected<=set(r["skills"]) for r in completed if r["stage"]=="reasoning")
                assert any(expected<=set(r["skills"]) for r in completed if r["stage"]=="synthesis")
                hints={name for r in completed for name in r["hinted_aliases"]}
                for name in case["expect"]:
                    sid=next(sid for sid,tools in catalogs if any(t["name"]==name for t in tools))
                    assert model_alias(sid,name) in hints
            row["skill_wire_verified"]=True
        except Exception as exc:
            row.update(state='failed',provider_error=repr(exc))
        row['elapsed_s']=round(time.monotonic()-start,2)
        results.append(row)
        (out/'results.json').write_text(json.dumps(results,indent=2))
        print(json.dumps(row),flush=True)
    return results

async def main(out):
    manifest=ROOT/'validation/native_mcp_skill_holdout.json'
    assert hashlib.sha256(manifest.read_bytes()).hexdigest()==MANIFEST_SHA
    cases=json.loads(manifest.read_text())['cases']
    results=await run_trials(out,[(case,thinking) for thinking in (False,True) for case in cases],wait_for_lease=True)
    assert len(results)==22 and all(r['state']=='passed' for r in results),'One or more frozen holdout trials failed; no deployment'

if __name__=='__main__':
    out=Path(sys.argv[1]).resolve()
    out.mkdir(mode=0o700)
    asyncio.run(main(out))
