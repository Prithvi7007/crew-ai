"""Real browser qualification of the first BAI shell slice (synthetic provider only)."""
import pytest
from test_browser import browser_page, running_app, ollama_control

pytestmark=pytest.mark.browser


def test_bai_theme_preferences_and_activity_navigation(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page
    page.emulate_media(color_scheme="dark")
    page.goto(base)
    expect(page.locator("html")).to_have_attribute("data-theme","dark")
    expect(page.locator("#send")).to_be_enabled()
    expect(page.locator(".brand")).to_contain_text("BAI")
    page.locator("#prompt").fill("Keep this synthetic draft")
    page.locator("#project-settings").click()
    page.locator("#appearance-theme").select_option("light")
    expect(page.locator("html")).to_have_attribute("data-theme","light")
    page.keyboard.press("Escape")
    expect(page.locator("#prompt")).to_have_value("Keep this synthetic draft")
    page.locator("#activity-open").click()
    expect(page.locator("#runs-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#runs-dialog")).not_to_be_visible()
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme","light")
    page.locator("#project-settings").click()
    page.locator("#appearance-theme").select_option("system")
    expect(page.locator("html")).to_have_attribute("data-theme","dark")


@pytest.mark.parametrize("width",[320,375,768,1024,1440])
def test_bai_shell_reflow(browser_page,width):
    from playwright.sync_api import expect
    page,base=browser_page
    page.set_viewport_size({"width":width,"height":900})
    page.goto(base)
    expect(page.locator("#send")).to_be_enabled()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.locator("#prompt")).to_be_visible()
    expect(page.locator("#model")).to_be_visible()
    expect(page.locator("#files-open")).to_be_visible()
    if width <= 800:
        page.locator("#sidebar-toggle").click()
        expect(page.locator("#activity-open")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("#sidebar-toggle")).to_be_focused()


@pytest.mark.parametrize("mode",["light","dark"])
def test_bai_native_file_control_contrast_and_memory_labels(browser_page,mode):
    """Catch real computed style regressions, not just intended token values."""
    import re
    from pathlib import Path
    from playwright.sync_api import expect

    page,base=browser_page
    page.set_viewport_size({"width":390,"height":844})
    page.emulate_media(color_scheme=mode)
    page.goto(base)
    expect(page.locator("html")).to_have_attribute("data-theme",mode)
    expect(page.locator("#send")).to_be_enabled()

    def luminance(color):
        values=[int(v)/255 for v in re.findall(r"\d+",color)[:3]]
        assert len(values)==3,color
        rgb=[v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in values]
        return .2126*rgb[0]+.7152*rgb[1]+.0722*rgb[2]

    review=Path(__file__).resolve().parents[1]/"output"/"ui-review"
    review.mkdir(parents=True,exist_ok=True)
    page.screenshot(path=str(review/f"bai-shell-{mode}-390.png"))
    page.locator("#files-open").click()
    expect(page.locator("#file-picker")).to_be_enabled()
    colors=page.locator("#file-picker").evaluate("""el => {
      const s=getComputedStyle(el,'::file-selector-button');
      return [s.color,s.backgroundColor];
    }""")
    a,b=sorted(luminance(c) for c in colors)
    assert (b+.05)/(a+.05)>=4.5,colors
    page.screenshot(path=str(review/f"bai-files-{mode}-390.png"))
    page.keyboard.press("Escape")
    page.locator("#sidebar-toggle").click()
    page.locator("#memory-open").click()
    expect(page.locator("#memory-dialog")).to_be_visible()
    assert page.locator("#memory-search").evaluate("""el =>
      el.getBoundingClientRect().width >= el.parentElement.getBoundingClientRect().width-2""")


