#!/usr/bin/env python3
"""v0.18.6 release gate: two consecutive independent real-Qwen4 runs.
All v0.18.5 grounding assertions and existing regression cases are retained.
Each stage uses fresh synthetic profiles and reviewed public read operations.
"""
import argparse
import json
import re
import time
from decimal import Decimal
import os
from pathlib import Path
import tempfile
import httpx
from live_release_acceptance import model_check, evaluation_active
from live_v0185_acceptance import (
    Profile, MODEL_FILENAME, PROVIDER, LOCK, EMBED_MODEL, HOSTED, PROJECT,
    AcceptanceError, check, test_atlas, test_exa, test_native_best_effort,
    test_episodes, test_multi_mcp, verify_synthesis, test_orion,
    test_conversation_summary, test_connector, test_schedule_restart,
    test_persistence, test_isolation, status, grounding,
)


FLIGHT="https://flightmapworld.com/mcp"


def _flight_payload(result):
    body=result.get("structuredContent")
    if isinstance(body,dict) and "nonstop" in body:return body
    for block in result.get("content",[]):
        try:body=json.loads(block.get("text",""))
        except (TypeError,ValueError):continue
        if isinstance(body,dict) and "nonstop" in body:return body
    raise AcceptanceError("FlightMapWorld returned no structured route")


