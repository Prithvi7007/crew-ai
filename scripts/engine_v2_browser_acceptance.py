"""Real Chromium driving the full CREW UI against an isolated ASGI TestClient.

Only the loopback-equivalent test origin is allowed. The browser uses real app
assets, DOM, navigation, and API calls. The ASGI boundary is in-process, not
a deployed HTTP service. Inference and connector outcomes are synthetic.
"""
from urllib.parse import urlsplit

ORIGIN='https://testserver'
GENERATION_SETTINGS_TOGGLE='#generation-settings > summary'


def gateway_path(url):
    parts=urlsplit(url)
    if ((parts.scheme,parts.netloc)!=('https','testserver')
            or not parts.path.startswith('/') or parts.path.startswith('//')):
        return None
    return parts.path+('?' + parts.query if parts.query else '')


def run_browser(client, *, calls, state, read_code, write_code, ledger, executable=None):
    from playwright.sync_api import sync_playwright, expect
    from scripts.engine_v2_acceptance import verify_pending_write, verify_completed_write

    expect.set_options(timeout=20000)
    assert str(client.base_url).rstrip('/')==ORIGIN,'Browser client must target the isolated test origin'
    response=client.patch('/api/projects/personal',json={'settings':{
        'plugins':[], 'memory_mode':'off','context_mode':'recent','context':8192,'output_tokens':512}})
    response.raise_for_status()
    submissions=[]
    decisions=[]
    reviews=[]
    page_errors=[]

    def proxy(route):
        request=route.request
        path=gateway_path(request.url)
        if path is None:
            route.abort()
            return
        # Browser-origin requests are forwarded to the actual authenticated
        # TestClient. No endpoint or HTTP header can escape the test origin.
        headers={k:v for k,v in request.headers.items() if k in ('origin','content-type','accept')}
        payload=request.post_data_buffer
        result=client.request(request.method,path,headers=headers,content=payload)
        if request.method=='POST':
            if path=='/api/runs' and result.status_code==200:
                submissions.append((request.post_data_json,result.json()['id']))
            elif path.startswith('/api/engine-v2/approvals/') and path.endswith('/decision'):
                decisions.append(request.post_data_json)
            elif path=='/api/engine-v2/review':
                reviews.append(request.post_data_json)
        # TestClient has already decoded any content encoding.
        response_headers={k:v for k,v in result.headers.items() if k not in ('content-length','content-encoding','transfer-encoding')}
        route.fulfill(status=result.status_code,headers=response_headers,body=result.content)

    def pending(rid):
        response=client.get('/api/engine-v2/approvals',params={'project_id':'personal','run_id':rid})
        response.raise_for_status()
        rows=[row for row in response.json()['approvals'] if row['state']=='pending']
        assert len(rows)==1 and rows[0]['arguments']=={'value':'phase6-test'},'Expected exact pending write'
        return rows[0]

    with sync_playwright() as p:
        options={'headless':True}
        if executable:
            options['executable_path']=executable
        browser=p.chromium.launch(**options)
        try:
            context=browser.new_context(viewport={'width':1280,'height':900},service_workers='block')
            context.route('**/*',proxy)
            page=context.new_page()
            page.set_default_timeout(20000)
            page.on('pageerror',lambda error:page_errors.append(str(error)[:160]))
            page.goto(ORIGIN+'/',wait_until='domcontentloaded')
            assert page.evaluate('window.isSecureContext && typeof crypto.randomUUID === "function"'),'Secure browser context unavailable'
            launch=page.locator('#engine-v2-open')
            panel=page.locator('#engine-v2-dialog')
            opt=page.locator('#engine-v2-opt-in')
            expect(launch).to_be_enabled()
            expect(launch).to_be_visible()
            launch.click()
            expect(panel).to_be_visible()
            expect(opt).not_to_be_checked()
            read_card=panel.locator('article').filter(has=page.get_by_role('heading',name='read_probe',exact=True))
            write_card=panel.locator('article').filter(has=page.get_by_role('heading',name='write_probe',exact=True))
            expect(read_card.locator('.engine-v2-state[data-state="unreviewed"]')).to_be_visible()
            expect(write_card.locator('.engine-v2-state[data-state="unreviewed"]')).to_be_visible()
            # Native details elements intentionally hide grant controls until
            # the reviewer expands the exact schema and identity disclosure.
            read_card.locator('summary').click()
            expect(read_card.get_by_role('region',name='Exact tool input schema')).to_be_visible()
            read_access=read_card.get_by_role('button',name='Grant reviewed read access')
            write_access=write_card.get_by_role('button',name='Grant subject to operation approval')
            expect(read_access).to_be_enabled()
            page.once('dialog',lambda dialog:dialog.dismiss())
            read_access.click()
            expect(read_access).to_be_enabled()
            assert not reviews,'Dismissed tool review sent a write'
            page.once('dialog',lambda dialog:dialog.accept())
            read_access.click()
            # A successful review re-renders the catalog, closing disclosures.
            # Assert the visible reviewed status instead of a hidden revoke button.
            expect(read_card.locator('.engine-v2-state[data-state="reviewed"]')).to_be_visible()
            write_card.locator('summary').click()
            expect(write_card.get_by_role('region',name='Exact tool input schema')).to_be_visible()
            expect(write_access).to_be_enabled()
            page.once('dialog',lambda dialog:dialog.accept())
            write_access.click()
            expect(write_card.locator('.engine-v2-state[data-state="reviewed"]')).to_be_visible()
            assert len(reviews)==2 and all(row['project_id']=='personal' for row in reviews)
            opt.check()
            panel.get_by_role('button',name='Close',exact=True).click()
            expect(panel).not_to_be_visible()
            expect(page.locator('#send')).to_be_enabled()
            print('PASS Chromium default-off opt-in and reviewed connector grants',flush=True)
            # The browser defaults to Full capacity, which would probe the
            # actual desktop model. Set manual context through the real UI.
            settings_toggle=page.locator(GENERATION_SETTINGS_TOGGLE)
            expect(settings_toggle).to_have_count(1)
            settings_toggle.click()
            page.locator('#generation-mode').select_option('manual')
            page.locator('#context').select_option('8192')
            page.locator('#output-tokens').fill('512')
            expect(page.locator('#generation-mode')).to_have_value('manual')
            expect(page.locator('#context')).to_have_value('8192')
            expect(page.locator('#output-tokens')).to_have_value('512')
            settings_toggle.click()
            print('PASS Chromium manual generation configuration',flush=True)

            def submit(prompt):
                expect(page.locator('#send')).to_be_enabled()
                old=len(submissions)
                page.locator('#prompt').fill(prompt)
                with page.expect_response(lambda r: r.url==ORIGIN+'/api/runs' and r.request.method=='POST') as received:
                    page.locator('#send').click()
                assert received.value.ok,'UI run submission failed'
                assert len(submissions)==old+1,'Expected one UI run submission'
                body,rid=submissions[-1]
                assert body['chat']['execution_engine']=='v2','UI did not select Engine V2'
                assert body['chat']['generation_mode']=='manual','Browser would probe live model capacity'
                assert received.value.json()['plan']['engine']=='v2','Server did not freeze V2'
                return rid

            read=submit('READ: Retrieve the synthetic code.')
            expect(page.locator('#messages')).to_contain_text(read_code)
            expect(page.locator('#send')).to_be_enabled()
            assert calls==[('read_probe',{})] and len(ledger(read))==1
            print('PASS Chromium chat submission and real API read receipt',flush=True)
            start=len(calls)
            write=submit('WRITE: Use write_probe with exact fixture value.')
            notice=page.locator('#engine-v2-notice')
            expect(notice).to_contain_text('Review 1 pending operation')
            row=pending(write)
            before=list(ledger(write))
            verify_pending_write(row,calls[start:],before,state,read_code)
            # Reload the actual document while the chat is blocked. The pending
            # operation must remain visible even though the new-run opt-in resets.
            page.reload(wait_until='domcontentloaded')
            expect(notice).to_contain_text('Review 1 pending operation')
            notice.click()
            expect(panel).to_be_visible()
            expect(opt).not_to_be_checked()
            exact=panel.get_by_role('region',name='Exact operation arguments')
            expect(exact).to_contain_text('phase6-test')
            expect(panel.get_by_text(row['digest'],exact=True)).to_be_visible()
            approve=panel.get_by_role('button',name='Approve exact operation')
            expect(approve).to_be_enabled()
            page.set_viewport_size({'width':390,'height':844})
            expect(approve).to_be_visible()
            assert panel.evaluate('(el)=>el.scrollWidth <= el.clientWidth + 2'),'Approval dialog has horizontal overflow at mobile width'
            page.once('dialog',lambda dialog:dialog.dismiss())
            approve.click()
            assert not decisions
            verify_pending_write(row,calls[start:],ledger(write),state,read_code)
            page.once('dialog',lambda dialog:dialog.accept())
            approve.click()
            expect(panel.locator('.engine-v2-state[data-state="completed"]')).to_be_visible()
            assert decisions==[{'project_id':'personal','digest':row['digest'],'approved':True}]
            verify_completed_write(row,calls[start:],ledger(write),state,read_code,write_code)
            panel.get_by_role('button',name='Close',exact=True).click()
            expect(page.locator('#messages')).to_contain_text(write_code)
            expect(page.locator('#send')).to_be_enabled()
            print('PASS Chromium reload recovery, mobile exact approval and single dispatch',flush=True)
            assert not page_errors,'Browser JavaScript errors: '+str(page_errors)
        finally:
            browser.close()
    print('ENGINE_V2_BROWSER_ACCEPTANCE PASS (Chromium/actual ASGI/synthetic model and connector)',flush=True)
