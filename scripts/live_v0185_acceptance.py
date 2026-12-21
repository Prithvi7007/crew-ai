#!/usr/bin/env python3
"""Release gate: actual Qwen4, public Exa, DeepWiki, Learn, memory, browser/tasks.

Exa is the supported web-search path; native SearXNG is explicitly best-effort.
No production state, credentials, model/run mocks or external write tools.
"""
import argparse
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import urlsplit

import httpx
from live_release_acceptance import model_check, evaluation_active
from live_release_acceptance import (
    Profile, MODEL_FILENAME, PROVIDER, LOCK, EMBED_MODEL, HOSTED, PROJECT,
    AcceptanceError, check, status, test_orion, test_conversation_summary,
    test_connector, test_schedule_restart, test_persistence, test_isolation,
)
from live_v0183_acceptance import test_episodes, test_multi_mcp
from live_v0184_acceptance import test_atlas, official_latest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import answer_grounding as grounding
from scripts.live_version_validation import latest_claim_pattern, version_pattern

EXA="https://mcp.exa.ai/mcp"
PYTHON="Use the connected Exa MCP tools to find the latest stable Python release. Search official Python sources, explain the major improvements, and provide clickable source links. Base your answer strictly on actual tool results."
MULTI=("Use Exa to research the latest stable versions of Python and PostgreSQL separately. "
       "Make at least two search calls, then fetch the official PostgreSQL release announcement "
       "for one or more major improvements. Summarize the findings with official source links and cite the actual current tool results.")
PY_DOMAINS=("python.org","www.python.org","docs.python.org","blog.python.org")
PG_DOMAINS=("postgresql.org","www.postgresql.org")

class TableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows=[];self.row=None;self.cell=None
    def handle_starttag(self,tag,attrs):
        if tag=="tr":self.row=[]
        if tag in ("td","th") and self.row is not None:self.cell=[]
    def handle_data(self,value):
        if self.cell is not None:self.cell.append(value)
    def handle_endtag(self,tag):
        if tag in ("td","th") and self.cell is not None:
            self.row.append(" ".join(" ".join(self.cell).split()));self.cell=None
        if tag=="tr" and self.row is not None:
            self.rows.append(self.row);self.row=None;self.cell=None

def public_reference(url):
    # Fixed official reference URLs only, no credential or user-controlled
    # fetch. The reference is NOT passed to the actual model or its tool.
    with httpx.Client(timeout=25,trust_env=False,follow_redirects=False) as c:
        r=c.get(url);r.raise_for_status()
        check(len(r.content)<2*1024*1024,"Official reference page exceeds test budget")
        return r.text

def postgres_latest():
    parser=TableParser();parser.feed(public_reference("https://www.postgresql.org/support/versioning/"))
    releases=[]
    for row in parser.rows:
        if len(row)>=3 and row[0].isdigit() and re.fullmatch(r"\d+\.\d+",row[1]) and row[2].lower()=="yes":
            releases.append(row[1])
    check(releases,"Official PostgreSQL current-version table unavailable")
    return max(releases,key=lambda v:tuple(map(int,v.split("."))))

def review_exa(profile):
    connector=profile.call("POST","/api/mcp/direct",{"endpoint":EXA,"token":""})
    sid=connector["id"];allowed={}
    catalog=profile.call("GET","/api/engine-v2/catalog?project_id=personal")["tools"]
    for name in ("web_search_exa","web_fetch_exa"):
        rows=[r for r in catalog if r["server_id"]==sid and r["tool_name"]==name]
        check(len(rows)==1,"Exa expected read tool could not be discovered: "+name)
        t=rows[0]
        # Do not grant or approve a novel/ambiguous write-capable schema.
        check(t["risk"]=="read" and t["status"]=="unreviewed","Exa public tool not classified as read")
        profile.call("POST","/api/engine-v2/review",{"project_id":PROJECT,"server_id":sid,"tool_name":name,
                "schema_digest":t["schema_digest"],"connector_revision":t["connector_revision"],
                "expected_risk":"read","expected_revision":t["grant_revision"],"action":"review"})
        allowed[(sid,name)]={"risk":"read"}
    return sid,allowed

