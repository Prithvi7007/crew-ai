"""Browser regression test using in-memory API fixtures, never real endpoints."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://workspace.test"
DIGEST = "a" * 64


@pytest.mark.browser
@pytest.mark.parametrize("width", [390, 1440])
def test_simple_workspace_review_and_tasks(width):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright, expect

    # The fixture exercises actual static assets; API state is synthetic.
    # During isolated overlay development only, unchanged assets may be loaded
    # from the pinned baseline directory. In the repository no fallback is needed.
    static = ROOT / "static"
    fallback = Path(os.environ.get("CREW_UI_BASE_ASSETS", str(static)))
    project = {"id": "personal", "name": "Personal", "instructions": "",
               "settings": {"plugins": [], "context": 8192, "output_tokens": 1024,
                            "think": False, "file_ids": [], "context_mode": "summary",
                            "memory_mode": "auto", "model": "test-model"}}
    model = {"name": "test-model", "size": 100}
    remote = {"id": "direct-1111111111111111", "name": "Example Maps",
              "endpoint": "https://example.test/mcp", "transport": "streamable_http",
              "tools": []}
    row = {"server_id": remote["id"], "tool_name": "lookup", "schema_digest": DIGEST,
           "connector_revision": "connection-revision", "grant_revision": None, "risk": "approval_required",
           "description": "Look up a fixture.", "status": "unreviewed",
           "input_schema": {"type": "object", "properties": {"value": {"type": "string"}}}}
    approval = {"project_id": "personal", "server_id": remote["id"], "tool_name": row["tool_name"],
                "run_state": "awaiting_approval", "run_id": "test-run", "operation_id": "test-operation",
                "state": "pending", "digest": DIGEST, "arguments_digest": DIGEST, "schema_digest": DIGEST,
                "connector_revision": row["connector_revision"], "grant_revision": "grant",
                "arguments_json": '{"value":"exact fixture"}'}
    tasks = []
    operations = []
    errors = []

    def fixture(route):
        parsed = urlsplit(route.request.url)
        if parsed.scheme != "https" or parsed.netloc != "workspace.test":
            return route.abort()
        path, method = parsed.path, route.request.method
        body = route.request.post_data_json if method in {"POST", "PATCH"} and route.request.post_data else {}
        if path == "/" or path.startswith("/assets/"):
            filename = "index.html" if path == "/" else path.removeprefix("/assets/")
            source = static / filename
            if not source.is_file():
                source = fallback / filename
            if not source.is_file():
                return route.abort()
            mime = {".html": "text/html", ".js": "application/javascript", ".css": "text/css", ".svg": "image/svg+xml"}[source.suffix]
            return route.fulfill(status=200, content_type=mime, body=source.read_text())
        routes = {
            "/api/status": {"version": "test", "revision": "browser", "provider": "ollama", "maximum_context": 8192},
            "/api/models": [model], "/api/projects": [project], "/api/conversations": [],
            "/api/capabilities": {"upload_bytes": 1048576, "search": False, "python": False},
            "/api/files": [], "/api/runs": [], "/api/plugins": [],
            "/api/github/status": {"configured": False}, "/api/mcp/direct": [remote],
            "/api/engine-v2/status": {"enabled": True, "available": True},
            "/api/engine-v2/catalog": {"tools": [row], "diagnostics": [], "migration": []},
            "/api/engine-v2/approvals": {"approvals": [approval]},
            "/api/health": {"provider": "ollama", "ollama": {"state": "ready", "models": [model]},
                            "build": {"version": "test", "revision": "browser"},
                            "inference": {"active": None, "queued": [], "state": "idle"}},
            "/api/tasks": {"tasks": tasks},
        }
        if method == "GET" and path in routes:
            return route.fulfill(json=routes[path])
        operations.append((path, method, body))
        if path == "/api/engine-v2/review-connector":
            row.update(status="reviewed", grant_revision="grant")
            return route.fulfill(json={"ok": True})
        if path.endswith("/decision"):
            approval.update(state="completed", run_state="completed")
            return route.fulfill(json={"ok": True})
        if path == "/api/tasks/draft":
            return route.fulfill(json={"draft": {"title": "Daily check", "prompt": "Summarize the project",
                "project_id": "personal", "model": "test-model", "enabled": True,
                "schedule": {"kind":"daily", "time": "09:00", "timezone": "UTC"}}})
        if path == "/api/tasks" and method == "POST":
            task = {**body, "id": "task-1", "enabled": True, "next_run_at": 1800000000}
            tasks.append(task)
            return route.fulfill(json=task)
        if path == "/api/tasks/task-1" and method == "PATCH":
            tasks[0].update(body)
            return route.fulfill(json=tasks[0])
        if path == "/api/tasks/task-1/runs":
            return route.fulfill(json={"runs":[]})
        return route.fulfill(status=404, json={"detail": "Fixture route missing: " + path})

    with sync_playwright() as playwright:
        launch = {"headless": True}
        if os.environ.get("CREW_AI_TEST_BROWSER"):
            launch["executable_path"] = os.environ["CREW_AI_TEST_BROWSER"]
        try:
            browser = playwright.chromium.launch(**launch)
        except Exception as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Chromium isn't installed")
            raise
        try:
            context = browser.new_context(viewport={"width":width, "height":844}, service_workers="block")
            context.route("**/*", fixture)
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(ORIGIN)
            expect(page.locator("#send")).to_be_enabled()
            expect(page.locator("#engine-status")).to_have_text("Engine V2")
            assert page.evaluate("globalThis.CrewEngineV2.engine()") == "v2"
            assert page.locator("#engine-v2-opt-in").count() == 0
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            def nav(target):
                if width < 801:
                    page.locator("#sidebar-toggle").click()
                page.locator(target).click()
            nav("#plugins-open")
            expect(page.locator(".connector-count")).to_have_text("0 of 1 tools reviewed")
            page.get_by_text("Review tools · 1 need review").click()
            # Large tool catalogs must not eagerly render every hidden schema.
            exact = page.get_by_role("region", name="Exact tool input schema", include_hidden=True)
            expect(exact).to_have_count(0)
            advanced = page.get_by_text("Exact schema and revisions", exact=True)
            advanced.click()
            expect(exact).to_be_visible()
            expect(exact).to_contain_text('"type": "object"')
            expect(advanced.locator("..").get_by_text(DIGEST, exact=True)).to_be_visible()
            advanced.click()
            expect(exact).to_have_count(0)
            advanced.focus()
            page.keyboard.press("Enter")
            expect(exact).to_be_visible()
            advanced.focus()
            page.keyboard.press("Enter")
            expect(exact).to_have_count(0)
            select = page.get_by_label("Select lookup for review")
            expect(select).not_to_be_checked()
            select.check()
            expect(page.get_by_text("Approval for every operation")).to_be_visible()
            page.once("dialog", lambda d: d.dismiss())
            page.get_by_role("button", name="Review 1 selected tool").click()
            assert not [op for op in operations if op[1] in {"POST", "PATCH", "DELETE"}]
            page.once("dialog", lambda d: d.accept())
            page.get_by_role("button", name="Review 1 selected tool").click()
            expect(page.locator(".connector-count")).to_have_text("1 of 1 tools reviewed")
            review = [op for op in operations if op[0].endswith("review-connector")][0][2]
            assert review == {"project_id": "personal", "server_id": remote["id"], "tools": [{
                "tool_name": row["tool_name"], "schema_digest": DIGEST,
                "connector_revision": "connection-revision", "expected_risk": "approval_required",
                "expected_revision": None}]}
            page.get_by_label("Close skills and tools").click()
            expect(page.locator("#engine-v2-notice")).to_contain_text("Review 1 pending operation")
            page.locator("#engine-v2-notice").click()
            expect(page.get_by_role("region", name="Exact operation arguments")).to_contain_text("exact fixture")
            expect(page.locator("#engine-v2-dialog").get_by_text(DIGEST, exact=True).first).to_be_visible()
            page.once("dialog", lambda d: d.accept())
            page.get_by_role("button", name="Approve exact operation").click()
            expect(page.locator(".engine-v2-state[data-state='completed']")).to_be_visible()
            assert [op[2] for op in operations if op[0].endswith("/decision")] == [
                {"project_id": "personal", "digest": DIGEST, "approved":True}]
            page.locator("#engine-v2-dialog").get_by_role("button", name="Close", exact=True).click()
            nav("#tasks-open")
            page.locator("#task-new").click()
            page.locator("#task-request").fill("Every day at 9am, summarize the project")
            page.locator("#task-draft-form button").click()
            expect(page.locator("#task-title")).to_have_value("Daily check")
            assert not tasks
            page.locator("#task-save").click()
            expect(page.locator(".task-card h3")).to_have_text("Daily check")
            expect(page.locator(".task-card")).to_contain_text("Every day at 09:00 · UTC")
            page.get_by_role("button", name="Pause", exact=True).click()
            expect(page.locator(".task-state")).to_have_text("Paused")
            page.get_by_text("Run history", exact=True).click()
            expect(page.locator(".task-history")).to_contain_text("No runs yet.")
            assert page.locator("#tasks-dialog").evaluate("(el)=>el.scrollWidth <= el.clientWidth + 2")
            assert not errors, errors
        finally:
            browser.close()
