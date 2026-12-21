#!/usr/bin/env python3
"""Reproduce the production Atlas and latest Python failures on real Qwen4.

Synthetic accounts and private loopback endpoints only. Uses the real model,
embedding service and search upstream; validates the final answers as well as
their source provenance. No production state or credentials are accessed.
"""
import argparse
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlsplit

import httpx

from live_release_acceptance import (
    Profile, MODEL_FILENAME, PROVIDER, LOCK, EMBED_MODEL, check, status,
    AcceptanceError,
)

ATLAS = ("I'm planning a project called Project Atlas. Sarah is the project manager, "
         "the budget is $8,500, and the deadline is March 15. "
         "We're building a forecasting application.")
UPDATE = "Increase the budget by 20% and move the deadline to April 1. Who is managing the project now?"
RECALL = "What were the latest details and decisions we discussed about Project Atlas?"
WEB = ("Search the web for the latest stable Python release. Find information from "
       "the official Python website, summarize its major improvements, and provide "
       "clickable source links. Use actual web search results rather than your existing knowledge.")
FALSE_DENIAL = re.compile(
    r"each (?:new )?(?:chat|conversation) starts fresh|"
    r"(?:no|cannot|can't|don't have|do not have) (?:any )?(?:access to|memory of|recall of) "
    r"(?:any |the )?(?:previous|prior|past|earlier|other) (?:chat|conversation|discussion)", re.I)


def test_atlas(profile, embed_url):
    start=time.monotonic()
    profile.start(embed_url)
    profile.settings()
    # Ordinary dialogue, no explicit remember/save instruction.
    unrelated=profile.chat("Let's discuss fictional movie locations in a science fiction film. The main location is a desert.")
    profile.settle_capture(unrelated)
    distractor=profile.chat("Create a brief project summary using the information I just provided.",conversation=unrelated["conversation_id"])
    profile.settle_capture(distractor)
    original=profile.chat(ATLAS)
    cid=original["conversation_id"]
    profile.settle_capture(original)
    changed=profile.chat(UPDATE,conversation=cid)
    profile.settle_capture(changed)
    check("sarah" in changed["response"].lower() and re.search(r"10,?200",changed["response"]),
          "Qwen4 failed ordinary history or the relative budget correction")
    def recall(prompt):
        run=profile.chat(prompt,output_tokens=768)
        check(run["conversation_id"]!=cid and run["request"].get("conversation_id") is None,
              "Recall was not a genuinely new conversation")
        memory=run["evidence"]["memory"]
        notes=memory.get("used",[])
        text=" ".join(n["text"] for n in notes).lower()
        check("sarah" in text and re.search(r"10,?200",text) and "april 1" in text and "forecast" in text,
              "Semantic recall did not supply all four corrected project facts")
        check(all(n.get("source_conversation_id")==cid and n.get("source_message_id") for n in notes
                  if re.search(r"sarah|10,?200|april 1|forecast",n["text"],re.I)),
              "Recalled facts lack original Atlas conversation provenance")
        response=run["response"]
        check("sarah" in response.lower() and re.search(r"10,?200",response)
              and re.search(r"april\s+1(?:st)?\b",response,re.I) and "forecast" in response.lower(),
              "Actual Qwen4 final new-chat response omitted or changed a recalled fact")
        check(not FALSE_DENIAL.search(response),"Qwen4 wrongly denied earlier-chat recall")
        check(not re.search(r"\b8,?500\b|march\s+15",response,re.I),
              "Superseded Atlas details resurfaced")
        check("desert" not in response.lower(),"Irrelevant historical context leaked into answer")
        profile.settle_capture(run)
    recall(RECALL)
    profile.stop();profile.start(embed_url)
    recall("Remind me what we settled on for the forecasting initiative: who is leading it, how much can we spend, and when is it due?")
    profile.stop()
    status("Actual Qwen4 corrected Atlas cross-chat answers, provenance and semantic paraphrase after restart",start)