def verify_synthesis(run):
    evidence=run["evidence"];review=evidence.get("grounding_review",{})
    print("LIVE_SYNTHESIS",json.dumps({"status":review.get("status"),"reason":review.get("reason"),
        "method":review.get("method"),"omitted":review.get("omitted"),"omission_reasons":review.get("omission_reasons",[]),"attempts":review.get("attempts"),"version_diagnostics":review.get("version_diagnostics",[]),"labels":[s.get("label") for s in evidence.get("sources",[])],
        "answer":run["response"][:300]},ensure_ascii=False),flush=True)
    model_check(review.get("status")=="source_anchors_checked"
          and review.get("method")=="structured_source_sections" and review.get("omitted")==0
          and evidence.get("verification",{}).get("synthesis_fallback") is False,
          "Model failed grounded final synthesis")
    sources=evidence.get("sources",[])
    if not evaluation_active() or review.get("status") in ("source_anchors_checked","partial_source_sections"):
        valid=grounding.verify_section_receipt(run["response"],review,sources)
        if evaluation_active() and not valid:
            # Finalization can append deterministic limitations after verified
            # sections. Accept only the exact backend-rendered result, never
            # arbitrary trailing prose or an altered checked receipt.
            from copy import deepcopy
            from engine_v2.runtime import ground_answer
            prefix=run["response"].split("\n\nLimitation:",1)[0].split("\n\nTool execution stopped because",1)[0]
            valid=(grounding.verify_section_receipt(prefix,review,sources)
                   and ground_answer(prefix,deepcopy(evidence))==run["response"])
        check(valid,"Server-rendered source sections did not reconstruct the supplied current-source packet")
    else:
        # A model miss is permissible only with an honest, unverified boundary.
        # A claimed checked receipt, fabricated label or false success remains fatal.
        allowed_status=(None,"review_unavailable") if sources else (None,"review_unavailable","recall_evidence_checked","recall_review_unavailable")
        check(review.get("status") in allowed_status
              and not review.get("complete") and not review.get("sections")
              and not grounding.citations(run["response"])-{row["label"] for row in sources},
              "Unverified synthesis presented a fabricated source or checked receipt")
        if sources:
            check("could not produce" in run["response"].casefold()
                  or "unverified" in run["response"].casefold(),
                  "Unverified external synthesis lacked its honest limitation")
            check(not set(re.findall(r"\[[^\]]+\]\((https?://[^)\s]+)\)",run["response"]))-set(grounding.source_urls(sources)),
                  "Unverified synthesis invented a clickable external source")
    return grounding.source_views(sources),review.get("anchors",[])

def check_exa_receipts(profile,sid,allowed,run,*,min_search,fetch=False):
    rows=profile.verify_read_only(allowed)
    actual=[json.loads(r["result_json"]) for r in rows if r["run_id"]==run["id"]]
    check(len([r for r in actual if r["tool_name"]=="web_search_exa"])>=min_search,
          "Actual model did not perform the requested independent Exa searches")
    if fetch:check(any(r["tool_name"]=="web_fetch_exa" for r in actual),"Actual model did not fetch an official article")
    for result in actual:
        check(result["server_id"]==sid and result["result"].get("isError") is False and result["result"].get("content"),
              "Actual Exa operation had an error or no data")
        check(any(r.get("server_id")==sid and r.get("result")==result["result"] and r.get("label")
                  and r.get("status")=="returned" for r in run["evidence"]["tool_receipts"]),
              "Actual receipt not visible or missing")
    print("EXA_ACTUAL_RECEIPTS",[r["tool_name"] for r in actual],flush=True)
    # A mere count is not enough: verify independent searches actually yielded
    # official documents for both subjects, and the fetch returned the real
    # official PostgreSQL announcement requested by the prompt.
    if fetch:
        def urls(result):
            view=grounding.source_views([{"kind":"mcp","label":"M1","text":json.dumps(result["result"],ensure_ascii=False)}])
            return grounding.source_urls(view)
        searches=[urls(r) for r in actual if r["tool_name"]=="web_search_exa"]
        check(any(i!=j and any(urlsplit(u).hostname in PY_DOMAINS for u in a)
                  and any(urlsplit(u).hostname in PG_DOMAINS for u in b)
                  for i,a in enumerate(searches) for j,b in enumerate(searches)),
              "Independent Exa searches did not supply both official domains")
        fetched=[r for r in actual if r["tool_name"]=="web_fetch_exa"
                 and any(urlsplit(u).hostname in PG_DOMAINS and
                         ("/about/news/" in urlsplit(u).path or "/release-" in urlsplit(u).path)
                         for u in urls(r))]
        check(fetched,"No official PostgreSQL release announcement in fetch receipt")
        return {e["label"] for e in run["evidence"]["tool_receipts"] if e.get("label")
                and any(e.get("result")==r["result"] for r in fetched)}
    return set()

