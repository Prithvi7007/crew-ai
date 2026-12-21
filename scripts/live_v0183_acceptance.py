#!/usr/bin/env python3
"""Live v0.18.3 gate. Synthetic accounts, actual Qwen4 + real hosted MCP and private search.

No production changes. Reuses the existing global inference lock, model and embedding
service, and a separately provisioned loopback-only SearXNG endpoint with real upstreams.
No mocks or direct invocation in place of Qwen's own tool selection. Exact public reads
are the only operations that can receive an approval from this test.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
from urllib.parse import urlsplit
import re
import tempfile
import time
import os
import httpx
from live_release_acceptance import model_check, evaluation_active
from live_release_acceptance import (
    Profile, MODEL, MODEL_FILENAME, PROVIDER, LOCK, EMBED_MODEL, EMBED_URL,
    PROJECT, HOSTED, check, status, AcceptanceError, test_orion,
    test_conversation_summary, test_connector, test_schedule_restart, test_persistence,
    test_isolation, poll,
)

A1C = ("imagine a patient with prediabetes a1c of 6 who has been on glp1 for weight loss. "
       "despite several months of glp1 therapy their a1c remains stable at 6. "
       "does that qualify as diabetes diagnosis?")
A1C_QUERY = "What did I ask about the A1C patient example?"
QUESTION = "Explain how state, nodes, edges and checkpointing work in this repository."
REPO = "langchain-ai/langgraph"


def test_episodes(profile, other, embed_url, browser_executable=None):
    start = time.monotonic()
    project = profile.call("POST", "/api/projects", {"name": "Episodic acceptance"})["id"]
    profile.settings(project, "auto")
    original = profile.chat(A1C, project=project)
    cid = original["conversation_id"]
    check(original["request"].get("conversation_id") is None, "Original chat wasn't new")
    # Wait for actual automatic capture. The question must not become a claimed
    # durable user diagnosis or fact. It is merely a fictional prior scenario.
    mem = profile.settle_capture(original) if project == PROJECT else original["evidence"]["memory"]
    # The earlier helper hardcodes personal for the deferred capture endpoint.
    if project != PROJECT and mem.get("capture_status") in ("queued", "running"):
        ref=mem["capture_ref"]
        uri=f"/api/conversation-memory/{cid}/captures/{ref['message_id']}?project_id={project}"
        mem=poll(lambda: profile.call("GET",uri),lambda m:m.get("capture_status") not in ("queued","running"),110,"Episode capture")
    check(mem.get("capture_status") != "failed", "Capture failed")
    items = profile.call("GET",f"/api/memory?project_id={project}&limit=100")["items"]
    check(not any("a1c" in i.get("text","").casefold() or "glp" in i.get("text","").casefold() for i in items),
          "Hypothetical patient was stored as a durable user fact")
    distractor=profile.chat("For an unrelated fictional movie discussion, what is your favorite scene in a space opera? Answer in one sentence.", project=project)
    check(distractor["conversation_id"]!=cid, "Distractor didn't use a new chat")
    def recall(prompt):
        run=profile.chat(prompt, project=project, output_tokens=384)
        check(run["conversation_id"]!=cid and run["request"].get("conversation_id") is None,
              "Recall reused prior conversation")
        m=run["evidence"].get("memory",{})
        e=m.get("episodic_retrieval",{})
        selected=m.get("episodes",[])
        check(e.get("method")=="semantic" and e.get("indexed",0)>0,
              "Past-chat semantic recall did not run")
        check(any(x.get("conversation_id")==cid and "glp1" in x.get("user_text","").casefold()
                  and "diagnosis" in x.get("user_text","").casefold() for x in selected),
              "Prior question was not actually retrieved by semantic episodic index")
        response=run["response"].casefold()
        model_check("a1c" in response and re.search(r"\b6(?:\.0)?\b",response)
              and re.search(r"glp[\s-]*1",response) and "diabet" in response
              and "patient" in response and ("stable" in response or "remain" in response or "unchanged" in response or "still" in response)
              and ("weight" in response or "obesity" in response) and "your diabetes" not in response,
              "Actual Qwen4 did not recall patient scenario accurately")
        check(not m.get("used"),"Question was answered by durable facts rather than episode")
        return run
    recalled=recall(A1C_QUERY)
    # Real browser loads the actual saved Qwen4 response and exposes provenance.
    from playwright.sync_api import sync_playwright, expect
    with sync_playwright() as playwright:
        opts={"headless":True}
        if browser_executable:opts["executable_path"]=browser_executable
        browser=playwright.chromium.launch(**opts)
        try:
            ctx=browser.new_context(viewport={"width":375,"height":812},http_credentials={
                "username":profile.user,"password":profile.password,"origin":profile.origin},service_workers="block")
            def local_only(route):
                u=urlsplit(route.request.url)
                if u.scheme+"://"+u.netloc==profile.origin:route.continue_()
                else:route.abort()
            ctx.route("**/*",local_only)
            page=ctx.new_page()
            page.goto(profile.origin,wait_until="domcontentloaded")
            expect(page.locator("#send")).to_be_enabled(timeout=30000)
            # Source project is selected using the real project UI.
            # The visible project selector is the same public UI used by users.
            # Open the persisted response after selecting its project.
            page.locator("#sidebar-toggle").click()
            page.locator("#project-select").select_option(project)
            expect(page.locator("#workspace-name")).to_have_text("Episodic acceptance")
            expect(page.locator("#send")).to_be_enabled(timeout=30000)
            check(page.evaluate("(cid)=>globalThis.CrewChatUI.openChat(cid)",recalled["conversation_id"]),
                  "Browser failed to load saved episodic response")
            page.locator(".memory-result summary").click()
            expect(page.get_by_text("Relevant past conversations",exact=True)).to_be_visible()
            # The answer may quote the recalled question too; assert the actual
            # source evidence, not an ambiguous page-wide text match.
            expect(page.locator(".memory-result li").get_by_text(A1C,exact=True)).to_be_visible()
            page.locator(".memory-result li").filter(has_text=A1C).get_by_role("button",name="Open source chat",exact=True).click()
            expect(page.locator(".turn.user .body").first).to_have_text(A1C,timeout=15000)
            check(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),"Mobile source evidence overflow")
            page.locator("#sidebar-toggle").click()
            page.locator("#new").click()
            page.locator("#generation-settings > summary").click()
            page.locator("#generation-mode").select_option("manual")
            page.locator("#context").select_option("8192")
            page.locator("#output-tokens").fill("384")
            page.locator("#think").uncheck()
            page.locator("#generation-settings > summary").click()
            page.locator("#tool-menu > summary").click()
            page.locator("#tool-mode").select_option("off")
            page.locator("#tool-menu > summary").click()
            expect(page.locator("#send")).to_be_enabled(timeout=30000)
            page.locator("#prompt").fill(A1C_QUERY)
            with page.expect_response(lambda r:r.url==profile.origin+"/api/runs" and r.request.method=="POST",timeout=100000) as submitted:
                page.locator("#send").click()
            response=submitted.value
            check(response.ok and response.request.post_data_json["chat"]["conversation_id"] is None,
                  "Actual new-chat browser did not submit a fresh conversation")
            live=profile.wait_run(response.json()["id"],project)
            expect(page.locator("#status")).to_have_text("Saved to history",timeout=300000)
            check(any(e.get("conversation_id")==cid for e in live["evidence"]["memory"].get("episodes",[])),
                  "Repeated real browser recall did not retrieve the original episode")
            reply=live["response"].lower()
            model_check("patient" in reply and re.search(r"glp[\s-]*1",reply) and re.search(r"\b6(?:\.0)?\b",reply),
                  "Repeated real browser Qwen4 recall did not remember patient details")
            expect(page.locator(".memory-result summary")).to_contain_text("past exchanges")
        finally:
            browser.close()
    # Restart a test-only profile. Query again with actual model and persistent index.
    profile.stop()
    profile.start(embed_url)
    recall("Remind me about the hypothetical A1C patient on weight-loss treatment and the question I asked about the diagnosis.")
    status("actual Qwen4 new-chat hypothetical A1C recall with no durable user facts; persisted after restart",start)
    other.start(embed_url)
    other.settings()
    isolated=other.chat(A1C_QUERY)
    check(not isolated["evidence"].get("memory",{}).get("episodes"), "Cross-account episode leakage")
    check(not re.search(r"glp[\s-]*1",isolated["response"].casefold()),"Fresh account recalled private scenario")
    other.stop()
    fresh=profile.call("POST","/api/projects",{"name":"No episode access"})["id"]
    profile.settings(fresh)
    isolated=profile.chat(A1C_QUERY,project=fresh)
    check(not isolated["evidence"].get("memory",{}).get("episodes"), "Cross-project episode leakage")
    # Turn off memory and ensure no stale episodes are supplied.
    profile.settings(project,"off")
    off=profile.chat(A1C_QUERY,project=project)
    check(not off["evidence"].get("memory",{}).get("episodes"), "Episodes leaked in memory-off mode")
    status("actual Qwen4 episode account/project/memory-off isolation",start)


def review(profile, sid, name, args, allowed):
    cat=profile.call("GET", "/api/engine-v2/catalog?project_id=personal")
    found=[t for t in cat["tools"] if t["server_id"]==sid and t["tool_name"]==name]
    check(len(found)==1,"Expected real public tool missing from catalog")
    t=found[0]
    check(t["status"]=="unreviewed" and t["risk"] in ("read","approval_required"),"Public read tool unavailable")
    # Handle public DeepWiki's repoName schema allowing either scalar or list.
    if t["input_schema"]["properties"]["repoName"].get("type")=="array":
        args["repoName"]=[args["repoName"]]
    profile.call("POST","/api/engine-v2/review",{
        "project_id":PROJECT,"server_id":sid,"tool_name":name,
        "schema_digest":t["schema_digest"],"connector_revision":t["connector_revision"],
        "expected_risk":t["risk"],"expected_revision":t["grant_revision"],"action":"review"})
    allowed[(sid,name)]={"risk":t["risk"],"arguments":args}
    return args


def test_multi_mcp(profile, state, allowed):
    started=time.monotonic()
    connector=profile.call("POST","/api/mcp/direct",{"endpoint":"https://mcp.deepwiki.com/mcp","token":""})
    sid=connector["id"]
    a=review(profile,sid,"read_wiki_structure",{"repoName":REPO},allowed)
    b=review(profile,sid,"ask_wiki_question",{"repoName":REPO,"question":QUESTION},allowed)
    prompt=("Use the connected DeepWiki MCP tools to explain the architecture of langchain-ai/langgraph. "
            "First call read_wiki_structure with exactly "+json.dumps(a)+
            ". Then call ask_wiki_question with exactly "+json.dumps(b)+
            ". Finish only after both calls have returned. Explain state, nodes, edges and checkpointing "
            "in your answer, citing the two actual receipts [M1] and [M2].")
    run=profile.chat(prompt,mode="auto",allow_pending=True,context=16384,output_tokens=1024)
    rid=run["id"]
    seen=set()
    while run["state"]=="awaiting_approval":
        rows=profile.call("GET",f"/api/engine-v2/approvals?project_id=personal&run_id={rid}")["approvals"]
        pending=[r for r in rows if r["state"]=="pending"]
        check(bool(pending),"Approval pause had no pending operation")
        for row in pending:
            name=row["tool_name"];ident=(row["server_id"],name)
            check(ident in allowed and allowed[ident]["risk"]=="approval_required"
                  and row["arguments"]==allowed[ident]["arguments"] and row["operation_id"] not in seen,
                  "Refused an unexpected external action or duplicate")
            check(not profile.rows("SELECT 1 FROM tool_operations WHERE run_id=? AND operation=?",(rid,row["operation_id"])),
                  "Approval-bound tool went out before approval")
            seen.add(row["operation_id"])
            profile.call("POST",f"/api/engine-v2/approvals/{rid}/{row['operation_id']}/decision",
                         {"project_id":PROJECT,"digest":row["digest"],"approved":True})
        check(len(seen)<=2,"Too many approval-bound calls")
        run=profile.wait_run(rid,allow_pending=True)
    rows=profile.verify_read_only(allowed)
    results=[json.loads(r["result_json"]) for r in rows if r["run_id"]==rid]
    model_check(len(results)==2 and {r["tool_name"] for r in results}=={"read_wiki_structure","ask_wiki_question"},
          "Multi-step Qwen4 run did not dispatch both actual real reads")
    receipts=run["evidence"].get("tool_receipts",[])
    for result in results:
        check(result["server_id"]==sid and result["result"].get("isError") is False
              and (result["result"].get("content") or result["result"].get("structuredContent")),
              "Real MCP response was missing or an error")
        check(any(r.get("tool_name")==result["tool_name"] and
                  r.get("result")==result["result"] and r.get("status") in ("returned","provider_acknowledged")
                  for r in receipts), "Successful actual tool receipt was absent from UI evidence")
    model_check(run["evidence"].get("verification",{}).get("synthesis_fallback") is False,"Final answer was a deterministic fallback, not model synthesis")
    model_check(all(w in run["response"].casefold() for w in ("state","node","edge","checkpoint")),
          "Final Qwen4 answer was incomplete")
    model_check("M1" in run["response"] and "M2" in run["response"],"Missing citations to two live results")
    durations=[(json.loads(r["result_json"])["tool_name"],round(r["updated"]-r["created"],2))
               for r in rows if r["run_id"]==rid]
    print("ACTUAL_MCP_CALL_DURATIONS",durations,flush=True)
    profile.settle_capture(run)
    state.setdefault("connector_runs",[]).append(rid)
    status("Qwen4 single run: two actual DeepWiki reads, exact approvals, durable receipts and final grounded answer",started)


def test_web(profile, embed_url, search_url):
    start=time.monotonic()
    with httpx.Client(timeout=35,trust_env=False) as client:
        direct=client.get(search_url+"/search",params={"q":"Python Software Foundation Python documentation","format":"json"})
        check(direct.status_code==200,"Private web search not healthy")
        check(any(x.get("url","").startswith("http") and x.get("content")
                  for x in direct.json().get("results",[])),"Web provider returned no real public results")
    profile.start(embed_url)
    profile.call("PATCH","/api/projects/personal",{"settings":{"memory_mode":"off","plugins":["web"]}})
    run=profile.chat("Use the web search tool now to find the official Python documentation on the Python Software Foundation site. Search for Python documentation. Give the official domain and a short explanation based on the returned web sources, citing [W1]. Do not answer without searching.",
                     mode="auto",context=16384,output_tokens=512)
    rows=profile.rows("SELECT state,result_json FROM tool_operations WHERE run_id=?",(run["id"],))
    check(rows and all(x["state"]=="completed" for x in rows),"No completed web operation ledger")
    results=[json.loads(x["result_json"]) for x in rows]
    check(all(x.get("kind")=="search" for x in results),"Unexpected external operation during web test")
    check(any(x.get("sources") for x in results),"Search operation had no actual sources")
    sources=[s for s in run["evidence"]["sources"] if s.get("kind")=="web" and s.get("label","").startswith("W")]
    official=[s for s in sources if (urlsplit(s.get("url","")).hostname or "").lower() in ("docs.python.org","www.python.org","python.org") and s.get("text") and s.get("retrieved")]
    check(bool(official),
          "Live web returned no usable official source in evidence")
    check(run["evidence"].get("verification",{}).get("synthesis_fallback") is False,"Web answer was a deterministic fallback")
    check("python.org" in run["response"].casefold() and any(s["label"] in re.findall(r"W\d+",run["response"]) for s in official),
          "Qwen4 did not produce a source-grounded web answer")
    check(any(r.get("kind")=="search" and r.get("result") for r in run["evidence"]["tool_receipts"]),
          "Real search receipt missing from tool activity")
    manual=profile.chat("Search the web for Python Software Foundation's official Python datetime documentation, using the configured web search now. Cite an actual returned W-label and its domain.",
                        mode="manual",web_search=True,context=16384,output_tokens=384)
    ms=[s for s in manual["evidence"]["sources"] if s.get("kind")=="web"]
    check(manual["evidence"].get("verification",{}).get("synthesis_fallback") is False,"Manual web answer was a deterministic fallback")
    check(ms and any((urlsplit(s.get("url","")).hostname or "").lower() in ("docs.python.org","www.python.org","python.org")
                     and s["label"] in re.findall(r"W\d+",manual["response"]) for s in ms),
          "Manual search did not produce real cited web results")
    check(profile.rows("SELECT 1 FROM tool_operations WHERE run_id=? AND state='completed'",(manual["id"],)),
          "Manual search had no actual completed operation")
    chat=profile.chat("What is 17 times 19? Answer numerically only.",mode="off")
    check(not chat["evidence"].get("tool_receipts") and not profile.rows("SELECT 1 FROM tool_operations WHERE run_id=?",(chat["id"],)),
          "Chat-only mode unexpectedly used a tool")
    profile.stop()
    status("Qwen4 native web search via private SearXNG, actual excerpts, citations and persisted receipt",start)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--search-port",type=int,required=True)
    p.add_argument("--embed-port",type=int,default=18181)
    p.add_argument("--browser-executable")
    p.add_argument("--stage",choices=("new","regression"),required=True)
    x=p.parse_args()
    check(1024<=x.search_port<=65535 and x.search_port not in (18080,18181),"Search port must be a dedicated loopback service")
    search_url=f"http://127.0.0.1:{x.search_port}"
    embed_url=f"http://127.0.0.1:{x.embed_port}"
    os.umask(0o077)
    with httpx.Client(timeout=10,trust_env=False) as c:
        models=c.get(PROVIDER+"/v1/models").json()["data"]
        check(len(models)==1 and models[0]["id"].replace("\\","/").rsplit("/",1)[-1]==MODEL_FILENAME,"Wrong actual Qwen4 model")
        check(c.get(embed_url+"/health").json().get("model")==EMBED_MODEL,"Wrong embedding model")
    check(Path(LOCK).is_file(),"Existing inference lock is missing")
    with tempfile.TemporaryDirectory(prefix="crew-v0183-acceptance-") as d:
        base=Path(d)
        a=Profile(base/"alpha","alpha");b=Profile(base/"beta","beta")
        w=Profile(base/"search","search",search_url=search_url)
        allowed={};state={}
        try:
            a.start(embed_url);a.settings()
            if x.stage=="new":
                test_episodes(a,b,embed_url,x.browser_executable)
                test_multi_mcp(a,state,allowed)
                test_web(w,embed_url,search_url)
            else:
                test_orion(a,state,x.browser_executable)
                test_conversation_summary(a)
                name,endpoint,tool,prompt=HOSTED[1]
                test_connector(a,name,endpoint,tool,prompt,state,allowed)
                test_schedule_restart(a,state,embed_url,allowed)
                test_persistence(a,state)
                a.verify_read_only(allowed)
                test_isolation(a,b,state,embed_url)
        finally:
            for profile in (w,b,a):profile.stop()
    print("LIVE_V0183_"+x.stage.upper()+"_PASS",flush=True)

if __name__=="__main__":
    try: main()
    except AcceptanceError as e:
        print("LIVE_V0183_FAIL:",e,flush=True);raise SystemExit(1) from None
    except Exception as e:
        print("LIVE_V0183_FAIL:",type(e).__name__,flush=True);raise SystemExit(1) from None
