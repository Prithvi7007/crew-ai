#!/usr/bin/env python3
"""Real release acceptance on an operator's VPS. No mocks, writes to MCP, or prod DB.

From the candidate checkout with its release venv active:
    python scripts/live_release_acceptance.py

Requires the existing Qwen4 Betelgeuse provider at 127.0.0.1:18080, the
operator-provisioned /run/crew-ai-inference/model.lock, the pinned private
embedding service at 127.0.0.1:18181, Playwright 1.62.0 with installed
Chromium (requirements-dev.txt), and outbound HTTPS to the two public
MCP endpoints. Never starts/stops those services, loads production
credentials or modifies a production data directory. Only its own ephemeral
loopback gateways are restarted. Allow several minutes for real inference.
"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from live_evaluation import active as evaluation_active, score, record_run


ROOT = Path(__file__).resolve().parents[1]
PROVIDER = "http://127.0.0.1:18080"
MODEL_FILENAME = "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
MODEL = "qwen4:latest"
LOCK = "/run/crew-ai-inference/model.lock"
EMBED_URL = "http://127.0.0.1:18181"
EMBED_MODEL = "crew-minilm-l6-v2-5f1b8cd-v1"
PROJECT = "personal"
HOSTED = (
    ("DeepWiki", "https://mcp.deepwiki.com/mcp", "read_wiki_structure",
     "Use the DeepWiki read_wiki_structure tool with repoName='openai/openai-python'. "
     "Actually call the connector, rather than answering from prior knowledge. "
     "Briefly name one section from the returned wiki structure and cite its receipt as [M1]."),
    ("Microsoft Learn", "https://learn.microsoft.com/api/mcp", "microsoft_docs_search",
     "Use the Microsoft Learn microsoft_docs_search tool to search for "
     "'Azure Blob Storage access tiers hot cool archive'. Actually call the connector, "
     "then report a concise fact from the retrieved documentation and cite its receipt as [M1]."),
)
TERMINAL = {"completed", "failed", "cancelled", "interrupted", "awaiting_approval"}


class AcceptanceError(Exception):
    """Only messages composed from known test assertions, never raw responses."""


def check(condition, message):
    if not condition:
        raise AcceptanceError(message)


def model_check(condition, message):
    return score(condition, message, check)


def status(label, started):
    print(("EVALUATED " if evaluation_active() else "PASS ") + label + " (" + str(round(time.monotonic()-started, 1)) + "s)", flush=True)


def poll(fetch, predicate, timeout, label):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fetch()
        if predicate(value):
            return value
        time.sleep(.5)
    raise AcceptanceError(label + " timed out")


class Profile:
    def __init__(self, directory, name, search_url=None):
        self.directory = directory
        self.search_url = search_url
        directory.mkdir(mode=0o700)
        self.db_path = directory / "acceptance.sqlite"
        self.user, self.password = "acceptance-" + name, secrets.token_urlsafe(32)
        self.process = None
        self.client = None

    def start(self, embed_url):
        check(self.process is None, "Profile already started")
        # Only a small known-safe environment is inherited. In particular no
        # connector/API tokens, proxy settings, production DB or tracing config.
        env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TZ") if k in os.environ}
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(128)
            listener.set_inheritable(True)
            self.origin = "http://127.0.0.1:" + str(listener.getsockname()[1])
            env.update(
                HOME=str(self.directory), XDG_CONFIG_HOME=str(self.directory),
                TMPDIR=str(self.directory), CREW_AI_DB=str(self.db_path),
                CREW_AI_USER=self.user, CREW_AI_PASSWORD=self.password, CREW_AI_ORIGIN=self.origin,
                CREW_ENGINE="v2", CREW_INFERENCE_PROVIDER="betelgeuse",
                BETELGEUSE_URL=PROVIDER, BETELGEUSE_MODEL_FILENAME=MODEL_FILENAME,
                CREW_ACTIVE_MODEL=MODEL, CREW_AI_INFERENCE_LOCK=LOCK,
                CREW_MEMORY_DEFAULT_MODE="auto", CREW_MEMORY_EMBED_URL=embed_url,
                CREW_MEMORY_EMBED_MODEL=EMBED_MODEL, LANGSMITH_TRACING="false",
                # Bound the scheduled auto-context run to avoid monopolizing the
                # production GPU. Ordinary interactive turns use manual budgets.
                CREW_AUTO_CONTEXT_MAX="8192", CREW_MODEL_IDLE_SECONDS="120",
                CREW_MODEL_TOTAL_SECONDS="240", PYTHONUNBUFFERED="1",
            )
            if self.search_url:
                env["CREW_SEARCH_URL"] = self.search_url
            self.process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app:app", "--fd", str(listener.fileno()),
                 "--no-access-log", "--log-level", "critical", "--timeout-graceful-shutdown", "8"],
                cwd=ROOT, env=env, pass_fds=(listener.fileno(),),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
        self.client = httpx.Client(base_url=self.origin, auth=(self.user, self.password),
                                   headers={"Origin": self.origin}, trust_env=False, timeout=90)
        def ready():
            check(self.process.poll() is None, "Ephemeral gateway exited during startup")
            try:
                return self.client.get("/api/status", timeout=.8)
            except httpx.TransportError:
                return None
        response = poll(ready, lambda r: r is not None and r.status_code == 200, 30,
                        "Ephemeral gateway startup")
        info = response.json()
        check(info.get("provider") == "betelgeuse" and info.get("version") == (ROOT / "VERSION").read_text().strip(),
              "Gateway did not run the candidate with Betelgeuse")
        check(self.call("GET", "/api/models") == [{"name": MODEL, "size": None}],
              "Gateway did not verify the expected single Qwen4 model")
        check(self.call("GET", "/api/engine-v2/status").get("available"),
              "Engine V2 unavailable in candidate")
        check(self.db_path.is_file(), "Ephemeral database was not created")

    def stop(self):
        if self.client:
            self.client.close()
            self.client = None
        if self.process:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
            self.process = None

    def call(self, method, endpoint, body=None, *, expected=200):
        response = self.client.request(method, endpoint, **({"json": body} if body is not None else {}))
        check(response.status_code == expected, f"{method} {endpoint.split('?')[0]} HTTP {response.status_code}, expected {expected}")
        return response.json() if response.content else None

    def rows(self, sql, parameters=()):
        # Read-only connection to this profile's own DB, never alter scheduling,
        # memory state, connector grants or dispatch receipts.
        check(self.db_path.is_file(), "Missing ephemeral SQLite database")
        with closing(sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(sql, parameters)]

    def settings(self, project=PROJECT, memory="auto"):
        self.call("PATCH", "/api/projects/" + project,
                  {"settings": {"memory_mode": memory, "plugins": []}})

    def wait_run(self, run_id, project=PROJECT, *, allow_pending=False):
        endpoint = f"/api/runs/{run_id}?project_id={project}&compact=true"
        run = poll(lambda: self.call("GET", endpoint), lambda r: r["state"] in TERMINAL,
                   290, "Durable analysis run")
        if allow_pending and run["state"] == "awaiting_approval":
            return run
        check(run["state"] == "completed", "Unexpected durable run state: " + run["state"])
        check(run.get("workflow") == "langgraph-v2" and run.get("model") == MODEL,
              "Run did not use Engine V2 and the selected Qwen4 model")
        check(run.get("metrics", {}).get("tokens", 0) > 0 and run.get("response", "").strip(),
              "Run missing real model completion metrics or answer")
        check(not run.get("unknown_tool_outcome"), "Run has an unknown tool dispatch outcome")
        record_run(run)
        return run

    def chat(self, prompt, *, conversation=None, project=PROJECT, mode="off", allow_pending=False,
             context=8192, output_tokens=512, web_search=False):
        body = {"request_key": uuid4().hex, "chat": {
            "model": MODEL, "content": prompt, "project_id": project,
            "execution_engine": "v2", "tool_mode": mode, "context": context, "web_search": web_search,
            "output_tokens": output_tokens, "context_mode": "summary", "think": False,
            "generation_mode": "manual",
        }}
        if conversation:
            body["chat"]["conversation_id"] = conversation
        queued = self.call("POST", "/api/runs", body)
        check(queued["plan"]["engine"] == "v2", "Run did not freeze V2")
        return self.wait_run(queued["id"], project, allow_pending=allow_pending)

    def settle_capture(self, run):
        cid, rid = run["conversation_id"], run["id"]
        memory = run.get("evidence", {}).get("memory", {})
        check(memory.get("mode") == "auto", "Automatic memory was not enabled")
        if memory.get("capture_status") in ("queued", "running"):
            ref = memory.get("capture_ref", {})
            check(ref.get("conversation_id") == cid and isinstance(ref.get("message_id"), int),
                  "Deferred capture did not provide its durable reference")
            path = f"/api/conversation-memory/{cid}/captures/{ref['message_id']}?project_id=personal"
            memory = poll(lambda: self.call("GET", path),
                          lambda m: m.get("capture_status") not in ("queued", "running"),
                          110, "Automatic memory capture")
        check(memory.get("capture_status") != "failed", "Automatic capture failed")
        return memory

    def memory_items(self):
        return self.call("GET", "/api/memory?project_id=personal&limit=100")["items"]

    def verify_read_only(self, allowed):
        # Compare the durable source-of-truth receipt against the only permitted
        # explicitly reviewed public read operations. A completed error result
        # does not count as success, and an unknown dispatch fails this gate.
        check(not self.rows("SELECT 1 FROM mcp_write_proposals"), "Unexpected legacy MCP write proposal")
        rows = self.rows("SELECT * FROM tool_operations")
        approvals = self.rows("SELECT * FROM engine_v2_approvals")
        for approval in approvals:
            identity = (approval["server_id"], approval["tool_name"])
            permitted = allowed.get(identity, {})
            check(permitted.get("risk") == "approval_required"
                  and (json.loads(approval["arguments"]) in permitted["argument_options"]
                       if "argument_options" in permitted else permitted.get("arguments") == json.loads(approval["arguments"]))
                  and approval["state"] == "completed",
                  "Unexpected, unapproved or incomplete approval-bound operation")
            check(any(row["run_id"] == approval["run_id"] and row["operation"] == approval["operation_id"]
                      and row["state"] == "completed" for row in rows),
                  "Exact read approval lacks a completed durable dispatch receipt")
        for row in rows:
            check(row["state"] == "completed", "Unknown or incomplete external operation")
            receipt = json.loads(row["result_json"])
            identity = (receipt.get("server_id"), receipt.get("tool_name"))
            permitted = allowed.get(identity, {})
            check(receipt.get("kind") == "mcp" and identity in allowed
                  and receipt.get("risk") == permitted.get("risk"),
                  "Unexpected dispatch or non-read permission")
            if permitted.get("risk") == "approval_required":
                check(any(approval["run_id"] == row["run_id"] and approval["operation_id"] == row["operation"]
                          for approval in approvals), "Approval-bound read dispatched without its exact approval")
        grants = self.rows("SELECT server_id,tool_name,risk,active FROM engine_v2_grants")
        check(all((g["server_id"], g["tool_name"]) in allowed and
                  g["risk"] == allowed[(g["server_id"], g["tool_name"])]["risk"] for g in grants),
              "Unexpected write or unrestricted connector grant")
        return rows


def has_amount(text, value):
    return re.search(r"(?<!\d)" + str(value) + r"(?!\d)", text.replace(",", "")) is not None


def has_date(text, month, day):
    value = text.casefold()
    short = month[:3]
    alternatives = (month + r"\s+" + str(day) + r"(?:st|nd|rd|th)?", short + r"\.?\s+" + str(day),
                    str(day) + r"(?:st|nd|rd|th)?\s+" + month,
                    str(day) + r"\s+" + short + r"\.?",
                    r"0?" + ("2" if month == "february" else "3") + r"[-/]0?" + str(day))
    return bool(re.search(r"(?:" + "|".join(alternatives) + r")(?!\d)", value))


def assert_orion(text, *, revised):
    model_check("sarah" in text.casefold(), "Missing project manager Sarah")
    model_check(has_amount(text, 5400 if revised else 4500), "Incorrect or missing Orion budget")
    model_check(has_date(text, "march" if revised else "february", 1 if revised else 15),
          "Incorrect or missing Orion deadline")


def semantic_orion(profile, prompt, *, manager_only=False):
    fresh = profile.chat(prompt)
    if manager_only:
        model_check("sarah" in fresh["response"].casefold(),
              "Low-overlap semantic query did not recall Sarah")
    else:
        assert_orion(fresh["response"], revised=True)
        model_check(not has_amount(fresh["response"], 4500) and not has_date(fresh["response"], "february", 15),
              "Fresh recall included superseded Orion values")
    mem = fresh.get("evidence", {}).get("memory", {})
    retrieval = mem.get("retrieval", {})
    check(retrieval.get("method") == "semantic" and retrieval.get("model") == EMBED_MODEL
          and retrieval.get("indexed", 0) > 0 and retrieval.get("selected", 0) > 0,
          "Actual semantic-only retrieval did not occur (keyword or hybrid fallback does not pass)")
    used = mem.get("used") or []
    check(bool(used), "Semantic evidence did not identify recalled notes")
    if manager_only:
        check("orion" not in prompt.casefold() and "manager" not in prompt.casefold(),
              "Semantic-only query leaked exact entity or field keywords")
        sarah_notes = [n for n in used if "sarah" in n.get("text", "").casefold()]
        check(bool(sarah_notes), "Sarah answer lacks an actual selected semantic note")
        query_terms = {"responsible", "overseeing", "initiative"}
        check(any(not query_terms.intersection(re.findall(r"\w+", (n.get("key", "") + " "
                  + n.get("text", "")).casefold().replace("_", " "))) for n in sarah_notes),
              "Low-overlap Sarah query did not select a note without shared substantive keywords")
    check(not mem.get("historical_receipts"), "Fresh-chat recall used prior conversation receipts")
    check(fresh["request"].get("conversation_id") is None, "Recall was not a fresh conversation")
    profile.settle_capture(fresh)
    return fresh


def browser_orion(profile, state, executable):
    """Exercise actual browser HTML, JS, requests and real model. No route mocks."""
    from playwright.sync_api import sync_playwright, expect

    prompts = (
        "I'm planning a project called Project Orion. Its budget is $4,500, its deadline is February 15, and Sarah is the project manager.",
        "Create a brief project summary using the information I just provided.",
        "Actually, increase the budget by 20% and move the deadline to March 1. Who's managing the project now?",
    )
    runs, cid = [], None
    with sync_playwright() as playwright:
        options = {"headless": True}
        if executable:
            options["executable_path"] = executable
        browser = playwright.chromium.launch(**options)
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 900},
                http_credentials={"username": profile.user, "password": profile.password, "origin": profile.origin},
                service_workers="block")
            # Browser's only accessible origin is our actual live loopback
            # server. Continue real HTTP requests; never synthesize responses.
            def local_only(route):
                u = urlsplit(route.request.url)
                if u.scheme + "://" + u.netloc == profile.origin:
                    route.continue_()
                else:
                    route.abort()
            context.route("**/*", local_only)
            page = context.new_page()
            page.set_default_timeout(20000)
            errors = []
            page.on("pageerror", lambda error: errors.append(type(error).__name__))
            page.goto(profile.origin + "/", wait_until="domcontentloaded")
            check(page.evaluate('window.isSecureContext && typeof crypto.randomUUID === "function"'),
                  "Browser lacks secure local context")
            expect(page.locator("#engine-status")).to_have_text("Engine V2")
            expect(page.locator("#send")).to_be_enabled()
            page.locator("#model").select_option(MODEL)
            settings = page.locator("#generation-settings > summary")
            settings.click()
            page.locator("#generation-mode").select_option("manual")
            page.locator("#context").select_option("8192")
            page.locator("#output-tokens").fill("512")
            page.locator("#think").uncheck()
            settings.click()
            tools = page.locator("#tool-menu > summary")
            tools.click()
            page.locator("#tool-mode").select_option("off")
            tools.click()
            for i, prompt in enumerate(prompts):
                expect(page.locator("#send")).to_be_enabled()
                page.locator("#prompt").fill(prompt)
                with page.expect_response(lambda r: r.url == profile.origin + "/api/runs"
                                          and r.request.method == "POST", timeout=100000) as submitted:
                    page.locator("#send").click()
                response = submitted.value
                check(response.ok, "Browser durable chat submission failed")
                request = response.request.post_data_json["chat"]
                queued = response.json()
                check(request["content"] == prompt and request["execution_engine"] == "v2"
                      and request["generation_mode"] == "manual" and request["tool_mode"] == "off"
                      and request["conversation_id"] == cid and queued["chat_view"],
                      "Actual ordinary UI run did not submit exact prompt and selected conversation")
                plan = queued["plan"]
                check(plan["engine"] == "v2" and plan["memory_mode"] == "auto"
                      and len(plan["history"]) == i * 2
                      and (plan["history_through"] > 0 if i else plan["history_through"] == 0),
                      "Browser request froze incorrect conversation history or memory policy")
                # The submission has been observed, and we wait for the actual
                # UI to load the committed conversation (not a stale prior status).
                # Locator assertions poll DOM text without CSP-blocked eval.
                expect(page.locator("#status")).to_have_text(
                    re.compile(r"^(Saved to history|failed|cancelled|interrupted|Waiting for your approval)"),
                    timeout=300000)
                expect(page.locator("#status")).to_have_text("Saved to history", timeout=10000)
                expect(page.locator("#send")).to_be_enabled()
                expect(page.locator(".turn.user .body")).to_have_count(i + 1)
                expect(page.locator(".turn.assistant .body")).to_have_count(i + 1)
                run = profile.wait_run(queued["id"])
                if cid is None:
                    cid = run["conversation_id"]
                    state["orion_cid"] = cid
                    state["orion_run"] = run["id"]
                check(run["conversation_id"] == cid
                      and page.evaluate("globalThis.CrewChatUI.cid()") == cid,
                      "Committed ordinary browser chat lost its conversation identifier")
                profile.settle_capture(run)
                runs.append(run)
                if i == 1:
                    # Turn one to two is a same-page follow-up; turn three
                    # must survive an actual reload of the restored chat.
                    page.reload(wait_until="domcontentloaded")
                    expect(page.locator("#send")).to_be_enabled()
                    poll(lambda: page.evaluate("globalThis.CrewChatUI?.cid()"),
                         lambda selected: selected == cid, 20, "Restored browser conversation")
                    expect(page.locator(".turn.user .body")).to_have_count(2)
                    expect(page.locator(".turn.assistant .body")).to_have_count(2)
                    # Generation settings are controls rather than the chat
                    # history itself; reapply the test's bounded model budget.
                    settings.click()
                    page.locator("#generation-mode").select_option("manual")
                    page.locator("#context").select_option("8192")
                    page.locator("#output-tokens").fill("512")
                    page.locator("#think").uncheck()
                    settings.click()
                    tools.click()
                    page.locator("#tool-mode").select_option("off")
                    tools.click()
                    print("PASS actual browser reload restored the selected Orion conversation", flush=True)
            check(not errors, "Actual browser emitted JavaScript errors")
        finally:
            browser.close()
    return runs


def test_orion(profile, state, executable):
    start = time.monotonic()
    first, second, third = browser_orion(profile, state, executable)
    cid = first["conversation_id"]
    check(cid == second["conversation_id"] == third["conversation_id"], "Orion follow-ups changed chat")
    assert_orion(second["response"], revised=False)
    assert_orion(third["response"], revised=True)
    conv = profile.call("GET", f"/api/conversations/{cid}?project_id=personal")
    check(len(conv.get("messages", [])) == 6, "Orion chat did not persist all three turns")
    items = profile.memory_items()
    check(bool(items), "Automatic memory did not persist any project facts")
    status("actual Chromium ordinary-chat exact Orion prompts and frozen history continuity", start)
    start = time.monotonic()
    paraphrase = semantic_orion(profile, "Who is responsible for overseeing the initiative?", manager_only=True)
    check(paraphrase["conversation_id"] != cid, "Low-overlap semantic paraphrase reused Orion conversation")
    state["paraphrase_run"] = paraphrase["id"]
    status("low-overlap semantic-only Sarah recall from actual semantic selected note", start)
    start = time.monotonic()
    fresh = semantic_orion(profile, "Orion: who is leading it, what can we spend, and when is it due?")
    check(fresh["conversation_id"] not in (cid, paraphrase["conversation_id"]),
          "Full semantic query reused prior conversation")
    state["recall_run"] = fresh["id"]
    vectors = profile.rows("SELECT memory_id,model,version,dimensions,length(vector) AS bytes FROM project_memory_vectors")
    check(vectors and all(r["dimensions"] > 0 and r["bytes"] == r["dimensions"] * 4 for r in vectors),
          "Real semantic vectors were not persisted")
    state["vectors"] = vectors
    status("fresh-chat semantic recall of all revised facts backed by persisted vectors", start)


def test_conversation_summary(profile):
    """Prove generated conversation summary continuity without project recall."""
    start = time.monotonic()
    project = profile.call("POST", "/api/projects", {"name": "Conversation summary acceptance"})["id"]
    profile.settings(project, "off")
    fact = "CEDAR-MINT-7319"
    first = profile.chat(
        "For this fictional calibration exercise, the inspection reference is " + fact +
        ". Please acknowledge the information in a short reply.",
        project=project, context=8192, output_tokens=256)
    cid = first["conversation_id"]
    # One actual large synthetic user turn is too large for the final context.
    # It also exceeds the summary model's byte budget, so the summarizer
    # processes the complete earlier fact, stops before the oversized filler,
    # and doesn't need to reproduce any synthetic padding.
    padding = "This inert sample line exists only to exercise bounded transcript compaction. "
    filler = "Acknowledge this synthetic padding in one short reply. No facts to retain. " + padding * 95
    check(6500 < len(filler.encode()) < 12000, "Summary test padding budget is invalid")
    second = profile.chat(filler, project=project, conversation=cid, context=8192, output_tokens=256)
    check(second["conversation_id"] == cid, "Summary test did not retain its conversation")
    earlier = profile.rows("SELECT id,role FROM messages WHERE conversation_id=? ORDER BY id", (cid,))
    check(len(earlier) == 4 and earlier[1]["role"] == "assistant", "Summary test source turns missing")
    final = profile.chat("What was the inspection reference from the earlier calibration exercise? Reply with the exact reference.",
                         project=project, conversation=cid, context=2048, output_tokens=256)
    check(final["conversation_id"] == cid and final["request"]["context"] == 2048,
          "Summary follow-up did not use its smaller real context")
    mem = final["evidence"].get("memory", {})
    allocation = final["evidence"].get("context", {})
    summary = mem.get("summary") or {}
    check(mem.get("mode") == "off" and not mem.get("used") and mem.get("retrieval", {}).get("method") == "disabled",
          "Summary was not isolated from project memory")
    check(allocation.get("omitted_messages", 0) >= 4 and allocation.get("history_bytes") == 0,
          "Earlier synthetic fact could still be present in verbatim history")
    check(summary.get("generated_this_turn") is True and summary.get("source_policy") == "user-statements-v1"
          and summary.get("model") == MODEL and summary.get("through_message_id") == earlier[1]["id"],
          "Real source-grounded conversation summary was not generated from the omitted complete earlier turn")
    check(summary.get("generation_metrics", {}).get("eval_count", 0) > 0,
          "Conversation summary lacks actual model generation metrics")
    model_check(fact in summary.get("summary", "") and fact in final["response"],
          "Real generated conversation summary did not carry the earlier unique inspection reference into the answer")
    persisted = profile.call("GET", f"/api/conversation-memory/{cid}?project_id={project}")
    check(persisted.get("summary") == summary["summary"] and persisted.get("through_message_id") == earlier[1]["id"],
          "Automatically generated summary did not persist with its source coverage")
    check(not profile.call("GET", "/api/memory?project_id=" + project)["items"],
          "Project memory was unexpectedly saved during isolated summary test")
    status("actual Qwen4 automatic summary of omitted history and answer continuity with project memory off", start)


def test_connector(profile, name, endpoint, tool_name, prompt, state, allowed):
    start = time.monotonic()
    # One publicly documented, semantically read-only tool per connector.
    # DeepWiki can omit readOnlyHint; honor the conservative approval-required
    # classification and approve only the exact known public repository read.
    # No credential or mutation tool is ever granted.
    connector = profile.call("POST", "/api/mcp/direct", {"endpoint": endpoint, "token": ""})
    sid = connector["id"]
    state.setdefault("connector_ids", []).append(sid)
    cat = profile.call("GET", "/api/engine-v2/catalog?project_id=personal")
    matching = [t for t in cat["tools"] if t["server_id"] == sid and t["tool_name"] == tool_name]
    check(len(matching) == 1, name + " expected real tool not discovered")
    tool = matching[0]
    risk = tool["risk"]
    check(tool["status"] == "unreviewed" and
          (risk == "read" or (name == "DeepWiki" and risk == "approval_required")),
          name + " expected known unreviewed read tool")
    args = None
    if risk == "approval_required":
        check(tool_name == "read_wiki_structure", "Only DeepWiki wiki structure may require read approval")
        check("repoName" in tool["input_schema"].get("properties", {}), "DeepWiki schema changed")
        args = {"repoName": "openai/openai-python"}
        prop = tool["input_schema"]["properties"]["repoName"]
        if prop.get("type") == "array":
            args["repoName"] = ["openai/openai-python"]
        prompt = ("Invoke the DeepWiki read_wiki_structure tool now with exactly "
                  + json.dumps(args) + ". The gateway handles exact operation approval; "
                  "do not answer without calling the tool. After it returns, briefly name one "
                  "section from the returned wiki structure and cite its receipt as [M1].")
    profile.call("POST", "/api/engine-v2/review", {
        "project_id": PROJECT, "server_id": sid, "tool_name": tool_name,
        "schema_digest": tool["schema_digest"], "connector_revision": tool["connector_revision"],
        "expected_risk": risk, "expected_revision": tool["grant_revision"], "action": "review",
    })
    allowed[(sid, tool_name)] = {"risk": risk, "arguments": args}
    run = profile.chat(prompt, mode="auto", allow_pending=risk == "approval_required")
    if risk == "approval_required":
        if not model_check(run["state"] == "awaiting_approval", "DeepWiki model did not request the approval-bound read"):
            profile.verify_read_only(allowed)
            return
        rid = run["id"]
        rows = profile.call("GET", f"/api/engine-v2/approvals?project_id=personal&run_id={rid}")["approvals"]
        check(len(rows) == 1, "DeepWiki expected exactly one approval")
        row = rows[0]
        check(row["state"] == "pending" and row["server_id"] == sid and row["tool_name"] == tool_name
              and row["arguments"] == args, "Refusing unexpected or non-read MCP approval arguments")
        check(not profile.rows("SELECT 1 FROM tool_operations WHERE run_id=? AND operation=?", (rid,row["operation_id"])),
              "Approval-bound read dispatched before decision")
        profile.call("POST", f"/api/engine-v2/approvals/{rid}/{row['operation_id']}/decision",
                     {"project_id": PROJECT, "digest": row["digest"], "approved": True})
        run = profile.wait_run(rid)
    rows = profile.verify_read_only(allowed)
    entries = [json.loads(r["result_json"]) for r in rows if r["run_id"] == run["id"]]
    actual = [r for r in entries if r["server_id"] == sid and r["tool_name"] == tool_name
              and r["result"].get("isError") is False
              and (r["result"].get("content") or r["result"].get("structuredContent"))]
    if not model_check(actual, name + " successful actual MCP ledger receipt missing"):
        # verify_read_only already checked every actual operation and grant.
        # Preserve a real run for the independent persistence/isolation checks.
        state.setdefault("connector_runs", []).append(run["id"])
        profile.settle_capture(run)
        return
    evidence = run["evidence"].get("tool_receipts", [])
    check(any(e.get("server_id") == sid and e.get("tool_name") == tool_name
              and e.get("status") == ("returned" if risk == "read" else "provider_acknowledged") and e.get("risk") == risk
              and e.get("result") == actual[0]["result"] for e in evidence),
          name + " real receipt missing from run evidence")
    model_check(any("[M" in run["response"] or "M"+str(i) in run["response"] for i in range(1, 6)),
          name + " answer missing connector evidence citation")
    if name == "Microsoft Learn":
        state["microsoft_read"] = sid
    profile.settle_capture(run)
    state.setdefault("connector_runs", []).append(run["id"])
    status(name + " live model-selected reviewed read, durable and visible receipt", start)


def test_schedule_restart(profile, state, embed_url, allowed):
    start = time.monotonic()
    # Use a fresh project and re-review only the already verified Microsoft
    # Learn read tool. A failed live connector stage must not prevent testing
    # the scheduler's actual model execution, so fall back only to arithmetic
    # (the separate hosted MCP failure remains a failing release gate).
    # Do not modify due times or replace the scheduler clock or worker.
    task_project = profile.call("POST", "/api/projects", {"name": "Scheduled acceptance"})["id"]
    profile.settings(task_project, "off")
    ms_sid = state.get("microsoft_read")
    ms_tool = "microsoft_docs_search"
    prompt = "Calculate 17 times 19. Respond with only the numerical result."
    if ms_sid:
        cat = profile.call("GET", "/api/engine-v2/catalog?project_id=" + task_project)
        matches = [t for t in cat["tools"] if t["server_id"] == ms_sid and t["tool_name"] == ms_tool]
        check(len(matches) == 1 and matches[0]["risk"] == "read"
              and matches[0]["status"] == "unreviewed", "Scheduled project read isolation failed")
        tool = matches[0]
        profile.call("POST", "/api/engine-v2/review", {"project_id": task_project,
            "server_id": ms_sid, "tool_name": ms_tool, "schema_digest": tool["schema_digest"],
            "connector_revision": tool["connector_revision"], "expected_risk": "read",
            "expected_revision": tool["grant_revision"], "action": "review"})
        prompt = ("Use the Microsoft Learn microsoft_docs_search tool to search for "
                  "'Azure Blob Storage access tiers hot cool archive'. Actually call the "
                  "reviewed tool and give one returned documentation fact with receipt [M1]. "
                  "Also calculate 17 times 19 and state the numerical result.")
    else:
        print("INFO Microsoft Learn did not produce a verified read; scheduled test will use actual arithmetic inference", flush=True)
    # At least 18 seconds before the next wall-clock minute; if too close,
    # select the following minute to ensure a genuine process restart.
    now = datetime.now(timezone.utc)
    due = (now + timedelta(seconds=18)).replace(second=0, microsecond=0) + timedelta(minutes=1)
    task = profile.call("POST", "/api/tasks", {
        "project_id": task_project, "title": "Qwen4 scheduled acceptance",
        "prompt": prompt,
        "model": MODEL, "schedule": {"kind": "once", "timezone": "UTC",
            "date": due.date().isoformat(), "time": due.strftime("%H:%M")},
    }, expected=201)
    task_id = task["id"]
    state["task_project"], state["task_id"] = task_project, task_id
    check(task["next_run_at"] == due.timestamp() and task["last_run"] is None,
          "Task did not save its actual future due time")
    check(not profile.call("GET", f"/api/tasks/{task_id}/runs?project_id={task_project}")["runs"],
          "Task ran before schedule")
    old_pid = profile.process.pid
    profile.stop()
    profile.start(embed_url)
    check(profile.process.pid != old_pid, "Gateway process did not restart")
    restored = profile.call("GET", "/api/tasks?project_id=" + task_project)["tasks"]
    check(len(restored) == 1 and restored[0]["id"] == task_id and restored[0]["next_run_at"] == task["next_run_at"],
          "Schedule was not persisted through actual process restart")
    check(time.time() < due.timestamp(), "Restart missed due moment; no before-due persistence verified")
    history_path = f"/api/tasks/{task_id}/runs?project_id={task_project}"
    occurrence = poll(lambda: profile.call("GET", history_path)["runs"],
                      lambda rows: bool(rows) and rows[0].get("status") in TERMINAL,
                      max(0, due.timestamp() - time.time()) + 320, "Scheduled real inference")
    check(len(occurrence) == 1 and occurrence[0]["status"] == "completed" and occurrence[0]["due_at"] == due.timestamp(),
          "Scheduled run did not complete exactly one due occurrence")
    run = profile.wait_run(occurrence[0]["analysis_run_id"], task_project)
    check(run["created"] >= task["next_run_at"], "Scheduled task ran early")
    model_check(has_amount(run["response"], 323), "Scheduled Qwen4 response missing expected arithmetic result")
    if ms_sid:
        rows = profile.verify_read_only(allowed)
        entries = [json.loads(row["result_json"]) for row in rows if row["run_id"] == run["id"]]
        actual = [r for r in entries if r["server_id"] == ms_sid and r["tool_name"] == ms_tool
                  and r["risk"] == "read" and r["result"].get("isError") is False
                  and (r["result"].get("content") or r["result"].get("structuredContent"))]
        if model_check(actual, "Scheduled task missing actual successful Microsoft Learn read receipt"):
            check(any(e.get("server_id") == ms_sid and e.get("tool_name") == ms_tool
                      and e.get("risk") == "read" and e.get("status") == "returned"
                      and e.get("result") == actual[0]["result"]
                      for e in run["evidence"].get("tool_receipts", [])),
                  "Scheduled run evidence did not include actual live Microsoft Learn receipt")
    else:
        check(not run["evidence"].get("tool_receipts"), "Scheduled task unexpectedly dispatched a tool")
    state["task_run"] = run["id"]
    # A second independent process replacement proves both the completed
    # occurrence and run persist and no replay is scheduled.
    profile.stop()
    profile.start(embed_url)
    # Give the real 2-second scheduler worker a chance to observe the
    # persisted completed occurrence before checking for accidental replay.
    time.sleep(2.5)
    history = profile.call("GET", history_path)["runs"]
    check(profile.call("GET", "/api/tasks?project_id=" + task_project)["tasks"][0]["next_run_at"] is None,
          "Completed one-off task retained a replayable schedule cursor")
    check(len(history) == 1 and history[0]["analysis_run_id"] == run["id"]
          and history[0]["status"] == "completed", "Completed schedule did not persist")
    check(profile.wait_run(run["id"], task_project)["response"] == run["response"],
          "Scheduled result changed after restart")
    if ms_sid and (not evaluation_active() or actual):
        check(profile.rows("SELECT 1 FROM tool_operations WHERE run_id=? AND state='completed'", (run["id"],)),
              "Scheduled live read receipt lost across gateway restart")
    status("real scheduled Qwen4 completion" + (" with Microsoft Learn read receipt" if ms_sid else "")
           + " and no replay across two gateway restarts", start)


def test_persistence(profile, state):
    start = time.monotonic()
    check("orion_cid" in state and "vectors" in state, "Orion prerequisite did not produce persistent memory")
    check(profile.call("GET", f"/api/conversations/{state['orion_cid']}?project_id=personal")["messages"],
          "Original chat lost on restart")
    vectors = profile.rows("SELECT memory_id,model,version,dimensions,length(vector) AS bytes FROM project_memory_vectors")
    check(all(row in vectors for row in state["vectors"]), "Indexed semantic vectors lost across restart")
    fresh = semantic_orion(profile, "What spending allowance, completion target and responsible person have we agreed for Project Orion? Only current values.")
    check(fresh["conversation_id"] != state["orion_cid"], "Post-restart recall was not a new chat")
    status("real semantic recall continues after actual gateway restarts", start)


def test_isolation(a, b, state, embed_url):
    start = time.monotonic()
    b.start(embed_url)
    b.settings()
    # Independent DB directories and auth credentials, same actual inference
    # lock. Nothing copied between profiles; connector files also profile-local.
    check(a.db_path != b.db_path and a.db_path.parent != b.db_path.parent, "Profile DB paths overlap")
    check(a.client.get("/api/memory", auth=(b.user, b.password)).status_code == 401
          and b.client.get("/api/memory", auth=(a.user, a.password)).status_code == 401,
          "Other profile credentials accepted")
    check(not b.memory_items(), "Other profile's memory appeared in fresh profile")
    check(b.call("GET", "/api/conversations?project_id=personal") == [], "Other profile's chats leaked")
    check(b.call("GET", "/api/mcp/direct") == [], "Other profile's MCP connectors leaked")
    check(b.call("GET", "/api/engine-v2/catalog?project_id=personal")["tools"] == [],
          "Other profile's reviewed MCP grants leaked")
    check(b.call("GET", "/api/tasks?project_id=personal")["tasks"] == [], "Other profile's scheduled tasks leaked")
    check(b.call("GET", "/api/runs?project_id=personal") == [], "Other profile's activity runs leaked")
    if "orion_cid" in state:
        b.call("GET", f"/api/conversations/{state['orion_cid']}?project_id=personal", expected=404)
        b.call("GET", f"/api/runs/{state['orion_run']}?project_id=personal", expected=404)
    if "task_id" in state:
        b.call("GET", f"/api/tasks/{state['task_id']}/runs?project_id={state['task_project']}", expected=404)
    for rid in state.get("connector_runs", []):
        b.call("GET", f"/api/runs/{rid}?project_id=personal", expected=404)
    other = b.chat("What budget, deadline and manager have I already told you for Project Orion? If unknown, say that.")
    check(not other["evidence"].get("memory", {}).get("used"), "Fresh profile used another user's project facts")
    check(not has_amount(other["response"], 5400) and not has_amount(other["response"], 4500)
          and "sarah" not in other["response"].casefold(),
          "Fresh profile model answer contained isolated Orion facts")
    check(not b.rows("SELECT 1 FROM project_memory_vectors"), "Private profile inherited another user's embeddings")
    b.verify_read_only({})
    status("independent accounts, chats, memories, vectors, tasks and connector isolation", start)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-executable", help="Optional installed Chromium executable; otherwise Playwright pinned Chromium")
    parser.add_argument("--embed-port", type=int, default=18181,
                        help="Operator-provisioned private local embedding-service port (default 18181)")
    args = parser.parse_args()
    check(1 <= args.embed_port <= 65535 and args.embed_port != 18080, "Invalid private embedding port")
    embed_url = "http://127.0.0.1:" + str(args.embed_port)
    os.umask(0o077)
    started = time.monotonic()
    with httpx.Client(timeout=10, trust_env=False) as client:
        response = client.get(PROVIDER + "/v1/models")
        check(response.status_code == 200, "Actual Betelgeuse provider unavailable")
        models = response.json()["data"]
        check(len(models) == 1 and models[0]["id"].replace("\\", "/").rsplit("/", 1)[-1] == MODEL_FILENAME,
              "Actual provider did not expose the exact expected resident Qwen4")
    check(Path(LOCK).is_file(), "Required shared model lock is absent; do not create or replace it")
    status("exact actual Qwen4 resident model identity and existing global inference lock", started)
    failures, state, allowed = [], {}, {}
    with tempfile.TemporaryDirectory(prefix="crew-live-release-") as scratch:
        a, b = Profile(Path(scratch) / "alpha", "alpha"), Profile(Path(scratch) / "beta", "beta")
        def stage(name, action):
            print("RUN " + name, flush=True)
            try:
                action()
            except AcceptanceError as exc:
                failures.append(name)
                print("FAIL " + name + ": " + str(exc), flush=True)
            except Exception as exc:
                failures.append(name)
                # Avoid raw upstream response bodies, URLs, auth or exception
                # tracebacks. Only the exception type is safe for shared logs.
                print("FAIL " + name + ": " + type(exc).__name__, flush=True)
        try:
            a.start(embed_url)
            a.settings()
            stage("Orion exact prompts and real semantic memory", lambda: test_orion(a, state, args.browser_executable))
            stage("automatic conversation summary", lambda: test_conversation_summary(a))
            for name, endpoint, tool_name, prompt in HOSTED:
                stage(name + " hosted MCP", lambda: test_connector(a, name, endpoint, tool_name, prompt, state, allowed))
            stage("scheduled completion and restart", lambda: test_schedule_restart(a, state, embed_url, allowed))
            stage("post-restart memory persistence", lambda: test_persistence(a, state))
            stage("no connector write dispatch", lambda: a.verify_read_only(allowed))
            stage("independent account isolation", lambda: test_isolation(a, b, state, embed_url))
        finally:
            b.stop()
            a.stop()
    elapsed = round(time.monotonic()-started, 1)
    print("LIVE_RELEASE_ACCEPTANCE " + ("FAIL" if failures else "PASS")
          + " stages_failed=" + str(len(failures)) + " elapsed_s=" + str(elapsed), flush=True)
    return int(bool(failures))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AcceptanceError as exc:
        print("LIVE_RELEASE_ACCEPTANCE FAIL: " + str(exc), flush=True)
        raise SystemExit(1) from None
    except Exception as exc:
        print("LIVE_RELEASE_ACCEPTANCE FAIL: " + type(exc).__name__, flush=True)
        raise SystemExit(1) from None