def test_flights(profile,embed_url):
    """Real Qwen4 route comparison; check against both current actual receipts."""
    started=time.monotonic()
    profile.start(embed_url);profile.settings(memory="off")
    sid=profile.call("POST","/api/mcp/direct",{"endpoint":FLIGHT,"token":""})["id"]
    catalog=profile.call("GET","/api/engine-v2/catalog?project_id=personal")["tools"]
    tools=[r for r in catalog if r["server_id"]==sid and r["tool_name"]=="get_route"]
    check(len(tools)==1,"FlightMapWorld get_route discovery failed")
    tool=tools[0];risk=tool["risk"]
    check(tool["status"]=="unreviewed" and risk in ("read","approval_required"),
          "Unexpected FlightMapWorld tool state")
    # A provider without read annotations still requires exact per-operation
    # approval. Only the two named public route lookups are eligible.
    props=tool["input_schema"].get("properties",{})
    key_pairs=(("origin","destination"),("from","to"),("origin_iata","destination_iata"),
               ("from_iata","to_iata"),("originIata","destinationIata"),("origin_code","destination_code"))
    pairs=[(a,b) for a,b in key_pairs if a in props and b in props]
    if risk=="approval_required":check(len(pairs)==1,"FlightMapWorld approval argument schema changed")
    args=[{pairs[0][0]:origin,pairs[0][1]:"DEN"} for origin in ("MCO","TPA")] if len(pairs)==1 else []
    profile.call("POST","/api/engine-v2/review",{"project_id":PROJECT,"server_id":sid,"tool_name":"get_route",
         "schema_digest":tool["schema_digest"],"connector_revision":tool["connector_revision"],
         "expected_risk":risk,"expected_revision":tool["grant_revision"],"action":"review"})
    prompt=("Flights from Orlando or Tampa to Denver. Use FlightMapWorld get_route for both MCO-DEN and TPA-DEN. "
            "Compare both lowest recently returned nonstop one-way fares in USD and nonstop airlines. "
            "Distinguish connecting fares and make clear these are estimates, not guaranteed live prices. "
            "Base the answer on the two actual route results.")
    if args:prompt+=" Make these exact two route lookups: "+json.dumps(args)+"."
    run=profile.chat(prompt,mode="auto",allow_pending=risk=="approval_required",context=16384,output_tokens=1024)
    rid=run["id"];seen=set()
    while run["state"]=="awaiting_approval":
        pending=[r for r in profile.call("GET",f"/api/engine-v2/approvals?project_id=personal&run_id={rid}")["approvals"] if r["state"]=="pending"]
        check(pending,"FlightMapWorld pause without pending operation")
        for row in pending:
            check(row["server_id"]==sid and row["tool_name"]=="get_route" and row["arguments"] in args
                  and row["operation_id"] not in seen,
                  "Refusing unexpected FlightMapWorld action")
            check(not profile.rows("SELECT 1 FROM tool_operations WHERE run_id=? AND operation=?",(rid,row["operation_id"])),
                  "FlightMapWorld dispatched before exact approval")
            seen.add(row["operation_id"]);check(len(seen)<=2,"Too many FlightMapWorld approval requests")
            profile.call("POST",f"/api/engine-v2/approvals/{rid}/{row['operation_id']}/decision",
                         {"project_id":PROJECT,"digest":row["digest"],"approved":True})
        run=profile.wait_run(rid,allow_pending=True)
    allowed={(sid,"get_route"):{"risk":risk,"argument_options":args}}
    ledger=profile.verify_read_only(allowed)
    actual=[json.loads(row["result_json"]) for row in ledger if row["run_id"]==rid]
    model_check(len(actual)==2,"Actual Qwen4 did not execute exactly both requested FlightMapWorld routes")
    verify_synthesis(run)
    sections=run["evidence"].get("grounding_review",{}).get("sections",[])
    origins=set()
    for receipt in actual:
        result=receipt["result"];check(result.get("isError") is False,"Actual FlightMapWorld route error")
        body=_flight_payload(result);origin=body["origin"]["iata"];destination=body["destination"]["iata"]
        check(origin in ("MCO","TPA") and destination=="DEN","FlightMapWorld wrong route")
        origins.add(origin)
        nonstop=body["nonstop"]
        check(nonstop.get("available") and nonstop.get("lowest_fare_usd") is not None,"Actual route has no comparable nonstop fare")
        labels={r["label"] for r in run["evidence"]["tool_receipts"] if r.get("label") and
                r.get("server_id")==sid and r.get("result")==result and r.get("status") in ("returned","provider_acknowledged")}
        check(labels,"FlightMapWorld result missing from source cards")
        related=" ".join(s["text"] for s in sections if labels.intersection(s["sources"]))
        price=Decimal(str(nonstop["lowest_fare_usd"]))
        number=re.escape(f"{price:.2f}").replace(r"\.00",r"(?:\.00)?")
        model_check(re.search(r"(?<![\d.])"+number+r"(?![\d.])",related.replace(",","")),
              "Accurate nonstop fare not present in its own cited route answer")
        city="orlando" if origin=="MCO" else "tampa"
        model_check(city in related.casefold() or origin in related,"Route not named in its own cited answer section")
        model_check(any(a.casefold() in related.casefold() for a in nonstop.get("airlines",[])),
              "Nonstop airline missing from its actual route answer")
    model_check(origins=={"MCO","TPA"},"Both distinct actual FlightMapWorld routes required")
    check('structuredContent' not in run["response"] and 'lowest_fare_usd' not in run["response"],
          "Raw MCP JSON leaked into the user-visible response")
    profile.stop()
    status("actual Qwen4 FlightMapWorld MCO/TPA-DEN comparison with real nonstop fares and citations",started)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--search-port",type=int,required=True)
    p.add_argument("--embed-port",type=int,default=18181)
    p.add_argument("--browser-executable",required=True)
    p.add_argument("--stage",choices=("consecutive-1","consecutive-2","new","regression"),required=True)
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
    with tempfile.TemporaryDirectory(prefix="crew-v0186-live-") as d:
        root=Path(d);a=Profile(root/"alpha","alpha");b=Profile(root/"beta","beta")
        exa=Profile(root/"exa","exa");native=Profile(root/"native","native",search_url=search)
        flights=Profile(root/"flights","flights")
        state={};allowed={}
        try:
            if args.stage in ("consecutive-1","consecutive-2"):
                # Independently seeded synthetic accounts, no shared history,
                # cached search results, or acceptance retries between runs.
                test_atlas(a,embed,require_complete_review=True)
                test_exa(exa,embed)
                test_flights(flights,embed)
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
            for profile in (a,b,exa,native,flights):profile.stop()
    print("LIVE_V0186_"+args.stage.upper()+"_PASS",flush=True)

if __name__=="__main__":
    try:main()
    except AcceptanceError as exc:
        print("LIVE_V0186_FAIL",str(exc),flush=True);raise SystemExit(1) from None
    except Exception as exc:
        print("LIVE_V0186_FAIL",type(exc).__name__,flush=True);raise SystemExit(1) from None