def support_version(run,sources,anchors,version,domains):
    cited=grounding.citations(run["response"])
    pattern=version_pattern(version,postgres=domains==PG_DOMAINS)
    plain=re.sub(r"[*_`#]","",run["response"])
    claim=latest_claim_pattern(pattern)
    if not re.search(claim,plain):
        # Synthetic public-provider answer only, for diagnosing a failed
        # strict gate without needing another model run.
        print("FAILED_PUBLIC_VERSION_ANSWER",json.dumps(run["response"][:5000],ensure_ascii=False),flush=True)
    model_check(re.search(claim,plain),"Final answer did not identify actual official latest version "+version)
    relevant={s["label"] for s in sources if s["label"] in cited
              and any((urlsplit(url).hostname or "") in domains for url in grounding.source_urls([s]))
              and re.search(pattern,s["text"])}
    model_check(relevant and any(a["label"] in relevant and re.search(pattern,a["quote"]) for a in anchors),
          "Latest version lacked current official evidence anchor")
    returned_links=grounding.source_urls([s for s in sources if s["label"] in relevant])
    clickable=set(re.findall(r"\[[^\]]+\]\((https?://[^)\s]+)\)",run["response"]))
    model_check(any(url in clickable and (urlsplit(url).hostname or "") in domains for url in returned_links),
          "Final answer lacked actual clickable official source link")
    return relevant

def check_python_features(run,sources,anchors,version):
    from live_v0184_acceptance import _OfficialText
    ref=_OfficialText();ref.feed(public_reference("https://docs.python.org/3/whatsnew/"+version.rsplit(".",1)[0]+".html"))
    # Match real source-supported feature phrases/PEP identifiers, rather
    # than require the model to choose one particular official URL or wording.
    # Each of these is a regression marker from the original public result,
    # and is independently checked against the official current series page.
    official=" ".join(" ".join(ref.chunks).lower().split())
    markers=("lazy imports","frozendict","sentinel","utf-8","unpacking in comprehensions","tachyon",
             "jit compiler","frame pointers","typed extra items","typeform","free-threaded")
    answer=run["response"].lower()
    cited=grounding.citations(run["response"])
    labels={s["label"] for s in sources if s["label"] in cited
            and any((urlsplit(url).hostname or "") in PY_DOMAINS for url in grounding.source_urls([s]))}
    quotes=" ".join(a["quote"].lower() for a in anchors if a["label"] in labels)
    matched=[m for m in markers if m in official and m in answer and m in quotes]
    print("OFFICIAL_FEATURE_ANCHORS",matched,flush=True)
    model_check(len(matched)>=2,"Requested Python improvements lacked two actual authoritative evidence anchors")

def test_exa(profile,embed_url):
    started=time.monotonic()
    profile.start(embed_url);profile.settings(memory="off")
    sid,allowed=review_exa(profile)
    py=official_latest();pg=postgres_latest()
    first=profile.chat(PYTHON,mode="auto",context=32768,output_tokens=1536)
    check_exa_receipts(profile,sid,allowed,first,min_search=1)
    sources,anchors=verify_synthesis(first)
    support_version(first,sources,anchors,py,PY_DOMAINS)
    check_python_features(first,sources,anchors,py)
    check(not re.search(r"\b3\.14\.1\b",first["response"]),"Superseded draft version leaked")
    status("actual Qwen4 original Exa search prompt: release, improvements, clickable sources and grounded answer",started)
    # New conversation rather than rely on the prior release answer. The
    # multi-call test uses only the receipts from its own actual tool calls.
    multi=profile.chat(MULTI,mode="auto",context=32768,output_tokens=1536)
    check(multi["conversation_id"]!=first["conversation_id"],"Multi-search reused previous evidence")
    fetched=check_exa_receipts(profile,sid,allowed,multi,min_search=2,fetch=True)
    sources,anchors=verify_synthesis(multi)
    support_version(multi,sources,anchors,py,PY_DOMAINS)
    support_version(multi,sources,anchors,pg,PG_DOMAINS)
    cited=fetched.intersection(grounding.citations(multi["response"]))
    check(cited and any(a["label"] in cited and len(a["quote"])>=35 for a in anchors),
          "No cited substantive feature evidence from fetched PostgreSQL announcement")
    profile.stop()
    status("actual Qwen4 multi-search and fetch with both latest versions and exact sources",started)