def test_latest_python(profile,embed_url):
    start=time.monotonic()
    profile.start(embed_url)
    profile.call("PATCH","/api/projects/personal",{"settings":{"memory_mode":"off","plugins":["web"]}})
    run=profile.chat(WEB,mode="auto",context=32768,output_tokens=1536)
    evidence=run["evidence"]
    rows=profile.rows("SELECT state,result_json FROM tool_operations WHERE run_id=?",(run["id"],))
    check(rows and all(r["state"]=="completed" and json.loads(r["result_json"]).get("kind")=="search" for r in rows),
          "No completed actual web search ledger")
    official=[s for s in evidence.get("sources",[]) if s.get("kind")=="web" and s.get("retrieved")
              and (urlsplit(s.get("url","")).hostname or "").lower() in ("www.python.org","python.org","docs.python.org")]
    check(official,"No official live Python website source")
    # Derive the expected stable version only from directly returned current
    # official evidence, not the test writer's knowledge of a particular date.
    latest=[]
    for source in official:
        for match in re.finditer(r"Latest Python 3 Release\s*[-–:]\s*Python\s+(\d+\.\d+\.\d+)\b",source.get("text",""),re.I):
            latest.append((match.group(1),source))
    check(latest and len({v for v,_ in latest})==1,
          "Live official results did not establish an unambiguous latest stable release")
    expected=latest[0][0]
    response=run["response"]
    check(re.search(r"(?<![\d.])"+re.escape(expected)+r"(?!\d|\.\d)",response),
          "Actual Qwen4 final answer does not state the current official version")
    review=evidence.get("grounding_review",{})
    check(review.get("status")=="source_anchors_checked"
          and evidence.get("verification",{}).get("synthesis_fallback") is False,
          "Grounded final Qwen4 synthesis failed")
    candidates={s["label"] for _,s in latest}
    check(any(a.get("label") in candidates and expected in a.get("quote","") for a in review.get("anchors",[])),
          "Correct version not supported by exact anchor in authoritative current source")
    check(any(s["url"] in response for s in official),"Missing actual clickable official source link")
    check(any(s["label"] in re.findall(r"W\d+",response) for s in official),
          "Missing official source citation")
    print("ACTUAL_OFFICIAL_LATEST",expected,"SEARCH_CALLS",len(rows),"SOURCE_ANCHORS",len(review["anchors"]),flush=True)
    profile.stop()
    status("Actual Qwen4 final latest-version answer, real search receipts, authoritative source anchors and links",start)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--search-port",type=int,required=True)
    parser.add_argument("--embed-port",type=int,default=18181)
    args=parser.parse_args()
    check(1024<=args.search_port<=65535 and args.search_port not in (18080,18181),"Invalid loopback search port")
    embed_url=f"http://127.0.0.1:{args.embed_port}"
    search_url=f"http://127.0.0.1:{args.search_port}"
    os.umask(0o077)
    with httpx.Client(timeout=10,trust_env=False) as c:
        models=c.get(PROVIDER+"/v1/models").json()["data"]
        check(len(models)==1 and models[0]["id"].replace("\\","/").rsplit("/",1)[-1]==MODEL_FILENAME,"Wrong actual Qwen4 model")
        check(c.get(embed_url+"/health").json().get("model")==EMBED_MODEL,"Wrong embedding model")
    check(Path(LOCK).is_file(),"Global inference lock missing")
    with tempfile.TemporaryDirectory(prefix="crew-v0184-acceptance-") as directory:
        base=Path(directory)
        a=Profile(base/"memory","memory")
        b=Profile(base/"web","web",search_url=search_url)
        try:
            test_atlas(a,embed_url)
            test_latest_python(b,embed_url)
        finally:
            b.stop();a.stop()
    print("LIVE_V0184_GROUNDING_PASS",flush=True)


if __name__=="__main__":
    try:main()
    except AcceptanceError as e:
        print("LIVE_V0184_FAIL:",e,flush=True)
        raise SystemExit(1) from None
    except Exception as e:
        print("LIVE_V0184_FAIL:",type(e).__name__,flush=True)
        raise SystemExit(1) from None
