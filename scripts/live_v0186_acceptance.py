#!/usr/bin/env python3
"""v0.18.6 release gate: two consecutive independent real-Qwen4 runs.
All v0.18.5 grounding assertions and existing regression cases are retained.
Each stage uses fresh synthetic profiles and reviewed public read operations.
"""
import argparse
import os
from pathlib import Path
import tempfile
import httpx
from live_v0185_acceptance import (
    Profile, MODEL_FILENAME, PROVIDER, LOCK, EMBED_MODEL, HOSTED, PROJECT,
    AcceptanceError, check, test_atlas, test_exa, test_native_best_effort,
    test_episodes, test_multi_mcp, verify_synthesis, test_orion,
    test_conversation_summary, test_connector, test_schedule_restart,
    test_persistence, test_isolation,
)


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
        state={};allowed={}
        try:
            if args.stage in ("consecutive-1","consecutive-2"):
                # Independently seeded synthetic accounts, no shared history,
                # cached search results, or acceptance retries between runs.
                test_atlas(a,embed,require_complete_review=True)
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
    print("LIVE_V0186_"+args.stage.upper()+"_PASS",flush=True)

if __name__=="__main__":
    try:main()
    except AcceptanceError as exc:
        print("LIVE_V0186_FAIL",str(exc),flush=True);raise SystemExit(1) from None
    except Exception as exc:
        print("LIVE_V0186_FAIL",type(exc).__name__,flush=True);raise SystemExit(1) from None