def test_bai_home_actions_and_real_reasoning_mode(browser_page,ollama_control):
    from playwright.sync_api import expect
    page,base=browser_page
    page.goto(base)
    expect(page.locator("#send")).to_be_enabled()
    expect(page.locator("#mode-standard")).to_have_attribute("aria-pressed","true")
    from pathlib import Path
    review=Path(__file__).resolve().parents[1]/"output"/"ui-review"
    review.mkdir(parents=True,exist_ok=True)
    for theme in ("light","dark"):
        page.emulate_media(color_scheme=theme)
        expect(page.locator("html")).to_have_attribute("data-theme",theme)
        # Check computed paired contrast immediately after switching, not
        # merely the intended stylesheet tokens.
        for selector in ("#new","#mode-standard",".workspace-actions .current-page"):
            ratio=page.locator(selector).evaluate(r"""el => {
              const style=getComputedStyle(el);
              const lum=c=>c.match(/\d+/g).slice(0,3).map(v=>Number(v)/255)
                .map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4)
                .reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
              const a=lum(style.color), b=lum(style.backgroundColor);
              return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
            }""")
            assert ratio>=4.5,(theme,selector,ratio)
        page.screenshot(path=str(review/f"bai-redesign-{theme}-1440.png"),animations="disabled")
    page.locator("#mode-smart").click()
    expect(page.locator("#think")).to_be_checked()
    expect(page.locator("#mode-smart")).to_have_attribute("aria-pressed","true")
    page.locator("#generation-settings>summary").click()
    page.locator("#think").uncheck()
    page.keyboard.press("Escape")
    expect(page.locator("#mode-standard")).to_have_attribute("aria-pressed","true")
    page.locator("#home-research").click()
    expect(page.locator("#prompt")).to_have_value("Research ")
    page.locator("#prompt").fill("Preserve draft")
    page.locator("#home-create").click()
    expect(page.locator("#prompt")).to_have_value("Preserve draft")
    # Click the button's own padding, not a rounded-off corner or a child.
    create = page.locator("#home-create")
    assert create.evaluate("""el => {
      const r=el.getBoundingClientRect();
      return document.elementFromPoint(r.left+13,r.top+13)===el;
    }""")
    create.click(position={"x": 12, "y": 12})
    expect(page.locator("#prompt")).to_have_value("Preserve draft")
    page.locator("#home-files").click()
    expect(page.locator("#files-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    page.locator("#mode-smart").click()
    page.locator("#send").click()
    expect(page.locator(".turn.assistant")).to_contain_text("Hello from the simulated local model",timeout=30000)
    assert ollama_control['calls'][-1].get('think') is True


def test_bai_artifact_cards_use_backend_id_only(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page
    page.goto(base)
    expect(page.locator("#send")).to_be_enabled()
    artifact_id='1'*64
    page.evaluate("""id => {
      const parent=document.createElement('div');document.querySelector('#messages').append(parent);
      CrewResearch.render(parent,{artifacts:[
        {artifact_id:id,filename:'report.csv',byte_size:12,sha256:'2'.repeat(64),lifecycle:'ready',url:'http://127.0.0.1/private'},
        {artifact_id:'3'.repeat(64),filename:'pending.pdf',lifecycle:'unavailable',availability_reason:'Verified bytes unavailable'},
        {artifact_id:'https://example.com',filename:'unsafe',lifecycle:'ready',byte_size:1,sha256:'4'.repeat(64)}
      ]});
    }""",artifact_id)
    expect(page.locator('.artifact-card')).to_have_count(2)
    expect(page.locator('.artifact-card a')).to_have_count(1)
    expect(page.locator('.artifact-card a')).to_have_attribute('href',f'/api/artifacts/{artifact_id}/download')
    expect(page.locator('.artifact-card').nth(1)).to_contain_text('Verified bytes unavailable')


def test_bai_file_knowledge_and_local_inbox(browser_page):
    """Real authenticated API, synthetic document, actual button and state changes."""
    from playwright.sync_api import expect
    page,base=browser_page
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    page.locator('#activity-open').click()
    expect(page.locator('#inbox-list')).to_contain_text('No notifications.')
    page.get_by_role('button',name='Turn on notifications: File ready').click()
    expect(page.get_by_role('button',name='Turn off notifications: File ready')).to_be_visible()
    page.keyboard.press('Escape')
    page.locator('#files-open').click()
    expect(page.locator('#file-picker')).to_be_enabled()
    page.locator('#file-picker').set_input_files({'name':'knowledge-fixture.txt','mimeType':'text/plain','buffer':b'forecast demand 88000'})
    expect(page.get_by_role('checkbox',name='Use knowledge-fixture.txt')).to_be_checked()
    page.get_by_role('button',name='Add to knowledge: knowledge-fixture.txt').click()
    expect(page.get_by_role('button',name='Remove from knowledge: knowledge-fixture.txt')).to_be_visible()
    page.get_by_role('button',name='Remove from knowledge: knowledge-fixture.txt').click()
    expect(page.get_by_role('button',name='Add to knowledge: knowledge-fixture.txt')).to_be_visible()
    page.keyboard.press('Escape')
    page.locator('#activity-open').click()
    expect(page.locator('#inbox-list')).to_contain_text('File ready')
    page.get_by_role('button',name='Mark read',exact=True).click()
    expect(page.locator('#inbox-list')).to_contain_text('Read')
    page.get_by_role('button',name='Turn off notifications: File ready').click()
    expect(page.get_by_role('button',name='Turn on notifications: File ready')).to_be_visible()


def test_bai_browser_download_verified_bytes_and_reuse(browser_page,ollama_control):
    """Seed only the isolated browser fixture's durable ledger, then use real HTTP."""
    import asyncio
    import base64
    from contextlib import closing
    from hashlib import sha256
    import json
    from pathlib import Path
    import sqlite3
    from playwright.sync_api import expect
    from crew_core.contracts import TurnRequest,canonical_digest
    from v1_migrations import accept_turn
    import agent_ledger
    import artifact_store
    import workspace_store
    page,base=browser_page
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    data=b'category,value\nexample,42\n'
    env=ollama_control['gateway']['env']
    rid='browser-generated-file'
    # Playwright owns an event loop on this thread. Seed and commit on a
    # separate thread with its own SQLite connection and asyncio loop.
    from concurrent.futures import ThreadPoolExecutor
    def seed_artifact():
        with closing(sqlite3.connect(env['CREW_AI_DB'],timeout=10)) as db,db:
            db.row_factory=sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            scope=workspace_store.resolve_v1_scope(db,'personal',profile_id=env.get('CREW_AI_PROFILE','primary'),
                actor_id=canonical_digest({'actor':'crew'}))
            accept_turn(db,scope,TurnRequest(client_request_id=rid,mode='standard',user_text='Synthetic output'),existing_run_id=rid)
            db.execute("""INSERT INTO analysis_runs(id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated)
                VALUES (?,?,?,'personal',?,?,'completed',1,1)""",
                (rid,rid,rid,json.dumps({'model':'small-test-model','content':'Synthetic output'}),'{}'))
            agent_ledger.claim(db,rid,'export',{'fixture':True})
            agent_ledger.complete(db,rid,'export',{'kind':'python','binding':{'name':'run_python',
                'schema_digest':'2'*64,'permission_version':scope.permission_version},
                'result':{'exit_code':0,'timed_out':False,'artifacts':[{'name':'verified.csv',
                    'size':len(data),'sha256':sha256(data).hexdigest(),'data':base64.b64encode(data).decode()}]}})
            prepared=asyncio.run(artifact_store.prepare(db,scope,rid))
            artifact_store.commit(db,prepared)
            return prepared[0][0]
    with ThreadPoolExecutor(max_workers=1) as executor:
        artifact=executor.submit(seed_artifact).result(timeout=30)
    assert artifact.lifecycle=='ready'
    page.evaluate("""async id=>{
        const response=await fetch('/api/artifacts/'+id);
        if(!response.ok)throw Error('Metadata unavailable');
        const parent=document.createElement('div');document.querySelector('#messages').append(parent);
        CrewResearch.render(parent,{artifacts:[await response.json()]});
    }""",artifact.artifact_id)
    with page.expect_download() as result:
        page.get_by_role('link',name='Download verified.csv').click()
    download=result.value
    assert download.suggested_filename=='verified.csv'
    assert sha256(download.path().read_bytes()).hexdigest()==sha256(data).hexdigest()
    page.get_by_role('button',name='Use in chat',exact=True).click()
    expect(page.locator('.artifact-card')).to_contain_text('Selected for your next message.')
    page.locator('#files-open').click()
    expect(page.get_by_role('checkbox',name='Use verified.csv')).to_be_checked()
    review=Path(__file__).resolve().parents[1]/'output'/'ui-review'
    review.mkdir(parents=True,exist_ok=True)
    page.screenshot(path=str(review/'bai-verified-file-reuse.png'))


def test_bai_copy_response(browser_page):
    from playwright.sync_api import expect
    page,base=browser_page
    page.context.grant_permissions(['clipboard-read','clipboard-write'],origin=base)
    page.goto(base)
    expect(page.locator('#send')).to_be_enabled()
    page.locator('#prompt').fill('Synthetic clipboard response')
    page.locator('#send').click()
    button=page.get_by_role('button',name='Copy response',exact=True)
    expect(button).to_be_visible()
    expected=page.locator('.turn.assistant .body').inner_text()
    button.click()
    expect(page.locator('.response-actions [role=status]')).to_have_text('Copied')
    assert page.evaluate('navigator.clipboard.readText()')==expected


@pytest.mark.parametrize("theme",["light","dark"])
@pytest.mark.parametrize("width,height",[(1440,900),(1024,768),(390,844),(320,568)])
def test_product_home_layout_has_task_cards_and_visible_composer(browser_page,theme,width,height):
    from playwright.sync_api import expect
    from pathlib import Path
    page,base=browser_page
    review=Path(__file__).resolve().parents[1]/"output"/"ui-review"
    review.mkdir(parents=True,exist_ok=True)
    page.set_viewport_size({"width":width,"height":height})
    page.emulate_media(color_scheme=theme)
    page.goto(base)
    expect(page.locator("#send")).to_be_enabled()
    expect(page.locator("html")).to_have_attribute("data-theme",theme)
    expect(page.locator(".welcome h1")).to_have_text("What can we accomplish today?")
    cards=page.locator(".home-actions button")
    expect(cards).to_have_count(3)
    expect(page.locator("#prompt")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator("#send").evaluate("el => el.getBoundingClientRect().bottom <= window.innerHeight")
    assert page.locator(".composer").evaluate("el => el.getBoundingClientRect().height < innerHeight")
    if width>=1024:
        assert page.locator(".home-actions").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length")==3
        assert cards.last.evaluate("""el => el.getBoundingClientRect().bottom <= document.querySelector('#messages').getBoundingClientRect().bottom+1""")
    if width>=1440:
        assert page.locator(".composer").evaluate("el => el.getBoundingClientRect().bottom < window.innerHeight - 10")
    if width<=800:
        for card in cards.all():
            card.scroll_into_view_if_needed()
            assert card.evaluate("""el=>{const r=el.getBoundingClientRect(),m=document.querySelector('#messages').getBoundingClientRect();return r.height>=64 && r.top>=m.top-1 && r.bottom<=m.bottom+1}""")
        page.locator("#messages").evaluate("el=>el.scrollTop=0")
        expect(page.locator("#jump-to-bottom")).not_to_be_visible()
        if width<=380 and height<=620:
            assert cards.first.evaluate("""el => el.getBoundingClientRect().bottom <= document.querySelector('#messages').getBoundingClientRect().bottom+1""")
    page.screenshot(path=str(review/f"bai-product-{theme}-{width}.png"),animations="disabled")
    cards.first.click()
    expect(page.locator("#prompt")).to_have_value("Research ")
    page.locator("#home-files").click()
    expect(page.locator("#files-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    page.locator("#sidebar-toggle").click()
    if width<=800:
        expect(page.locator("#navigation-dialog")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("#sidebar-toggle")).to_be_focused()
    else:
        assert page.locator(".layout").evaluate("el=>el.classList.contains('nav-collapsed')")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("prompt,model_reply",[("Hi!","Glad to see you."),("Good morning","Morning! Ready when you are."),("Hello, explain the result","The result is a measured change, not a forecast.")])
def test_actual_model_text_is_not_replaced_by_a_canned_reply(browser_page,ollama_control,prompt,model_reply):
    from playwright.sync_api import expect
    page,base=browser_page
    ollama_control["chunks"]=[model_reply[:4],model_reply[4:]]
    ollama_control["reasoning"]="synthetic reasoning marker — must not be published"
    page.goto(base)
    expect(page.locator("#send")).to_be_enabled()
    page.locator("#prompt").fill(prompt)
    page.locator("#send").click()
    expect(page.locator(".turn.assistant .body")).to_have_text(model_reply)
    expect(page.locator("#status")).to_have_text("Saved to history")
    assert not page.get_by_text(ollama_control["reasoning"],exact=False).count()
    assert any(m.get("role")=="user" and prompt in m.get("content","") for call in ollama_control["calls"] for m in call["messages"])


def test_product_receipts_keep_unresolved_job_visible_and_copy_full_answer(browser_page):
    from playwright.sync_api import expect
    from pathlib import Path
    page,base=browser_page
    page.context.grant_permissions(["clipboard-read","clipboard-write"],origin=base)
    page.goto(base)
    expect(page.locator("#send")).to_be_enabled()
    expected=page.evaluate("""() => {
      document.querySelector('#messages').replaceChildren();
      turn('user','Make an example presentation');
      const report='**Operation outcomes (backend receipts)**\\n- Provider job: queued.';
      const text='The provider accepted the request.\\n\\n'+report;
      const row=turn('assistant',text);
      const digest='a'.repeat(64);
      renderTurnEvidence(row,{operation_outcome_receipt:{rows:[{status:'acknowledged',job:{state:'queued'}}],report_sha256:digest},
        operation_display:{report,report_sha256:digest,review_required:true},
        artifacts:[{artifact_id:'1'.repeat(64),filename:'example-presentation.pptx',media_type:'application/vnd.openxmlformats-officedocument.presentationml.presentation',byte_size:1200,sha256:'2'.repeat(64),lifecycle:'ready'}]});
      return text;
    }""")
    details=page.locator(".operation-receipts")
    expect(details).to_have_attribute("open","")
    expect(details.locator("summary")).to_contain_text("review required")
    expect(details).to_contain_text("Provider job: queued.")
    expect(page.locator(".artifact-card")).to_be_visible()
    review=Path(__file__).resolve().parents[1]/"output"/"ui-review"
    review.mkdir(parents=True,exist_ok=True)
    page.screenshot(path=str(review/"bai-product-receipts-artifact.png"),animations="disabled")
    details.locator("summary").click()
    assert not details.evaluate("el=>el.open")
    page.get_by_role("button",name="Copy response",exact=True).click()
    expect(page.locator(".response-actions [role=status]")).to_have_text("Copied")
    assert page.evaluate("navigator.clipboard.readText()")==expected