def test_native_best_effort(profile,embed_url):
    started=time.monotonic()
    profile.start(embed_url)
    profile.call("PATCH","/api/projects/personal",{"settings":{"memory_mode":"off","plugins":["web"]}})
    run=profile.chat("Search the web for official Python documentation. Cite actual search results if available; do not invent results.",
                     mode="manual",web_search=True,context=16384,output_tokens=512)
    rows=profile.rows("SELECT state,result_json FROM tool_operations WHERE run_id=?",(run["id"],))
    check(rows and all(r["state"]=="completed" and json.loads(r["result_json"])["kind"]=="search" for r in rows),
          "Native search dispatch failed to produce durable search receipts")
    if run["evidence"].get("sources"):
        verify_synthesis(run)
        print("NATIVE_BEST_EFFORT_AVAILABLE",flush=True)
    else:
        check(run["evidence"]["verification"]["status"]=="no_result" and
              "No successful external result" in run["response"] and not grounding.citations(run["response"]),
              "Empty native provider response was presented as a successful search")
        print("NATIVE_BEST_EFFORT_UNAVAILABLE_HONEST_FALLBACK",flush=True)
    profile.stop()
    status("actual Qwen4 native search best-effort behavior and durable receipt",started)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--search-port",type=int,required=True)
    p.add_argument("--embed-port",type=int,default=18181)
    p.add_argument("--browser-executable",required=True)
    p.add_argument("--stage",choices=("grounding","new","regression"),required=True)
    args=p.parse_args()
    check(1024<=args.search_port<=65535 and args.search_port not in (18080,18181),"Invalid private search port")
    embed=f"http://127.0.0.1:{args.embed_port}"
    search=f"http://127.0.0.1:{args.search_port}"
    os.umask(0o077)
    with httpx.Client(timeout=10,trust_env=False) as c:
        models=c.get(PROVIDER+"/v1/models").json()["data"]
        check(len(models)==1 and models[0]["id"].replace("\\","/").rsplit("/",1)[-1]==MODEL_FILENAME,"Wrong actual Qwen4")
        check(c.get(embed+"/health").json().get("model")==EMBED_MODEL,"Wrong actual embedding model")
    check(Path(LOCK).is_file(),"Global inference lock missing")
    with tempfile.TemporaryDirectory(prefix="crew-v0185-live-") as d:
        root=Path(d);a=Profile(root/"alpha","alpha");b=Profile(root/"beta","beta")
        exa=Profile(root/"exa","exa");native=Profile(root/"native","native",search_url=search)
        state={};allowed={}
        try:
            if args.stage=="grounding":
                test_atlas(a,embed)
                test_exa(exa,embed)
                test_native_best_effort(native,embed)
            else:
                a.start(embed);a.settings()
                if args.stage=="new":
                    test_episodes(a,b,embed,args.browser_executable)
                    test_multi_mcp(a,state,allowed)
                    for rid in state["connector_runs"]:verify_synthesis(a.wait_run(rid))
                else:
                    test_orion(a,state,args.browser_executable)
                    test_conversation_summary(a)
                    name,endpoint,tool,prompt=HOSTED[1]
                    test_connector(a,name,endpoint,tool,prompt,state,allowed)
                    for rid in state["connector_runs"]:verify_synthesis(a.wait_run(rid))
                    test_schedule_restart(a,state,embed,allowed)
                    verify_synthesis(a.wait_run(state["task_run"],state["task_project"]))
                    test_persistence(a,state)
                    a.verify_read_only(allowed)
                    test_isolation(a,b,state,embed)
        finally:
            for profile in (a,b,exa,native):profile.stop()
    print("LIVE_V0185_"+args.stage.upper()+"_PASS",flush=True)

if __name__=="__main__":
    try:main()
    except AcceptanceError as exc:
        print("LIVE_V0185_FAIL",str(exc),flush=True);raise SystemExit(1) from None
    except Exception as exc:
        print("LIVE_V0185_FAIL",type(exc).__name__,flush=True);raise SystemExit(1) from None
